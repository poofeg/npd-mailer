"""FastAPI-зависимости: сервисы приложения, заголовки и проверка вебхука."""

import logging
from typing import Annotated, cast

from fastapi import Depends, Header, HTTPException, Request

from .config import Settings
from .exceptions import IgnoredWebhookError
from .services.email_service import EmailService
from .services.tax_service import TaxService
from .utils.idempotency import IdempotencyStore
from .utils.signature import verify_qtickets_signature

logger = logging.getLogger(__name__)

EventTypeHeader = Annotated[str, Header(alias='X-Event-Type')]
ModelNameHeader = Annotated[str, Header(alias='X-Model-Name')]
SignatureHeader = Annotated[str | None, Header(alias='X-Signature')]


def get_app_settings(request: Request) -> Settings:
    """Настройки приложения из `app.state`."""
    return cast('Settings', request.app.state.settings)


def get_tax_service(request: Request) -> TaxService:
    """Клиент «Мой налог» из `app.state`."""
    return cast('TaxService', request.app.state.tax_service)


def get_email_service(request: Request) -> EmailService:
    """Сервис отправки писем из `app.state`."""
    return cast('EmailService', request.app.state.email_service)


def get_idempotency(request: Request) -> IdempotencyStore:
    """Хранилище ключей идемпотентности из `app.state`."""
    return cast('IdempotencyStore', request.app.state.idempotency)


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
TaxServiceDep = Annotated[TaxService, Depends(get_tax_service)]
EmailServiceDep = Annotated[EmailService, Depends(get_email_service)]
IdempotencyDep = Annotated[IdempotencyStore, Depends(get_idempotency)]


async def verify_webhook_signature(
    request: Request,
    settings: SettingsDep,
    signature: SignatureHeader = None,
) -> None:
    """Проверить `X-Signature` по сырому телу запроса.

    Зависимость выполняется до валидации полей body, поэтому при неверной
    подписи ответ будет 403, а не 422.
    """
    secret = settings.webhook_secret
    if not secret:
        return

    body = await request.body()
    if not verify_qtickets_signature(
        body=body,
        signature_header=signature,
        secret=secret,
    ):
        logger.warning('Отклонён вебхук Qtickets: неверная или устаревшая подпись')
        raise HTTPException(status_code=403, detail='Invalid X-Signature')


async def require_payed_event(event_type: EventTypeHeader = 'payed') -> None:
    """Пропустить событие `payed`, остальные — игнорировать с 200.

    Заголовок необязателен: без него событие считается оплатой. Зависимость
    выполняется до валидации body, поэтому неоплаченные события не требуют,
    чтобы их тело соответствовало модели заказа.
    """
    normalized = event_type.strip().lower()
    if normalized != 'payed':
        logger.info(
            'Событие Qtickets %r не является оплатой, пропускаю',
            normalized or '<none>',
        )
        raise IgnoredWebhookError('not_payed')


async def require_order_model(model_name: ModelNameHeader = 'Order') -> None:
    """Пропустить только вебхуки по заказу, остальные модели игнорировать с 200.

    Заголовок необязателен: без него модель считается `Order`. Регистр и
    пробелы не важны, поэтому `order` и ` Order ` тоже подходят.
    """
    normalized = model_name.strip().lower()
    if normalized != 'order':
        logger.info(
            'Модель Qtickets %r не поддерживается, пропускаю',
            normalized or '<none>',
        )
        raise IgnoredWebhookError('not_order')
