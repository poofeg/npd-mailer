"""Тесты обёртки над my-tax."""

from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from conftest import FakeRedis
from my_tax import MyTaxClient

from npd_mailer.config import Settings
from npd_mailer.models.income import ReceiptPosition
from npd_mailer.services.tax_service import TaxService, TaxServiceError

POSITION_NAME = 'Входной билет на мероприятие "Тест", 28.11.2026, № 125780948'


def build_service(settings: Settings, fake_redis: FakeRedis) -> tuple[TaxService, SimpleNamespace]:
    service = TaxService(settings=settings, redis=fake_redis)
    create = AsyncMock(return_value=SimpleNamespace(uuid='receipt-uuid-1'))
    print_receipt = AsyncMock(return_value=b'%PDF-1.4 receipt')
    client = SimpleNamespace(
        income=SimpleNamespace(create=create, print_receipt=print_receipt),
        aclose=AsyncMock(),
    )
    service._client = cast('MyTaxClient', client)
    return service, client


async def test_create_income_passes_multiple_positions(
    settings: Settings,
    fake_redis: FakeRedis,
) -> None:
    service, client = build_service(settings, fake_redis)
    positions = [
        ReceiptPosition(name=POSITION_NAME, amount=Decimal('1000')),
        ReceiptPosition(name=POSITION_NAME, amount=Decimal('1000')),
    ]

    receipt = await service.create_income(positions)

    assert receipt.amount == Decimal('2000')
    assert receipt.service_name == POSITION_NAME
    assert receipt.print_url == 'https://lknpd.nalog.ru/api/v1/receipt/770000000000/receipt-uuid-1/print'

    client.income.create.assert_awaited_once()
    items = client.income.create.await_args.kwargs['services']
    assert [item.name for item in items] == [POSITION_NAME, POSITION_NAME]
    assert [item.amount for item in items] == [Decimal('1000'), Decimal('1000')]
    assert [item.quantity for item in items] == [1, 1]
    assert all(isinstance(item.quantity, int) for item in items)


async def test_create_income_supports_quantity_and_different_names(
    settings: Settings,
    fake_redis: FakeRedis,
) -> None:
    service, client = build_service(settings, fake_redis)
    positions = [
        ReceiptPosition(name='Услуга A', amount=Decimal('100'), quantity=2),
        ReceiptPosition(name='Услуга B', amount=Decimal('50')),
    ]

    receipt = await service.create_income(positions)

    assert receipt.amount == Decimal('250')
    assert receipt.service_name == 'Услуга A; Услуга B'

    items = client.income.create.await_args.kwargs['services']
    assert [item.quantity for item in items] == [2, 1]


async def test_create_income_wraps_api_errors(settings: Settings, fake_redis: FakeRedis) -> None:
    service, client = build_service(settings, fake_redis)
    client.income.create.side_effect = RuntimeError('lknpd недоступен')

    with pytest.raises(TaxServiceError, match='Не удалось создать чек'):
        await service.create_income([ReceiptPosition(name='Услуга', amount=Decimal('100'))])


@pytest.mark.parametrize('amount', [Decimal('0'), Decimal('-10')])
async def test_create_income_rejects_non_positive_amount(
    settings: Settings,
    fake_redis: FakeRedis,
    amount: Decimal,
) -> None:
    service, client = build_service(settings, fake_redis)

    with pytest.raises(ValueError, match='положительной'):
        await service.create_income([ReceiptPosition(name='Услуга', amount=amount)])

    client.income.create.assert_not_awaited()


async def test_create_income_rejects_empty_positions(settings: Settings, fake_redis: FakeRedis) -> None:
    service, client = build_service(settings, fake_redis)

    with pytest.raises(ValueError, match='пустым'):
        await service.create_income([])

    client.income.create.assert_not_awaited()


async def test_print_url_uses_configured_template(settings: Settings, fake_redis: FakeRedis) -> None:
    custom_settings = settings.model_copy(update={'receipt_url_template': 'https://receipts.local/{inn}/{uuid}'})
    service, _ = build_service(custom_settings, fake_redis)

    receipt = await service.create_income([ReceiptPosition(name='Услуга', amount=Decimal('10'))])

    assert receipt.print_url == 'https://receipts.local/770000000000/receipt-uuid-1'


async def test_download_receipt_file_returns_bytes(settings: Settings, fake_redis: FakeRedis) -> None:
    service, client = build_service(settings, fake_redis)

    result = await service.download_receipt_file('receipt-uuid-1')

    assert result == b'%PDF-1.4 receipt'
    client.income.print_receipt.assert_awaited_once_with(
        inn='770000000000',
        receipt_uuid='receipt-uuid-1',
    )


async def test_download_receipt_file_returns_none_on_error(settings: Settings, fake_redis: FakeRedis) -> None:
    service, client = build_service(settings, fake_redis)
    client.income.print_receipt.side_effect = RuntimeError('файл недоступен')

    assert await service.download_receipt_file('receipt-uuid-1') is None


async def test_aclose_closes_client(settings: Settings, fake_redis: FakeRedis) -> None:
    service, client = build_service(settings, fake_redis)

    await service.aclose()

    client.aclose.assert_awaited_once()
    assert service._client is None
