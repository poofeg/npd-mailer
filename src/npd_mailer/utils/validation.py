"""Валидация email покупателя без внешних зависимостей."""

import re

# Достаточно строгая проверка для практических целей: local@domain.tld.
_EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+$')


def is_valid_email(email: str | None) -> bool:
    """Проверить, что строка похожа на корректный email-адрес."""
    if not email:
        return False
    candidate = email.strip()
    if not candidate or len(candidate) > 254:
        return False
    return _EMAIL_RE.fullmatch(candidate) is not None
