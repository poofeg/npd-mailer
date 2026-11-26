"""Тесты эндпоинта POST /api/webhooks/qtickets."""

import copy
import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
from conftest import (
    BUYER_EMAIL,
    ORDER_ID,
    PAYMENT_ID,
    FakeEmailService,
    FakeRedis,
    FakeTaxService,
    signed_headers,
)
from fastapi import FastAPI
from pydantic import SecretStr

from npd_mailer.config import Settings
from npd_mailer.main import create_app
from npd_mailer.models.income import ReceiptPosition
from npd_mailer.services.email_service import EmailServiceError
from npd_mailer.services.tax_service import TaxServiceError
from npd_mailer.utils.idempotency import IdempotencyStore

EXPECTED_SERVICE_NAME = 'Входной билет на мероприятие "Под сводами итальянского монастыря", 28.11.2026, № 125780948'
EVENT_DESCRIPTION = 'мероприятие "Под сводами итальянского монастыря", 28.11.2026'


def dump(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode('utf-8')


async def test_successful_webhook_creates_receipt_and_sends_email(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
) -> None:
    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload),
    )

    assert response.status_code == 200
    body = response.json()
    assert body['status'] == 'ok'
    assert body['order_id'] == ORDER_ID
    assert body['receipt_uuid'] == 'receipt-uuid-1'
    assert body['email_sent'] is True

    assert tax_service.calls == [(ReceiptPosition(name=EXPECTED_SERVICE_NAME, amount=Decimal('1000')),)]

    assert len(email_service.sent) == 1
    sent = email_service.sent[0]
    assert sent.to == BUYER_EMAIL
    assert sent.items == (ReceiptPosition(name=EXPECTED_SERVICE_NAME, amount=Decimal('1000')),)
    assert sent.event_name == 'Под сводами итальянского монастыря'
    assert sent.order_number == 4360
    assert sent.amount == Decimal('1000')
    assert sent.receipt_uuid == 'receipt-uuid-1'
    assert sent.attachment == b'%PDF-1.4 fake receipt'


async def test_two_baskets_create_two_receipt_positions(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
) -> None:
    payload['price'] = 2000
    second_basket = copy.deepcopy(payload['baskets'][0])
    second_basket['id'] = 125780951
    payload['baskets'].append(second_basket)
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 200
    assert tax_service.calls == [
        (
            ReceiptPosition(name=EXPECTED_SERVICE_NAME, amount=Decimal('1000')),
            ReceiptPosition(
                name='Входной билет на мероприятие "Под сводами итальянского монастыря", 28.11.2026, № 125780951',
                amount=Decimal('1000'),
            ),
        )
    ]
    assert email_service.sent[0].amount == Decimal('2000')
    assert [item.name for item in email_service.sent[0].items] == [
        EXPECTED_SERVICE_NAME,
        'Входной билет на мероприятие "Под сводами итальянского монастыря", 28.11.2026, № 125780951',
    ]


async def test_positions_fallback_when_sum_differs_from_order_price(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
) -> None:
    payload['price'] = 1500
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 200
    assert tax_service.calls == [(ReceiptPosition(name=EVENT_DESCRIPTION, amount=Decimal('1500')),)]


async def test_custom_api_prefix(
    settings: Settings,
    fake_redis: FakeRedis,
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
    raw_payload: bytes,
) -> None:
    custom_settings = settings.model_copy(update={'api_prefix': '/custom'})
    application = create_app(custom_settings)
    application.state.redis = fake_redis
    application.state.tax_service = tax_service
    application.state.email_service = email_service
    application.state.idempotency = IdempotencyStore(
        fake_redis,
        ttl_seconds=custom_settings.idempotency_ttl,
    )
    transport = httpx.ASGITransport(app=application)

    async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
        prefixed = await client.post(
            '/custom/webhooks/qtickets',
            content=raw_payload,
            headers=signed_headers(raw_payload),
        )
        unprefixed = await client.post(
            '/webhooks/qtickets',
            content=raw_payload,
            headers=signed_headers(raw_payload),
        )

    assert prefixed.status_code == 200
    assert unprefixed.status_code == 404


async def test_duplicate_webhook_is_ignored(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
) -> None:
    first = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload),
    )
    second = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload),
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == {'status': 'duplicate', 'order_id': ORDER_ID}

    assert len(tax_service.calls) == 1
    assert len(email_service.sent) == 1


async def test_tax_error_returns_500_and_releases_idempotency_key(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
    idempotency: IdempotencyStore,
) -> None:
    tax_service.error = TaxServiceError('ФНС недоступна')

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload),
    )

    assert response.status_code == 500
    assert await idempotency.contains(ORDER_ID) is False

    # Повторная доставка после восстановления API должна обработаться.
    tax_service.error = None
    retry = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload),
    )

    assert retry.status_code == 200
    assert retry.json()['email_sent'] is True
    assert len(tax_service.calls) == 2


async def test_email_error_returns_200_and_keeps_idempotency_key(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
    idempotency: IdempotencyStore,
) -> None:
    email_service.error = EmailServiceError('SMTP недоступен')

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload),
    )

    assert response.status_code == 200
    body = response.json()
    assert body['status'] == 'ok'
    assert body['email_sent'] is False
    assert body['reason'] == 'email_delivery_failed'

    # Чек создан, поэтому ключ должен остаться, а повторной отправки нет.
    assert len(tax_service.calls) == 1
    assert await idempotency.contains(ORDER_ID) is True

    duplicate = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload),
    )
    assert duplicate.json()['status'] == 'duplicate'
    assert len(tax_service.calls) == 1


async def test_invalid_signature_returns_403(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
    idempotency: IdempotencyStore,
) -> None:
    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload, secret='wrong-secret'),
    )

    assert response.status_code == 403
    assert tax_service.calls == []
    assert await idempotency.contains(ORDER_ID) is False


async def test_signature_is_checked_before_event_type(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
) -> None:
    payload['payed'] = False
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body, secret='wrong-secret', event_type='unpaid'),
    )

    assert response.status_code == 403
    assert tax_service.calls == []


async def test_missing_signature_header_returns_403(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
) -> None:
    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers={'Content-Type': 'application/json', 'X-Event-Type': 'payed'},
    )

    assert response.status_code == 403
    assert tax_service.calls == []


async def test_signature_check_is_skipped_without_secret(
    api: httpx.AsyncClient,
    app: FastAPI,
    settings: Settings,
    raw_payload: bytes,
    tax_service: FakeTaxService,
) -> None:
    app.state.settings = settings.model_copy(update={'qtickets_webhook_secret': SecretStr('')})

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers={'Content-Type': 'application/json', 'X-Event-Type': 'payed'},
    )

    assert response.status_code == 200
    assert response.json()['email_sent'] is True
    assert len(tax_service.calls) == 1


async def test_non_payed_event_is_ignored(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
    idempotency: IdempotencyStore,
) -> None:
    payload['payed'] = False
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body, event_type='unpaid'),
    )

    assert response.status_code == 200
    assert response.json()['status'] == 'ignored'
    assert tax_service.calls == []
    # Ключ не должен заниматься событиями, отличными от payed.
    assert await idempotency.contains(ORDER_ID) is False


async def test_non_payed_event_with_incomplete_payload_is_ignored(
    api: httpx.AsyncClient,
) -> None:
    raw_body = b'{}'

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body, event_type='unpaid'),
    )

    assert response.status_code == 200
    assert response.json() == {'status': 'ignored', 'reason': 'not_payed'}


async def test_event_type_header_mismatch_is_ignored(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
) -> None:
    # Тело говорит payed=true, но заголовок X-Event-Type другой.
    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload, event_type='refunded'),
    )

    assert response.status_code == 200
    assert response.json()['status'] == 'ignored'
    assert tax_service.calls == []


async def test_missing_event_and_model_headers_default_to_payed_order(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
) -> None:
    # Заголовки необязательны: без них считаем событие payed, модель — Order.
    headers = signed_headers(raw_payload)
    headers.pop('X-Event-Type')
    headers.pop('X-Model-Name')

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()['status'] == 'ok'
    assert response.json()['email_sent'] is True
    assert len(tax_service.calls) == 1
    assert len(email_service.sent) == 1


async def test_foreign_model_name_is_ignored(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
    idempotency: IdempotencyStore,
) -> None:
    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload, model_name='Ticket'),
    )

    assert response.status_code == 200
    assert response.json() == {'status': 'ignored', 'reason': 'not_order'}
    assert tax_service.calls == []
    assert await idempotency.contains(ORDER_ID) is False


async def test_model_name_ignores_case_and_spaces(
    api: httpx.AsyncClient,
    raw_payload: bytes,
    tax_service: FakeTaxService,
) -> None:
    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_payload,
        headers=signed_headers(raw_payload, model_name=' order '),
    )

    assert response.status_code == 200
    assert response.json()['status'] == 'ok'
    assert len(tax_service.calls) == 1


async def test_invalid_email_still_creates_receipt(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
) -> None:
    payload['client']['email'] = 'not-an-email'
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 200
    body = response.json()
    assert body['email_sent'] is False
    assert body['reason'] == 'invalid_email'
    assert len(tax_service.calls) == 1
    assert email_service.sent == []


async def test_missing_email_still_creates_receipt(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
) -> None:
    payload.pop('client')
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 200
    assert response.json()['reason'] == 'invalid_email'
    assert len(tax_service.calls) == 1
    assert email_service.sent == []


async def test_non_positive_amount_is_ignored(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
    idempotency: IdempotencyStore,
) -> None:
    payload['price'] = 0
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 200
    assert response.json() == {
        'status': 'ignored',
        'reason': 'non_positive_amount',
        'order_id': ORDER_ID,
    }
    assert tax_service.calls == []
    assert await idempotency.contains(ORDER_ID) is False


@pytest.mark.parametrize('payment_id', [None, PAYMENT_ID + 1])
async def test_agent_purchase_is_ignored(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
    idempotency: IdempotencyStore,
    payment_id: int | None,
) -> None:
    # Отсутствующий или чужой payment_id — покупка через агента, деньги не поступали.
    payload['payment_id'] = payment_id
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 200
    assert response.json() == {
        'status': 'ignored',
        'reason': 'agent_purchase',
        'order_id': ORDER_ID,
    }
    assert tax_service.calls == []
    assert email_service.sent == []
    assert await idempotency.contains(ORDER_ID) is False


@pytest.mark.parametrize('payment_type_id', [None, 'system', 'card'])
async def test_payment_type_id_does_not_affect_receipt(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
    payment_type_id: str | None,
) -> None:
    # Способ оплаты больше не проверяется: решает только payment_id.
    payload['payment_type_id'] = payment_type_id
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 200
    assert response.json()['status'] == 'ok'
    assert len(tax_service.calls) == 1
    assert len(email_service.sent) == 1


async def test_missing_payment_id_is_ignored(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
    idempotency: IdempotencyStore,
) -> None:
    # Отсутствующее поле ведёт себя так же, как чужой payment_id.
    payload.pop('payment_id')
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 200
    assert response.json()['reason'] == 'agent_purchase'
    assert tax_service.calls == []
    assert await idempotency.contains(ORDER_ID) is False


async def test_health_ok(api: httpx.AsyncClient) -> None:
    response = await api.get('/health')

    assert response.status_code == 200
    assert response.json() == {'status': 'ok', 'redis': True}


async def test_health_returns_503_when_redis_is_down(
    api: httpx.AsyncClient,
    fake_redis: FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_ping() -> bool:
        raise ConnectionError('Redis недоступен')

    monkeypatch.setattr(fake_redis, 'ping', failing_ping)

    response = await api.get('/health')

    assert response.status_code == 503
    assert response.json() == {'status': 'degraded', 'redis': False}


async def test_malformed_json_returns_422(api: httpx.AsyncClient) -> None:
    raw_body = b'{"uniqid": }'

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 422


async def test_missing_uniqid_returns_422(
    api: httpx.AsyncClient,
    payload: dict[str, Any],
    tax_service: FakeTaxService,
) -> None:
    payload.pop('uniqid')
    raw_body = dump(payload)

    response = await api.post(
        '/api/webhooks/qtickets',
        content=raw_body,
        headers=signed_headers(raw_body),
    )

    assert response.status_code == 422
    assert tax_service.calls == []
