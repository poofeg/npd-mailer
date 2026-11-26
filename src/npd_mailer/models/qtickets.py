"""Pydantic-модели входящего вебхука Qtickets."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class QticketsClient(BaseModel):
    """Покупатель из вебхука (`payload["client"]`)."""

    model_config = ConfigDict(extra='ignore')

    email: str | None = None
    name: str | None = None
    phone: str | None = None


class QticketsEvent(BaseModel):
    """Мероприятие (`baskets[].show.event`)."""

    model_config = ConfigDict(extra='ignore')

    name: str | None = None


class QticketsShow(BaseModel):
    """Сеанс (`baskets[].show`)."""

    model_config = ConfigDict(extra='ignore')

    start_date: str | None = None
    event: QticketsEvent | None = None


class QticketsBasket(BaseModel):
    """Позиция заказа (`payload["baskets"][]`)."""

    model_config = ConfigDict(extra='ignore')

    show: QticketsShow | None = None
    id: int | None = None
    seat_name: str | None = None
    price: Decimal | None = None
    quantity: int | None = None


class QticketsWebhook(BaseModel):
    """Тело вебхука Qtickets об оплате заказа."""

    model_config = ConfigDict(extra='ignore')

    uniqid: str = Field(..., min_length=1, max_length=255)
    id: int | None = None
    payed: bool = False
    payment_id: int | None = None
    price: Decimal
    event: QticketsEvent | None = None
    client: QticketsClient | None = None
    baskets: list[QticketsBasket] = Field(default_factory=list)

    @field_validator('uniqid')
    @classmethod
    def _strip_uniqid(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError('uniqid не может быть пустым')
        return cleaned

    @property
    def buyer_email(self) -> str | None:
        """Email покупателя или `None`, если он не передан."""
        if self.client is None or self.client.email is None:
            return None
        email = self.client.email.strip()
        return email or None

    @property
    def event_name(self) -> str | None:
        """Название мероприятия заказа (`event.name`) или `None`, если оно не передано.

        Берётся только с уровня заказа; мероприятия из `baskets` не используются.
        """
        if self.event is None or self.event.name is None:
            return None
        name = self.event.name.strip()
        return name or None
