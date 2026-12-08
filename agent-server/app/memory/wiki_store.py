from __future__ import annotations

import logging
import re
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

_WIKILINK_RE = re.compile(r"\[\[([a-zA-Z0-9_\u4e00-\u9fff:.\-/]{2,160})\]\]")


def make_wiki_ref(entity_type: str, entity_key: str) -> str:
    return f"{entity_type.strip()}:{entity_key.strip()}"


def parse_wiki_ref(ref: str) -> tuple[str, str] | None:
    cleaned = ref.strip()
    if ":" not in cleaned:
        return None
    etype, ekey = cleaned.split(":", 1)
    etype, ekey = etype.strip(), ekey.strip()
    if not etype or not ekey:
        return None
    return etype, ekey


def extract_wikilinks(summary_md: str) -> list[str]:
    """Extract canonical `entity_type:entity_key` refs from Obsidian-style `[[type:key]]` syntax."""
    if not summary_md:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for m in _WIKILINK_RE.finditer(summary_md):
        raw = m.group(1).strip()
        if ":" not in raw:
            continue
        parsed = parse_wiki_ref(raw)
        if parsed is None:
            continue
        canonical = make_wiki_ref(parsed[0], parsed[1])
        if canonical not in seen:
            seen.add(canonical)
            found.append(canonical)
    return found


def normalize_linked_keys(
    raw_links: Sequence[str] | None,
    *,
    self_ref: str | None = None,
) -> list[str]:
    if not raw_links:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_links:
        parsed = parse_wiki_ref(str(item))
        if parsed is None:
            continue
        canonical = make_wiki_ref(parsed[0], parsed[1])
        if self_ref and canonical == self_ref:
            continue
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
    return out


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
            "linked_keys": list(getattr(p, "linked_keys", None) or []),
            "version": p.version,
        }
        for p in pages[:limit]
    ]


def build_wiki_markdown_index(pages: Sequence[EntityWiki]) -> dict:
    """Compile Karpathy LLM-Wiki style `index.md` directory grouped by entity_type."""
    grouped: dict[str, list[EntityWiki]] = {}
    edge_pairs: set[tuple[str, str]] = set()
    for p in pages:
        grouped.setdefault(p.entity_type, []).append(p)
        src = make_wiki_ref(p.entity_type, p.entity_key)
        for tgt in getattr(p, "linked_keys", None) or []:
            parsed = parse_wiki_ref(str(tgt))
            if parsed is not None:
                a, b = sorted((src, make_wiki_ref(parsed[0], parsed[1])))
                edge_pairs.add((a, b))

    lines: list[str] = [
        "# Mireo Personal Entity Wiki Index",
        "",
        f"> 共 {len(pages)} 张实体页 · {len(edge_pairs)} 条双向关联边",
        "",
    ]
    for etype in sorted(grouped.keys()):
        lines.append(f"## {etype}")
        for p in grouped[etype]:
            ref = make_wiki_ref(p.entity_type, p.entity_key)
            first_line = (p.summary_md or "").strip().splitlines()[0][:100] if p.summary_md else ""
            links = list(getattr(p, "linked_keys", None) or [])
            link_suffix = (
                " · 关联: " + ", ".join(f"[[{lk}]]" for lk in links[:4]) if links else ""
            )
            archived_tag = " *(已归档)*" if (p.facts_json or {}).get("archived") else ""
            lines.append(f"- [[{ref}]] **{p.title}**{archived_tag} — {first_line}{link_suffix}")
        lines.append("")

    return {
        "page_count": len(pages),
        "edge_count": len(edge_pairs),
        "categories": {k: len(v) for k, v in grouped.items()},
        "index_md": "\n".join(lines).strip(),
    }


async def _append_backlink(
    db: AsyncSession,
    *,
    user_id: int,
    target_ref: str,
    source_ref: str,
) -> bool:
    """Ensure `target_ref` includes `source_ref` in its `linked_keys` (idempotent backlink sync)."""
    parsed = parse_wiki_ref(target_ref)
    if parsed is None or target_ref == source_ref:
        return False
    target = await get_entity_page(
        db, user_id=user_id, entity_type=parsed[0], entity_key=parsed[1]
    )
    if target is None:
        return False
    cur_links = normalize_linked_keys(
        getattr(target, "linked_keys", None) or [],
        self_ref=target_ref,
    )
    if source_ref in cur_links:
        return False
    next_links = [*cur_links, source_ref]
    now = utc_now()
    res = await db.execute(
        update(EntityWiki)
        .where(
            EntityWiki.id == target.id,
            EntityWiki.user_id == user_id,
            EntityWiki.version == target.version,
        )
        .values(
            linked_keys=next_links,
            version=int(target.version or 1) + 1,
            updated_at=now,
        )
    )
    if (res.rowcount or 0) == 1:
        await db.refresh(target)
        new_rev = await bump_user_wiki_revision(db, user_id)
        from app.memory.retrieval import patch_wiki_cache_page

        patch_wiki_cache_page(db, user_id, target, new_rev)
        return True
    return False


async def link_wiki_pages(
    db: AsyncSession,
    *,
    user_id: int,
    source_ref: str,
    target_ref: str,
    bidirectional: bool = True,
) -> dict:
    """Explicitly connect two existing EntityWiki pages via normalized `linked_keys`."""
    src_parsed = parse_wiki_ref(source_ref)
    tgt_parsed = parse_wiki_ref(target_ref)
    if src_parsed is None or tgt_parsed is None:
        raise ValueError("source_ref and target_ref must follow 'entity_type:entity_key'")
    src_canon = make_wiki_ref(*src_parsed)
    tgt_canon = make_wiki_ref(*tgt_parsed)
    if src_canon == tgt_canon:
        raise ValueError("Cannot link a Wiki page to itself")

    src_page = await get_entity_page(
        db, user_id=user_id, entity_type=src_parsed[0], entity_key=src_parsed[1]
    )
    tgt_page = await get_entity_page(
        db, user_id=user_id, entity_type=tgt_parsed[0], entity_key=tgt_parsed[1]
    )
    if src_page is None or tgt_page is None:
        raise LookupError("Both source and target Wiki pages must exist")

    forward_added = await _append_backlink(
        db, user_id=user_id, target_ref=src_canon, source_ref=tgt_canon
    )
    reverse_added = False
    if bidirectional:
        reverse_added = await _append_backlink(
            db, user_id=user_id, target_ref=tgt_canon, source_ref=src_canon
        )
    return {
        "source_ref": src_canon,
        "target_ref": tgt_canon,
        "bidirectional": bidirectional,
        "forward_added": forward_added,
        "reverse_added": reverse_added,
    }


async def upsert_entity_page(
    db: AsyncSession,
    *,
    user_id: int,
    entity_type: str,
    entity_key: str,
    title: str,
    summary_md: str,
    facts_json: dict | None = None,
    linked_keys: Sequence[str] | None = None,
    sync_backlinks: bool = True,
    source_tag: str = "agent",
    embedder: EmbeddingService | None = None,
    importance: float | None = None,
) -> EntityWiki:
    """Concurrency-safe upsert using ON CONFLICT DO NOTHING insert + version CAS optimistic locking.

    Supports Obsidian-style `[[entity_type:entity_key]]` extraction, explicit `linked_keys`,
    automatic bidirectional backlink propagation, O(1) UserWikiMeta revision bump, and
    incremental in-memory retrieval cache patching.
    """
    self_ref = make_wiki_ref(entity_type, entity_key)
    inline_links = extract_wikilinks(summary_md)
    incoming_links = normalize_linked_keys(
        [*(linked_keys or ()), *inline_links],
        self_ref=self_ref,
    )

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

    saved_page: EntityWiki | None = None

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
                    linked_keys=incoming_links,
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
                saved_page = page
                break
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

        if linked_keys is not None:
            merged_links = normalize_linked_keys(
                [*linked_keys, *inline_links],
                self_ref=self_ref,
            )
        else:
            merged_links = normalize_linked_keys(
                [*(getattr(existing, "linked_keys", None) or []), *inline_links],
                self_ref=self_ref,
            )

        new_imp = max(float(existing.importance or 0.7), base_imp)
        upd_values: dict = {
            "title": title,
            "summary_md": summary_md,
            "facts_json": merged_facts,
            "source_tags": tags,
            "linked_keys": merged_links,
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
            saved_page = existing
            break

        # CAS mismatch (concurrent writer bumped version) -> expire & retry merge cleanly
        db.expire(existing)

    if saved_page is None:
        saved_page = await get_entity_page(
            db, user_id=user_id, entity_type=entity_type, entity_key=entity_key
        )
        assert saved_page is not None

    if sync_backlinks:
        for tgt_ref in getattr(saved_page, "linked_keys", None) or []:
            await _append_backlink(
                db, user_id=user_id, target_ref=str(tgt_ref), source_ref=self_ref
            )

    return saved_page


async def consolidate_trip_into_wiki(
    db: AsyncSession,
    user_id: int,
    trip: TripItinerary,
    embedder: EmbeddingService | None = None,
) -> EntityWiki:
    """Mirror newly parsed 12306 trip into shared travel Entity Wiki linked with user profile."""
    depart_str = trip.depart_time.strftime("%Y-%m-%d %H:%M")
    summary = (
        f"- 最近行程：{depart_str} {trip.train_no}（{trip.depart_station} → {trip.arrive_station}）\n"
        f"- 席位：{trip.seat_info or '待补充'}；检票口：{trip.ticket_gate or '待补充'}\n"
        f"- 关联档案：[[user_profile:default]]\n"
    )
    linked = ["user_profile:default"]
    if trip.linked_entity and ":" in trip.linked_entity:
        linked.append(trip.linked_entity)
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
        linked_keys=linked,
        source_tag="secretary_agent",
        embedder=embedder,
    )
