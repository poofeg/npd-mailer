"""Дедупликация вебхуков на основе Redis."""

import logging
from typing import Any, Protocol

logger = logging.getLogger(__name__)


class RedisLike(Protocol):
    """Минимальный интерфейс Redis-клиента, нужный для дедупликации."""

    async def set(
        self,
        name: str,
        value: Any,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> Any: ...

    async def delete(self, *names: str) -> Any: ...

    async def exists(self, *names: str) -> Any: ...


class IdempotencyStore:
    """Идемпотентность вебхуков по `uniqid` заказа.

    Ключ создаётся атомарно через `SET NX EX`, поэтому параллельные доставки
    одного и того же вебхука не приведут к двойному созданию чека.
    """

    KEY_PREFIX = 'qtickets:webhook'

    def __init__(self, redis: RedisLike, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            raise ValueError('TTL ключа идемпотентности должен быть положительным')
        self._redis = redis
        self._ttl_seconds = ttl_seconds

    @property
    def ttl_seconds(self) -> int:
        return self._ttl_seconds

    def key_for(self, uniqid: str) -> str:
        """Полный ключ Redis для заказа."""
        return f'{self.KEY_PREFIX}:{uniqid}'

    async def acquire(self, uniqid: str) -> bool:
        """Атомарно занять ключ.

        Returns:
            `True`, если ключ создан этим вызовом (вебхук обрабатывается впервые),
            `False`, если ключ уже существует (повторная доставка).
        """
        key = self.key_for(uniqid)
        created = await self._redis.set(key, '1', ex=self._ttl_seconds, nx=True)
        if not created:
            logger.info('Ключ идемпотентности уже существует: %s', key)
            return False
        logger.debug('Ключ идемпотентности создан: %s (ttl=%s)', key, self._ttl_seconds)
        return True

    async def release(self, uniqid: str) -> None:
        """Снять ключ, чтобы Qtickets мог повторить обработку."""
        key = self.key_for(uniqid)
        await self._redis.delete(key)
        logger.info('Ключ идемпотентности удалён: %s', key)

    async def contains(self, uniqid: str) -> bool:
        """Проверить наличие ключа (используется в тестах и диагностике)."""
        return bool(await self._redis.exists(self.key_for(uniqid)))
