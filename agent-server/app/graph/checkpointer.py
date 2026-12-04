from __future__ import annotations

import base64
import json
import logging
import random
from collections import OrderedDict
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
)
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.idempotency import dialect_insert
from app.db.models import GraphCheckpoint, GraphCheckpointWrite, utc_now
from app.db.session import get_session_factory

logger = logging.getLogger(__name__)


class BoundedMemorySaver(MemorySaver):
    """LRU-bounded MemorySaver preventing unbounded thread checkpoint growth in local dev mode."""

    def __init__(self, max_threads: int = 512) -> None:
        super().__init__()
        self._max_threads = max(16, max_threads)
        self._thread_lru: OrderedDict[str, None] = OrderedDict()

    def put(self, config, checkpoint, metadata, new_versions):
        thread_id = str((config.get("configurable") or {}).get("thread_id") or "")
        if thread_id:
            self._thread_lru[thread_id] = None
            self._thread_lru.move_to_end(thread_id)
            while len(self._thread_lru) > self._max_threads:
                old_tid, _ = self._thread_lru.popitem(last=False)
                self.storage.pop(old_tid, None)
                self.writes = {
                    k: v
                    for k, v in self.writes.items()
                    if not (isinstance(k, tuple) and k and k[0] == old_tid)
                }
        return super().put(config, checkpoint, metadata, new_versions)


class SQLAlchemyCheckpointSaver(BaseCheckpointSaver[str]):
    """Externalized PostgreSQL / SQLite async LangGraph Checkpointer enabling stateless workers."""

    def __init__(self, session_factory=None) -> None:
        super().__init__()
        self._session_factory = session_factory

    def _factory(self):
        return self._session_factory or get_session_factory()

    @asynccontextmanager
    async def _session_scope(self, config: RunnableConfig | None) -> AsyncIterator[tuple[AsyncSession, bool]]:
        """Yield (db_session, should_commit).

        On PostgreSQL (MVCC), always opens an independent session and commits immediately so checkpoints
        survive even if a later node rolls back. On SQLite (single-writer lock), reuses the active
        request session if present to avoid self-deadlocking the file lock.
        """
        deps = ((config or {}).get("configurable") or {}).get("deps")
        deps_db = getattr(deps, "db", None)
        if deps_db is not None:
            bind = deps_db.get_bind()
            if bind is not None and bind.dialect.name == "sqlite":
                yield deps_db, False
                return

        factory = self._factory()
        async with factory() as db:
            yield db, True

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        checkpoint_id = get_checkpoint_id(config)

        async with self._session_scope(config) as (db, _):
            if checkpoint_id:
                row = await db.scalar(
                    select(GraphCheckpoint).where(
                        GraphCheckpoint.thread_id == thread_id,
                        GraphCheckpoint.checkpoint_ns == checkpoint_ns,
                        GraphCheckpoint.checkpoint_id == checkpoint_id,
                    )
                )
            else:
                row = await db.scalar(
                    select(GraphCheckpoint)
                    .where(
                        GraphCheckpoint.thread_id == thread_id,
                        GraphCheckpoint.checkpoint_ns == checkpoint_ns,
                    )
                    .order_by(GraphCheckpoint.checkpoint_id.desc())
                    .limit(1)
                )
            if row is None:
                return None

            write_rows = list(
                (
                    await db.scalars(
                        select(GraphCheckpointWrite)
                        .where(
                            GraphCheckpointWrite.thread_id == thread_id,
                            GraphCheckpointWrite.checkpoint_ns == checkpoint_ns,
                            GraphCheckpointWrite.checkpoint_id == row.checkpoint_id,
                        )
                        .order_by(
                            GraphCheckpointWrite.task_path.asc(),
                            GraphCheckpointWrite.task_id.asc(),
                            GraphCheckpointWrite.idx.asc(),
                        )
                    )
                ).all()
            )

        checkpoint: Checkpoint = self.serde.loads_typed((row.checkpoint_type, row.checkpoint_blob))
        metadata: CheckpointMetadata = self.serde.loads_typed((row.metadata_type, row.metadata_blob))
        pending_writes = [
            (w.task_id, w.channel, self.serde.loads_typed((w.value_type, w.value_blob)))
            for w in write_rows
        ]
        parent_cfg = (
            {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": row.parent_checkpoint_id,
                }
            }
            if row.parent_checkpoint_id
            else None
        )
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": row.checkpoint_id,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_cfg,
            pending_writes=pending_writes,
        )

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        stmt = select(GraphCheckpoint).order_by(GraphCheckpoint.checkpoint_id.desc())
        if config:
            configurable = config.get("configurable") or {}
            if "thread_id" in configurable:
                stmt = stmt.where(GraphCheckpoint.thread_id == str(configurable["thread_id"]))
            if "checkpoint_ns" in configurable:
                stmt = stmt.where(GraphCheckpoint.checkpoint_ns == str(configurable["checkpoint_ns"]))
            if cid := get_checkpoint_id(config):
                stmt = stmt.where(GraphCheckpoint.checkpoint_id == cid)
        if before and (before_id := get_checkpoint_id(before)):
            stmt = stmt.where(GraphCheckpoint.checkpoint_id < before_id)

        async with self._session_scope(config) as (db, _):
            rows = list((await db.scalars(stmt)).all())

        emitted = 0
        for row in rows:
            metadata = self.serde.loads_typed((row.metadata_type, row.metadata_blob))
            if filter and not all(metadata.get(k) == v for k, v in filter.items()):
                continue
            checkpoint = self.serde.loads_typed((row.checkpoint_type, row.checkpoint_blob))
            parent_cfg = (
                {
                    "configurable": {
                        "thread_id": row.thread_id,
                        "checkpoint_ns": row.checkpoint_ns,
                        "checkpoint_id": row.parent_checkpoint_id,
                    }
                }
                if row.parent_checkpoint_id
                else None
            )
            yield CheckpointTuple(
                config={
                    "configurable": {
                        "thread_id": row.thread_id,
                        "checkpoint_ns": row.checkpoint_ns,
                        "checkpoint_id": row.checkpoint_id,
                    }
                },
                checkpoint=checkpoint,
                metadata=metadata,
                parent_config=parent_cfg,
                pending_writes=[],
            )
            emitted += 1
            if limit is not None and emitted >= limit:
                break

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        del new_versions  # Full channel_values are stored in the serialized checkpoint snapshot
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        parent_checkpoint_id = configurable.get("checkpoint_id")
        checkpoint_id = str(checkpoint["id"])

        cp_type, cp_blob = self.serde.dumps_typed(checkpoint)
        md_type, md_blob = self.serde.dumps_typed(metadata)

        async with self._session_scope(config) as (db, should_commit):
            stmt = dialect_insert(db, GraphCheckpoint).values(
                thread_id=thread_id,
                checkpoint_ns=checkpoint_ns,
                checkpoint_id=checkpoint_id,
                parent_checkpoint_id=str(parent_checkpoint_id) if parent_checkpoint_id else None,
                checkpoint_type=cp_type,
                checkpoint_blob=cp_blob,
                metadata_type=md_type,
                metadata_blob=md_blob,
                created_at=utc_now(),
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["thread_id", "checkpoint_ns", "checkpoint_id"],
                set_={
                    "parent_checkpoint_id": stmt.excluded.parent_checkpoint_id,
                    "checkpoint_type": stmt.excluded.checkpoint_type,
                    "checkpoint_blob": stmt.excluded.checkpoint_blob,
                    "metadata_type": stmt.excluded.metadata_type,
                    "metadata_blob": stmt.excluded.metadata_blob,
                },
            )
            await db.execute(stmt)
            if should_commit:
                await db.commit()
            else:
                await db.flush()

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        checkpoint_id = str(configurable["checkpoint_id"])

        async with self._session_scope(config) as (db, should_commit):
            for idx, (channel, value) in enumerate(writes):
                mapped_idx = WRITES_IDX_MAP.get(channel, idx)
                val_type, val_blob = self.serde.dumps_typed(value)
                stmt = dialect_insert(db, GraphCheckpointWrite).values(
                    thread_id=thread_id,
                    checkpoint_ns=checkpoint_ns,
                    checkpoint_id=checkpoint_id,
                    task_id=task_id,
                    idx=mapped_idx,
                    channel=channel,
                    value_type=val_type,
                    value_blob=val_blob,
                    task_path=task_path,
                )
                if mapped_idx >= 0:
                    stmt = stmt.on_conflict_do_nothing(
                        index_elements=["thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx"]
                    )
                else:
                    stmt = stmt.on_conflict_do_update(
                        index_elements=["thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx"],
                        set_={
                            "channel": stmt.excluded.channel,
                            "value_type": stmt.excluded.value_type,
                            "value_blob": stmt.excluded.value_blob,
                            "task_path": stmt.excluded.task_path,
                        },
                    )
                await db.execute(stmt)
            if should_commit:
                await db.commit()
            else:
                await db.flush()

    async def adelete_thread(self, thread_id: str) -> None:
        factory = self._factory()
        async with factory() as db:
            await db.execute(
                delete(GraphCheckpointWrite).where(GraphCheckpointWrite.thread_id == thread_id)
            )
            await db.execute(
                delete(GraphCheckpoint).where(GraphCheckpoint.thread_id == thread_id)
            )
            await db.commit()

    def get_next_version(self, current: str | None, channel: None) -> str:
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(str(current).split(".")[0])
        return f"{current_v + 1:032}.{random.random():016}"


class RedisCheckpointSaver(BaseCheckpointSaver[str]):
    """Externalized Redis LangGraph Checkpointer with per-thread TTL auto-expiration."""

    def __init__(self, redis_client: Any, *, ttl_seconds: int = 604800, prefix: str = "pa:ckpt") -> None:
        super().__init__()
        self._redis = redis_client
        self._ttl = max(60, int(ttl_seconds))
        self._prefix = prefix

    def _entries_key(self, thread_id: str, checkpoint_ns: str) -> str:
        return f"{self._prefix}:{thread_id}:{checkpoint_ns}:entries"

    def _writes_key(self, thread_id: str, checkpoint_ns: str, checkpoint_id: str) -> str:
        return f"{self._prefix}:{thread_id}:{checkpoint_ns}:writes:{checkpoint_id}"

    def _index_key(self, thread_id: str) -> str:
        return f"{self._prefix}:idx:{thread_id}"

    @staticmethod
    def _decode_str(raw: Any) -> str:
        return raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)

    async def _load_writes(
        self, thread_id: str, checkpoint_ns: str, checkpoint_id: str
    ) -> list[tuple[str, str, Any]]:
        raw_map = await self._redis.hgetall(self._writes_key(thread_id, checkpoint_ns, checkpoint_id))
        if not raw_map:
            return []
        parsed: list[tuple[str, str, int, str, Any]] = []
        for raw_val in raw_map.values():
            obj = json.loads(self._decode_str(raw_val))
            val = self.serde.loads_typed((obj["t"], base64.b64decode(obj["b"])))
            parsed.append((obj.get("path", ""), obj["task_id"], int(obj["idx"]), obj["channel"], val))
        parsed.sort(key=lambda item: (item[0], item[1], item[2]))
        return [(item[1], item[3], item[4]) for item in parsed]

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        entries_key = self._entries_key(thread_id, checkpoint_ns)

        checkpoint_id = get_checkpoint_id(config)
        if checkpoint_id:
            raw_entry = await self._redis.hget(entries_key, checkpoint_id)
            if raw_entry is None:
                return None
        else:
            all_entries = await self._redis.hgetall(entries_key)
            if not all_entries:
                return None
            decoded_keys = {self._decode_str(k): v for k, v in all_entries.items()}
            checkpoint_id = max(decoded_keys.keys())
            raw_entry = decoded_keys[checkpoint_id]

        record = json.loads(self._decode_str(raw_entry))
        checkpoint: Checkpoint = self.serde.loads_typed(
            (record["cp_t"], base64.b64decode(record["cp_b"]))
        )
        metadata: CheckpointMetadata = self.serde.loads_typed(
            (record["md_t"], base64.b64decode(record["md_b"]))
        )
        pending_writes = await self._load_writes(thread_id, checkpoint_ns, checkpoint_id)
        parent_id = record.get("parent_id")
        parent_cfg = (
            {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": parent_id,
                }
            }
            if parent_id
            else None
        )
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": checkpoint_id,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_cfg,
            pending_writes=pending_writes,
        )

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        if not config or "thread_id" not in (config.get("configurable") or {}):
            return
        configurable = config["configurable"]
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        target_cid = get_checkpoint_id(config)
        before_cid = get_checkpoint_id(before) if before else None

        all_entries = await self._redis.hgetall(self._entries_key(thread_id, checkpoint_ns))
        decoded = {self._decode_str(k): v for k, v in (all_entries or {}).items()}
        emitted = 0
        for cid in sorted(decoded.keys(), reverse=True):
            if target_cid and cid != target_cid:
                continue
            if before_cid and cid >= before_cid:
                continue
            record = json.loads(self._decode_str(decoded[cid]))
            metadata = self.serde.loads_typed((record["md_t"], base64.b64decode(record["md_b"])))
            if filter and not all(metadata.get(k) == v for k, v in filter.items()):
                continue
            checkpoint = self.serde.loads_typed((record["cp_t"], base64.b64decode(record["cp_b"])))
            parent_id = record.get("parent_id")
            yield CheckpointTuple(
                config={
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": cid,
                    }
                },
                checkpoint=checkpoint,
                metadata=metadata,
                parent_config=(
                    {
                        "configurable": {
                            "thread_id": thread_id,
                            "checkpoint_ns": checkpoint_ns,
                            "checkpoint_id": parent_id,
                        }
                    }
                    if parent_id
                    else None
                ),
                pending_writes=[],
            )
            emitted += 1
            if limit is not None and emitted >= limit:
                break

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        del new_versions
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        parent_id = configurable.get("checkpoint_id")
        checkpoint_id = str(checkpoint["id"])

        cp_t, cp_b = self.serde.dumps_typed(checkpoint)
        md_t, md_b = self.serde.dumps_typed(metadata)
        payload = json.dumps(
            {
                "cp_t": cp_t,
                "cp_b": base64.b64encode(cp_b).decode("ascii"),
                "md_t": md_t,
                "md_b": base64.b64encode(md_b).decode("ascii"),
                "parent_id": str(parent_id) if parent_id else None,
            },
            separators=(",", ":"),
        )
        entries_key = self._entries_key(thread_id, checkpoint_ns)
        idx_key = self._index_key(thread_id)
        await self._redis.hset(entries_key, checkpoint_id, payload)
        await self._redis.expire(entries_key, self._ttl)
        await self._redis.sadd(idx_key, entries_key)
        await self._redis.expire(idx_key, self._ttl)
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        checkpoint_id = str(configurable["checkpoint_id"])
        writes_key = self._writes_key(thread_id, checkpoint_ns, checkpoint_id)
        idx_key = self._index_key(thread_id)

        for idx, (channel, value) in enumerate(writes):
            mapped_idx = WRITES_IDX_MAP.get(channel, idx)
            field = f"{task_id}:{mapped_idx}"
            val_t, val_b = self.serde.dumps_typed(value)
            encoded = json.dumps(
                {
                    "task_id": task_id,
                    "idx": mapped_idx,
                    "channel": channel,
                    "path": task_path,
                    "t": val_t,
                    "b": base64.b64encode(val_b).decode("ascii"),
                },
                separators=(",", ":"),
            )
            if mapped_idx >= 0:
                await self._redis.hsetnx(writes_key, field, encoded)
            else:
                await self._redis.hset(writes_key, field, encoded)

        await self._redis.expire(writes_key, self._ttl)
        await self._redis.sadd(idx_key, writes_key)
        await self._redis.expire(idx_key, self._ttl)

    async def adelete_thread(self, thread_id: str) -> None:
        idx_key = self._index_key(thread_id)
        members = await self._redis.smembers(idx_key)
        keys = [self._decode_str(k) for k in (members or set())] + [idx_key]
        if keys:
            await self._redis.delete(*keys)

    def get_next_version(self, current: str | None, channel: None) -> str:
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(str(current).split(".")[0])
        return f"{current_v + 1:032}.{random.random():016}"


def build_checkpointer(
    settings: Settings,
    *,
    redis_client: Any = None,
) -> tuple[BaseCheckpointSaver, str]:
    """Select the optimal LangGraph checkpointer with graceful dev fallback.

    Returns (checkpointer, active_backend_label).
    """
    choice = settings.checkpointer_backend
    is_pg = settings.database_url.startswith("postgresql")

    if choice == "memory":
        return BoundedMemorySaver(max_threads=settings.checkpointer_memory_max_threads), "memory"

    if choice == "redis":
        if redis_client is not None:
            return (
                RedisCheckpointSaver(
                    redis_client, ttl_seconds=settings.checkpointer_redis_ttl_seconds
                ),
                "redis",
            )
        logger.warning(
            "CHECKPOINTER_BACKEND=redis requested but Redis is unavailable; falling back to %s",
            "postgres" if is_pg else "memory",
        )
        if is_pg:
            return SQLAlchemyCheckpointSaver(), "postgres"
        return BoundedMemorySaver(max_threads=settings.checkpointer_memory_max_threads), "memory"

    if choice == "postgres":
        return SQLAlchemyCheckpointSaver(), "postgres" if is_pg else "sqlite_db"

    # auto mode: PostgreSQL -> Redis -> BoundedMemorySaver
    if is_pg:
        return SQLAlchemyCheckpointSaver(), "postgres"
    if redis_client is not None:
        return (
            RedisCheckpointSaver(
                redis_client, ttl_seconds=settings.checkpointer_redis_ttl_seconds
            ),
            "redis",
        )
    return BoundedMemorySaver(max_threads=settings.checkpointer_memory_max_threads), "memory"
