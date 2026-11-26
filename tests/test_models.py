"""Тесты Pydantic-моделей вебхука Qtickets."""

from typing import Any

import pytest

from npd_mailer.models.qtickets import QticketsWebhook


def build_webhook(overrides: dict[str, Any]) -> QticketsWebhook:
    return QticketsWebhook.model_validate(
        {
            'uniqid': 'order-1',
            'price': 1000,
            'baskets': [
                {
                    'show': {
                        'start_date': '2026-11-28 16:00:00',
                        'event': {'name': 'Мероприятие из корзины'},
                    }
                }
            ],
            **overrides,
        }
    )


@pytest.mark.parametrize(
    ('overrides', 'expected'),
    [
        ({'event': {'name': 'Концерт'}}, 'Концерт'),
        ({'event': {'name': '  Концерт  '}}, 'Концерт'),
        ({'event': {'name': '   '}}, None),
        ({'event': {}}, None),
        ({}, None),
    ],
)
def test_event_name_is_taken_from_order_level(overrides: dict[str, Any], expected: str | None) -> None:
    webhook = build_webhook(overrides)

    assert webhook.event_name == expected


def test_order_id_is_parsed() -> None:
    assert build_webhook({'id': 4360}).id == 4360
    assert build_webhook({}).id is None
