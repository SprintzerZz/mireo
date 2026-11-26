from __future__ import annotations

import logging
from collections.abc import Sequence

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.idempotency import dialect_insert
from app.db.models import EntityWiki, TripItinerary, UserWikiMeta, utc_now
from app.memory.embeddings import EmbeddingService, format_pgvector_literal
from app.memory.importance import (
    can_overwrite_field,
    infer_base_importance,
    record_field_authority,
)
from app.utils.ids import next_id

logger = logging.getLogger(__name__)


async def bump_user_wiki_revision(db: AsyncSession, user_id: int) -> int:
    """Atomically increment per-user monotonic revision in pa_user_wiki_meta for O(1) index checks."""
    now = utc_now()
    ins = dialect_insert(db, UserWikiMeta).values(
        user_id=user_id,
        revision=1,
        updated_at=now,
    )
    stmt = ins.on_conflict_do_update(
        index_elements=["user_id"],
        set_={
            "revision": UserWikiMeta.revision + 1,
            "updated_at": now,
        },
    )
    await db.execute(stmt)
    rev = await db.scalar(select(UserWikiMeta.revision).where(UserWikiMeta.user_id == user_id))
    return int(rev or 1)


async def sync_pgvector_embedding(
    db: AsyncSession, page_id: int, vec: Sequence[float] | None
) -> bool:
    """Dual-write native pgvector `embedding` column when running on PostgreSQL with pgvector."""
    if not vec:
        return False
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return False
    literal = format_pgvector_literal(vec)
    try:
        async with db.begin_nested():
            await db.execute(
                text(
                    "UPDATE pa_entity_wiki "
                    "SET embedding = CAST(:vec AS vector) "
                    "WHERE id = :pid"
                ),
                {"vec": literal, "pid": page_id},
            )
        return True
    except Exception as exc:
        logger.debug("pgvector dual-write skipped for page %s: %s", page_id, exc)
        return False


async def get_entity_page(
    db: AsyncSession,
    *,
    user_id: int,
    entity_type: str,
    entity_key: str,
) -> EntityWiki | None:
    return await db.scalar(
        select(EntityWiki).where(
            EntityWiki.user_id == user_id,
            EntityWiki.entity_type == entity_type,
            EntityWiki.entity_key == entity_key,
        )
    )


async def list_user_wiki(
    db: AsyncSession, user_id: int, entity_type: str | None = None
) -> list[EntityWiki]:
    stmt = select(EntityWiki).where(EntityWiki.user_id == user_id)
    if entity_type:
        stmt = stmt.where(EntityWiki.entity_type == entity_type)
    stmt = stmt.order_by(EntityWiki.updated_at.desc())
    result = await db.scalars(stmt)
    return list(result.all())


async def get_compact_wiki_index(db: AsyncSession, user_id: int, limit: int = 10) -> list[dict]:
    """Return slim entity summaries so Supervisor prompts stay compact and cross-agent aware."""
    pages = await list_user_wiki(db, user_id)
    return [
        {
            "entity_type": p.entity_type,
            "entity_key": p.entity_key,
            "title": p.title,
            "summary": p.summary_md[:240],
            "facts": p.facts_json,
            "version": p.version,
        }
        for p in pages[:limit]
    ]


async def upsert_entity_page(
    db: AsyncSession,
    *,
    user_id: int,
    entity_type: str,
    entity_key: str,
    title: str,
    summary_md: str,
    facts_json: dict | None = None,
    source_tag: str = "agent",
    embedder: EmbeddingService | None = None,
    importance: float | None = None,
) -> EntityWiki:
    """Concurrency-safe upsert using ON CONFLICT DO NOTHING insert + version CAS optimistic locking.

    Eliminates duplicate-key IntegrityError on concurrent first-writes and Lost Update on concurrent
    updates, bumps O(1) UserWikiMeta revision, and incrementally patches the in-memory retrieval index.
    """
    emb = (
        await embedder.embed_text(f"{title}\n{summary_md}")
        if embedder is not None and embedder.enabled
        else None
    )
    base_imp = (
        float(importance)
        if importance is not None
        else infer_base_importance(entity_type, source_tag)
    )

    from app.memory.retrieval import patch_wiki_cache_page

    for _attempt in range(4):
        existing = await get_entity_page(
            db, user_id=user_id, entity_type=entity_type, entity_key=entity_key
        )
        now = utc_now()

        if existing is None:
            init_facts = dict(facts_json or {})
            for k in list(init_facts.keys()):
                if not str(k).startswith("_"):
                    record_field_authority(init_facts, str(k), source_tag)

            new_id = next_id()
            ins_stmt = (
                dialect_insert(db, EntityWiki)
                .values(
                    id=new_id,
                    user_id=user_id,
                    entity_type=entity_type,
                    entity_key=entity_key,
                    title=title,
                    summary_md=summary_md,
                    facts_json=init_facts,
                    embedding_json=emb,
                    version=1,
                    source_tags=[source_tag],
                    importance=base_imp,
                    access_count=0,
                    last_accessed_at=None,
                    updated_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=["user_id", "entity_type", "entity_key"]
                )
            )
            res = await db.execute(ins_stmt)
            if (res.rowcount or 0) == 1:
                page = await db.get(EntityWiki, new_id)
                assert page is not None
                await sync_pgvector_embedding(db, page.id, emb)
                new_rev = await bump_user_wiki_revision(db, user_id)
                patch_wiki_cache_page(db, user_id, page, new_rev)
                return page
            # Another concurrent transaction inserted first; reload and merge on next iteration
            continue

        expected_ver = int(existing.version or 1)
        merged_facts = dict(existing.facts_json or {})
        if facts_json:
            for k, v in facts_json.items():
                ks = str(k)
                if ks.startswith("_"):
                    merged_facts[ks] = v
                    continue
                allowed, _, _ = can_overwrite_field(merged_facts, ks, source_tag)
                if allowed or ks not in merged_facts:
                    merged_facts[ks] = v
                    record_field_authority(merged_facts, ks, source_tag)

        tags = list(existing.source_tags or [])
        if source_tag not in tags:
            tags.append(source_tag)

        new_imp = max(float(existing.importance or 0.7), base_imp)
        upd_values: dict = {
            "title": title,
            "summary_md": summary_md,
            "facts_json": merged_facts,
            "source_tags": tags,
            "importance": new_imp,
            "version": expected_ver + 1,
            "updated_at": now,
        }
        if emb is not None:
            upd_values["embedding_json"] = emb

        upd_stmt = (
            update(EntityWiki)
            .where(
                EntityWiki.id == existing.id,
                EntityWiki.user_id == user_id,
                EntityWiki.version == expected_ver,
            )
            .values(**upd_values)
        )
        upd_res = await db.execute(upd_stmt)
        if (upd_res.rowcount or 0) == 1:
            await db.refresh(existing)
            await sync_pgvector_embedding(db, existing.id, emb)
            new_rev = await bump_user_wiki_revision(db, user_id)
            patch_wiki_cache_page(db, user_id, existing, new_rev)
            return existing

        # CAS mismatch (concurrent writer bumped version) -> expire & retry merge cleanly
        db.expire(existing)

    # Final reload fallback after extreme contention
    page = await get_entity_page(
        db, user_id=user_id, entity_type=entity_type, entity_key=entity_key
    )
    assert page is not None
    return page


async def consolidate_trip_into_wiki(
    db: AsyncSession,
    user_id: int,
    trip: TripItinerary,
    embedder: EmbeddingService | None = None,
) -> EntityWiki:
    """Mirror newly parsed 12306 trip into shared travel Entity Wiki for all sub-agents."""
    depart_str = trip.depart_time.strftime("%Y-%m-%d %H:%M")
    summary = (
        f"- 最近行程：{depart_str} {trip.train_no}（{trip.depart_station} → {trip.arrive_station}）\n"
        f"- 席位：{trip.seat_info or '待补充'}；检票口：{trip.ticket_gate or '待补充'}\n"
    )
    return await upsert_entity_page(
        db,
        user_id=user_id,
        entity_type="travel_profile",
        entity_key=f"trip:{trip.train_no}:{trip.depart_time.strftime('%Y%m%d')}",
        title=f"12306 行程 · {trip.train_no} ({trip.depart_station}→{trip.arrive_station})",
        summary_md=summary,
        facts_json={
            "trip_id": str(trip.id),
            "train_no": trip.train_no,
            "depart_station": trip.depart_station,
            "arrive_station": trip.arrive_station,
            "depart_time": trip.depart_time.isoformat(),
            "ticket_gate": trip.ticket_gate,
            "seat_info": trip.seat_info,
        },
        source_tag="secretary_agent",
        embedder=embedder,
    )
