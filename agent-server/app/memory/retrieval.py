from __future__ import annotations

import asyncio
import heapq
import logging
import math
import re
import time
import uuid
from array import array
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from weakref import WeakKeyDictionary

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import EntityWiki, UserWikiMeta
from app.memory.context_budget import select_adaptive_wiki_hits
from app.memory.embeddings import (
    EmbeddingService,
    binary_quantize_vector,
    format_pgvector_literal,
    normalize_vector_f32,
)
from app.memory.importance import compute_memory_strength
from app.memory.wiki_store import make_wiki_ref, parse_wiki_ref

logger = logging.getLogger(__name__)

_ASCII_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

_STOP_CHARS = frozenset("的了是在我你他她它们和与或呢吗吧啊呀就都也要把被给去到这那请帮查一下")

_MAX_CACHED_USERS = 128
_EXACT_SCAN_THRESHOLD = 512
_TO_THREAD_BUILD_THRESHOLD = 500
_TO_THREAD_SCORE_THRESHOLD = 2000
_BM25_K1 = 1.2
_BM25_B = 0.75
_RRF_K = 60.0

ScoringMode = Literal[
    "rrf",
    "linear",
    "lexical_legacy",
    "bm25_only",
    "dense_exact",
    "bq_only",
    "bq_rerank",
]


@dataclass(slots=True)
class WikiSearchHit:
    page: EntityWiki
    score: float
    lexical_score: float
    semantic_score: float
    matched_terms: list[str]
    memory_strength: float = 0.0
    via_link_from: str | None = None


@dataclass(slots=True)
class _IndexedWikiDoc:
    page_id: int
    entity_type: str
    snippet_lower: str
    doc_len: int
    entity_boost: float
    importance: float
    access_count: int
    updated_utc: datetime
    last_accessed_utc: datetime | None
    unit_vec: array | None  # compact float32 array ('f', 4B/dim)
    vec_dim: int
    bq_sig: int
    deleted: bool = False


@dataclass(slots=True)
class _UserWikiIndex:
    fingerprint: tuple[str, int, str]
    docs: list[_IndexedWikiDoc]
    bq_sigs: list[int]
    id_to_idx: dict[int, int]
    postings: dict[str, set[int]]
    profile_indices: set[int]
    vec_indices_by_dim: dict[int, list[int]]
    total_doc_len: int
    live_count: int
    approx_bytes: int


# Unique token per SQLAlchemy Engine/Bind via weakref -> immune to Python id() address reuse
_BIND_TOKENS: WeakKeyDictionary[Any, str] = WeakKeyDictionary()
_PGVECTOR_CAPABLE: WeakKeyDictionary[Any, bool] = WeakKeyDictionary()

_INDEX_CACHE: OrderedDict[tuple[str, int], _UserWikiIndex] = OrderedDict()
_CACHE_TOTAL_BYTES: int = 0


def _bind_token(db: AsyncSession) -> str:
    bind = db.get_bind()
    if bind is None:
        return "nobind"
    tok = _BIND_TOKENS.get(bind)
    if tok is None:
        tok = uuid.uuid4().hex
        try:
            _BIND_TOKENS[bind] = tok
        except TypeError:
            return str(id(bind))
    return tok


def _max_cache_bytes() -> int:
    try:
        mb = int(get_settings().memory_max_cache_mb)
    except Exception:
        mb = 256
    return max(16, mb) * 1024 * 1024


def _estimate_doc_bytes(doc: _IndexedWikiDoc) -> int:
    vec_bytes = len(doc.unit_vec) * 4 if doc.unit_vec is not None else 0
    bq_bytes = (doc.vec_dim // 8 + 32) if doc.vec_dim else 0
    return 256 + len(doc.snippet_lower) + vec_bytes + bq_bytes


def _evict_cache_if_needed() -> None:
    global _CACHE_TOTAL_BYTES
    limit = _max_cache_bytes()
    while len(_INDEX_CACHE) > _MAX_CACHED_USERS or (
        _CACHE_TOTAL_BYTES > limit and len(_INDEX_CACHE) > 1
    ):
        _, evicted = _INDEX_CACHE.popitem(last=False)
        _CACHE_TOTAL_BYTES = max(0, _CACHE_TOTAL_BYTES - evicted.approx_bytes)


def get_wiki_cache_stats() -> dict[str, int]:
    return {
        "cached_users": len(_INDEX_CACHE),
        "approx_bytes": _CACHE_TOTAL_BYTES,
        "max_bytes": _max_cache_bytes(),
    }


def invalidate_wiki_cache(user_id: int | None = None) -> None:
    """Invalidate cached per-user Wiki retrieval index."""
    global _CACHE_TOTAL_BYTES
    if user_id is None:
        _INDEX_CACHE.clear()
        _CACHE_TOTAL_BYTES = 0
        return
    dead_keys = [k for k in _INDEX_CACHE if k[1] == user_id]
    for k in dead_keys:
        ev = _INDEX_CACHE.pop(k, None)
        if ev is not None:
            _CACHE_TOTAL_BYTES = max(0, _CACHE_TOTAL_BYTES - ev.approx_bytes)


def tokenize_mixed(text_in: str) -> set[str]:
    """Language-agnostic CJK bigram + unigram + ASCII tokenizer requiring zero native deps."""
    if not text_in:
        return set()
    lowered = text_in.lower()
    tokens: set[str] = set(_ASCII_TOKEN_RE.findall(lowered))
    for run in _CJK_RUN_RE.findall(lowered):
        n = len(run)
        if n == 1:
            if run not in _STOP_CHARS:
                tokens.add(run)
            continue
        for i in range(n - 1):
            tokens.add(run[i : i + 2])
        for ch in run:
            if ch not in _STOP_CHARS:
                tokens.add(ch)
    return tokens


def _page_searchable_text(page: EntityWiki) -> str:
    fact_parts: list[str] = []
    for k, v in (page.facts_json or {}).items():
        if str(k).startswith("_"):
            continue
        fact_parts.append(f"{k} {v}")
    return f"{page.entity_type} {page.entity_key} {page.title} {page.summary_md} {' '.join(fact_parts)}"


def _doc_from_fields(
    *,
    page_id: int,
    entity_type: str,
    entity_key: str,
    title: str,
    summary_md: str,
    facts_json: dict | None,
    embedding_json: list | None,
    importance: float | None,
    access_count: int | None,
    last_accessed_at: datetime | None,
    updated_at: datetime,
) -> tuple[_IndexedWikiDoc, set[str]]:
    fact_parts: list[str] = []
    for k, v in (facts_json or {}).items():
        if str(k).startswith("_"):
            continue
        fact_parts.append(f"{k} {v}")
    searchable_lower = f"{entity_type} {entity_key} {title} {summary_md} {' '.join(fact_parts)}".lower()
    doc_tokens = tokenize_mixed(searchable_lower)
    entity_boost = 0.18 if entity_type == "user_profile" else 0.04

    updated = updated_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)

    last_acc = last_accessed_at
    if last_acc is not None and last_acc.tzinfo is None:
        last_acc = last_acc.replace(tzinfo=UTC)

    unit_vec = normalize_vector_f32(embedding_json) if embedding_json else None
    if unit_vec is not None:
        vec_dim = len(unit_vec)
        bq_sig = binary_quantize_vector(unit_vec)
    else:
        vec_dim = 0
        bq_sig = 0

    doc = _IndexedWikiDoc(
        page_id=page_id,
        entity_type=entity_type,
        snippet_lower=searchable_lower[:320],
        doc_len=max(1, len(doc_tokens)),
        entity_boost=entity_boost,
        importance=float(importance if importance is not None else 0.7),
        access_count=int(access_count or 0),
        updated_utc=updated,
        last_accessed_utc=last_acc,
        unit_vec=unit_vec,
        vec_dim=vec_dim,
        bq_sig=bq_sig,
    )
    return doc, doc_tokens


def _doc_from_page(page: EntityWiki) -> tuple[_IndexedWikiDoc, set[str]]:
    return _doc_from_fields(
        page_id=page.id,
        entity_type=page.entity_type,
        entity_key=page.entity_key,
        title=page.title,
        summary_md=page.summary_md,
        facts_json=page.facts_json,
        embedding_json=page.embedding_json,
        importance=getattr(page, "importance", 0.7),
        access_count=getattr(page, "access_count", 0),
        last_accessed_at=getattr(page, "last_accessed_at", None),
        updated_at=page.updated_at,
    )


def patch_wiki_cache_page(
    db: AsyncSession, user_id: int, page: EntityWiki, new_rev: int
) -> None:
    """Incrementally patch a single updated/inserted page in O(L+D) without wiping a 50K-page index."""
    global _CACHE_TOTAL_BYTES
    key = (_bind_token(db), user_id)
    index = _INDEX_CACHE.get(key)
    if index is None:
        return

    new_doc, new_tokens = _doc_from_page(page)
    old_idx = index.id_to_idx.get(page.id)

    if old_idx is not None:
        old_doc = index.docs[old_idx]
        old_bytes = _estimate_doc_bytes(old_doc)
        # Tombstone old slot and append fresh doc (avoids O(vocab) posting scan); rebuild lazily if >20% tombstones
        if not old_doc.deleted:
            old_doc.deleted = True
            index.live_count = max(0, index.live_count - 1)
            index.total_doc_len = max(0, index.total_doc_len - old_doc.doc_len)
            index.profile_indices.discard(old_idx)
        old_doc.unit_vec = None
        old_doc.snippet_lower = ""
        _CACHE_TOTAL_BYTES = max(0, _CACHE_TOTAL_BYTES - old_bytes)
        index.approx_bytes = max(0, index.approx_bytes - old_bytes)

    new_idx = len(index.docs)
    index.docs.append(new_doc)
    index.bq_sigs.append(new_doc.bq_sig)
    index.id_to_idx[page.id] = new_idx
    index.live_count += 1
    index.total_doc_len += new_doc.doc_len
    if new_doc.entity_type == "user_profile":
        index.profile_indices.add(new_idx)
    if new_doc.vec_dim > 0:
        index.vec_indices_by_dim.setdefault(new_doc.vec_dim, []).append(new_idx)
    for tok in new_tokens:
        index.postings.setdefault(tok, set()).add(new_idx)

    added_bytes = _estimate_doc_bytes(new_doc) + len(new_tokens) * 16
    index.approx_bytes += added_bytes
    _CACHE_TOTAL_BYTES += added_bytes
    index.fingerprint = ("rev", new_rev, "")

    # Compact tombstones only when dead slots exceed 25% of list
    if len(index.docs) > 64 and (len(index.docs) - index.live_count) > len(index.docs) // 4:
        invalidate_wiki_cache(user_id)
        return
    _INDEX_CACHE.move_to_end(key)
    _evict_cache_if_needed()


def remove_wiki_cache_page(
    db: AsyncSession, user_id: int, page_id: int, new_rev: int
) -> None:
    """Incrementally tombstone a deleted page in O(1) and advance cached revision."""
    global _CACHE_TOTAL_BYTES
    key = (_bind_token(db), user_id)
    index = _INDEX_CACHE.get(key)
    if index is None:
        return
    idx = index.id_to_idx.pop(page_id, None)
    if idx is not None:
        doc = index.docs[idx]
        if not doc.deleted:
            old_bytes = _estimate_doc_bytes(doc)
            doc.deleted = True
            doc.unit_vec = None
            doc.snippet_lower = ""
            index.live_count = max(0, index.live_count - 1)
            index.total_doc_len = max(0, index.total_doc_len - doc.doc_len)
            index.profile_indices.discard(idx)
            index.approx_bytes = max(0, index.approx_bytes - old_bytes)
            _CACHE_TOTAL_BYTES = max(0, _CACHE_TOTAL_BYTES - old_bytes)
    index.fingerprint = ("rev", new_rev, "")


async def _get_wiki_fingerprint(db: AsyncSession, user_id: int) -> tuple[str, int, str]:
    """O(1) PK revision lookup via pa_user_wiki_meta, falling back to covering-index aggregate if unseeded."""
    rev = await db.scalar(select(UserWikiMeta.revision).where(UserWikiMeta.user_id == user_id))
    if rev is not None:
        return ("rev", int(rev), "")

    row = (
        await db.execute(
            select(
                func.count(),
                func.max(EntityWiki.updated_at),
                func.coalesce(func.sum(EntityWiki.version), 0),
            ).where(EntityWiki.user_id == user_id)
        )
    ).one()
    cnt = int(row[0] or 0)
    max_ts = row[1].isoformat() if row[1] is not None else ""
    sum_ver = int(row[2] or 0)
    return ("agg", cnt, f"{max_ts}|{sum_ver}")


def _build_user_index_from_rows_sync(
    rows: list[Any], fingerprint: tuple[str, int, str]
) -> _UserWikiIndex:
    docs: list[_IndexedWikiDoc] = []
    bq_sigs: list[int] = []
    id_to_idx: dict[int, int] = {}
    postings: dict[str, set[int]] = defaultdict(set)
    profile_idxs: set[int] = set()
    vec_idxs_by_dim: dict[int, list[int]] = defaultdict(list)
    total_doc_len = 0
    approx_bytes = 0

    for idx, r in enumerate(rows):
        doc, doc_tokens = _doc_from_fields(
            page_id=int(r[0]),
            entity_type=str(r[1]),
            entity_key=str(r[2]),
            title=str(r[3]),
            summary_md=str(r[4]),
            facts_json=r[5],
            embedding_json=r[6],
            importance=r[7],
            access_count=r[8],
            last_accessed_at=r[9],
            updated_at=r[10],
        )
        docs.append(doc)
        bq_sigs.append(doc.bq_sig)
        id_to_idx[doc.page_id] = idx
        total_doc_len += doc.doc_len
        if doc.entity_type == "user_profile" and len(profile_idxs) < 8:
            profile_idxs.add(idx)
        if doc.vec_dim > 0:
            vec_idxs_by_dim[doc.vec_dim].append(idx)
        for tok in doc_tokens:
            postings[tok].add(idx)
        approx_bytes += _estimate_doc_bytes(doc) + len(doc_tokens) * 16

    return _UserWikiIndex(
        fingerprint=fingerprint,
        docs=docs,
        bq_sigs=bq_sigs,
        id_to_idx=id_to_idx,
        postings=dict(postings),
        profile_indices=profile_idxs,
        vec_indices_by_dim=dict(vec_idxs_by_dim),
        total_doc_len=total_doc_len,
        live_count=len(docs),
        approx_bytes=approx_bytes,
    )


async def _get_or_build_user_index(
    db: AsyncSession, user_id: int
) -> _UserWikiIndex | None:
    global _CACHE_TOTAL_BYTES
    fingerprint = await _get_wiki_fingerprint(db, user_id)
    if fingerprint[0] == "agg" and fingerprint[1] == 0:
        invalidate_wiki_cache(user_id)
        return None

    cache_key = (_bind_token(db), user_id)
    cached = _INDEX_CACHE.get(cache_key)
    if cached is not None and cached.fingerprint == fingerprint:
        _INDEX_CACHE.move_to_end(cache_key)
        return cached

    # Lightweight column projection avoids SQLAlchemy ORM hydration overhead at 10K-100K scale
    rows = list(
        (
            await db.execute(
                select(
                    EntityWiki.id,
                    EntityWiki.entity_type,
                    EntityWiki.entity_key,
                    EntityWiki.title,
                    EntityWiki.summary_md,
                    EntityWiki.facts_json,
                    EntityWiki.embedding_json,
                    EntityWiki.importance,
                    EntityWiki.access_count,
                    EntityWiki.last_accessed_at,
                    EntityWiki.updated_at,
                )
                .where(EntityWiki.user_id == user_id)
                .order_by(EntityWiki.updated_at.desc())
            )
        ).all()
    )
    if not rows:
        invalidate_wiki_cache(user_id)
        return None

    if len(rows) >= _TO_THREAD_BUILD_THRESHOLD:
        index = await asyncio.to_thread(_build_user_index_from_rows_sync, rows, fingerprint)
    else:
        index = _build_user_index_from_rows_sync(rows, fingerprint)

    old = _INDEX_CACHE.pop(cache_key, None)
    if old is not None:
        _CACHE_TOTAL_BYTES = max(0, _CACHE_TOTAL_BYTES - old.approx_bytes)

    _INDEX_CACHE[cache_key] = index
    _CACHE_TOTAL_BYTES += index.approx_bytes
    _INDEX_CACHE.move_to_end(cache_key)
    _evict_cache_if_needed()
    return index


async def _pgvector_candidate_search(
    db: AsyncSession,
    *,
    user_id: int,
    q_unit: array,
    limit: int,
    allowed_entity_types: set[str] | None = None,
) -> dict[int, float] | None:
    """Native PostgreSQL pgvector HNSW candidate search with iterative scan for tenant filtering."""
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return None
    if _PGVECTOR_CAPABLE.get(bind) is False:
        return None

    q_lit = format_pgvector_literal(q_unit)
    try:
        async with db.begin_nested():
            try:
                await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
            except Exception:
                pass
            if allowed_entity_types:
                sql = text(
                    "SELECT id, 1.0 - (embedding <=> CAST(:qvec AS vector)) AS sim "
                    "FROM pa_entity_wiki "
                    "WHERE user_id = :uid AND embedding IS NOT NULL AND entity_type = ANY(:etypes) "
                    "ORDER BY embedding <=> CAST(:qvec AS vector) "
                    "LIMIT :lim"
                )
                params: dict[str, Any] = {
                    "qvec": q_lit,
                    "uid": user_id,
                    "etypes": sorted(allowed_entity_types),
                    "lim": limit,
                }
            else:
                sql = text(
                    "SELECT id, 1.0 - (embedding <=> CAST(:qvec AS vector)) AS sim "
                    "FROM pa_entity_wiki "
                    "WHERE user_id = :uid AND embedding IS NOT NULL "
                    "ORDER BY embedding <=> CAST(:qvec AS vector) "
                    "LIMIT :lim"
                )
                params = {"qvec": q_lit, "uid": user_id, "lim": limit}
            rows = (await db.execute(sql, params)).all()
        _PGVECTOR_CAPABLE[bind] = True
        if not rows:
            return None
        return {int(r[0]): max(0.0, float(r[1])) for r in rows}
    except Exception as exc:
        logger.debug("pgvector HNSW query unavailable, falling back to in-memory index: %s", exc)
        _PGVECTOR_CAPABLE[bind] = False
        return None


def _score_index_sync(
    *,
    index: _UserWikiIndex,
    q_tokens: set[str],
    q_lower: str,
    q_unit: array | None,
    q_dim: int,
    q_bq: int,
    top_k: int,
    scoring_mode: ScoringMode,
    bq_oversample: int | None,
    allowed_entity_types: set[str] | None,
    pg_sem_by_page_id: dict[int, float] | None,
) -> tuple[list[tuple[float, float, float, float, int]], dict[str, float]]:
    """CPU-bound retrieval & scoring core (safe to execute in asyncio.to_thread)."""
    timings: dict[str, float] = {}
    docs = index.docs
    bq_sigs = index.bq_sigs
    n_live = max(1, index.live_count)
    avg_dl = max(1.0, index.total_doc_len / n_live)
    has_q_substr = bool(q_lower and len(q_lower) >= 2)
    weighted_total = max(1.0, sum(2.0 if len(t) >= 2 else 0.7 for t in q_tokens)) if q_tokens else 1.0

    # 1. Lexical pass: BM25 with IDF (or legacy overlap for ablation)
    t_lex0 = time.perf_counter()
    bm25_scores: dict[int, float] = {}
    legacy_lex_weights: dict[int, float] = {}
    max_possible_bm25 = 0.0

    if q_tokens and scoring_mode not in ("dense_exact", "bq_only", "bq_rerank"):
        postings = index.postings
        for tok in q_tokens:
            doc_idxs = postings.get(tok)
            if not doc_idxs:
                if scoring_mode not in ("lexical_legacy", "linear"):
                    idf_miss = math.log((n_live + 0.5) / 0.5 + 1.0)
                    tok_boost = 1.25 if len(tok) >= 2 else 0.65
                    max_possible_bm25 += (
                        idf_miss * tok_boost * (_BM25_K1 + 1.0) / (1.0 + _BM25_K1 * (1.0 - _BM25_B))
                    )
                continue
            df = len(doc_idxs)
            # Prune ultra-dense single CJK characters at scale (prevents O(N) postings blowup)
            if n_live >= 200 and len(tok) == 1 and (df / n_live) > 0.45:
                continue

            if scoring_mode == "lexical_legacy" or scoring_mode == "linear":
                w = 2.0 if len(tok) >= 2 else 0.7
                for d_idx in doc_idxs:
                    d = docs[d_idx]
                    if d.deleted:
                        continue
                    if allowed_entity_types and d.entity_type not in allowed_entity_types:
                        continue
                    legacy_lex_weights[d_idx] = legacy_lex_weights.get(d_idx, 0.0) + w
            else:
                idf = math.log((n_live - df + 0.5) / (df + 0.5) + 1.0)
                tok_boost = 1.25 if len(tok) >= 2 else 0.65
                eff_idf = idf * tok_boost
                max_possible_bm25 += eff_idf * (_BM25_K1 + 1.0) / (1.0 + _BM25_K1 * (1.0 - _BM25_B))
                for d_idx in doc_idxs:
                    d = docs[d_idx]
                    if d.deleted:
                        continue
                    if allowed_entity_types and d.entity_type not in allowed_entity_types:
                        continue
                    denom = 1.0 + _BM25_K1 * (1.0 - _BM25_B + _BM25_B * (d.doc_len / avg_dl))
                    bm25_scores[d_idx] = bm25_scores.get(d_idx, 0.0) + eff_idf * (_BM25_K1 + 1.0) / denom

    lex_map = legacy_lex_weights if scoring_mode in ("lexical_legacy", "linear") else bm25_scores
    timings["lex_ms"] = round((time.perf_counter() - t_lex0) * 1000.0, 3)

    # 2. Candidate generation (Exact vs PG HNSW vs 1-bit BQ Hamming Shortlist)
    t_bq0 = time.perf_counter()
    bq_hamming: dict[int, int] = {}

    def _allowed(idx: int) -> bool:
        d = docs[idx]
        if d.deleted:
            return False
        if allowed_entity_types and d.entity_type not in allowed_entity_types:
            return False
        return True

    if scoring_mode == "dense_exact":
        same_dim = index.vec_indices_by_dim.get(q_dim, [])
        candidate_indices: list[int] | set[int] = [i for i in same_dim if _allowed(i)]
    elif scoring_mode == "bm25_only" or scoring_mode == "lexical_legacy":
        lex_budget = max(128, top_k * 24)
        if len(lex_map) <= lex_budget:
            candidate_indices = set(lex_map.keys())
        else:
            candidate_indices = set(heapq.nlargest(lex_budget, lex_map, key=lex_map.__getitem__))
        if len(candidate_indices) < top_k:
            for i in range(len(docs)):
                if _allowed(i):
                    candidate_indices.add(i)
                    if len(candidate_indices) >= top_k:
                        break
    elif scoring_mode == "bq_only":
        same_dim = [i for i in index.vec_indices_by_dim.get(q_dim, []) if _allowed(i)]
        budget = bq_oversample or max(top_k, 16)
        chosen = heapq.nsmallest(
            min(budget, len(same_dim)),
            same_dim,
            key=lambda idx: (q_bq ^ bq_sigs[idx]).bit_count(),
        )
        for idx in chosen:
            bq_hamming[idx] = (q_bq ^ bq_sigs[idx]).bit_count()
        candidate_indices = chosen
    elif pg_sem_by_page_id is not None:
        cand_set: set[int] = {i for i in index.profile_indices if _allowed(i)}
        for pid in pg_sem_by_page_id:
            idx = index.id_to_idx.get(pid)
            if idx is not None and _allowed(idx):
                cand_set.add(idx)
        lex_budget = max(128, top_k * 20)
        if len(lex_map) <= lex_budget:
            cand_set.update(lex_map.keys())
        else:
            cand_set.update(heapq.nlargest(lex_budget, lex_map, key=lex_map.__getitem__))
        candidate_indices = cand_set
    elif n_live <= _EXACT_SCAN_THRESHOLD and scoring_mode != "bq_rerank":
        candidate_indices = [i for i in range(len(docs)) if _allowed(i)]
    else:
        cand_set = {i for i in index.profile_indices if _allowed(i)}
        if scoring_mode != "bq_rerank":
            lex_budget = max(128, top_k * 20)
            if len(lex_map) <= lex_budget:
                cand_set.update(lex_map.keys())
            else:
                cand_set.update(heapq.nlargest(lex_budget, lex_map, key=lex_map.__getitem__))

        if q_unit is not None:
            same_dim = index.vec_indices_by_dim.get(q_dim, [])
            default_bq_budget = min(1024, max(192, top_k * 32, int(math.sqrt(n_live) * 6)))
            bq_budget = bq_oversample if bq_oversample is not None else default_bq_budget
            if len(same_dim) <= bq_budget:
                for idx in same_dim:
                    if _allowed(idx):
                        cand_set.add(idx)
            else:
                live_same_dim = (
                    [i for i in same_dim if _allowed(i)]
                    if (allowed_entity_types or len(docs) != n_live)
                    else same_dim
                )
                bq_top = heapq.nsmallest(
                    bq_budget,
                    live_same_dim,
                    key=lambda idx: (q_bq ^ bq_sigs[idx]).bit_count(),
                )
                cand_set.update(bq_top)

        if len(cand_set) < top_k:
            for i in range(len(docs)):
                if _allowed(i):
                    cand_set.add(i)
                    if len(cand_set) >= top_k:
                        break
        candidate_indices = cand_set
    timings["bq_ms"] = round((time.perf_counter() - t_bq0) * 1000.0, 3)

    # 3. Exact Rerank & Fusion (RRF / Linear / Ablation arms) + Ebbinghaus Importance
    t_rr0 = time.perf_counter()
    now = datetime.now(UTC)
    raw_candidates: list[tuple[int, float, float, float, bool]] = []
    # (d_idx, norm_lex, sem, mem_strength, has_sem)

    norm_bm25_denom = max(max_possible_bm25, max(bm25_scores.values(), default=1.0), 1e-6)

    for d_idx in candidate_indices:
        doc = docs[d_idx]
        if doc.deleted:
            continue

        lexical = 0.0
        if scoring_mode in ("lexical_legacy", "linear"):
            raw_w = legacy_lex_weights.get(d_idx, 0.0)
            lexical = min(1.0, raw_w / weighted_total) if raw_w > 0.0 else 0.0
        elif scoring_mode not in ("dense_exact", "bq_only", "bq_rerank"):
            raw_b = bm25_scores.get(d_idx, 0.0)
            lexical = min(1.0, raw_b / norm_bm25_denom) if raw_b > 0.0 else 0.0
        if has_q_substr and q_lower in doc.snippet_lower and scoring_mode not in ("dense_exact", "bq_only", "bq_rerank"):
            lexical = min(1.0, lexical + 0.20)

        semantic = 0.0
        has_semantic = False
        if scoring_mode == "bq_only" and q_dim > 0:
            dist = bq_hamming.get(d_idx, (q_bq ^ doc.bq_sig).bit_count())
            semantic = max(0.0, 1.0 - 2.0 * (dist / q_dim))
            has_semantic = True
        elif scoring_mode not in ("bm25_only", "lexical_legacy"):
            if pg_sem_by_page_id is not None and doc.page_id in pg_sem_by_page_id:
                semantic = pg_sem_by_page_id[doc.page_id]
                has_semantic = True
            elif q_unit is not None and doc.unit_vec is not None and doc.vec_dim == q_dim:
                sim = math.sumprod(q_unit, doc.unit_vec)
                semantic = float(sim) if sim > 0.0 else 0.0
                has_semantic = True

        mem_strength = compute_memory_strength(
            importance=doc.importance,
            access_count=doc.access_count,
            updated_utc=doc.updated_utc,
            last_accessed_utc=doc.last_accessed_utc,
            now_utc=now,
        )
        raw_candidates.append((d_idx, lexical, semantic, mem_strength, has_semantic))

    # Compute rank maps for RRF when scoring_mode == "rrf"
    lex_ranks: dict[int, int] = {}
    sem_ranks: dict[int, int] = {}
    if scoring_mode == "rrf" and raw_candidates:
        lex_sorted = sorted(
            (c for c in raw_candidates if c[1] > 0.0),
            key=lambda c: (c[1], c[3], -docs[c[0]].page_id),
            reverse=True,
        )
        for rank, c in enumerate(lex_sorted, start=1):
            lex_ranks[c[0]] = rank

        sem_sorted = sorted(
            (c for c in raw_candidates if c[4] and c[2] > 0.0),
            key=lambda c: (c[2], c[3], -docs[c[0]].page_id),
            reverse=True,
        )
        for rank, c in enumerate(sem_sorted, start=1):
            sem_ranks[c[0]] = rank

    # Tuple layout for deterministic tie-breaking:
    # (sort_key, score, lex, sem, mem_strength, d_idx)
    scored_rows: list[tuple[tuple[float, float, float, int], float, float, float, float, int]] = []
    rrf_norm = (1.0 / (_RRF_K + 1.0)) * 2.0  # normalize max RRF sum (~0.0328) into [0, 1]

    for d_idx, lexical, semantic, mem_strength, has_semantic in raw_candidates:
        doc = docs[d_idx]
        if scoring_mode in ("dense_exact", "bq_only", "bq_rerank"):
            total = semantic
        elif scoring_mode in ("bm25_only", "lexical_legacy"):
            total = 0.82 * lexical + 0.12 * doc.entity_boost + 0.06 * mem_strength
        elif scoring_mode == "linear":
            age_days = max(0.0, (now - doc.updated_utc).total_seconds() / 86400.0)
            recency_boost = 0.07 / (1.0 + age_days / 14.0)
            if has_semantic:
                total = 0.50 * semantic + 0.35 * lexical + doc.entity_boost + recency_boost
            else:
                total = 0.78 * lexical + doc.entity_boost + recency_boost
        else:
            # Hybrid RRF + Direct Score Calibration + Ebbinghaus Importance
            r_lex = lex_ranks.get(d_idx)
            r_sem = sem_ranks.get(d_idx)
            if has_semantic:
                rrf_val = (1.15 / (_RRF_K + r_sem) if r_sem else 0.0) + (
                    0.85 / (_RRF_K + r_lex) if r_lex else 0.0
                )
                rrf_scaled = min(1.0, rrf_val / rrf_norm)
                direct_mix = 0.55 * semantic + 0.45 * lexical
                total = 0.42 * rrf_scaled + 0.38 * direct_mix + 0.12 * mem_strength + 0.08 * doc.entity_boost
            else:
                rrf_val = (1.0 / (_RRF_K + r_lex)) if r_lex else 0.0
                rrf_scaled = min(1.0, rrf_val / (1.0 / (_RRF_K + 1.0)))
                total = 0.40 * rrf_scaled + 0.42 * lexical + 0.10 * mem_strength + 0.08 * doc.entity_boost

        s_round = round(total, 4)
        tie_key = (s_round, round(mem_strength, 4), doc.updated_utc.timestamp(), -doc.page_id)
        scored_rows.append(
            (tie_key, s_round, round(lexical, 4), round(semantic, 4), round(mem_strength, 4), d_idx)
        )

    top_rows = heapq.nlargest(top_k, scored_rows, key=lambda r: r[0])
    timings["rerank_ms"] = round((time.perf_counter() - t_rr0) * 1000.0, 3)

    result = [(r[1], r[2], r[3], r[4], r[5]) for r in top_rows]
    return result, timings


async def search_relevant_wiki(
    db: AsyncSession,
    *,
    user_id: int,
    query: str,
    top_k: int = 6,
    embedder: EmbeddingService | None = None,
    query_embedding: list[float] | None = None,
    scoring_mode: ScoringMode = "rrf",
    bq_oversample: int | None = None,
    allowed_entity_types: set[str] | None = None,
    adaptive: bool = False,
    min_k: int = 0,
    expand_links: bool = True,
    max_link_hops: int = 2,
    timing_out: dict[str, float] | None = None,
) -> list[WikiSearchHit]:
    """Production 3-signal hybrid retrieval engine:
    - O(1) UserWikiMeta revision check (fallback to covering index)
    - Compact float32 memory-bounded LRU index with incremental O(1) write patching
    - True BM25 (IDF + length norm) + 1-bit BQ Hamming / PG pgvector HNSW + math.sumprod exact rerank
    - RRF fusion + Ebbinghaus importance/recency + optional Adaptive TopK score-gap pruning
    - Tenant defense-in-depth hydration (WHERE id IN (...) AND user_id = :uid)
    """
    if top_k <= 0:
        return []

    t_fp0 = time.perf_counter()
    index = await _get_or_build_user_index(db, user_id)
    fp_ms = round((time.perf_counter() - t_fp0) * 1000.0, 3)
    if index is None or index.live_count == 0:
        return []

    q_vec = query_embedding
    if q_vec is None and embedder is not None and embedder.enabled and query.strip():
        q_vec = await embedder.embed_text(query)

    q_unit = normalize_vector_f32(q_vec) if q_vec else None
    q_dim = len(q_unit) if q_unit is not None else 0
    q_bq = binary_quantize_vector(q_unit) if q_unit is not None else 0

    q_tokens = tokenize_mixed(query)
    q_lower = query.strip().lower()

    # Use native PostgreSQL pgvector HNSW when running on PG with pgvector enabled
    pg_sem_map: dict[int, float] | None = None
    if q_unit is not None and scoring_mode in ("rrf", "linear", "dense_exact", "bq_rerank"):
        pg_limit = bq_oversample or max(64, top_k * 12)
        pg_sem_map = await _pgvector_candidate_search(
            db,
            user_id=user_id,
            q_unit=q_unit,
            limit=pg_limit,
            allowed_entity_types=allowed_entity_types,
        )

    # Offload CPU-heavy scoring at large scale so FastAPI asyncio event loop stays responsive
    score_kwargs = dict(
        index=index,
        q_tokens=q_tokens,
        q_lower=q_lower,
        q_unit=q_unit,
        q_dim=q_dim,
        q_bq=q_bq,
        top_k=top_k,
        scoring_mode=scoring_mode,
        bq_oversample=bq_oversample,
        allowed_entity_types=allowed_entity_types,
        pg_sem_by_page_id=pg_sem_map,
    )
    if index.live_count >= _TO_THREAD_SCORE_THRESHOLD:
        top_scored, inner_timings = await asyncio.to_thread(_score_index_sync, **score_kwargs)
    else:
        top_scored, inner_timings = _score_index_sync(**score_kwargs)

    if not top_scored:
        return []

    # Hydrate ONLY top_k live ORM rows with explicit user_id tenant defense-in-depth
    t_hy0 = time.perf_counter()
    docs = index.docs
    top_ids = [docs[d_idx].page_id for _, _, _, _, d_idx in top_scored]
    live_pages = list(
        (
            await db.scalars(
                select(EntityWiki).where(
                    EntityWiki.id.in_(top_ids),
                    EntityWiki.user_id == user_id,
                )
            )
        ).all()
    )
    page_by_id = {p.id: p for p in live_pages}
    hy_ms = round((time.perf_counter() - t_hy0) * 1000.0, 3)

    if timing_out is not None:
        timing_out["fingerprint_ms"] = fp_ms
        timing_out.update(inner_timings)
        timing_out["hydrate_ms"] = hy_ms

    hits: list[WikiSearchHit] = []
    for score, lex_score, sem_score, mem_strength, d_idx in top_scored:
        doc = docs[d_idx]
        page = page_by_id.get(doc.page_id)
        if page is None:
            continue
        # Record in-memory access reinforcement (zero extra write amplification on hot read path)
        doc.access_count += 1
        doc.last_accessed_utc = datetime.now(UTC)
        matched = (
            sorted(q_tokens & tokenize_mixed(_page_searchable_text(page)))[:8]
            if q_tokens
            else []
        )
        hits.append(
            WikiSearchHit(
                page=page,
                score=score,
                lexical_score=lex_score,
                semantic_score=sem_score,
                matched_terms=matched,
                memory_strength=mem_strength,
            )
        )

    if adaptive:
        hits = select_adaptive_wiki_hits(hits, min_k=min_k, max_k=top_k)

    # P1: Optional 1-hop bidirectional Wiki link expansion (strictly enforcing namespace & tenant isolation)
    if expand_links and max_link_hops > 0 and hits:
        seen_ids = {h.page.id for h in hits}
        seen_refs = {make_wiki_ref(h.page.entity_type, h.page.entity_key) for h in hits}
        candidate_links: list[tuple[str, str, float]] = []  # (target_ref, parent_ref, parent_score)
        queued_refs: set[str] = set()
        for h in hits[:3]:
            parent_ref = make_wiki_ref(h.page.entity_type, h.page.entity_key)
            for raw_ref in getattr(h.page, "linked_keys", None) or []:
                parsed = parse_wiki_ref(str(raw_ref))
                if parsed is None:
                    continue
                tgt_type, tgt_key = parsed
                if allowed_entity_types is not None and tgt_type not in allowed_entity_types:
                    continue
                canon = make_wiki_ref(tgt_type, tgt_key)
                if canon in seen_refs or canon in queued_refs:
                    continue
                queued_refs.add(canon)
                candidate_links.append((canon, parent_ref, h.score))
                if len(candidate_links) >= max_link_hops:
                    break
            if len(candidate_links) >= max_link_hops:
                break

        if candidate_links:
            target_pairs = [parse_wiki_ref(ref) for ref, _, _ in candidate_links]
            types_set = {p[0] for p in target_pairs if p is not None}
            keys_set = {p[1] for p in target_pairs if p is not None}
            linked_rows = list(
                (
                    await db.scalars(
                        select(EntityWiki).where(
                            EntityWiki.user_id == user_id,
                            EntityWiki.entity_type.in_(types_set),
                            EntityWiki.entity_key.in_(keys_set),
                        )
                    )
                ).all()
            )
            linked_by_ref = {
                make_wiki_ref(p.entity_type, p.entity_key): p for p in linked_rows
            }
            for canon, parent_ref, parent_score in candidate_links:
                linked_page = linked_by_ref.get(canon)
                if linked_page is None or linked_page.id in seen_ids:
                    continue
                if (linked_page.facts_json or {}).get("archived") is True:
                    continue
                seen_ids.add(linked_page.id)
                hits.append(
                    WikiSearchHit(
                        page=linked_page,
                        score=round(max(0.15, parent_score * 0.72), 4),
                        lexical_score=0.0,
                        semantic_score=0.0,
                        matched_terms=[f"link:{parent_ref}"],
                        memory_strength=float(getattr(linked_page, "importance", 0.7) or 0.7),
                        via_link_from=parent_ref,
                    )
                )

    return hits
