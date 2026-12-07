from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

import redis.asyncio as aioredis

from app.config import Settings

logger = logging.getLogger(__name__)

# Atomic CAS release: only delete lock key when token matches the holder's fencing token
_UNLOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class RedisClusterCoordinator:
    """Optional Redis cluster coordinator for multi-node horizontal scaling.

    Provides:
    1. Cross-node WebSocket Pub/Sub bus (proactive pushes + Android Hand RPC relay)
    2. Atomic Lua-CAS distributed locks for APScheduler multi-instance deduplication
    3. Shared async Redis client for RedisCheckpointSaver & UserTokenBucketLimiter

    Gracefully degrades to zero-dependency single-node mode when REDIS_ENABLED=false
    or when Redis is unreachable in local development.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.node_id: str = settings.node_id.strip() or f"node_{uuid.uuid4().hex[:8]}"
        self.channel: str = settings.redis_ws_channel
        self.mcp_channel: str = settings.redis_mcp_channel
        self._redis: Any | None = None
        self._owns_client: bool = False
        self._pubsub: Any | None = None
        self._sub_task: asyncio.Task[None] | None = None
        self._extra_subs: dict[str, tuple[Any, asyncio.Task[None]]] = {}
        self._local_locks: dict[str, asyncio.Lock] = {}

    @property
    def client(self) -> Any | None:
        return self._redis

    @property
    def is_distributed(self) -> bool:
        return self._redis is not None

    async def startup(self, *, redis_client_override: Any | None = None) -> bool:
        if redis_client_override is not None:
            self._redis = redis_client_override
            self._owns_client = False
            return True

        if not self._settings.redis_enabled:
            logger.info("Redis cluster disabled (local single-node mode, node_id=%s)", self.node_id)
            return False

        client = aioredis.from_url(
            self._settings.redis_url,
            encoding="utf-8",
            decode_responses=False,
            socket_connect_timeout=2.0,
            socket_timeout=5.0,
        )
        try:
            await client.ping()
            self._redis = client
            self._owns_client = True
            logger.info(
                "Redis cluster connected (url=%s, node_id=%s, ws_channel=%s)",
                self._settings.redis_url,
                self.node_id,
                self.channel,
            )
            return True
        except Exception as exc:
            logger.warning(
                "Redis unavailable (%s); degrading cleanly to single-node local mode", exc
            )
            with suppress(Exception):
                await client.aclose()
            self._redis = None
            return False

    async def start_subscriber(
        self, handler: Callable[[dict[str, Any]], Awaitable[None]]
    ) -> None:
        if self._redis is None or self._sub_task is not None:
            return
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(self.channel)
        self._pubsub = pubsub

        async def _listen() -> None:
            try:
                async for message in pubsub.listen():
                    if not isinstance(message, dict) or message.get("type") != "message":
                        continue
                    raw = message.get("data")
                    if isinstance(raw, (bytes, bytearray)):
                        raw = raw.decode("utf-8", errors="ignore")
                    if not isinstance(raw, str):
                        continue
                    try:
                        payload = json.loads(raw)
                    except Exception:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    if payload.get("origin_node") == self.node_id:
                        continue
                    try:
                        await handler(payload)
                    except Exception:
                        logger.exception("Error handling Redis Pub/Sub cluster event")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Redis Pub/Sub subscriber loop stopped unexpectedly")

        self._sub_task = asyncio.create_task(_listen(), name=f"redis_ws_sub_{self.node_id}")

    async def publish_bus_message(self, payload: dict[str, Any]) -> bool:
        return await self.publish_channel_message(self.channel, payload)

    async def publish_channel_message(self, channel: str, payload: dict[str, Any]) -> bool:
        if self._redis is None:
            return False
        envelope = {**payload, "origin_node": self.node_id}
        data = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
        try:
            await self._redis.publish(channel, data)
            return True
        except Exception as exc:
            logger.warning("Failed to publish cluster event on %s: %s", channel, exc)
            return False

    async def subscribe_channel(
        self, channel: str, handler: Callable[[dict[str, Any]], Awaitable[None]]
    ) -> None:
        if self._redis is None or channel in self._extra_subs:
            return
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(channel)

        async def _listen_channel() -> None:
            try:
                async for message in pubsub.listen():
                    if not isinstance(message, dict) or message.get("type") != "message":
                        continue
                    raw = message.get("data")
                    if isinstance(raw, (bytes, bytearray)):
                        raw = raw.decode("utf-8", errors="ignore")
                    if not isinstance(raw, str):
                        continue
                    try:
                        payload = json.loads(raw)
                    except Exception:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    if payload.get("origin_node") == self.node_id:
                        continue
                    try:
                        await handler(payload)
                    except Exception:
                        logger.exception("Error handling Redis Pub/Sub event on %s", channel)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Redis Pub/Sub subscriber on %s stopped unexpectedly", channel)

        task = asyncio.create_task(
            _listen_channel(), name=f"redis_sub_{channel}_{self.node_id}"
        )
        self._extra_subs[channel] = (pubsub, task)

    @asynccontextmanager
    async def distributed_lock(
        self, lock_name: str, *, ttl_seconds: int = 25
    ) -> AsyncIterator[bool]:
        """Acquire a non-blocking distributed lock (Redis NX+PX + Lua CAS unlock).

        Yields True iff this instance owns the lock; False if another instance holds it.
        """
        if self._redis is not None:
            key = f"pa:lock:{lock_name}"
            token = f"{self.node_id}:{uuid.uuid4().hex}"
            ttl_ms = max(1000, int(ttl_seconds * 1000))
            acquired = False
            try:
                acquired = bool(await self._redis.set(key, token, nx=True, px=ttl_ms))
            except Exception as exc:
                logger.warning("Redis lock acquire error for %s: %s", lock_name, exc)
                acquired = False
            try:
                yield acquired
            finally:
                if acquired:
                    with suppress(Exception):
                        await self._redis.eval(_UNLOCK_LUA, 1, key, token)
            return

        # Single-node fallback: non-blocking per-process asyncio.Lock
        local_lock = self._local_locks.setdefault(lock_name, asyncio.Lock())
        if local_lock.locked():
            yield False
            return
        async with local_lock:
            yield True

    async def shutdown(self) -> None:
        for ch, (pubsub, task) in list(self._extra_subs.items()):
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
            with suppress(Exception):
                await pubsub.unsubscribe(ch)
            with suppress(Exception):
                await pubsub.aclose()
        self._extra_subs.clear()
        if self._sub_task is not None:
            self._sub_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._sub_task
            self._sub_task = None
        if self._pubsub is not None:
            with suppress(Exception):
                await self._pubsub.unsubscribe(self.channel)
            with suppress(Exception):
                await self._pubsub.aclose()
            self._pubsub = None
        if self._redis is not None and self._owns_client:
            with suppress(Exception):
                await self._redis.aclose()
        self._redis = None
        self._owns_client = False
