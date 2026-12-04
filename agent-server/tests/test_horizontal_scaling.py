from __future__ import annotations

import asyncio
import math
import time
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.db.models import ProactiveReminder, utc_now
from app.db.session import configure_database, dispose_db, get_session_factory, init_db
from app.graph.checkpointer import (
    BoundedMemorySaver,
    RedisCheckpointSaver,
    SQLAlchemyCheckpointSaver,
    build_checkpointer,
)
from app.graph.supervisor import compile_supervisor_graph
from app.infra.redis_cluster import RedisClusterCoordinator
from app.main import create_app
from app.proactive.device_hand import DeviceHandHub
from app.proactive.scheduler import ProactiveSchedulerService
from app.security.rate_limit import UserTokenBucketLimiter


class _FakePubSub:
    def __init__(self, broker: _FakeAsyncRedis) -> None:
        self._broker = broker
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._channels: set[str] = set()
        self._closed = False

    async def subscribe(self, channel: str) -> None:
        self._channels.add(channel)
        self._broker._subscribers.setdefault(channel, set()).add(self._queue)

    async def unsubscribe(self, channel: str) -> None:
        self._channels.discard(channel)
        subs = self._broker._subscribers.get(channel)
        if subs:
            subs.discard(self._queue)

    async def listen(self):
        while not self._closed:
            msg = await self._queue.get()
            if msg.get("type") == "__close__":
                break
            yield msg

    async def aclose(self) -> None:
        self._closed = True
        for ch in list(self._channels):
            await self.unsubscribe(ch)
        await self._queue.put({"type": "__close__"})


class _FakeAsyncRedis:
    """In-memory async Redis stub supporting Hash/Set/KV/TTL, Pub/Sub, NX+PX Lock, and Lua eval."""

    def __init__(self) -> None:
        self._kv: dict[str, tuple[bytes, float | None]] = {}
        self._hashes: dict[str, dict[bytes, bytes]] = {}
        self._sets: dict[str, set[bytes]] = {}
        self._ttls: dict[str, float] = {}
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}

    @staticmethod
    def _b(v: Any) -> bytes:
        return v if isinstance(v, (bytes, bytearray)) else str(v).encode("utf-8")

    def _prune_if_expired(self, key: str) -> None:
        exp = self._ttls.get(key)
        if exp is not None and time.monotonic() >= exp:
            self._kv.pop(key, None)
            self._hashes.pop(key, None)
            self._sets.pop(key, None)
            self._ttls.pop(key, None)

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None

    async def set(
        self, key: str, value: Any, *, nx: bool = False, px: int | None = None
    ) -> bool:
        self._prune_if_expired(key)
        if nx and key in self._kv:
            return False
        exp = (time.monotonic() + px / 1000.0) if px is not None else None
        self._kv[key] = (self._b(value), exp)
        if exp is not None:
            self._ttls[key] = exp
        return True

    async def get(self, key: str) -> bytes | None:
        self._prune_if_expired(key)
        item = self._kv.get(key)
        return item[0] if item is not None else None

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for key in keys:
            removed = False
            if key in self._kv:
                del self._kv[key]
                removed = True
            if key in self._hashes:
                del self._hashes[key]
                removed = True
            if key in self._sets:
                del self._sets[key]
                removed = True
            self._ttls.pop(key, None)
            if removed:
                deleted += 1
        return deleted

    async def expire(self, key: str, seconds: int) -> bool:
        self._ttls[key] = time.monotonic() + seconds
        return True

    async def hset(self, key: str, field: str, value: Any) -> int:
        self._prune_if_expired(key)
        h = self._hashes.setdefault(key, {})
        fk = self._b(field)
        is_new = fk not in h
        h[fk] = self._b(value)
        return 1 if is_new else 0

    async def hsetnx(self, key: str, field: str, value: Any) -> int:
        self._prune_if_expired(key)
        h = self._hashes.setdefault(key, {})
        fk = self._b(field)
        if fk in h:
            return 0
        h[fk] = self._b(value)
        return 1

    async def hget(self, key: str, field: str) -> bytes | None:
        self._prune_if_expired(key)
        return self._hashes.get(key, {}).get(self._b(field))

    async def hgetall(self, key: str) -> dict[bytes, bytes]:
        self._prune_if_expired(key)
        return dict(self._hashes.get(key, {}))

    async def sadd(self, key: str, *members: Any) -> int:
        self._prune_if_expired(key)
        s = self._sets.setdefault(key, set())
        added = 0
        for m in members:
            bm = self._b(m)
            if bm not in s:
                s.add(bm)
                added += 1
        return added

    async def smembers(self, key: str) -> set[bytes]:
        self._prune_if_expired(key)
        return set(self._sets.get(key, set()))

    def pubsub(self) -> _FakePubSub:
        return _FakePubSub(self)

    async def publish(self, channel: str, data: str | bytes) -> int:
        payload = self._b(data)
        subs = list(self._subscribers.get(channel, ()))
        for q in subs:
            await q.put({"type": "message", "channel": self._b(channel), "data": payload})
        return len(subs)

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        keys = keys_and_args[:numkeys]
        args = keys_and_args[numkeys:]
        if 'redis.call("del", KEYS[1])' in script:
            key = str(keys[0])
            expected = self._b(args[0])
            cur = await self.get(key)
            if cur == expected:
                return await self.delete(key)
            return 0

        if 'HMGET' in script:
            key = str(keys[0])
            capacity = float(args[0])
            refill = float(args[1])
            now_ms = int(args[2])
            cost = float(args[3])
            self._prune_if_expired(key)
            h = self._hashes.setdefault(key, {})
            if b"tokens" not in h or b"ts" not in h:
                tokens = capacity
                last_ts = now_ms
            else:
                prev_tokens = float(h[b"tokens"].decode("utf-8"))
                prev_ts = int(float(h[b"ts"].decode("utf-8")))
                elapsed_sec = max(0.0, (now_ms - prev_ts) / 1000.0)
                tokens = min(capacity, prev_tokens + elapsed_sec * refill)
                last_ts = now_ms
            if tokens >= cost:
                allowed = 1
                tokens -= cost
                retry_ms = 0
            else:
                allowed = 0
                retry_ms = math.ceil(((cost - tokens) / refill) * 1000.0) if refill > 0 else 60000
            h[b"tokens"] = str(tokens).encode("utf-8")
            h[b"ts"] = str(last_ts).encode("utf-8")
            ttl_sec = max(60, math.ceil((capacity / max(refill, 0.001)) * 2))
            await self.expire(key, ttl_sec)
            return [allowed, math.floor(tokens), retry_ms]

        raise NotImplementedError(f"Unsupported Lua script in stub: {script[:40]}")


class _FakeWebSocket:
    def __init__(self) -> None:
        self.accepted = False
        self.sent: list[dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted = True

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)


@pytest.mark.asyncio
async def test_sqlalchemy_checkpointer_persists_across_stateless_workers(tmp_path):
    """Worker A saves LangGraph checkpoint to DB; completely fresh Worker B resumes same thread_id."""
    db_file = tmp_path / "ckpt_test.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        checkpointer_backend="postgres",
        scheduler_enabled=False,
    )
    configure_database(settings)
    await init_db()
    try:
        saver_a = SQLAlchemyCheckpointSaver()
        cp = {
            "v": 1,
            "id": "cp_0001",
            "ts": "2026-12-04T10:00:00+00:00",
            "channel_values": {"user_message": "查明天杭州高铁", "selected_agents": ["secretary_agent"]},
            "channel_versions": {"user_message": "0001.1"},
            "versions_seen": {},
            "pending_sends": [],
        }
        cfg = {"configurable": {"thread_id": "thr_worker_shared", "checkpoint_ns": ""}}
        saved_cfg = await saver_a.aput(cfg, cp, {"source": "loop", "step": 1}, {"user_message": "0001.1"})
        await saver_a.aput_writes(saved_cfg, [("final_content", "已查询完成")], task_id="task_1")

        # Worker B uses a brand-new checkpointer instance with zero shared RAM
        saver_b = SQLAlchemyCheckpointSaver()
        loaded = await saver_b.aget_tuple({"configurable": {"thread_id": "thr_worker_shared"}})
        assert loaded is not None
        assert loaded.checkpoint["id"] == "cp_0001"
        assert loaded.checkpoint["channel_values"]["user_message"] == "查明天杭州高铁"
        assert loaded.metadata["step"] == 1
        assert len(loaded.pending_writes or []) == 1
        assert loaded.pending_writes[0][1] == "final_content"
        assert loaded.pending_writes[0][2] == "已查询完成"

        # Cleanup thread works cleanly
        await saver_b.adelete_thread("thr_worker_shared")
        assert await saver_b.aget_tuple({"configurable": {"thread_id": "thr_worker_shared"}}) is None
    finally:
        await dispose_db()


@pytest.mark.asyncio
async def test_redis_checkpointer_persists_with_ttl_and_auto_selector():
    """RedisCheckpointSaver persists across workers, sets TTL, and build_checkpointer routes cleanly."""
    fake_redis = _FakeAsyncRedis()

    # Verify build_checkpointer backend selection rules
    pg_settings = Settings(database_url="postgresql+asyncpg://u:p@localhost:5432/db", checkpointer_backend="auto")
    cp_pg, label_pg = build_checkpointer(pg_settings, redis_client=fake_redis)
    assert isinstance(cp_pg, SQLAlchemyCheckpointSaver)
    assert label_pg == "postgres"

    redis_settings = Settings(database_url="sqlite+aiosqlite:///./dev.db", checkpointer_backend="auto", redis_enabled=True)
    cp_redis, label_redis = build_checkpointer(redis_settings, redis_client=fake_redis)
    assert isinstance(cp_redis, RedisCheckpointSaver)
    assert label_redis == "redis"

    mem_settings = Settings(database_url="sqlite+aiosqlite:///./dev.db", checkpointer_backend="auto", redis_enabled=False)
    cp_mem, label_mem = build_checkpointer(mem_settings, redis_client=None)
    assert isinstance(cp_mem, BoundedMemorySaver)
    assert label_mem == "memory"

    # Persist on Worker A, read from fresh Worker B over shared Redis
    saver_a = RedisCheckpointSaver(fake_redis, ttl_seconds=3600)
    cp = {
        "v": 1,
        "id": "cp_redis_01",
        "ts": "2026-12-04T10:05:00+00:00",
        "channel_values": {"user_message": "帮我审租房合同"},
        "channel_versions": {"user_message": "0001.1"},
        "versions_seen": {},
        "pending_sends": [],
    }
    saved_cfg = await saver_a.aput(
        {"configurable": {"thread_id": "thr_redis_99"}}, cp, {"step": 2}, {}
    )
    await saver_a.aput_writes(saved_cfg, [("final_agent_id", "legal_agent")], task_id="t99")

    saver_b = RedisCheckpointSaver(fake_redis, ttl_seconds=3600)
    loaded = await saver_b.aget_tuple({"configurable": {"thread_id": "thr_redis_99"}})
    assert loaded is not None
    assert loaded.checkpoint["id"] == "cp_redis_01"
    assert loaded.checkpoint["channel_values"]["user_message"] == "帮我审租房合同"
    assert loaded.pending_writes == [("t99", "final_agent_id", "legal_agent")]

    # Verify TTL was attached so expired threads reclaim automatically
    assert "pa:ckpt:thr_redis_99::entries" in fake_redis._ttls

    # Verify compiled LangGraph works end-to-end with RedisCheckpointSaver
    graph = compile_supervisor_graph(checkpointer=saver_a)
    assert graph is not None

    await saver_b.adelete_thread("thr_redis_99")
    assert await saver_b.aget_tuple({"configurable": {"thread_id": "thr_redis_99"}}) is None


@pytest.mark.asyncio
async def test_cross_node_websocket_pubsub_and_hand_rpc():
    """Worker A pushes notification & invokes Android Hand RPC on a phone connected to Worker B."""
    shared_redis = _FakeAsyncRedis()
    settings_a = Settings(redis_enabled=True, node_id="worker_a")
    settings_b = Settings(redis_enabled=True, node_id="worker_b")

    cluster_a = RedisClusterCoordinator(settings_a)
    cluster_b = RedisClusterCoordinator(settings_b)
    await cluster_a.startup(redis_client_override=shared_redis)
    await cluster_b.startup(redis_client_override=shared_redis)

    hub_a = DeviceHandHub(cluster=cluster_a)
    hub_b = DeviceHandHub(cluster=cluster_b)
    await cluster_a.start_subscriber(hub_a.handle_cluster_message)
    await cluster_b.start_subscriber(hub_b.handle_cluster_message)

    try:
        # User 777's phone is connected ONLY to Worker B
        ws_phone = _FakeWebSocket()
        await hub_b.connect_device(
            user_id=777,
            ws=ws_phone,  # type: ignore[arg-type]
            device_id="pixel_9_pro",
            capabilities=["accessibility_hand"],
        )

        # 1. Worker A sends proactive push -> routed across Redis Pub/Sub to Worker B's socket
        await hub_a.push_to_user(777, {"event": "contract_risk_alert", "title": "发现高危押金条款"})
        await asyncio.sleep(0.05)
        assert len(ws_phone.sent) == 1
        assert ws_phone.sent[0]["event"] == "contract_risk_alert"

        # 2. Worker A invokes Android Hand RPC -> relayed to Worker B -> phone replies on Worker B -> resolves on Worker A
        async def _phone_responder():
            for _ in range(30):
                for frame in ws_phone.sent:
                    if frame.get("event") == "device_command":
                        await hub_b.resolve_command_result_distributed(
                            frame["cmd_id"],
                            {
                                "ok": True,
                                "device_id": "pixel_9_pro",
                                "data": {"screen": "安寓家合同详情页"},
                            },
                        )
                        return
                await asyncio.sleep(0.02)

        responder_task = asyncio.create_task(_phone_responder())
        rpc_res = await hub_a.invoke_device_command(
            user_id=777,
            command="dump_ui_tree",
            params={},
            timeout_seconds=3.0,
        )
        await responder_task
        assert rpc_res["ok"] is True
        assert rpc_res["data"]["screen"] == "安寓家合同详情页"
    finally:
        await cluster_a.shutdown()
        await cluster_b.shutdown()


@pytest.mark.asyncio
async def test_distributed_scheduler_lock_prevents_multi_node_duplicate_pushes(tmp_path):
    """When Worker A and Worker B tick concurrently, only the lock winner dispatches reminders."""
    db_file = tmp_path / "sched_lock.db"
    shared_redis = _FakeAsyncRedis()
    settings_a = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_enabled=True,
        node_id="worker_a",
        scheduler_enabled=False,
    )
    settings_b = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_enabled=True,
        node_id="worker_b",
        scheduler_enabled=False,
    )
    configure_database(settings_a)
    await init_db()

    cluster_a = RedisClusterCoordinator(settings_a)
    cluster_b = RedisClusterCoordinator(settings_b)
    await cluster_a.startup(redis_client_override=shared_redis)
    await cluster_b.startup(redis_client_override=shared_redis)

    try:
        # 1. Verify mutual exclusion & safe Lua CAS fencing token
        async with cluster_a.distributed_lock("scheduler:tick", ttl_seconds=10) as acq_a:
            assert acq_a is True
            async with cluster_b.distributed_lock("scheduler:tick", ttl_seconds=10) as acq_b:
                assert acq_b is False

        # After Worker A exits, lock is atomically released and Worker B can acquire
        async with cluster_b.distributed_lock("scheduler:tick", ttl_seconds=10) as acq_b2:
            assert acq_b2 is True

        # 2. Seed one due reminder and verify Worker A wins while Worker B skips when lock held
        factory = get_session_factory()
        async with factory() as db:
            db.add(
                ProactiveReminder(
                    user_id=888,
                    category="train_12306",
                    dedup_key="trip:G31:202612050800",
                    priority=1,
                    trigger_at=utc_now(),
                    title="G31 发车提醒",
                    payload_json={"train_no": "G31"},
                    status="PENDING",
                )
            )
            await db.commit()

        hub_a = DeviceHandHub(cluster=cluster_a)
        ws = _FakeWebSocket()
        await hub_a.connect(888, ws)  # type: ignore[arg-type]

        sched_a = ProactiveSchedulerService(hub=hub_a, settings=settings_a, cluster=cluster_a)
        sched_b = ProactiveSchedulerService(hub=hub_a, settings=settings_b, cluster=cluster_b)

        # Hold lock with Worker B while Worker A tries to tick -> Worker A must skip
        async with cluster_b.distributed_lock("scheduler:tick", ttl_seconds=10) as held:
            assert held is True
            await sched_a._tick()
            assert len(ws.sent) == 0

        # Release lock -> now Worker A ticks once and delivers exactly 1 reminder
        await sched_a._tick()
        await sched_b._tick()
        assert len(ws.sent) == 1
        assert ws.sent[0]["title"] == "G31 发车提醒"
    finally:
        await cluster_a.shutdown()
        await cluster_b.shutdown()
        await dispose_db()


@pytest.mark.asyncio
async def test_per_user_token_bucket_rate_limit_end_to_end(tmp_path):
    """Verify atomic Redis Lua + HTTP 429 + per-user isolation + /health scaling status."""
    shared_redis = _FakeAsyncRedis()

    # 1. Unit-test Redis Lua token bucket directly
    redis_limiter = UserTokenBucketLimiter(
        enabled=True, capacity=2, refill_per_sec=0.0, redis_client=shared_redis
    )
    assert redis_limiter.backend_name == "redis_lua"
    d1 = await redis_limiter.consume(1001)
    d2 = await redis_limiter.consume(1001)
    d3 = await redis_limiter.consume(1001)
    d_other = await redis_limiter.consume(2002)
    assert d1.allowed is True and d1.remaining == 1
    assert d2.allowed is True and d2.remaining == 0
    assert d3.allowed is False and d3.retry_after_seconds > 0
    # User 2002 has an independent bucket
    assert d_other.allowed is True and d_other.remaining == 1

    # 2. Full FastAPI E2E test with Redis cluster + DB checkpointer + rate limiter
    db_file = tmp_path / "e2e_scaling.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_enabled=True,
        node_id="worker_e2e_1",
        checkpointer_backend="redis",
        rate_limit_enabled=True,
        rate_limit_chat_capacity=2,
        rate_limit_chat_refill_per_sec=0.0,
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        weather_open_meteo_fallback=False,
        llm_api_key="",
        embedding_enabled=False,
    )
    app = create_app(settings, redis_client_override=shared_redis)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Check /health exposes scaling telemetry
            h = await client.get("/health")
            assert h.status_code == 200
            scaling = h.json()["scaling"]
            assert scaling["node_id"] == "worker_e2e_1"
            assert scaling["checkpointer_backend"] == "redis"
            assert scaling["redis_cluster_active"] is True
            assert scaling["rate_limit"]["backend"] == "redis_lua"
            assert scaling["rate_limit"]["chat_capacity"] == 2

            # Login User A & User B
            ra = await client.post("/api/v1/auth/dev-login", json={"phone": "13800001111", "nickname": "A"})
            rb = await client.post("/api/v1/auth/dev-login", json={"phone": "13800002222", "nickname": "B"})
            headers_a = {"Authorization": f"Bearer {ra.json()['access_token']}"}
            headers_b = {"Authorization": f"Bearer {rb.json()['access_token']}"}

            # User A consumes 2 tokens -> 3rd request hits HTTP 429 with Retry-After
            c1 = await client.post("/api/v1/chat/send", json={"message": "你好"}, headers=headers_a)
            assert c1.status_code == 200
            assert c1.headers["x-ratelimit-limit"] == "2"
            assert c1.headers["x-ratelimit-remaining"] == "1"

            c2 = await client.post("/api/v1/chat/send", json={"message": "再问一句"}, headers=headers_a)
            assert c2.status_code == 200
            assert c2.headers["x-ratelimit-remaining"] == "0"

            c3 = await client.post("/api/v1/chat/send", json={"message": "触发限流"}, headers=headers_a)
            assert c3.status_code == 429
            assert "retry-after" in c3.headers
            assert c3.json()["detail"]["code"] == "RATE_LIMIT_EXCEEDED"

            # User B is completely unaffected by User A hitting 429
            cb = await client.post("/api/v1/chat/send", json={"message": "你好"}, headers=headers_b)
            assert cb.status_code == 200
            assert cb.headers["x-ratelimit-remaining"] == "1"
