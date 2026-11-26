from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

try:
    import tiktoken

    _ENCODING = tiktoken.get_encoding("cl100k_base")
except Exception:
    _ENCODING = None

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def count_tokens(text: str) -> int:
    """Accurate token counter using tiktoken cl100k_base with deterministic zero-network fallback."""
    if not text:
        return 0
    if _ENCODING is not None:
        return len(_ENCODING.encode(text))
    cjk_count = len(_CJK_RE.findall(text))
    other_count = len(text) - cjk_count
    return max(1, int(math.ceil(cjk_count * 1.35 + other_count * 0.30)))


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    """Truncate text cleanly to fit within max_tokens."""
    if max_tokens <= 0 or not text:
        return ""
    if _ENCODING is not None:
        toks = _ENCODING.encode(text)
        if len(toks) <= max_tokens:
            return text
        return _ENCODING.decode(toks[:max_tokens]).rstrip() + "…"
    if count_tokens(text) <= max_tokens:
        return text
    # Binary search character boundary under fallback estimator
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if count_tokens(text[:mid]) <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


def select_adaptive_wiki_hits(
    hits: list[Any],
    *,
    min_k: int = 0,
    max_k: int = 8,
    min_relevance_floor: float = 0.08,
    relative_drop_ratio: float = 0.48,
) -> list[Any]:
    """Adaptive Top-K selector using minimum relevance gate + Score-Gap knee detection.

    Prevents injecting irrelevant Wiki pages on greetings/chitchat (min_k=0) while expanding
    up to max_k when multiple pages are genuinely relevant.
    """
    if not hits or max_k <= 0:
        return []

    relevant: list[Any] = []
    for h in hits[:max_k]:
        lex = float(getattr(h, "lexical_score", 0.0))
        sem = float(getattr(h, "semantic_score", 0.0))
        # A hit is genuinely query-relevant if either lexical or semantic signal clears floor
        if max(lex, sem) >= min_relevance_floor:
            relevant.append(h)

    if not relevant:
        return hits[:min_k] if min_k > 0 else []

    top1_score = float(getattr(relevant[0], "score", 0.0))
    cutoff = top1_score * relative_drop_ratio
    selected: list[Any] = [relevant[0]]
    for h in relevant[1:]:
        s = float(getattr(h, "score", 0.0))
        if len(selected) < min_k or s >= cutoff:
            selected.append(h)
        else:
            break
    return selected[:max_k]


@dataclass(slots=True)
class PackedContext:
    wiki_items: list[dict[str, Any]] = field(default_factory=list)
    session_summary: str = ""
    recent_messages: list[dict[str, Any]] = field(default_factory=list)
    total_tokens: int = 0
    l1_tokens: int = 0
    l2_tokens: int = 0
    l3_tokens: int = 0
    budget_tokens: int = 2048
    wiki_dropped: int = 0
    recent_dropped: int = 0

    def render_wiki_block(self) -> str:
        if not self.wiki_items:
            return "暂无"
        return "\n".join(f"- {w['title']}: {w['summary']}" for w in self.wiki_items)

    def render_history_block(self, assistant_label: str = "助手") -> str:
        lines: list[str] = []
        if self.session_summary:
            lines.append(f"[早期对话摘要]\n{self.session_summary}")
        for m in self.recent_messages:
            role_name = "用户" if m.get("role") == "user" else assistant_label
            lines.append(f"{role_name}：{m.get('content', '')}")
        return "\n".join(lines) if lines else "暂无"


class ContextBudgetPlanner:
    """Dynamic Token-Budget allocator across L1 (sliding window), L2 (session summary), and L3 (Entity Wiki).

    Allocation priority:
      1. Reserve fixed overhead for system prompt + current user query.
      2. Guarantee last `min_recent` L1 turns so immediate multi-turn coherence never breaks.
      3. Reserve dedicated slot for L2 session summary if present (prevents long-chat amnesia).
      4. Greedily pack highest-scored L3 Wiki items up to `l3_max_share` of remaining budget.
      5. Back-fill remaining tokens with older L1 turns (`min_recent+1 .. max_recent`).
    """

    def __init__(
        self,
        *,
        total_budget: int = 2048,
        system_reserve: int = 256,
        min_recent: int = 4,
        l2_max_tokens: int = 320,
        l3_max_share: float = 0.45,
        per_msg_max_tokens: int = 180,
        per_wiki_max_tokens: int = 160,
    ) -> None:
        self.total_budget = max(256, total_budget)
        self.system_reserve = max(0, system_reserve)
        self.min_recent = max(1, min_recent)
        self.l2_max_tokens = max(64, l2_max_tokens)
        self.l3_max_share = min(0.75, max(0.15, l3_max_share))
        self.per_msg_max_tokens = max(48, per_msg_max_tokens)
        self.per_wiki_max_tokens = max(48, per_wiki_max_tokens)

    def pack(
        self,
        *,
        user_query: str,
        recent_messages: list[dict[str, Any]],
        wiki_items: list[dict[str, Any]],
        session_summary_md: str = "",
    ) -> PackedContext:
        query_tokens = count_tokens(user_query)
        available = max(128, self.total_budget - self.system_reserve - query_tokens)

        packed = PackedContext(budget_tokens=self.total_budget)

        # Separate session_summary if caller passed it inside wiki_items
        summary_text = session_summary_md.strip()
        non_summary_wiki: list[dict[str, Any]] = []
        for w in wiki_items:
            if w.get("entity_type") == "session_summary" and not summary_text:
                summary_text = str(w.get("summary") or "").strip()
            else:
                non_summary_wiki.append(w)

        # Step 1: Guarantee last `min_recent` L1 turns (fairly capped under tight budgets so L2/L3 aren't starved)
        tail_recent = recent_messages[-self.min_recent :] if recent_messages else []
        head_recent = recent_messages[: -self.min_recent] if len(recent_messages) > self.min_recent else []
        tail_per_msg_cap = min(
            self.per_msg_max_tokens,
            max(28, int(available * 0.55) // max(1, len(tail_recent))),
        )

        kept_tail: list[dict[str, Any]] = []
        l1_tokens = 0
        for m in reversed(tail_recent):
            clipped = truncate_to_tokens(str(m.get("content") or ""), tail_per_msg_cap)
            t = count_tokens(clipped) + 4
            if l1_tokens + t > available and kept_tail:
                break
            kept_tail.append({**m, "content": clipped})
            l1_tokens += t
        kept_tail.reverse()
        rem = max(0, available - l1_tokens)

        # Step 2: Dedicated L2 session summary slot
        l2_tokens = 0
        if summary_text and rem >= 48:
            l2_cap = min(self.l2_max_tokens, int(rem * 0.35) + 48)
            clipped_sum = truncate_to_tokens(summary_text, l2_cap)
            t = count_tokens(clipped_sum)
            if t <= rem:
                packed.session_summary = clipped_sum
                l2_tokens = t
                rem -= t

        # Step 3: Greedy L3 Entity Wiki packing (by relevance score order)
        l3_budget = int(rem * self.l3_max_share) if head_recent else rem
        l3_tokens = 0
        kept_wiki: list[dict[str, Any]] = []
        for w in non_summary_wiki:
            title = str(w.get("title") or "")
            raw_sum = str(w.get("summary") or "")
            clipped_sum = truncate_to_tokens(raw_sum, self.per_wiki_max_tokens)
            line_tokens = count_tokens(f"- {title}: {clipped_sum}")
            if l3_tokens + line_tokens <= l3_budget:
                kept_wiki.append({**w, "summary": clipped_sum})
                l3_tokens += line_tokens
            elif rem - l3_tokens >= 40 and not kept_wiki:
                # Always try to fit at least the top-1 relevant wiki hit
                tiny_sum = truncate_to_tokens(raw_sum, max(24, rem - count_tokens(title) - 8))
                t2 = count_tokens(f"- {title}: {tiny_sum}")
                if t2 <= rem:
                    kept_wiki.append({**w, "summary": tiny_sum})
                    l3_tokens += t2
                    break
            else:
                packed.wiki_dropped += 1
        rem = max(0, rem - l3_tokens)

        # Step 4: Back-fill older L1 turns (`head_recent`, newest to oldest) with remaining tokens
        kept_head: list[dict[str, Any]] = []
        for m in reversed(head_recent):
            clipped = truncate_to_tokens(str(m.get("content") or ""), self.per_msg_max_tokens)
            t = count_tokens(clipped) + 4
            if t <= rem:
                kept_head.append({**m, "content": clipped})
                l1_tokens += t
                rem -= t
            else:
                packed.recent_dropped += 1
        kept_head.reverse()

        packed.recent_messages = kept_head + kept_tail
        packed.wiki_items = kept_wiki
        packed.l1_tokens = l1_tokens
        packed.l2_tokens = l2_tokens
        packed.l3_tokens = l3_tokens
        packed.total_tokens = l1_tokens + l2_tokens + l3_tokens
        return packed
