from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EntityWiki, Message
from app.memory.embeddings import EmbeddingService
from app.memory.wiki_store import get_entity_page, upsert_entity_page

_FOLLOWUP_MARKERS = (
    "那明天", "那后天", "那大后天", "那下周", "那周", "改到", "换成",
    "那边", "那里", "当地", "顺便", "再查", "还有吗", "再看看",
)


async def load_recent_conversation_messages(
    db: AsyncSession,
    *,
    user_id: int,
    conversation_id: int,
    limit: int = 12,
    exclude_message_id: int | None = None,
) -> list[dict[str, Any]]:
    """Load chronological sliding window of recent messages for multi-turn continuity."""
    stmt = select(Message).where(
        Message.conversation_id == conversation_id,
        Message.user_id == user_id,
    )
    if exclude_message_id is not None:
        stmt = stmt.where(Message.id != exclude_message_id)
    stmt = stmt.order_by(Message.id.desc()).limit(limit)
    rows = list((await db.scalars(stmt)).all())
    rows.reverse()

    return [
        {
            "message_id": str(m.id),
            "role": m.role,
            "agent_id": m.agent_id,
            "content": m.content,
            "cards": m.cards_json or [],
        }
        for m in rows
    ]


def infer_followup_context(
    current_message: str, recent_messages: list[dict[str, Any]]
) -> dict[str, Any]:
    """Extract carry-over entities (route, city, last agent) from recent turns for ellipsis follow-ups."""
    ctx: dict[str, Any] = {}
    if not recent_messages:
        return ctx

    for msg in reversed(recent_messages):
        if not ctx.get("last_agent_id") and msg.get("role") == "assistant" and msg.get("agent_id"):
            ctx["last_agent_id"] = msg["agent_id"]

        for card in reversed(msg.get("cards") or []):
            if not isinstance(card, dict):
                continue
            ctype = card.get("card_type")
            data = card.get("data") or {}
            if ctype == "train_plan_card" and not ctx.get("last_destination"):
                if data.get("origin"):
                    ctx["last_origin"] = str(data["origin"])
                if data.get("destination"):
                    ctx["last_destination"] = str(data["destination"])
                if data.get("date"):
                    ctx["last_date"] = str(data["date"])
                ctx["last_secretary_tool"] = "train"
            elif ctype == "weather_brief_card" and not ctx.get("last_weather_city"):
                if data.get("city"):
                    ctx["last_weather_city"] = str(data["city"])
                if not ctx.get("last_secretary_tool"):
                    ctx["last_secretary_tool"] = "weather"
            elif ctype == "reminder_card" and not ctx.get("last_destination"):
                if data.get("depart_station"):
                    ctx["last_origin"] = str(data["depart_station"])
                if data.get("arrive_station"):
                    ctx["last_destination"] = str(data["arrive_station"])

    text = current_message.strip()
    is_followup = (len(text) <= 18 and any(m in text for m in _FOLLOWUP_MARKERS)) or any(
        m in text for m in ("那边", "那里", "当地", "那后天呢", "那明天呢", "改到")
    )
    ctx["is_followup"] = is_followup
    return ctx


async def compact_conversation_if_needed(
    db: AsyncSession,
    *,
    user_id: int,
    conversation_id: int,
    threshold: int = 20,
    keep_recent: int = 10,
    compact_step: int = 8,
    embedder: EmbeddingService | None = None,
) -> EntityWiki | None:
    """Rolling incremental conversation compaction with watermark guard.

    Fixes two P0 issues:
      1. Watermark guard (`compact_step`): skips redundant re-compaction & Wiki cache invalidation
         unless at least `compact_step` new older messages have aged out since the last compaction.
      2. Rolling retention: preserves early anchor highlights alongside newly compacted delta lines
         so turn-1..N facts are not silently truncated away.
    """
    total = await db.scalar(
        select(func.count(Message.id)).where(
            Message.conversation_id == conversation_id,
            Message.user_id == user_id,
        )
    )
    if not total or total < threshold:
        return None

    target_older_count = max(1, int(total) - keep_recent)
    entity_key = f"conv:{conversation_id}"
    existing = await get_entity_page(
        db,
        user_id=user_id,
        entity_type="session_summary",
        entity_key=entity_key,
    )

    prev_compacted = 0
    prev_last_id = 0
    prev_bullets: list[str] = []
    if existing is not None:
        facts = existing.facts_json or {}
        prev_compacted = int(facts.get("compacted_message_count") or 0)
        try:
            prev_last_id = int(facts.get("last_compacted_message_id") or 0)
        except (TypeError, ValueError):
            prev_last_id = 0
        # Watermark step-size guard: prevent per-turn thrashing once total >= threshold
        if (target_older_count - prev_compacted) < max(1, compact_step):
            return None
        prev_bullets = [
            ln.strip()
            for ln in (existing.summary_md or "").splitlines()
            if ln.strip().startswith("- ")
        ]

    delta_limit = max(1, target_older_count - prev_compacted)
    stmt = select(Message).where(
        Message.conversation_id == conversation_id,
        Message.user_id == user_id,
    )
    if prev_last_id > 0:
        stmt = stmt.where(Message.id > prev_last_id)
    stmt = stmt.order_by(Message.id.asc()).limit(delta_limit)
    delta_msgs = list((await db.scalars(stmt)).all())
    if not delta_msgs:
        return None

    new_bullets: list[str] = []
    for m in delta_msgs:
        prefix = "用户" if m.role == "user" else "助手"
        snippet = m.content.replace("\n", " ").strip()[:80]
        if snippet:
            line = f"- {prefix}：{snippet}"
            if line not in new_bullets:
                new_bullets.append(line)

    # Preserve early anchor bullets (first 4) + latest rolling highlights (last 10), deduplicated
    merged_bullets: list[str] = []
    seen: set[str] = set()
    early_anchors = prev_bullets[:4] if prev_bullets else new_bullets[:4]
    recent_tail = (prev_bullets[4:] + new_bullets)[-10:]
    for line in early_anchors + recent_tail:
        if line not in seen:
            seen.add(line)
            merged_bullets.append(line)

    new_total_compacted = prev_compacted + len(delta_msgs)
    summary_md = (
        f"历史对话滚动压缩（已覆盖最早 {new_total_compacted} 条消息，保留最近 {keep_recent} 条滑窗）：\n"
        + "\n".join(merged_bullets[:14])
    )
    return await upsert_entity_page(
        db,
        user_id=user_id,
        entity_type="session_summary",
        entity_key=entity_key,
        title=f"历史会话摘要 #{conversation_id}",
        summary_md=summary_md,
        facts_json={
            "conversation_id": str(conversation_id),
            "compacted_message_count": new_total_compacted,
            "last_compacted_message_id": str(delta_msgs[-1].id),
        },
        source_tag="compactor",
        embedder=embedder,
    )
