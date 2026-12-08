from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import EntityWiki, utc_now
from app.graph.llm import get_chat_model
from app.memory.retrieval import (
    patch_wiki_cache_page,
    remove_wiki_cache_page,
    tokenize_mixed,
)
from app.memory.wiki_store import (
    bump_user_wiki_revision,
    list_user_wiki,
    make_wiki_ref,
    normalize_linked_keys,
)

logger = logging.getLogger(__name__)

# Structured facts checked across different EntityWiki pages for silent divergence
_CROSS_PAGE_CONFLICT_FIELDS: tuple[str, ...] = (
    "home_city",
    "budget_max",
    "rent_type",
)

_DUPLICATE_NOTE_JACCARD_THRESHOLD = 0.80


@dataclass(slots=True)
class WikiLintIssue:
    code: str  # cross_page_conflict | broken_link | missing_backlink | stale_trip | duplicate_note | llm_contradiction
    severity: str  # LOW | MEDIUM | HIGH
    summary: str
    pages: list[str] = field(default_factory=list)
    fixed: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "summary": self.summary,
            "pages": list(self.pages),
            "fixed": self.fixed,
            "details": dict(self.details),
        }


@dataclass(slots=True)
class WikiLintReport:
    user_id: int
    pages_scanned: int = 0
    broken_links_pruned: int = 0
    backlinks_repaired: int = 0
    stale_trips_archived: int = 0
    duplicate_notes_merged: int = 0
    conflicts_detected: int = 0
    llm_checks_run: bool = False
    apply_fixes: bool = True
    issues: list[WikiLintIssue] = field(default_factory=list)

    @property
    def health_score(self) -> int:
        penalty = 0
        for issue in self.issues:
            if issue.fixed:
                continue
            if issue.severity == "HIGH":
                penalty += 20
            elif issue.severity == "MEDIUM":
                penalty += 10
            else:
                penalty += 4
        return max(0, 100 - penalty)

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": str(self.user_id),
            "pages_scanned": self.pages_scanned,
            "broken_links_pruned": self.broken_links_pruned,
            "backlinks_repaired": self.backlinks_repaired,
            "stale_trips_archived": self.stale_trips_archived,
            "duplicate_notes_merged": self.duplicate_notes_merged,
            "conflicts_detected": self.conflicts_detected,
            "llm_checks_run": self.llm_checks_run,
            "apply_fixes": self.apply_fixes,
            "health_score": self.health_score,
            "issues": [i.to_dict() for i in self.issues],
        }


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except Exception:
        return None


async def _persist_page_patch(
    db: AsyncSession,
    *,
    user_id: int,
    page: EntityWiki,
    values: dict[str, Any],
) -> bool:
    expected_ver = int(page.version or 1)
    now = utc_now()
    res = await db.execute(
        update(EntityWiki)
        .where(
            EntityWiki.id == page.id,
            EntityWiki.user_id == user_id,
            EntityWiki.version == expected_ver,
        )
        .values(
            **values,
            version=expected_ver + 1,
            updated_at=now,
        )
    )
    if (res.rowcount or 0) == 1:
        await db.refresh(page)
        new_rev = await bump_user_wiki_revision(db, user_id)
        patch_wiki_cache_page(db, user_id, page, new_rev)
        return True
    return False


async def _run_llm_semantic_contradiction_check(
    pages: list[EntityWiki],
    settings: Settings,
) -> list[WikiLintIssue]:
    """Optional low-cost P2_FAST LLM pass on recently active pages to catch subtle prose conflicts."""
    if not settings.llm_enabled or len(pages) < 2:
        return []
    llm = get_chat_model(settings, tier="P2_FAST")
    if llm is None:
        return []

    sample = [
        p
        for p in pages
        if p.entity_type != "session_summary" and not (p.facts_json or {}).get("archived")
    ][:8]
    if len(sample) < 2:
        return []

    digest_lines = []
    for p in sample:
        ref = make_wiki_ref(p.entity_type, p.entity_key)
        digest_lines.append(f"[{ref}] {p.title}: {(p.summary_md or '')[:260]}")

    prompt = (
        "你是个人知识库 Wiki Linter。请检查下面多张实体记忆页之间是否存在明确的事实矛盾"
        "（如常驻城市、租房预算、已取消行程等冲突）。无明确矛盾请返回空数组 []。\n"
        "只返回 JSON 数组，每项格式：{\"pages\": [\"type:key\", ...], \"summary\": \"矛盾说明\", \"severity\": \"HIGH|MEDIUM\"}\n\n"
        + "\n".join(digest_lines)
    )
    try:
        resp = await llm.ainvoke(prompt)
        raw = str(getattr(resp, "content", resp) or "").strip()
        start = raw.find("[")
        end = raw.rfind("]")
        if start < 0 or end <= start:
            return []
        parsed = json.loads(raw[start : end + 1])
        if not isinstance(parsed, list):
            return []
        issues: list[WikiLintIssue] = []
        for item in parsed[:5]:
            if not isinstance(item, dict) or not item.get("summary"):
                continue
            sev = str(item.get("severity") or "MEDIUM").upper()
            if sev not in ("HIGH", "MEDIUM", "LOW"):
                sev = "MEDIUM"
            issues.append(
                WikiLintIssue(
                    code="llm_contradiction",
                    severity=sev,
                    summary=str(item["summary"])[:240],
                    pages=[str(x) for x in (item.get("pages") or [])][:4],
                    fixed=False,
                )
            )
        return issues
    except Exception as exc:
        logger.debug("LLM wiki lint pass skipped due to error: %s", exc)
        return []


async def run_wiki_lint(
    db: AsyncSession,
    *,
    user_id: int,
    settings: Settings | None = None,
    apply_fixes: bool = True,
    stale_trip_days: int = 7,
    now_utc: datetime | None = None,
    enable_llm_check: bool = True,
) -> WikiLintReport:
    """L4 Karpathy-inspired Wiki Lint loop:
    1. Prune broken/dangling `linked_keys` & repair asymmetric missing backlinks
    2. Archive stale 12306 trip pages past `stale_trip_days` (de-boosting retrieval weight)
    3. Detect & merge near-duplicate `user_note` pages (Jaccard >= 0.80)
    4. Flag cross-page structured fact conflicts (non-destructive warning annotation)
    5. Optional P2_FAST LLM pass for subtle prose contradictions
    """
    report = WikiLintReport(user_id=user_id, apply_fixes=apply_fixes)
    pages = await list_user_wiki(db, user_id)
    report.pages_scanned = len(pages)
    if not pages:
        return report

    now = (now_utc or datetime.now(UTC)).astimezone(UTC)
    page_by_ref: dict[str, EntityWiki] = {
        make_wiki_ref(p.entity_type, p.entity_key): p for p in pages
    }

    # --- Pass 1: Prune broken links & repair missing reverse backlinks ---
    for ref, page in list(page_by_ref.items()):
        cur_links = normalize_linked_keys(
            getattr(page, "linked_keys", None) or [],
            self_ref=ref,
        )
        valid_links = [lk for lk in cur_links if lk in page_by_ref]
        broken = [lk for lk in cur_links if lk not in page_by_ref]
        if broken:
            fixed = False
            if apply_fixes:
                fixed = await _persist_page_patch(
                    db, user_id=user_id, page=page, values={"linked_keys": valid_links}
                )
            if fixed:
                report.broken_links_pruned += len(broken)
            report.issues.append(
                WikiLintIssue(
                    code="broken_link",
                    severity="LOW",
                    summary=f"实体页 {ref} 存在 {len(broken)} 条悬空链接：{', '.join(broken[:4])}",
                    pages=[ref],
                    fixed=fixed,
                    details={"broken_links": broken},
                )
            )

    # Repair one-way links so bidirectional graph stays consistent
    for ref, page in list(page_by_ref.items()):
        valid_links = normalize_linked_keys(
            getattr(page, "linked_keys", None) or [],
            self_ref=ref,
        )
        for tgt_ref in valid_links:
            tgt_page = page_by_ref.get(tgt_ref)
            if tgt_page is None:
                continue
            tgt_links = normalize_linked_keys(
                getattr(tgt_page, "linked_keys", None) or [],
                self_ref=tgt_ref,
            )
            if ref not in tgt_links:
                fixed = False
                if apply_fixes:
                    fixed = await _persist_page_patch(
                        db,
                        user_id=user_id,
                        page=tgt_page,
                        values={"linked_keys": [*tgt_links, ref]},
                    )
                if fixed:
                    report.backlinks_repaired += 1
                report.issues.append(
                    WikiLintIssue(
                        code="missing_backlink",
                        severity="LOW",
                        summary=f"补齐双向背链：{tgt_ref} ← {ref}",
                        pages=[tgt_ref, ref],
                        fixed=fixed,
                    )
                )

    # --- Pass 2: Archive stale 12306 trip pages ---
    cutoff = now - timedelta(days=max(1, stale_trip_days))
    for ref, page in list(page_by_ref.items()):
        if page.entity_type != "travel_profile" or not page.entity_key.startswith("trip:"):
            continue
        facts = dict(page.facts_json or {})
        if facts.get("archived") is True:
            continue
        depart_dt = _parse_iso_utc(facts.get("depart_time"))
        if depart_dt is not None and depart_dt < cutoff:
            fixed = False
            if apply_fixes:
                facts["archived"] = True
                facts["archived_at"] = now.isoformat()
                tags = list(page.source_tags or [])
                if "archived" not in tags:
                    tags.append("archived")
                fixed = await _persist_page_patch(
                    db,
                    user_id=user_id,
                    page=page,
                    values={
                        "facts_json": facts,
                        "source_tags": tags,
                        "importance": min(float(page.importance or 0.7), 0.25),
                    },
                )
            if fixed:
                report.stale_trips_archived += 1
            report.issues.append(
                WikiLintIssue(
                    code="stale_trip",
                    severity="LOW",
                    summary=f"历史行程 {page.title} 已过发车时间超过 {stale_trip_days} 天，已降权归档",
                    pages=[ref],
                    fixed=fixed,
                    details={"depart_time": facts.get("depart_time")},
                )
            )

    # --- Pass 3: Merge near-duplicate user_note pages ---
    note_pages = [
        p
        for p in page_by_ref.values()
        if p.entity_type == "user_note" and not (p.facts_json or {}).get("archived")
    ]
    note_pages.sort(key=lambda p: p.updated_at or now, reverse=True)
    consumed_ids: set[int] = set()
    note_tokens = {
        p.id: tokenize_mixed(f"{p.title} {p.summary_md}") for p in note_pages
    }

    for idx, keeper in enumerate(note_pages):
        if keeper.id in consumed_ids:
            continue
        k_toks = note_tokens[keeper.id]
        if len(k_toks) < 3:
            continue
        keeper_ref = make_wiki_ref(keeper.entity_type, keeper.entity_key)
        for dup in note_pages[idx + 1 :]:
            if dup.id in consumed_ids:
                continue
            d_toks = note_tokens[dup.id]
            if len(d_toks) < 3:
                continue
            inter = len(k_toks & d_toks)
            union = len(k_toks | d_toks)
            jaccard = inter / union if union else 0.0
            if jaccard < _DUPLICATE_NOTE_JACCARD_THRESHOLD:
                continue

            dup_ref = make_wiki_ref(dup.entity_type, dup.entity_key)
            consumed_ids.add(dup.id)
            fixed = False
            if apply_fixes:
                merged_links = normalize_linked_keys(
                    [
                        *(getattr(keeper, "linked_keys", None) or []),
                        *(getattr(dup, "linked_keys", None) or []),
                    ],
                    self_ref=keeper_ref,
                )
                merged_tags = list(keeper.source_tags or [])
                for t in dup.source_tags or []:
                    if t not in merged_tags:
                        merged_tags.append(t)
                if "lint_merged" not in merged_tags:
                    merged_tags.append("lint_merged")
                merged_summary = keeper.summary_md
                if dup.summary_md and dup.summary_md.strip() not in keeper.summary_md:
                    merged_summary = f"{keeper.summary_md.rstrip()}\n\n> [归并去重] {dup.summary_md.strip()}"
                ok = await _persist_page_patch(
                    db,
                    user_id=user_id,
                    page=keeper,
                    values={
                        "summary_md": merged_summary[:8000],
                        "linked_keys": merged_links,
                        "source_tags": merged_tags,
                    },
                )
                if ok:
                    dup_id = dup.id
                    await db.delete(dup)
                    await db.flush()
                    new_rev = await bump_user_wiki_revision(db, user_id)
                    remove_wiki_cache_page(db, user_id, dup_id, new_rev)
                    page_by_ref.pop(dup_ref, None)
                    fixed = True
            if fixed:
                report.duplicate_notes_merged += 1
            report.issues.append(
                WikiLintIssue(
                    code="duplicate_note",
                    severity="MEDIUM",
                    summary=f"发现高度重复笔记（相似度 {jaccard:.2f}）：保留 {keeper_ref}，归并 {dup_ref}",
                    pages=[keeper_ref, dup_ref],
                    fixed=fixed,
                    details={"jaccard": round(jaccard, 3)},
                )
            )

    # --- Pass 4: Cross-page structured fact conflict detection ---
    field_values: dict[str, list[tuple[str, Any, EntityWiki]]] = {}
    for ref, page in page_by_ref.items():
        facts = page.facts_json or {}
        if facts.get("archived") is True:
            continue
        for fname in _CROSS_PAGE_CONFLICT_FIELDS:
            val = facts.get(fname)
            if val is not None and str(val).strip() != "":
                field_values.setdefault(fname, []).append((ref, val, page))

    for fname, entries in field_values.items():
        distinct = {str(v).strip() for _, v, _ in entries}
        if len(distinct) <= 1:
            continue
        involved_refs = [ref for ref, _, _ in entries]
        val_map = {ref: val for ref, val, _ in entries}
        report.conflicts_detected += 1
        issue_summary = f"跨页事实冲突（{fname}）：" + " vs ".join(
            f"{r}={v}" for r, v in val_map.items()
        )
        if apply_fixes:
            for _ref, _, page in entries:
                facts = dict(page.facts_json or {})
                warnings = list(facts.get("_lint_warnings") or [])
                if issue_summary not in warnings:
                    warnings.append(issue_summary)
                    facts["_lint_warnings"] = warnings[-5:]
                    await _persist_page_patch(
                        db, user_id=user_id, page=page, values={"facts_json": facts}
                    )
        report.issues.append(
            WikiLintIssue(
                code="cross_page_conflict",
                severity="HIGH",
                summary=issue_summary,
                pages=involved_refs,
                fixed=False,
                details={"field": fname, "values": val_map},
            )
        )

    # --- Pass 5: Optional P2_FAST LLM semantic contradiction check ---
    if enable_llm_check and settings is not None and settings.llm_enabled:
        report.llm_checks_run = True
        llm_issues = await _run_llm_semantic_contradiction_check(
            list(page_by_ref.values()), settings
        )
        for li in llm_issues:
            report.conflicts_detected += 1
            report.issues.append(li)

    return report
