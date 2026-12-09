from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import Settings, get_settings


class Base(DeclarativeBase):
    pass


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def configure_database(settings: Settings | None = None) -> AsyncEngine:
    global _engine, _session_factory
    cfg = settings or get_settings()
    engine_kwargs: dict = {"echo": False, "pool_pre_ping": True}
    if cfg.database_url.startswith("sqlite"):
        engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    elif cfg.database_url.startswith("postgresql"):
        engine_kwargs["pool_size"] = max(2, cfg.db_pool_size)
        engine_kwargs["max_overflow"] = max(0, cfg.db_max_overflow)
        engine_kwargs["pool_recycle"] = 1800
    _engine = create_async_engine(cfg.database_url, **engine_kwargs)
    if cfg.database_url.startswith("sqlite"):
        @event.listens_for(_engine.sync_engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=30000")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.execute("PRAGMA journal_mode=WAL")
            except Exception:
                pass
            finally:
                cursor.close()
    _session_factory = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return _engine


def get_engine() -> AsyncEngine:
    if _engine is None:
        return configure_database()
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    if _session_factory is None:
        configure_database()
    assert _session_factory is not None
    return _session_factory


async def init_db() -> None:
    from app.db import models  # noqa: F401

    engine = get_engine()
    if engine.dialect.name == "postgresql":
        try:
            async with engine.begin() as pg_conn:
                await pg_conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        except Exception:
            # Allow running on PostgreSQL instances where pgvector extension is not installed yet
            pass
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_ensure_incremental_columns)


def _ensure_incremental_columns(sync_conn) -> None:
    """Safely migrate new columns onto existing SQLite/PostgreSQL dev databases."""
    inspector = inspect(sync_conn)
    table_names = set(inspector.get_table_names())
    if "pa_user" in table_names:
        user_cols = {c["name"] for c in inspector.get_columns("pa_user")}
        if "role" not in user_cols:
            sync_conn.execute(
                text(
                    "ALTER TABLE pa_user "
                    "ADD COLUMN role VARCHAR(16) NOT NULL DEFAULT 'user'"
                )
            )
    if "pa_conversation" in table_names:
        cols = {c["name"] for c in inspector.get_columns("pa_conversation")}
        if "agent_key" not in cols:
            sync_conn.execute(
                text(
                    "ALTER TABLE pa_conversation "
                    "ADD COLUMN agent_key VARCHAR(48) NOT NULL DEFAULT 'supervisor'"
                )
            )
    if "pa_entity_wiki" in table_names:
        wiki_cols = {c["name"] for c in inspector.get_columns("pa_entity_wiki")}
        if "importance" not in wiki_cols:
            sync_conn.execute(
                text("ALTER TABLE pa_entity_wiki ADD COLUMN importance FLOAT NOT NULL DEFAULT 0.7")
            )
        if "access_count" not in wiki_cols:
            sync_conn.execute(
                text("ALTER TABLE pa_entity_wiki ADD COLUMN access_count INTEGER NOT NULL DEFAULT 0")
            )
        if "last_accessed_at" not in wiki_cols:
            sync_conn.execute(
                text("ALTER TABLE pa_entity_wiki ADD COLUMN last_accessed_at TIMESTAMP")
            )
        if "linked_keys" not in wiki_cols:
            sync_conn.execute(
                text("ALTER TABLE pa_entity_wiki ADD COLUMN linked_keys TEXT NOT NULL DEFAULT '[]'")
            )
        sync_conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_pa_wiki_user_ver_upd "
                "ON pa_entity_wiki (user_id, updated_at, version)"
            )
        )
    if "pa_mcp_server_config" in table_names:
        srv_cols = {c["name"] for c in inspector.get_columns("pa_mcp_server_config")}
        if "owner_user_id" not in srv_cols:
            sync_conn.execute(
                text(
                    "ALTER TABLE pa_mcp_server_config "
                    "ADD COLUMN owner_user_id BIGINT NOT NULL DEFAULT 0"
                )
            )
            sync_conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uk_pa_mcp_srv_owner_name "
                    "ON pa_mcp_server_config (owner_user_id, name)"
                )
            )
            sync_conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_pa_mcp_srv_owner_enabled "
                    "ON pa_mcp_server_config (owner_user_id, is_enabled, updated_at)"
                )
            )
    if "pa_mcp_tool_policy" in table_names:
        pol_cols = {c["name"] for c in inspector.get_columns("pa_mcp_tool_policy")}
        if "owner_user_id" not in pol_cols:
            sync_conn.execute(
                text(
                    "ALTER TABLE pa_mcp_tool_policy "
                    "ADD COLUMN owner_user_id BIGINT NOT NULL DEFAULT 0"
                )
            )
            sync_conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uk_pa_mcp_tool_owner_policy "
                    "ON pa_mcp_tool_policy (owner_user_id, server_name, tool_name)"
                )
            )
            sync_conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_pa_mcp_tool_owner_server "
                    "ON pa_mcp_tool_policy (owner_user_id, server_name, is_enabled)"
                )
            )


async def dispose_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None


async def get_db() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        yield session
