"""Формирование названия услуги для чека из данных вебхука Qtickets."""

import logging
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..models.income import ReceiptPosition

if TYPE_CHECKING:
    from ..models.qtickets import QticketsBasket, QticketsEvent, QticketsWebhook

logger = logging.getLogger(__name__)

FALLBACK_SERVICE_NAME = 'Билеты на мероприятие'
FALLBACK_SEAT_NAME = 'Билет'

_DATETIME_FORMATS = (
    '%d.%m.%Y %H:%M:%S',
    '%d.%m.%Y %H:%M',
    '%d.%m.%Y',
)


def parse_start_date(value: str | None, timezone: str = 'Europe/Moscow') -> datetime | None:
    """Разобрать дату начала мероприятия.

    Поддерживаются ISO 8601 (`2026-11-28T16:00:00+03:00`, `2026-11-28 16:00:00`)
    и «человеческие» форматы (`28.11.2026 16:00`). Время без зоны считается
    локальным для `timezone`; время с зоной приводится к `timezone`.
    """
    if value is None:
        return None

    text = value.strip()
    if not text:
        return None

    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        for fmt in _DATETIME_FORMATS:
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue

    if parsed is None:
        logger.warning('Не удалось разобрать дату начала мероприятия: %r', value)
        return None

    if parsed.tzinfo is not None:
        try:
            parsed = parsed.astimezone(ZoneInfo(timezone))
        except (ZoneInfoNotFoundError, ValueError):  # fmt: skip
            logger.warning('Неизвестная таймзона %r, оставляю исходное время', timezone)

    return parsed


def format_start_date(value: datetime) -> str:
    """Отформатировать дату как `ДД.ММ.ГГГГ`."""
    return value.strftime('%d.%m.%Y')


def _event_description(event_name: str, start_date: datetime) -> str:
    """Описание мероприятия без привязки к типу события."""
    return f'мероприятие "{event_name}", {format_start_date(start_date)}'


def build_service_name(
    webhook: QticketsWebhook,
    timezone: str = 'Europe/Moscow',
) -> str:
    """Собрать общее описание мероприятий для fallback-позиции.

    Пример:
        `мероприятие "Под сводами итальянского монастыря", 28.11.2026`

    Если в заказе несколько разных мероприятий, они перечисляются через `;`.
    Если данных о мероприятии или дате нет, возвращается fallback
    `Билеты на мероприятие`.
    """
    descriptions: list[str] = []
    seen: set[tuple[str, datetime]] = set()

    for basket in webhook.baskets:
        show = basket.show
        if show is None or show.event is None:
            continue

        event_name = (show.event.name or '').strip()
        start_date = parse_start_date(show.start_date, timezone)
        if not event_name or start_date is None:
            continue

        marker = (event_name, start_date)
        if marker in seen:
            continue
        seen.add(marker)
        descriptions.append(_event_description(event_name, start_date))

    if not descriptions:
        logger.warning(
            'Недостаточно данных для названия услуги (order=%s), использую fallback',
            webhook.uniqid,
        )
        return FALLBACK_SERVICE_NAME

    return '; '.join(descriptions)


def _basket_service_name(
    basket: QticketsBasket,
    default_event: QticketsEvent | None,
    timezone: str,
) -> str:
    """Название услуги для одной позиции заказа."""
    show = basket.show
    event_name = ''
    start_date = None

    if show is not None:
        if show.event is not None:
            event_name = (show.event.name or '').strip()
        start_date = parse_start_date(show.start_date, timezone)

    if not event_name and default_event is not None:
        event_name = (default_event.name or '').strip()

    if not event_name or start_date is None:
        logger.debug('Недостаточно данных для позиции basket, использую fallback')
        return FALLBACK_SERVICE_NAME

    seat_name = (basket.seat_name or '').strip() or FALLBACK_SEAT_NAME
    description = f'{seat_name} на {_event_description(event_name, start_date)}'
    if basket.id is not None:
        description += f', № {basket.id}'
    return description


def build_income_positions(
    webhook: QticketsWebhook,
    timezone: str = 'Europe/Moscow',
) -> list[ReceiptPosition]:
    """Собрать позиции чека из `baskets`.

    На каждый basket формируется отдельная позиция:
    `amount = basket.price`, `quantity = basket.quantity`.

    Если в basket нет `price`/`quantity`, количество некорректно или сумма
    позиций не совпадает с `price` заказа, возвращается одна позиция на всю
    сумму заказа: чек не должен расходиться с фактически оплаченной суммой.
    """
    if webhook.price <= 0:
        return []

    fallback_name = build_service_name(webhook, timezone)
    fallback_positions = [ReceiptPosition(name=fallback_name, amount=webhook.price)]

    if not webhook.baskets:
        logger.info(
            'В заказе нет baskets, создаю одну позицию на сумму заказа: order=%s',
            webhook.uniqid,
        )
        return fallback_positions

    positions: list[ReceiptPosition] = []
    for basket in webhook.baskets:
        amount = basket.price
        quantity = basket.quantity if basket.quantity is not None else 1

        if amount is None or amount <= 0 or quantity < 1:
            logger.warning(
                'Некорректные данные basket (order=%s, price=%r, quantity=%r), создаю одну позицию на сумму заказа',
                webhook.uniqid,
                amount,
                basket.quantity,
            )
            return fallback_positions

        positions.append(
            ReceiptPosition(
                name=_basket_service_name(basket, webhook.event, timezone),
                amount=amount,
                quantity=quantity,
            )
        )

    positions_total = sum((position.total for position in positions), start=Decimal('0'))
    if positions_total != webhook.price:
        logger.warning(
            'Сумма позиций %s не совпадает с ценой заказа %s (order=%s), создаю одну позицию на сумму заказа',
            positions_total,
            webhook.price,
            webhook.uniqid,
        )
        return fallback_positions

    return positions
