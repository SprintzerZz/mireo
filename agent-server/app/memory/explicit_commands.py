from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.embeddings import EmbeddingService
from app.memory.retrieval import remove_wiki_cache_page, search_relevant_wiki
from app.memory.wiki_store import (
    bump_user_wiki_revision,
    list_user_wiki,
    upsert_entity_page,
)
from app.security.crypto import mask_pii

_REMEMBER_RE = re.compile(
    r"^(?:请)?(?:帮我)?(?:记住|记一下|记下来|牢记|备忘)[:：,，\s]*(.+)$"
)
_FORGET_RE = re.compile(
    r"^(?:请)?(?:帮我)?(?:忘掉|忘记|删除关于|删掉关于|清除关于|不要再记|别再记|别记)[:：,，\s]*(.+?)(?:的记忆|这条记忆|这个记忆)?[。！!]?$"
)
_LIST_RE = re.compile(
    r"^(?:请)?(?:帮我)?(?:查看我的记忆|查看记忆|我的记忆档案|列出我的记忆|你记住了我哪些|你记得我哪些|看看你记住了什么).*$"
)


@dataclass(slots=True)
class ExplicitMemoryResult:
    action: str  # "remember" | "forget" | "list"
    reply: str
    affected_titles: list[str]


def detect_explicit_memory_command(message: str) -> tuple[str, str] | None:
    text = message.strip()
    m_rem = _REMEMBER_RE.match(text)
    if m_rem and m_rem.group(1).strip():
        return ("remember", m_rem.group(1).strip())
    m_fgt = _FORGET_RE.match(text)
    if m_fgt and m_fgt.group(1).strip():
        return ("forget", m_fgt.group(1).strip())
    if _LIST_RE.match(text):
        return ("list", "")
    return None


async def execute_explicit_memory_command(
    db: AsyncSession,
    *,
    user_id: int,
    action: str,
    target_text: str,
    embedder: EmbeddingService | None = None,
) -> ExplicitMemoryResult:
    if action == "remember":
        safe_text = mask_pii(target_text)
        key_hash = hashlib.sha256(safe_text.encode("utf-8")).hexdigest()[:10]
        title = f"备忘 · {safe_text[:18]}"
        page = await upsert_entity_page(
            db,
            user_id=user_id,
            entity_type="user_note",
            entity_key=f"note_{key_hash}",
            title=title,
            summary_md=f"- {safe_text}",
            facts_json={"note": safe_text},
            source_tag="explicit_remember",
            embedder=embedder,
        )
        return ExplicitMemoryResult(
            action="remember",
            reply=f"好的，已牢牢记住并写入你的个人 Wiki：「{safe_text}」（所有子 Agent 均已同步知晓，你随时可在「记忆」页修改或删除）。",
            affected_titles=[page.title],
        )

    if action == "list":
        pages = await list_user_wiki(db, user_id)
        if not pages:
            return ExplicitMemoryResult(
                action="list",
                reply="你的个人记忆 Wiki 暂时还没有条目，你可以直接说「记住……」，我会为你跨会话沉淀。",
                affected_titles=[],
            )
        lines = [f"- **{p.title}**：{p.summary_md.strip().splitlines()[0][:80]}" for p in pages[:10]]
        return ExplicitMemoryResult(
            action="list",
            reply="以下是我在你个人记忆 Wiki 中保存的核心档案：\n" + "\n".join(lines),
            affected_titles=[p.title for p in pages[:10]],
        )

    # action == "forget"
    hits = await search_relevant_wiki(
        db,
        user_id=user_id,
        query=target_text,
        top_k=3,
        embedder=embedder,
    )
    deleted_titles: list[str] = []
    deleted_ids: list[int] = []
    for h in hits:
        if h.lexical_score >= 0.25 or h.semantic_score >= 0.75:
            deleted_titles.append(h.page.title)
            deleted_ids.append(h.page.id)
            await db.delete(h.page)
    await db.flush()
    if deleted_ids:
        new_rev = await bump_user_wiki_revision(db, user_id)
        for pid in deleted_ids:
            remove_wiki_cache_page(db, user_id, pid, new_rev)

    if not deleted_titles:
        return ExplicitMemoryResult(
            action="forget",
            reply=f"我在你的个人记忆 Wiki 里没有找到与「{target_text}」明显匹配的条目，你可以去「记忆」Tab 手动查看。",
            affected_titles=[],
        )

    joined = "、".join(f"「{t}」" for t in deleted_titles)
    return ExplicitMemoryResult(
        action="forget",
        reply=f"已从你的个人记忆 Wiki 中彻底忘掉并删除：{joined}。",
        affected_titles=deleted_titles,
    )
