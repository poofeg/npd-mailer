"""Отправка письма с чеком через aiosmtplib."""

import logging
from dataclasses import dataclass
from decimal import Decimal  # noqa: TC003 — dataclass материализует аннотации
from email.message import EmailMessage
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiosmtplib
from jinja2 import Environment, FileSystemLoader, Template, TemplateError, select_autoescape

from ..models.income import ReceiptPosition  # noqa: TC001 — dataclass материализует аннотации
from ..utils.validation import is_valid_email

if TYPE_CHECKING:
    from ..config import Settings

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / 'templates'
RECEIPT_IMAGE_CID_SUFFIX = '@npd-mailer'
DEFAULT_EMAIL_SUBJECT = 'Ваш чек по заказу'


class EmailServiceError(RuntimeError):
    """Ошибка отправки письма."""


@dataclass(frozen=True, slots=True)
class ReceiptEmail:
    """Данные для письма с чеком."""

    to: str
    items: tuple[ReceiptPosition, ...]
    amount: Decimal
    print_url: str
    receipt_uuid: str
    event_name: str | None = None
    order_number: int | None = None
    attachment: bytes | None = None


@dataclass(frozen=True, slots=True)
class ReceiptAttachment:
    """Описание файла чека, определённое по его сигнатуре."""

    maintype: str
    subtype: str
    filename: str
    inline: bool


def detect_attachment(data: bytes, receipt_uuid: str) -> ReceiptAttachment | None:
    """Определить формат файла чека по сигнатуре.

    API «Мой налог» на `/receipt/{inn}/{uuid}/print` обычно отдаёт PNG,
    но может вернуть PDF или JPEG. Неизвестные данные не прикладываем, чтобы
    не отправлять файл с неверным расширением.
    """
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return ReceiptAttachment(
            maintype='image',
            subtype='png',
            filename=f'receipt-{receipt_uuid}.png',
            inline=True,
        )
    if data.startswith(b'\xff\xd8\xff'):
        return ReceiptAttachment(
            maintype='image',
            subtype='jpeg',
            filename=f'receipt-{receipt_uuid}.jpg',
            inline=True,
        )
    if data.startswith(b'%PDF'):
        return ReceiptAttachment(
            maintype='application',
            subtype='pdf',
            filename=f'receipt-{receipt_uuid}.pdf',
            inline=False,
        )

    logger.warning(
        'Неизвестный формат файла чека (receipt=%s, первые байты=%r), вложение пропущено',
        receipt_uuid,
        data[:8],
    )
    return None


def format_money(amount: Decimal) -> str:
    """Отформатировать сумму в рублях: `1 000,00 ₽`."""
    formatted = f'{amount:,.2f}'.replace(',', '\u00a0').replace('.', ',')
    return f'{formatted} ₽'


# Автоэкранирование включено только для HTML: текстовую версию письма
# экранировать нельзя, иначе `&` превратится в `&amp;`.
_templates = Environment(
    loader=FileSystemLoader(TEMPLATES_DIR),
    autoescape=select_autoescape(default=False, default_for_string=False),
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)
_templates.filters['money'] = format_money


class EmailService:
    """Формирование и отправка письма с чеком через SMTP."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._subject_template: Template | None = None
        try:
            self._subject_template = _templates.from_string(settings.email_subject)
        except TemplateError as exc:
            logger.warning(
                'Некорректный шаблон EMAIL_SUBJECT (%r), используется %r: %s',
                settings.email_subject,
                DEFAULT_EMAIL_SUBJECT,
                exc,
            )

    def _build_subject(self, event_name: str | None) -> str:
        """Тема письма из Jinja2-шаблона `EMAIL_SUBJECT` (`{{ event_name }}`).

        Если мероприятие в вебхуке не передано, шаблон с `{{ event_name }}`
        дал бы «... на «»», поэтому используется тема по умолчанию.
        """
        if not event_name or self._subject_template is None:
            return DEFAULT_EMAIL_SUBJECT

        subject = self._subject_template.render(event_name=event_name).strip()
        return subject or DEFAULT_EMAIL_SUBJECT

    def _build_message(self, receipt: ReceiptEmail) -> EmailMessage:
        """Собрать MIME-письмо: текст, HTML и файл чека (PNG/JPEG/PDF)."""
        attachment = detect_attachment(receipt.attachment, receipt.receipt_uuid) if receipt.attachment else None
        image_cid = (
            f'receipt-{receipt.receipt_uuid}{RECEIPT_IMAGE_CID_SUFFIX}'
            if attachment is not None and attachment.inline
            else None
        )
        attachment_note = None
        if attachment is not None:
            attachment_note = (
                'Изображение чека приложено к письму.' if attachment.inline else 'Чек приложен к письму в формате PDF.'
            )

        context: dict[str, Any] = {
            'items': receipt.items,
            'total': receipt.amount,
            'print_url': receipt.print_url,
            'image_cid': image_cid,
            'attachment_note': attachment_note,
            'order_number': receipt.order_number,
        }

        message = EmailMessage()
        message['From'] = self._settings.smtp_from_header
        message['To'] = receipt.to
        message['Subject'] = self._build_subject(receipt.event_name)

        bcc_recipients = self._bcc_recipients(receipt.to)
        if bcc_recipients:
            # aiosmtplib добавит адреса в SMTP-envelope, но удалит заголовок
            # Bcc перед передачей письма, поэтому получатели скрыты друг от друга.
            message['Bcc'] = ', '.join(bcc_recipients)

        message.set_content(_templates.get_template('receipt.txt').render(context))
        message.add_alternative(_templates.get_template('receipt.html').render(context), subtype='html')

        if attachment is not None and receipt.attachment is not None:
            if image_cid is not None:
                message.add_attachment(
                    receipt.attachment,
                    maintype=attachment.maintype,
                    subtype=attachment.subtype,
                    filename=attachment.filename,
                    disposition='inline',
                    cid=f'<{image_cid}>',
                )
            else:
                message.add_attachment(
                    receipt.attachment,
                    maintype=attachment.maintype,
                    subtype=attachment.subtype,
                    filename=attachment.filename,
                    disposition='attachment',
                )

        return message

    def _bcc_recipients(self, buyer_email: str) -> list[str]:
        """Разобрать `SMTP_BCC`: список адресов через запятую или точку с запятой.

        Некорректные адреса пропускаются с предупреждением, дубликаты и адрес
        покупателя исключаются.
        """
        recipients: list[str] = []
        seen = {buyer_email.strip().lower()}

        for raw_address in self._settings.smtp_bcc:
            address = raw_address.strip()
            if not address:
                continue

            key = address.lower()
            if key in seen:
                continue
            if not is_valid_email(address):
                logger.warning('Некорректный адрес в SMTP_BCC пропущен: %r', address)
                continue

            seen.add(key)
            recipients.append(address)

        return recipients

    async def send_receipt(self, receipt: ReceiptEmail) -> None:
        """Отправить письмо с чеком.

        Raises:
            EmailServiceError: SMTP-сервер недоступен или отклонил письмо.
        """
        message = self._build_message(receipt)

        password = self._settings.smtp_password

        try:
            await aiosmtplib.send(
                message,
                hostname=self._settings.smtp_host,
                port=self._settings.smtp_port,
                username=self._settings.smtp_user,
                password=password.get_secret_value() if password is not None else None,
                use_tls=self._settings.smtp_use_tls,
                timeout=self._settings.smtp_timeout,
            )
        except Exception as exc:  # noqa: BLE001 — SMTP-ошибки приводим к доменной
            raise EmailServiceError(f'Не удалось отправить письмо: {exc}') from exc

        logger.info('Письмо с чеком отправлено на %s (receipt=%s)', receipt.to, receipt.receipt_uuid)
