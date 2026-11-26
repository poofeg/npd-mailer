"""Модели позиций чека."""

from dataclasses import dataclass
from decimal import Decimal  # noqa: TC003 — dataclass материализует аннотации


@dataclass(frozen=True, slots=True)
class ReceiptPosition:
    """Позиция (услуга) в чеке НПД."""

    name: str
    amount: Decimal
    quantity: int = 1

    @property
    def total(self) -> Decimal:
        """Стоимость позиции с учётом количества."""
        return self.amount * self.quantity
