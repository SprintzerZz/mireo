from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, HTTPException, Request, Response, status

from app.db.models import User
from app.security.auth import get_current_user

logger = logging.getLogger(__name__)

# Atomic Redis Token Bucket Lua script:
# KEYS[1] = bucket key
# ARGV[1] = capacity (float)
# ARGV[2] = refill_per_sec (float)
# ARGV[3] = now_ms (int)
# ARGV[4] = cost (float)
# Returns {allowed (0|1), remaining_floor (int), retry_after_ms (int)}
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill = tonumber(ARGV[2])
local now_ms = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])

local data = redis.call("HMGET", key, "tokens", "ts")
local tokens = tonumber(data[1])
local last_ts = tonumber(data[2])

if tokens == nil or last_ts == nil then
    tokens = capacity
    last_ts = now_ms
else
    local elapsed_sec = math.max(0, (now_ms - last_ts) / 1000.0)
    tokens = math.min(capacity, tokens + elapsed_sec * refill)
    last_ts = now_ms
end

local allowed = 0
local retry_ms = 0
if tokens >= cost then
    allowed = 1
    tokens = tokens - cost
else
    if refill > 0 then
        retry_ms = math.ceil(((cost - tokens) / refill) * 1000.0)
    else
        retry_ms = 60000
    end
end

local ttl_sec = math.max(60, math.ceil((capacity / math.max(refill, 0.001)) * 2))
redis.call("HMSET", key, "tokens", tostring(tokens), "ts", tostring(last_ts))
redis.call("EXPIRE", key, ttl_sec)
return {allowed, math.floor(tokens), retry_ms}
"""


@dataclass(slots=True)
class RateLimitDecision:
    allowed: bool
    capacity: int
    remaining: int
    retry_after_seconds: float
    backend: str


class UserTokenBucketLimiter:
    """Per-user Token Bucket rate limiter protecting LLM quotas & chat endpoints.

    Uses an atomic Redis Lua script when Redis is enabled for cluster-wide enforcement,
    and degrades cleanly to an LRU-bounded in-memory token bucket for single-node / dev runs.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        capacity: int = 20,
        refill_per_sec: float = 0.5,
        redis_client: Any | None = None,
        max_memory_users: int = 10000,
        key_prefix: str = "pa:rl:chat",
    ) -> None:
        self.enabled = enabled
        self.capacity = max(1, int(capacity))
        self.refill_per_sec = max(0.0, float(refill_per_sec))
        self._redis = redis_client
        self._max_users = max(64, int(max_memory_users))
        self._prefix = key_prefix
        self._lock = asyncio.Lock()
        # user_id -> (tokens_float, last_monotonic_sec)
        self._buckets: OrderedDict[int, tuple[float, float]] = OrderedDict()

    @property
    def backend_name(self) -> str:
        if not self.enabled:
            return "disabled"
        return "redis_lua" if self._redis is not None else "memory_lru"

    async def consume(self, user_id: int, cost: float = 1.0) -> RateLimitDecision:
        if not self.enabled:
            return RateLimitDecision(
                allowed=True,
                capacity=self.capacity,
                remaining=self.capacity,
                retry_after_seconds=0.0,
                backend="disabled",
            )

        if self._redis is not None:
            try:
                now_ms = int(time.time() * 1000)
                key = f"{self._prefix}:{user_id}"
                res = await self._redis.eval(
                    _TOKEN_BUCKET_LUA,
                    1,
                    key,
                    str(self.capacity),
                    str(self.refill_per_sec),
                    str(now_ms),
                    str(cost),
                )
                allowed = int(res[0]) == 1
                remaining = max(0, int(res[1]))
                retry_sec = max(0.0, int(res[2]) / 1000.0)
                return RateLimitDecision(
                    allowed=allowed,
                    capacity=self.capacity,
                    remaining=remaining,
                    retry_after_seconds=retry_sec,
                    backend="redis_lua",
                )
            except Exception as exc:
                logger.warning("Redis rate-limit eval failed (%s); falling back to local bucket", exc)

        return await self._consume_memory(user_id, cost=cost)

    async def _consume_memory(self, user_id: int, *, cost: float) -> RateLimitDecision:
        now = time.monotonic()
        async with self._lock:
            state = self._buckets.get(user_id)
            if state is None:
                tokens = float(self.capacity)
            else:
                prev_tokens, prev_ts = state
                elapsed = max(0.0, now - prev_ts)
                tokens = min(float(self.capacity), prev_tokens + elapsed * self.refill_per_sec)

            if tokens >= cost:
                tokens -= cost
                allowed = True
                retry_sec = 0.0
            else:
                allowed = False
                retry_sec = (
                    (cost - tokens) / self.refill_per_sec
                    if self.refill_per_sec > 0
                    else 60.0
                )

            self._buckets[user_id] = (tokens, now)
            self._buckets.move_to_end(user_id)
            while len(self._buckets) > self._max_users:
                self._buckets.popitem(last=False)

            return RateLimitDecision(
                allowed=allowed,
                capacity=self.capacity,
                remaining=max(0, int(math.floor(tokens))),
                retry_after_seconds=round(retry_sec, 3),
                backend="memory_lru",
            )


async def enforce_chat_rate_limit(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
) -> RateLimitDecision:
    """FastAPI dependency enforcing per-user token bucket rate limits on chat endpoints."""
    limiter: UserTokenBucketLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return RateLimitDecision(
            allowed=True, capacity=0, remaining=0, retry_after_seconds=0.0, backend="disabled"
        )

    decision = await limiter.consume(current_user.id, cost=1.0)
    response.headers["X-RateLimit-Limit"] = str(decision.capacity)
    response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
    if not decision.allowed:
        retry_int = max(1, int(math.ceil(decision.retry_after_seconds)))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "RATE_LIMIT_EXCEEDED",
                "message": f"请求过于频繁，已触发用户配额令牌桶限流，请在 {retry_int} 秒后重试。",
                "retry_after_seconds": retry_int,
            },
            headers={
                "Retry-After": str(retry_int),
                "X-RateLimit-Limit": str(decision.capacity),
                "X-RateLimit-Remaining": "0",
            },
        )
    return decision
