from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import Message, ProactiveFeedback, ProactiveReminder, User, utc_now
from app.memory.conversation_memory import compact_conversation_if_needed
from app.memory.embeddings import EmbeddingService
from app.memory.extractor import (
    apply_extracted_facts,
    extract_implicit_facts_llm,
    extract_implicit_facts_rules,
)
from app.memory.wiki_lint import run_wiki_lint
from app.proactive.scheduler import ensure_user_policy, record_feedback_and_refine_policy

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ConsolidationReport:
    user_id: int
    messages_scanned: int = 0
    wiki_pages_updated: int = 0
    conflicts_resolved: list[dict[str, Any]] = field(default_factory=list)
    conversations_compacted: int = 0
    feedback_processed: int = 0
    lint_report: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": str(self.user_id),
            "messages_scanned": self.messages_scanned,
            "wiki_pages_updated": self.wiki_pages_updated,
            "conflicts_resolved": self.conflicts_resolved,
            "conversations_compacted": self.conversations_compacted,
            "feedback_processed": self.feedback_processed,
            "lint_report": self.lint_report,
        }


async def consolidate_user_memory(
    db: AsyncSession,
    *,
    user_id: int,
    settings: Settings,
    embedder: EmbeddingService | None = None,
    force_rescan: bool = False,
) -> ConsolidationReport:
    """Linger-style nightly (or manual) memory consolidation for a single user."""
    report = ConsolidationReport(user_id=user_id)
    policy = await ensure_user_policy(db, user_id)

    cursor_id = None if force_rescan else policy.last_consolidated_msg_id
    touched_convs: set[int] = set()
    updated_page_ids: set[int] = set()
    max_per_run = 2000
    batch_size = 200

    # Paginated cursor sweep (eliminates 200-message daily backlog truncation)
    while report.messages_scanned < max_per_run:
        stmt = select(Message).where(Message.user_id == user_id, Message.role == "user")
        if cursor_id is not None:
            stmt = stmt.where(Message.id > cursor_id)
        stmt = stmt.order_by(Message.id.asc()).limit(batch_size)
        msgs = list((await db.scalars(stmt)).all())
        if not msgs:
            break

        report.messages_scanned += len(msgs)
        for m in msgs:
            touched_convs.add(m.conversation_id)
            updates = extract_implicit_facts_rules(m.content)
            if settings.llm_enabled:
                llm_updates = await extract_implicit_facts_llm(m.content, settings)
                updates.extend(llm_updates)
            if updates:
                pages, conflicts = await apply_extracted_facts(
                    db, user_id=user_id, updates=updates, embedder=embedder
                )
                updated_page_ids.update(p.id for p in pages)
                report.conflicts_resolved.extend(conflicts)

        cursor_id = msgs[-1].id
        policy.last_consolidated_msg_id = cursor_id
        if len(msgs) < batch_size:
            break

    # Compact any touched long conversations
    for conv_id in touched_convs:
        compacted = await compact_conversation_if_needed(
            db,
            user_id=user_id,
            conversation_id=conv_id,
            threshold=settings.memory_compact_threshold,
            keep_recent=settings.memory_history_limit,
            compact_step=settings.memory_compact_step,
            embedder=embedder,
        )
        if compacted is not None:
            report.conversations_compacted += 1
            updated_page_ids.add(compacted.id)

    # Sweep any unprocessed feedback into user policy
    unprocessed_fb = list(
        (
            await db.scalars(
                select(ProactiveFeedback)
                .where(ProactiveFeedback.user_id == user_id, ProactiveFeedback.processed.is_(False))
                .order_by(ProactiveFeedback.created_at.asc())
                .limit(100)
            )
        ).all()
    )
    for fb in unprocessed_fb:
        reminder = await db.get(ProactiveReminder, fb.reminder_id)
        if reminder is not None:
            await record_feedback_and_refine_policy(
                db,
                user_id=user_id,
                reminder=reminder,
                feedback_type=fb.feedback_type,
                note=fb.note,
            )
        fb.processed = True
        report.feedback_processed += 1

    # P0: Run L4 Wiki Lint (prunes broken links, repairs backlinks, archives stale trips, merges dup notes, flags conflicts)
    lint = await run_wiki_lint(
        db,
        user_id=user_id,
        settings=settings,
        apply_fixes=True,
    )
    report.lint_report = lint.to_dict()

    report.wiki_pages_updated = len(updated_page_ids)
    policy.last_refined_at = utc_now()
    await db.flush()
    return report


async def run_nightly_consolidation_all_users(
    db: AsyncSession,
    *,
    settings: Settings,
    embedder: EmbeddingService | None = None,
) -> list[ConsolidationReport]:
    """Nightly batch consolidation across all active users (02:15 Asia/Shanghai)."""
    user_ids = list((await db.scalars(select(User.id).where(User.status == 1))).all())
    reports: list[ConsolidationReport] = []
    for uid in user_ids:
        try:
            rep = await consolidate_user_memory(
                db, user_id=uid, settings=settings, embedder=embedder
            )
            await db.commit()
            reports.append(rep)
        except Exception:
            await db.rollback()
            logger.exception("Nightly consolidation failed for user %s (rolled back)", uid)
    return reports
