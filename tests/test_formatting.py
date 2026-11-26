"""Тесты формирования названия услуги из baskets."""

import copy
from decimal import Decimal
from typing import Any

import pytest

from npd_mailer.models.income import ReceiptPosition
from npd_mailer.models.qtickets import QticketsWebhook
from npd_mailer.utils.formatting import (
    FALLBACK_SERVICE_NAME,
    build_income_positions,
    build_service_name,
    parse_start_date,
)


def make_webhook(payload: dict[str, Any], **overrides: Any) -> QticketsWebhook:
    data = {**payload, **overrides}
    return QticketsWebhook.model_validate(data)


def test_service_name_matches_expected_format(payload: dict[str, Any]) -> None:
    webhook = make_webhook(payload)

    assert build_service_name(webhook) == ('мероприятие "Под сводами итальянского монастыря", 28.11.2026')


def test_service_name_supports_iso_datetime_with_timezone(payload: dict[str, Any]) -> None:
    payload['baskets'][0]['show']['start_date'] = '2026-11-28T13:00:00Z'
    webhook = make_webhook(payload)

    assert build_service_name(webhook, 'Europe/Moscow').endswith('28.11.2026')


def test_service_name_supports_local_human_datetime(payload: dict[str, Any]) -> None:
    payload['baskets'][0]['show']['start_date'] = '28.11.2026 16:00'
    webhook = make_webhook(payload)

    assert build_service_name(webhook).endswith('28.11.2026')


def test_service_name_falls_back_without_event_name(payload: dict[str, Any]) -> None:
    payload['baskets'][0]['show']['event'] = {}
    webhook = make_webhook(payload)

    assert build_service_name(webhook) == FALLBACK_SERVICE_NAME


def test_service_name_falls_back_without_start_date(payload: dict[str, Any]) -> None:
    payload['baskets'][0]['show'].pop('start_date')
    webhook = make_webhook(payload)

    assert build_service_name(webhook) == FALLBACK_SERVICE_NAME


def test_service_name_falls_back_without_baskets(payload: dict[str, Any]) -> None:
    webhook = make_webhook(payload, baskets=[])

    assert build_service_name(webhook) == FALLBACK_SERVICE_NAME


def test_service_name_falls_back_on_unparsable_date(payload: dict[str, Any]) -> None:
    payload['baskets'][0]['show']['start_date'] = 'не дата'
    webhook = make_webhook(payload)

    assert build_service_name(webhook) == FALLBACK_SERVICE_NAME


def test_service_name_lists_multiple_baskets(payload: dict[str, Any]) -> None:
    payload['baskets'].append(
        {
            'show': {
                'start_date': '2026-12-01 19:00:00',
                'event': {'name': 'Второй концерт'},
            }
        }
    )
    webhook = make_webhook(payload)

    name = build_service_name(webhook)

    assert 'мероприятие "Под сводами итальянского монастыря", 28.11.2026' in name
    assert 'мероприятие "Второй концерт", 01.12.2026' in name


def test_service_name_deduplicates_identical_baskets(payload: dict[str, Any]) -> None:
    payload['baskets'].append(payload['baskets'][0].copy())
    webhook = make_webhook(payload)

    name = build_service_name(webhook)

    assert name.count('Под сводами итальянского монастыря') == 1


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        ('2026-11-28', '28.11.2026 в 00:00'),
        ('2026-11-28T16:00:00+03:00', '28.11.2026 в 16:00'),
    ],
)
def test_parse_start_date_formats(value: str, expected: str) -> None:
    parsed = parse_start_date(value)

    assert parsed is not None
    assert parsed.strftime('%d.%m.%Y в %H:%M') == expected


def test_income_positions_one_per_basket(payload: dict[str, Any]) -> None:
    payload['price'] = 2000
    payload['baskets'].append(copy.deepcopy(payload['baskets'][0]))
    webhook = make_webhook(payload)

    positions = build_income_positions(webhook)

    expected_name = 'Входной билет на мероприятие "Под сводами итальянского монастыря", 28.11.2026, № 125780948'
    assert positions == [
        ReceiptPosition(name=expected_name, amount=Decimal('1000')),
        ReceiptPosition(name=expected_name, amount=Decimal('1000')),
    ]


def test_income_positions_preserve_quantity(payload: dict[str, Any]) -> None:
    payload['price'] = 2000
    payload['baskets'][0]['quantity'] = 2
    webhook = make_webhook(payload)

    positions = build_income_positions(webhook)

    expected_name = 'Входной билет на мероприятие "Под сводами итальянского монастыря", 28.11.2026, № 125780948'
    assert positions == [ReceiptPosition(name=expected_name, amount=Decimal('1000'), quantity=2)]


def test_income_positions_fallback_on_total_mismatch(payload: dict[str, Any]) -> None:
    payload['price'] = 1500
    webhook = make_webhook(payload)

    positions = build_income_positions(webhook)

    expected_name = 'мероприятие "Под сводами итальянского монастыря", 28.11.2026'
    assert positions == [ReceiptPosition(name=expected_name, amount=Decimal('1500'))]


def test_income_positions_fallback_without_basket_price(payload: dict[str, Any]) -> None:
    payload['baskets'][0].pop('price')
    webhook = make_webhook(payload)

    positions = build_income_positions(webhook)

    expected_name = 'мероприятие "Под сводами итальянского монастыря", 28.11.2026'
    assert positions == [ReceiptPosition(name=expected_name, amount=Decimal('1000'))]


def test_income_positions_fallback_without_baskets(payload: dict[str, Any]) -> None:
    payload['baskets'] = []
    webhook = make_webhook(payload)

    positions = build_income_positions(webhook)

    assert positions == [ReceiptPosition(name=FALLBACK_SERVICE_NAME, amount=Decimal('1000'))]


def test_income_positions_uses_fallback_name_for_incomplete_show(payload: dict[str, Any]) -> None:
    payload['baskets'][0]['show'].pop('start_date')
    webhook = make_webhook(payload)

    positions = build_income_positions(webhook)

    assert positions == [ReceiptPosition(name=FALLBACK_SERVICE_NAME, amount=Decimal('1000'))]


def test_income_positions_empty_for_non_positive_order_price(payload: dict[str, Any]) -> None:
    payload['price'] = 0
    webhook = make_webhook(payload)

    assert build_income_positions(webhook) == []
