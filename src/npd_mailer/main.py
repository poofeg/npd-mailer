"""FastAPI-приложение: приём вебхуков об оплате заказа и создание чеков НПД."""

import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, cast

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from .config import Settings, get_settings
from .deps import (
    EmailServiceDep,
    IdempotencyDep,
    SettingsDep,
    TaxServiceDep,
    require_order_model,
    require_payed_event,
    verify_webhook_signature,
)
from .exceptions import IgnoredWebhookError
from .models.qtickets import QticketsWebhook  # noqa: TC001 — FastAPI резолвит аннотацию в рантайме
from .models.responses import WebhookResponse
from .services.email_service import EmailService, ReceiptEmail
from .services.tax_service import TaxService
from .utils.formatting import build_income_positions
from .utils.idempotency import IdempotencyStore, RedisLike
from .utils.validation import is_valid_email

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

logger = logging.getLogger(__name__)

router = APIRouter()


def configure_logging(level: str) -> None:
    """Базовая настройка логирования (не перетирает настройки uvicorn)."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format='%(asctime)s %(levelname)s [%(name)s] %(message)s',
    )


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncGenerator[None]:
    """Инициализация Redis, клиента my-tax и зависимостей на старте приложения."""
    settings: Settings = application.state.settings
    redis = Redis.from_url(settings.redis_url)

    tax_service = TaxService(settings=settings, redis=redis)
    await tax_service.start()

    application.state.redis = redis
    application.state.tax_service = tax_service
    application.state.idempotency = IdempotencyStore(
        redis=cast('RedisLike', redis),
        ttl_seconds=settings.idempotency_ttl,
    )

    if not settings.webhook_secret:
        logger.warning('QTICKETS_WEBHOOK_SECRET не задан — подпись вебхуков не проверяется')
    logger.info('Сервис запущен, Redis: %s', settings.redis_url)

    try:
        yield
    finally:
        await tax_service.aclose()
        await redis.aclose()
        logger.info('Сервис остановлен')


@router.post(
    '/webhooks/qtickets',
    summary='Вебхук Qtickets «Заказ оплачен»',
    response_model=WebhookResponse,
    response_model_exclude_none=True,
    dependencies=[
        Depends(verify_webhook_signature),
        Depends(require_order_model),
        Depends(require_payed_event),
    ],
)
async def qtickets_webhook(
    payload: QticketsWebhook,
    settings: SettingsDep,
    idempotency: IdempotencyDep,
    tax_service: TaxServiceDep,
    email_service: EmailServiceDep,
) -> WebhookResponse:
    """Обработать вебхук Qtickets о событии `payed`.

    Подпись, модель и тип события проверяются зависимостями до валидации body:
    неверная подпись → 403, чужая модель и не-`payed` событие → 200 `ignored`.
    Дальше: идемпотентность → создание чека → отправка письма.
    """
    order_id = payload.uniqid
    logger.info(
        'Вебхук Qtickets: order=%s event=payed price=%s',
        order_id,
        payload.price,
    )

    if not payload.payed:
        logger.info('Заказ ещё не оплачен, пропускаю: order=%s', order_id)
        return WebhookResponse(status='ignored', reason='not_payed', order_id=order_id)

    if payload.payment_id != settings.qtickets_payment_id:
        # Чужой payment_id — покупка через агента: деньги шли не нам, чек НПД не нужен.
        logger.info(
            'Покупка через агента (payment_id=%r, ожидался %s), чек не создаётся: order=%s',
            payload.payment_id,
            settings.qtickets_payment_id,
            order_id,
        )
        return WebhookResponse(
            status='ignored',
            reason='agent_purchase',
            order_id=order_id,
        )

    if payload.price <= 0:
        logger.warning(
            'Сумма заказа не положительна, чек не создаётся: order=%s price=%s',
            order_id,
            payload.price,
        )
        return WebhookResponse(
            status='ignored',
            reason='non_positive_amount',
            order_id=order_id,
        )

    if not await idempotency.acquire(order_id):
        logger.info('Повторная доставка вебхука проигнорирована: order=%s', order_id)
        return WebhookResponse(status='duplicate', order_id=order_id)

    positions = build_income_positions(payload, settings.event_timezone)

    try:
        receipt = await tax_service.create_income(positions=positions)
    except Exception:
        # Чек не создан — снимаем ключ, чтобы следующая доставка Qtickets
        # (до 10 попыток, ~50 минут) обработала заказ заново.
        logger.exception(
            'Не удалось создать чек, ключ идемпотентности будет удалён: order=%s',
            order_id,
        )
        await idempotency.release(order_id)
        raise HTTPException(status_code=500, detail='Receipt creation failed') from None

    logger.info(
        'Чек создан: order=%s receipt=%s url=%s',
        order_id,
        receipt.uuid,
        receipt.print_url,
    )

    email = payload.buyer_email
    if email is None or not is_valid_email(email):
        logger.warning(
            'Email покупателя отсутствует или некорректен, письмо не отправлено: order=%s email=%r',
            order_id,
            email,
        )
        return WebhookResponse(
            status='ok',
            order_id=order_id,
            receipt_uuid=receipt.uuid,
            print_url=receipt.print_url,
            email_sent=False,
            reason='invalid_email',
        )

    try:
        attachment = await tax_service.download_receipt_file(receipt.uuid)
    except Exception:  # noqa: BLE001 — вложение опционально
        logger.warning(
            'Не удалось скачать файл чека %s, письмо уйдёт без вложения',
            receipt.uuid,
            exc_info=True,
        )
        attachment = None

    try:
        await email_service.send_receipt(
            ReceiptEmail(
                to=email,
                items=tuple(positions),
                amount=receipt.amount,
                print_url=receipt.print_url,
                receipt_uuid=receipt.uuid,
                event_name=payload.event_name,
                order_number=payload.id,
                attachment=attachment,
            )
        )
    except Exception:
        # Чек уже создан: повторная доставка вебхука не нужна, поэтому 200.
        logger.exception(
            'Чек создан, но письмо не отправлено: order=%s email=%s',
            order_id,
            email,
        )
        return WebhookResponse(
            status='ok',
            order_id=order_id,
            receipt_uuid=receipt.uuid,
            print_url=receipt.print_url,
            email_sent=False,
            reason='email_delivery_failed',
        )

    return WebhookResponse(
        status='ok',
        order_id=order_id,
        receipt_uuid=receipt.uuid,
        print_url=receipt.print_url,
        email_sent=True,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Создать FastAPI-приложение с внедрёнными настройками."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)

    application = FastAPI(
        title='npd-mailer — чеки НПД',
        version='0.1.0',
        description=(
            'Принимает вебхуки платёжных площадок об оплате заказа (сейчас — '
            'Qtickets), создаёт чек в «Мой налог» и отправляет его покупателю на email.'
        ),
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.email_service = EmailService(resolved_settings)
    application.include_router(router, prefix=resolved_settings.api_prefix)

    @application.exception_handler(IgnoredWebhookError)
    async def handle_ignored_webhook(_: Request, exc: IgnoredWebhookError) -> JSONResponse:
        """Не-`payed` события всегда получают 200 без обработки."""
        return JSONResponse(
            status_code=200,
            content={'status': 'ignored', 'reason': exc.reason},
        )

    @application.get('/health', include_in_schema=False)
    async def health(request: Request) -> JSONResponse:
        redis = getattr(request.app.state, 'redis', None)
        redis_ok = False
        if redis is not None:
            try:
                redis_ok = bool(await redis.ping())
            except Exception as exc:  # noqa: BLE001 — health всегда отвечает
                logger.warning('Redis недоступен при проверке /health: %s', exc)
        return JSONResponse(
            status_code=200 if redis_ok else 503,
            content={'status': 'ok' if redis_ok else 'degraded', 'redis': redis_ok},
        )

    return application


app = create_app()
