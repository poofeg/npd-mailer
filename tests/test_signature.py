"""Тесты проверки подписи X-Signature (HMAC-SHA1 от тела)."""

import hashlib
import hmac

from npd_mailer.utils.signature import (
    compute_signature,
    verify_qtickets_signature,
)

SECRET = 'super-secret'
BODY = b'{"uniqid":"abc","payed":true}'


def make_header(secret: str = SECRET) -> str:
    """Подпись так, как её формирует Qtickets: HMAC-SHA1(secret, body)."""
    return hmac.new(secret.encode('utf-8'), BODY, hashlib.sha1).hexdigest()


def test_compute_signature_matches_manual_hmac() -> None:
    expected = hmac.new(SECRET.encode('utf-8'), BODY, hashlib.sha1).hexdigest()

    assert compute_signature(SECRET, BODY) == expected
    assert len(expected) == 40


def test_verify_valid_signature() -> None:
    assert verify_qtickets_signature(BODY, make_header(), SECRET)


def test_verify_accepts_uppercase_and_sha1_prefix() -> None:
    signature = make_header()

    assert verify_qtickets_signature(BODY, signature.upper(), SECRET)
    assert verify_qtickets_signature(BODY, f'sha1={signature}', SECRET)


def test_verify_rejects_tampered_body() -> None:
    assert not verify_qtickets_signature(BODY + b' ', make_header(), SECRET)


def test_verify_rejects_wrong_secret() -> None:
    assert not verify_qtickets_signature(BODY, make_header(), 'other-secret')


def test_verify_rejects_missing_header() -> None:
    assert not verify_qtickets_signature(BODY, None, SECRET)


def test_verify_rejects_empty_header() -> None:
    assert not verify_qtickets_signature(BODY, '   ', SECRET)


def test_verify_rejects_malformed_signature() -> None:
    assert not verify_qtickets_signature(BODY, 'not-a-signature', SECRET)


def test_verify_skipped_without_secret() -> None:
    assert verify_qtickets_signature(BODY, None, '')
