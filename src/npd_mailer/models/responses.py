"""Pydantic-модели ответов API."""

from typing import Literal

from pydantic import BaseModel


class WebhookResponse(BaseModel):
    """Ответ обработчика вебхука об оплате заказа."""

    status: Literal['ok', 'ignored', 'duplicate']
    order_id: str | None = None
    receipt_uuid: str | None = None
    print_url: str | None = None
    email_sent: bool | None = None
    reason: str | None = None
