from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import WebhookEventLog, utc_now


def dialect_insert(db: AsyncSession, model):
    """Return a dialect-specific INSERT supporting ON CONFLICT DO NOTHING (PG & SQLite)."""
    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind is not None else "sqlite"
    if dialect_name == "postgresql":
        return pg_insert(model)
    return sqlite_insert(model)


async def try_claim_event(
    db: AsyncSession,
    *,
    event_id: str,
    provider: str,
    event_type: str,
    payload_hash: str,
    status: str = "PROCESSED",
) -> bool:
    """Atomically claim an idempotency key via INSERT ... ON CONFLICT DO NOTHING.

    Returns True iff this caller won the atomic insert (rowcount == 1), guaranteeing
    zero IntegrityError / HTTP 500 under concurrent duplicate webhook or notification storms.
    """
    stmt = (
        dialect_insert(db, WebhookEventLog)
        .values(
            event_id=event_id,
            provider=provider,
            event_type=event_type,
            payload_hash=payload_hash,
            status=status,
            received_at=utc_now(),
        )
        .on_conflict_do_nothing(index_elements=["event_id"])
    )
    result = await db.execute(stmt)
    return (result.rowcount or 0) == 1
