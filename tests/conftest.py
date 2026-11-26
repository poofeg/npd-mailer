"""Общие фикстуры тестов."""

import hashlib
import hmac
import json
import os
from collections.abc import AsyncIterator, Sequence
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

# Значения должны быть заданы до импорта `npd_mailer.main`, где создаётся
# экземпляр приложения по умолчанию.
WEBHOOK_SECRET = 'webhook-secret'
BUYER_EMAIL = 'buyer@example.com'
ORDER_ID = 'ysjDRnIksH'
PAYMENT_ID = 777001

os.environ.setdefault('TAX_INN', '770000000000')
os.environ.setdefault('TAX_PASSWORD', 'test-tax-password')
os.environ.setdefault('SMTP_USER', 'sender@example.com')
os.environ.setdefault('SMTP_PASSWORD', 'test-smtp-password')
os.environ.setdefault('QTICKETS_WEBHOOK_SECRET', WEBHOOK_SECRET)
os.environ.setdefault('QTICKETS_PAYMENT_ID', str(PAYMENT_ID))
os.environ.setdefault('REDIS_URL', 'redis://localhost:6379/15')

from npd_mailer.config import Settings  # noqa: E402
from npd_mailer.main import create_app  # noqa: E402
from npd_mailer.models.income import ReceiptPosition  # noqa: E402
from npd_mailer.services.email_service import EmailServiceError, ReceiptEmail  # noqa: E402
from npd_mailer.services.tax_service import Receipt, TaxServiceError  # noqa: E402
from npd_mailer.utils.idempotency import IdempotencyStore  # noqa: E402


class FakeRedis:
    """Минимальная in-memory замена redis.asyncio.Redis."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.expires: dict[str, int | None] = {}

    async def set(
        self,
        name: str,
        value: Any,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        if nx and name in self.values:
            return None
        self.values[name] = value
        self.expires[name] = ex
        return True

    async def get(self, name: str) -> Any:
        return self.values.get(name)

    async def delete(self, *names: str) -> int:
        removed = 0
        for name in names:
            if name in self.values:
                del self.values[name]
                removed += 1
        return removed

    async def exists(self, *names: str) -> int:
        return sum(1 for name in names if name in self.values)

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class FakeTaxService:
    """Замена TaxService, записывающая вызовы."""

    def __init__(self) -> None:
        self.calls: list[tuple[ReceiptPosition, ...]] = []
        self.error: Exception | None = None
        self.attachment: bytes | None = b'%PDF-1.4 fake receipt'
        self.receipt = Receipt(
            uuid='receipt-uuid-1',
            print_url='https://lknpd.nalog.ru/api/v1/receipt/770000000000/receipt-uuid-1/print',
            service_name='test',
            amount=Decimal('1000'),
        )

    async def create_income(self, positions: Sequence[ReceiptPosition]) -> Receipt:
        self.calls.append(tuple(positions))
        if self.error is not None:
            raise self.error

        names = list(dict.fromkeys(position.name for position in positions))
        service_name = names[0] if len(names) == 1 else '; '.join(names)
        total = sum((position.total for position in positions), start=Decimal('0'))

        self.receipt = Receipt(
            uuid=self.receipt.uuid,
            print_url=self.receipt.print_url,
            service_name=service_name,
            amount=total,
        )
        return self.receipt

    async def download_receipt_file(self, receipt_uuid: str) -> bytes | None:
        return self.attachment

    async def aclose(self) -> None:
        return None


class FakeEmailService:
    """Замена EmailService, записывающая письма."""

    def __init__(self) -> None:
        self.sent: list[ReceiptEmail] = []
        self.error: Exception | None = None

    async def send_receipt(self, receipt: ReceiptEmail) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append(receipt)


@pytest.fixture
def settings() -> Settings:
    """Настройки с тестовыми значениями (без чтения .env)."""
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        tax_inn='770000000000',
        tax_password='test-tax-password',
        my_tax_redis_prefix='my_tax:test',
        my_tax_session_ttl=3600,
        redis_url='redis://localhost:6379/15',
        idempotency_ttl=2_592_000,
        qtickets_webhook_secret=WEBHOOK_SECRET,
        qtickets_payment_id=PAYMENT_ID,
        smtp_host='localhost',
        smtp_port=25,
        smtp_user='sender@example.com',
        smtp_password='test-smtp-password',
        smtp_from='sender@example.com',
        event_timezone='Europe/Moscow',
        log_level='WARNING',
    )


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def tax_service() -> FakeTaxService:
    return FakeTaxService()


@pytest.fixture
def email_service() -> FakeEmailService:
    return FakeEmailService()


@pytest.fixture
def idempotency(fake_redis: FakeRedis, settings: Settings) -> IdempotencyStore:
    return IdempotencyStore(fake_redis, ttl_seconds=settings.idempotency_ttl)


@pytest.fixture
def app(
    settings: Settings,
    fake_redis: FakeRedis,
    tax_service: FakeTaxService,
    email_service: FakeEmailService,
) -> FastAPI:
    """Приложение без запуска lifespan: зависимости подменены вручную."""
    application = create_app(settings)
    application.state.redis = fake_redis
    application.state.tax_service = tax_service
    application.state.email_service = email_service
    application.state.idempotency = IdempotencyStore(
        fake_redis,
        ttl_seconds=settings.idempotency_ttl,
    )
    return application


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
        yield client


@pytest.fixture
def payload() -> dict[str, Any]:
    """Пример тела вебхука Qtickets «Заказ оплачен»."""
    return {
        'id': 4360,
        'uniqid': ORDER_ID,
        'payed': True,
        'payment_id': PAYMENT_ID,
        'payment_type_id': 'card',
        'price': 1000,
        'client': {
            'email': BUYER_EMAIL,
            'name': 'Иван',
            'phone': '+79990000000',
        },
        'event': {'name': 'Под сводами итальянского монастыря'},
        'baskets': [
            {
                'id': 125780948,
                'seat_name': 'Входной билет',
                'price': 1000,
                'quantity': 1,
                'show': {
                    'start_date': '2026-11-28 16:00:00',
                    'event': {'name': 'Под сводами итальянского монастыря'},
                },
            }
        ],
    }


@pytest.fixture
def raw_payload(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode('utf-8')


def signed_headers(
    body: bytes,
    *,
    secret: str = WEBHOOK_SECRET,
    event_type: str = 'payed',
    model_name: str = 'Order',
) -> dict[str, str]:
    """Собрать заголовки с корректной подписью Qtickets (HMAC-SHA1 тела)."""
    signature = hmac.new(secret.encode('utf-8'), body, hashlib.sha1).hexdigest()
    return {
        'Content-Type': 'application/json',
        'X-Event-Type': event_type,
        'X-Model-Name': model_name,
        'X-Signature': signature,
    }


__all__ = [
    'BUYER_EMAIL',
    'EmailServiceError',
    'FakeRedis',
    'ORDER_ID',
    'TaxServiceError',
    'WEBHOOK_SECRET',
    'signed_headers',
]
