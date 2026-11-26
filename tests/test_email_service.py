"""Тесты формирования и отправки письма с чеком."""

from dataclasses import replace
from decimal import Decimal
from email.message import EmailMessage
from typing import Any

import aiosmtplib
import pytest

from npd_mailer.config import Settings
from npd_mailer.models.income import ReceiptPosition
from npd_mailer.services.email_service import (
    EmailService,
    EmailServiceError,
    ReceiptEmail,
    format_money,
)


@pytest.fixture
def receipt() -> ReceiptEmail:
    return ReceiptEmail(
        to='buyer@example.com',
        items=(
            ReceiptPosition(
                name='Входной билет на мероприятие "Тест", 28.11.2026, № 125780948',
                amount=Decimal('1000.50'),
            ),
        ),
        amount=Decimal('1000.50'),
        print_url='https://lknpd.nalog.ru/api/v1/receipt/770000000000/receipt-uuid-1/print',
        receipt_uuid='receipt-uuid-1',
        event_name='Тестовое мероприятие',
        order_number=4360,
        attachment=b'%PDF-1.4 receipt',
    )


def test_format_money() -> None:
    assert format_money(Decimal('1000')) == '1\u00a0000,00 ₽'
    assert format_money(Decimal('1000.5')) == '1\u00a0000,50 ₽'


def test_build_message_contains_html_and_attachments(
    settings: Settings,
    receipt: ReceiptEmail,
) -> None:
    message = EmailService(settings)._build_message(receipt)

    assert message['Subject'] == 'Ваш чек по заказу на «Тестовое мероприятие»'
    assert message['From'] == 'sender@example.com'
    assert message['To'] == 'buyer@example.com'

    html_part = message.get_body(preferencelist=('html',))
    assert html_part is not None
    html_body = html_part.get_content()
    assert receipt.print_url in html_body
    assert 'Входной билет на мероприятие' in html_body
    assert 'Чек по вашему заказу № 4360 сформирован.' in html_body
    assert '1\u00a0000,50 ₽' in html_body

    text_part = message.get_body(preferencelist=('plain',))
    assert text_part is not None
    text_body = text_part.get_content()
    assert 'Входной билет на мероприятие' in text_body
    assert 'Чек по вашему заказу № 4360 сформирован.' in text_body
    assert 'Итого: 1\u00a0000,50 ₽' in text_body


def test_message_without_order_number_omits_it(settings: Settings, receipt: ReceiptEmail) -> None:
    receipt = replace(receipt, order_number=None)

    message = EmailService(settings)._build_message(receipt)

    html_part = message.get_body(preferencelist=('html',))
    assert html_part is not None
    assert 'Чек по вашему заказу сформирован.' in html_part.get_content()

    text_part = message.get_body(preferencelist=('plain',))
    assert text_part is not None
    assert 'Чек по вашему заказу сформирован.' in text_part.get_content()

    attachments = list(message.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_content_type() == 'application/pdf'
    assert attachments[0].get_filename() == 'receipt-receipt-uuid-1.pdf'
    assert attachments[0].get_content() == b'%PDF-1.4 receipt'
    assert attachments[0].get_content_disposition() == 'attachment'


def test_subject_without_event_name_uses_default(settings: Settings, receipt: ReceiptEmail) -> None:
    receipt = replace(receipt, event_name=None)

    message = EmailService(settings)._build_message(receipt)

    assert message['Subject'] == 'Ваш чек по заказу'


def test_subject_template_can_be_customized(settings: Settings, receipt: ReceiptEmail) -> None:
    custom_settings = settings.model_copy(update={'email_subject': 'Чек: {{ event_name | upper }}'})

    message = EmailService(custom_settings)._build_message(receipt)

    assert message['Subject'] == 'Чек: ТЕСТОВОЕ МЕРОПРИЯТИЕ'


def test_broken_subject_template_falls_back_to_default(
    settings: Settings,
    receipt: ReceiptEmail,
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken_settings = settings.model_copy(update={'email_subject': '{% broken'})

    message = EmailService(broken_settings)._build_message(receipt)

    assert message['Subject'] == 'Ваш чек по заказу'
    assert 'Некорректный шаблон EMAIL_SUBJECT' in caplog.text


def test_from_header_includes_display_name(settings: Settings, receipt: ReceiptEmail) -> None:
    named_settings = settings.model_copy(update={'smtp_from_name': 'Чеки НПД'})

    message = EmailService(named_settings)._build_message(receipt)

    assert str(message['From']) == 'Чеки НПД <sender@example.com>'
    # На проводе имя кодируется по RFC 2047, чтобы пройти через SMTP (ASCII).
    assert b'=?utf-8?' in message.as_bytes()


def test_from_header_keeps_ascii_display_name(settings: Settings, receipt: ReceiptEmail) -> None:
    named_settings = settings.model_copy(update={'smtp_from_name': 'NPD Mailer'})

    message = EmailService(named_settings)._build_message(receipt)

    assert message['From'] == 'NPD Mailer <sender@example.com>'


def test_items_are_listed_on_separate_rows(settings: Settings, receipt: ReceiptEmail) -> None:
    receipt = replace(
        receipt,
        items=(
            ReceiptPosition(name='Первый билет', amount=Decimal('500'), quantity=2),
            ReceiptPosition(name='Второй билет', amount=Decimal('1000')),
        ),
        amount=Decimal('2000'),
        attachment=None,
    )

    message = EmailService(settings)._build_message(receipt)

    html_part = message.get_body(preferencelist=('html',))
    assert html_part is not None
    html_body = html_part.get_content()
    assert '<div>Первый билет</div>' in html_body
    assert '<div>Второй билет</div>' in html_body
    assert '2 × 500,00 ₽' in html_body
    assert 'Первый билет; Второй билет' not in html_body

    text_part = message.get_body(preferencelist=('plain',))
    assert text_part is not None
    text_body = text_part.get_content()
    assert '1. Первый билет (2 × 500,00 ₽) — 1\u00a0000,00 ₽' in text_body
    assert '2. Второй билет — 1\u00a0000,00 ₽' in text_body
    assert 'Итого: 2\u00a0000,00 ₽' in text_body


def test_build_message_embeds_png_receipt(
    settings: Settings,
    receipt: ReceiptEmail,
) -> None:
    receipt = replace(receipt, attachment=b'\x89PNG\r\n\x1a\nfake png')

    message = EmailService(settings)._build_message(receipt)

    attachments = list(message.iter_attachments())
    assert len(attachments) == 1
    image = attachments[0]
    assert image.get_content_type() == 'image/png'
    assert image.get_filename() == 'receipt-receipt-uuid-1.png'
    assert image.get_content_disposition() == 'inline'
    assert image['Content-ID'] == '<receipt-receipt-uuid-1@npd-mailer>'

    html_part = message.get_body(preferencelist=('html',))
    assert html_part is not None
    assert 'cid:receipt-receipt-uuid-1@npd-mailer' in html_part.get_content()


def test_unknown_attachment_format_is_skipped(
    settings: Settings,
    receipt: ReceiptEmail,
) -> None:
    receipt = replace(receipt, attachment=b'not an image or pdf')

    message = EmailService(settings)._build_message(receipt)

    assert list(message.iter_attachments()) == []


def test_build_message_without_attachment_has_no_attachments(
    settings: Settings,
    receipt: ReceiptEmail,
) -> None:
    receipt = replace(receipt, attachment=None)

    message = EmailService(settings)._build_message(receipt)

    assert list(message.iter_attachments()) == []


def test_build_message_includes_bcc_recipients(
    settings: Settings,
    receipt: ReceiptEmail,
) -> None:
    bcc_settings = settings.model_copy(update={'smtp_bcc': ['accountant@example.com', 'owner@example.com']})

    message = EmailService(bcc_settings)._build_message(receipt)

    assert message['Bcc'] == 'accountant@example.com, owner@example.com'


def test_bcc_skips_invalid_duplicates_and_buyer(
    settings: Settings,
    receipt: ReceiptEmail,
) -> None:
    bcc_settings = settings.model_copy(
        update={
            'smtp_bcc': [
                'buyer@example.com',
                'not-an-email',
                'accountant@example.com',
                'ACCOUNTANT@example.com',
            ]
        }
    )

    message = EmailService(bcc_settings)._build_message(receipt)

    assert message['Bcc'] == 'accountant@example.com'


def test_no_bcc_header_when_not_configured(
    settings: Settings,
    receipt: ReceiptEmail,
) -> None:
    message = EmailService(settings)._build_message(receipt)

    assert message['Bcc'] is None


def test_html_escapes_item_name(settings: Settings, receipt: ReceiptEmail) -> None:
    receipt = ReceiptEmail(
        to=receipt.to,
        items=(ReceiptPosition(name='Билет <script>alert("x")</script>', amount=receipt.amount),),
        amount=receipt.amount,
        print_url=receipt.print_url,
        receipt_uuid=receipt.receipt_uuid,
    )

    message = EmailService(settings)._build_message(receipt)
    html_part = message.get_body(preferencelist=('html',))
    assert html_part is not None
    html_body = html_part.get_content()

    assert '<script>' not in html_body
    assert '&lt;script&gt;' in html_body


async def test_send_receipt_uses_smtp_settings(
    settings: Settings,
    receipt: ReceiptEmail,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_send(message: EmailMessage, **kwargs: Any) -> None:
        captured['message'] = message
        captured['kwargs'] = kwargs

    monkeypatch.setattr(aiosmtplib, 'send', fake_send)

    await EmailService(settings).send_receipt(receipt)

    assert captured['message']['To'] == 'buyer@example.com'
    assert captured['kwargs'] == {
        'hostname': 'localhost',
        'port': 25,
        'username': 'sender@example.com',
        'password': 'test-smtp-password',
        'use_tls': False,
        'timeout': 30.0,
    }


async def test_send_receipt_uses_implicit_tls_when_enabled(
    settings: Settings,
    receipt: ReceiptEmail,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_send(message: EmailMessage, **kwargs: Any) -> None:
        captured['kwargs'] = kwargs

    monkeypatch.setattr(aiosmtplib, 'send', fake_send)
    tls_settings = settings.model_copy(update={'smtp_use_tls': True})

    await EmailService(tls_settings).send_receipt(receipt)

    assert captured['kwargs']['use_tls'] is True


async def test_send_receipt_without_auth_passes_none(
    settings: Settings,
    receipt: ReceiptEmail,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_send(message: EmailMessage, **kwargs: Any) -> None:
        captured['kwargs'] = kwargs

    monkeypatch.setattr(aiosmtplib, 'send', fake_send)
    anonymous_settings = settings.model_copy(update={'smtp_user': None, 'smtp_password': None})

    await EmailService(anonymous_settings).send_receipt(receipt)

    assert captured['kwargs']['username'] is None
    assert captured['kwargs']['password'] is None


async def test_send_receipt_wraps_smtp_errors(
    settings: Settings,
    receipt: ReceiptEmail,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_send(message: EmailMessage, **kwargs: Any) -> None:
        raise ConnectionError('SMTP недоступен')

    monkeypatch.setattr(aiosmtplib, 'send', failing_send)

    with pytest.raises(EmailServiceError, match='Не удалось отправить письмо'):
        await EmailService(settings).send_receipt(receipt)
