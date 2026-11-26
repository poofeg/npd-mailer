"""Обёртка над async-клиентом API «Мой налог» (библиотека my-tax)."""

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from my_tax import CreateIncomeItem, Credentials, MyTaxClient

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ..config import Settings
    from ..models.income import ReceiptPosition

logger = logging.getLogger(__name__)

# Тип redis.asyncio.Redis не совпадает с протоколом AuthStorage из my-tax
# из-за внутренних протоколов redis-py, поэтому в TaxService храним его как Any.


class TaxServiceError(RuntimeError):
    """Ошибка создания чека в «Мой налог»."""


@dataclass(frozen=True, slots=True)
class Receipt:
    """Минимальные данные созданного чека, нужные для письма."""

    uuid: str
    print_url: str
    service_name: str
    amount: Decimal


def _summarize_service_names(positions: Sequence[ReceiptPosition]) -> str:
    """Краткое описание услуг для письма (уникальные названия через `;`)."""
    names = list(dict.fromkeys(position.name for position in positions))
    return names[0] if len(names) == 1 else '; '.join(names)


class TaxService:
    """Создание чеков НПД и получение их файлов.

    Один экземпляр `MyTaxClient` живёт в течение всего времени работы приложения,
    а сессия авторизации кэшируется в Redis (`{redis_prefix}:session`), поэтому
    повторная авторизация между запросами и рестартами не требуется.
    """

    def __init__(self, settings: Settings, redis: Any) -> None:
        self._settings = settings
        self._redis = redis
        self._client: MyTaxClient | None = None

    @property
    def client(self) -> MyTaxClient:
        """Активный клиент my-tax."""
        if self._client is None:
            raise RuntimeError('TaxService не запущен: вызовите start()')
        return self._client

    async def start(self) -> None:
        """Создать клиент my-tax и включить кэширование сессии в Redis."""
        self._client = MyTaxClient(
            credentials=Credentials(
                username=self._settings.tax_inn,
                password=self._settings.tax_password.get_secret_value(),
            ),
            redis=self._redis,
            redis_prefix=self._settings.my_tax_redis_prefix,
            redis_ttl_seconds=self._settings.my_tax_session_ttl,
        )
        logger.info('Клиент «Мой налог» инициализирован (ИНН %s)', self._settings.tax_inn)

    async def aclose(self) -> None:
        """Закрыть HTTP-клиент my-tax."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _build_print_url(self, receipt_uuid: str) -> str:
        """Собрать ссылку на печатную форму чека (PNG/PDF).

        `my-tax` не возвращает `print_url` в объекте чека, поэтому ссылка
        формируется из ИНН и UUID по настраиваемому шаблону. По умолчанию это
        тот же адрес, что зашит в QR-код чека.
        """
        return self._settings.receipt_url_template.format(
            inn=self._settings.tax_inn,
            uuid=quote(receipt_uuid, safe=''),
        )

    async def create_income(self, positions: Sequence[ReceiptPosition]) -> Receipt:
        """Создать чек по списку позиций.

        Args:
            positions: Позиции чека (название, цена за единицу, количество).

        Raises:
            ValueError: Список пуст или позиции некорректны.
            TaxServiceError: API «Мой налог» вернул ошибку или недоступен.
        """
        if not positions:
            raise ValueError('Список позиций чека не может быть пустым')

        items: list[CreateIncomeItem] = []
        total = Decimal('0')

        for position in positions:
            if position.amount <= 0:
                raise ValueError('Сумма позиции должна быть положительной')
            if position.quantity < 1:
                raise ValueError('Количество позиции должно быть положительным')

            items.append(
                CreateIncomeItem(
                    name=position.name,
                    amount=position.amount,
                    quantity=position.quantity,
                )
            )
            total += position.total

        try:
            income = await self.client.income.create(services=items)
        except Exception as exc:  # noqa: BLE001 — любые ошибки API превращаем в доменную
            raise TaxServiceError(f'Не удалось создать чек: {exc}') from exc

        service_name = _summarize_service_names(positions)
        logger.info(
            'Чек создан в «Мой налог»: uuid=%s positions=%s total=%s',
            income.uuid,
            len(items),
            total,
        )
        return Receipt(
            uuid=income.uuid,
            print_url=self._build_print_url(income.uuid),
            service_name=service_name,
            amount=total,
        )

    async def download_receipt_file(self, receipt_uuid: str) -> bytes | None:
        """Скачать файл чека (PNG/JPEG/PDF) best-effort.

        Ошибка скачивания не должна мешать отправке письма, поэтому вместо
        исключения возвращается `None`.
        """
        try:
            return await self.client.income.print_receipt(
                inn=self._settings.tax_inn,
                receipt_uuid=receipt_uuid,
            )
        except Exception:  # noqa: BLE001 — файл опционален
            logger.warning(
                'Не удалось скачать файл чека %s, письмо уйдёт без вложения',
                receipt_uuid,
                exc_info=True,
            )
            return None
