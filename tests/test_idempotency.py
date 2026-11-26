"""Тесты дедупликации вебхуков в Redis."""

import pytest
from conftest import FakeRedis

from npd_mailer.utils.idempotency import IdempotencyStore


async def test_acquire_is_atomic_and_idempotent(fake_redis: FakeRedis) -> None:
    store = IdempotencyStore(fake_redis, ttl_seconds=2_592_000)

    assert await store.acquire('order-1') is True
    assert await store.acquire('order-1') is False
    assert await store.contains('order-1') is True


async def test_release_allows_reprocessing(fake_redis: FakeRedis) -> None:
    store = IdempotencyStore(fake_redis, ttl_seconds=60)

    assert await store.acquire('order-2') is True
    await store.release('order-2')

    assert await store.contains('order-2') is False
    assert await store.acquire('order-2') is True


async def test_key_format_and_ttl(fake_redis: FakeRedis) -> None:
    store = IdempotencyStore(fake_redis, ttl_seconds=2_592_000)

    await store.acquire('ysjDRnIksH')

    assert 'qtickets:webhook:ysjDRnIksH' in fake_redis.values
    assert fake_redis.expires['qtickets:webhook:ysjDRnIksH'] == 2_592_000


def test_rejects_non_positive_ttl(fake_redis: FakeRedis) -> None:
    with pytest.raises(ValueError, match='TTL'):
        IdempotencyStore(fake_redis, ttl_seconds=0)
