from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EntityWiki, User
from app.db.session import get_db
from app.memory.nightly_consolidator import consolidate_user_memory
from app.memory.retrieval import remove_wiki_cache_page, search_relevant_wiki
from app.memory.wiki_store import bump_user_wiki_revision, list_user_wiki, upsert_entity_page
from app.schemas.cards import WikiUpsertRequest
from app.security.auth import get_current_user

router = APIRouter(prefix="/api/v1/wiki", tags=["wiki-memory"])


@router.get("")
async def get_wiki_pages(
    entity_type: str | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    pages = await list_user_wiki(db, current_user.id, entity_type=entity_type)
    return [
        {
            "id": str(p.id),
            "entity_type": p.entity_type,
            "entity_key": p.entity_key,
            "title": p.title,
            "summary_md": p.summary_md,
            "facts": p.facts_json,
            "version": p.version,
            "source_tags": p.source_tags,
            "updated_at": p.updated_at.isoformat(),
        }
        for p in pages
    ]


@router.get("/search")
async def search_wiki(
    request: Request,
    q: str = Query(..., min_length=1, max_length=200),
    top_k: int = Query(default=6, ge=1, le=20),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """3-signal hybrid search (lexical CJK/ASCII + optional vector cosine + entity/recency boost)."""
    hits = await search_relevant_wiki(
        db,
        user_id=current_user.id,
        query=q,
        top_k=top_k,
        embedder=request.app.state.embedder,
    )
    return [
        {
            "id": str(h.page.id),
            "entity_type": h.page.entity_type,
            "entity_key": h.page.entity_key,
            "title": h.page.title,
            "summary_md": h.page.summary_md,
            "facts": h.page.facts_json,
            "version": h.page.version,
            "score": h.score,
            "lexical_score": h.lexical_score,
            "semantic_score": h.semantic_score,
            "matched_terms": h.matched_terms,
        }
        for h in hits
    ]


@router.post("/consolidate")
async def trigger_memory_consolidation(
    request: Request,
    force_rescan: bool = False,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manually trigger Linger-style memory consolidation (fact extraction, conflict merge, compaction)."""
    report = await consolidate_user_memory(
        db,
        user_id=current_user.id,
        settings=request.app.state.settings,
        embedder=request.app.state.embedder,
        force_rescan=force_rescan,
    )
    await db.commit()
    return report.to_dict()


@router.put("/{entity_type}/{entity_key}")
async def put_wiki_page(
    entity_type: str,
    entity_key: str,
    req: WikiUpsertRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    page = await upsert_entity_page(
        db,
        user_id=current_user.id,
        entity_type=entity_type,
        entity_key=entity_key,
        title=req.title,
        summary_md=req.summary_md,
        facts_json=req.facts_json,
        source_tag="user_edit",
        embedder=request.app.state.embedder,
    )
    await db.commit()
    return {
        "id": str(page.id),
        "entity_type": page.entity_type,
        "entity_key": page.entity_key,
        "title": page.title,
        "version": page.version,
    }


@router.delete("/{wiki_id}")
async def delete_wiki_page(
    wiki_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    page = await db.scalar(
        select(EntityWiki).where(EntityWiki.id == wiki_id, EntityWiki.user_id == current_user.id)
    )
    if page is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wiki page not found")
    await db.delete(page)
    await db.flush()
    new_rev = await bump_user_wiki_revision(db, current_user.id)
    remove_wiki_cache_page(db, current_user.id, wiki_id, new_rev)
    await db.commit()
    return {"deleted": True, "id": str(wiki_id)}
