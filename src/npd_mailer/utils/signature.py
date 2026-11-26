"""Проверка подписи вебхуков Qtickets (HMAC-SHA1 от сырого тела)."""

import hashlib
import hmac


def compute_signature(secret: str, body: bytes) -> str:
    """Вычислить HMAC-SHA1 от сырого тела запроса в hex-виде.

    Соответствует примеру из документации Qtickets:
    `hash_hmac('sha1', $body, $secret)`.
    """
    return hmac.new(secret.encode('utf-8'), body, hashlib.sha1).hexdigest()


def verify_qtickets_signature(
    body: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    """Проверить заголовок `X-Signature` по документации Qtickets.

    Подпись — HMAC-SHA1 от сырого тела запроса; timestamp Qtickets не передаёт.
    Пустой секрет отключает проверку подписи.

    Args:
        body: Сырое тело запроса (до парсинга JSON).
        signature_header: Значение заголовка `X-Signature`.
        secret: Секрет вебхука из настроек Qtickets.

    Returns:
        `True`, если подпись корректна или проверка отключена.
    """
    if not secret:
        return True

    if not signature_header:
        return False

    provided = signature_header.strip().lower().removeprefix('sha1=')
    if not provided:
        return False

    expected = compute_signature(secret, body)
    return hmac.compare_digest(expected, provided)
