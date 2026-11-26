from __future__ import annotations

import asyncio
import math
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import func, select

from app.config import Settings
from app.db.models import Conversation, EntityWiki, Message, User, UserWikiMeta, utc_now
from app.db.session import dispose_db, get_session_factory
from app.graph.supervisor import BoundedMemorySaver
from app.main import create_app
from app.memory.context_budget import (
    ContextBudgetPlanner,
    count_tokens,
    select_adaptive_wiki_hits,
)
from app.memory.conversation_memory import compact_conversation_if_needed
from app.memory.embeddings import EmbeddingService, normalize_vector_f32
from app.memory.explicit_commands import execute_explicit_memory_command
from app.memory.extractor import (
    ExtractedFactUpdate,
    apply_extracted_facts,
    extract_implicit_facts_rules,
)
from app.memory.importance import compute_memory_strength
from app.memory.retrieval import (
    _INDEX_CACHE,
    _bind_token,
    _pgvector_candidate_search,
    search_relevant_wiki,
)
from app.memory.wiki_store import get_entity_page, upsert_entity_page
from app.security.auth import create_access_token


def test_negation_guard_and_importance_and_bounded_memory_saver():
    # Negation guard: must NOT extract Shanghai as home_city
    assert extract_implicit_facts_rules("我不是住在上海，只是明天去上海出差") == []
    assert extract_implicit_facts_rules("我并不常驻北京，不要合租") == []
    # Positive extraction still works
    pos = extract_implicit_facts_rules("我住在杭州西湖区，租房预算4500整租")
    by_t = {u.entity_type: u.facts for u in pos}
    assert by_t["user_profile"]["home_city"] == "杭州"
    assert by_t["rental_case"]["budget_max"] == 4500

    # Ebbinghaus importance + access reinforcement
    now = datetime.now(UTC)
    s_high = compute_memory_strength(
        importance=0.95,
        access_count=12,
        updated_utc=now - timedelta(days=20),
        last_accessed_utc=now - timedelta(days=1),
        now_utc=now,
    )
    s_low = compute_memory_strength(
        importance=0.30,
        access_count=0,
        updated_utc=now - timedelta(days=20),
        last_accessed_utc=None,
        now_utc=now,
    )
    assert s_high > s_low + 0.4

    # BoundedMemorySaver LRU eviction
    saver = BoundedMemorySaver(max_threads=16)
    for i in range(25):
        cfg = {"configurable": {"thread_id": f"thr_{i}", "checkpoint_ns": ""}}
        saver.put(
            cfg,
            {"id": f"cp_{i}", "v": 1, "ts": "2026-01-01T00:00:00Z", "channel_values": {}, "channel_versions": {}, "versions_seen": {}},
            {"source": "input", "step": 1, "writes": {}},
            {},
        )
    assert len(saver._thread_lru) == 16
    assert "thr_0" not in saver._thread_lru
    assert "thr_24" in saver._thread_lru


def test_dynamic_token_budget_and_adaptive_topk():
    planner = ContextBudgetPlanner(total_budget=512, system_reserve=128, min_recent=4)
    recent = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"第{i}轮对话内容：讨论西湖区租房合同押金条款与高铁行程细节" * 3}
        for i in range(12)
    ]
    wiki = [
        {"entity_type": "rental_case", "title": f"合同档案#{i}", "summary": "合同条款摘要：提前退租押金与维修义务说明" * 4}
        for i in range(6)
    ]
    packed = planner.pack(
        user_query="请帮我核对押金条款",
        recent_messages=recent,
        wiki_items=wiki,
        session_summary_md="早期核心约束：必须核验房东不动产权证原件与押一付一约定。",
    )
    assert packed.total_tokens <= 512 - 128
    assert len(packed.recent_messages) >= 4
    assert "不动产权证原件" in packed.session_summary
    assert len(packed.wiki_items) >= 1
    assert count_tokens(packed.render_wiki_block()) > 0

    # Adaptive TopK: drops noise when relevance < floor
    class _FakeHit:
        def __init__(self, score: float, lex: float, sem: float) -> None:
            self.score = score
            self.lexical_score = lex
            self.semantic_score = sem

    noise_hits = [_FakeHit(0.18, 0.0, 0.0), _FakeHit(0.12, 0.01, 0.0)]
    assert select_adaptive_wiki_hits(noise_hits, min_k=0, max_k=6) == []

    real_hits = [
        _FakeHit(0.88, 0.85, 0.90),
        _FakeHit(0.76, 0.70, 0.78),
        _FakeHit(0.22, 0.12, 0.15),  # drops sharply below 0.48 * 0.88
    ]
    kept = select_adaptive_wiki_hits(real_hits, min_k=0, max_k=6)
    assert len(kept) == 2


@pytest.mark.asyncio
async def test_rolling_compaction_watermark_and_authority_conflict(tmp_path: Path):
    db_file = tmp_path / "compact_auth.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
    )
    app = create_app(settings_override=settings)
    async with app.router.lifespan_context(app):
        factory = get_session_factory()
        async with factory() as db:
            db.add(User(id=401, nickname="compact_user"))
            conv = Conversation(user_id=401, agent_key="supervisor", title="长对话", thread_id="thr_c1")
            db.add(conv)
            await db.flush()

            # Insert 22 messages; message #1 carries an early critical anchor fact
            db.add(Message(conversation_id=conv.id, user_id=401, role="user", content="早期核心约束：房东必须提供不动产权证原件"))
            for i in range(2, 23):
                db.add(Message(conversation_id=conv.id, user_id=401, role="user" if i % 2 else "assistant", content=f"普通讨论第{i}条消息内容"))
            await db.commit()

            # First compaction triggers (22 >= 20)
            p1 = await compact_conversation_if_needed(
                db, user_id=401, conversation_id=conv.id, threshold=20, keep_recent=10, compact_step=8
            )
            await db.commit()
            assert p1 is not None
            assert p1.version == 1
            assert "不动产权证原件" in p1.summary_md
            rev1 = await db.scalar(select(UserWikiMeta.revision).where(UserWikiMeta.user_id == 401))

            # Add 2 messages -> delta=2 < step=8 -> MUST skip compaction & NOT bump revision!
            for i in range(23, 25):
                db.add(Message(conversation_id=conv.id, user_id=401, role="user", content=f"新增消息{i}"))
            await db.commit()
            p2 = await compact_conversation_if_needed(
                db, user_id=401, conversation_id=conv.id, threshold=20, keep_recent=10, compact_step=8
            )
            assert p2 is None
            rev2 = await db.scalar(select(UserWikiMeta.revision).where(UserWikiMeta.user_id == 401))
            assert rev2 == rev1

            # Add 12 more messages (25..36) -> total=36, keep_recent=10 -> messages 25..26 age into L2!
            for i in range(25, 37):
                db.add(Message(conversation_id=conv.id, user_id=401, role="user", content=f"后期新话题消息{i}"))
            await db.commit()
            p3 = await compact_conversation_if_needed(
                db, user_id=401, conversation_id=conv.id, threshold=20, keep_recent=10, compact_step=8
            )
            await db.commit()
            assert p3 is not None
            assert p3.version == 2
            assert "不动产权证原件" in p3.summary_md
            assert "后期新话题消息" in p3.summary_md

            # Authority-gated conflict resolution: user_edit(100) cannot be overwritten by auto_extract(60)
            await upsert_entity_page(
                db,
                user_id=401,
                entity_type="user_profile",
                entity_key="default",
                title="个人基础画像",
                summary_md="- 常驻城市：杭州",
                facts_json={"home_city": "杭州"},
                source_tag="user_edit",
            )
            await db.commit()

            _, conflicts = await apply_extracted_facts(
                db,
                user_id=401,
                updates=[
                    ExtractedFactUpdate(
                        entity_type="user_profile",
                        entity_key="default",
                        title="个人基础画像",
                        facts={"home_city": "上海"},
                        source_tag="auto_extract",
                    )
                ],
            )
            await db.commit()
            prof = await get_entity_page(db, user_id=401, entity_type="user_profile", entity_key="default")
            assert prof is not None
            assert prof.facts_json["home_city"] == "杭州"
            assert any(c.get("resolution") == "blocked_low_authority" for c in conflicts)
    await dispose_db()


@pytest.mark.asyncio
async def test_concurrent_wiki_cas_incremental_patch_namespace_and_pii(tmp_path: Path):
    db_file = tmp_path / "cas_patch.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
    )
    app = create_app(settings_override=settings)
    async with app.router.lifespan_context(app):
        factory = get_session_factory()
        async with factory() as db:
            db.add(User(id=501, nickname="cas_user"))
            await db.commit()

        # 1. 15 concurrent first-writes to the exact same Wiki key -> 0 IntegrityError, 1 row!
        async def _writer(i: int) -> None:
            async with factory() as s:
                await upsert_entity_page(
                    s,
                    user_id=501,
                    entity_type="rental_case",
                    entity_key="concurrent:same",
                    title="并发租房档案",
                    summary_md=f"- 并发写入 {i}",
                    facts_json={f"k_{i}": i},
                    source_tag="legal_agent",
                )
                await s.commit()

        await asyncio.gather(*(_writer(i) for i in range(15)))

        async with factory() as db:
            cnt = await db.scalar(
                select(func.count(EntityWiki.id)).where(
                    EntityWiki.user_id == 501,
                    EntityWiki.entity_key == "concurrent:same",
                )
            )
            assert cnt == 1

            # 2. Populate index cache, then verify incremental patch updates cache IN-PLACE (no full rebuild)
            hits0 = await search_relevant_wiki(db, user_id=501, query="并发租房档案", top_k=3)
            assert len(hits0) == 1
            ckey = (_bind_token(db), 501)
            cached_obj_before = _INDEX_CACHE.get(ckey)
            assert cached_obj_before is not None

            await upsert_entity_page(
                db,
                user_id=501,
                entity_type="user_note",
                entity_key="note:tea",
                title="饮品备忘",
                summary_md="- 喜欢无糖茉莉花茶",
                facts_json={"drink": "茉莉花茶"},
                source_tag="explicit_remember",
            )
            await db.commit()

            # Same _UserWikiIndex instance patched in-place & immediately searchable
            assert _INDEX_CACHE.get(ckey) is cached_obj_before
            hits_tea = await search_relevant_wiki(db, user_id=501, query="无糖茉莉花茶", top_k=3)
            assert any(h.page.entity_key == "note:tea" for h in hits_tea)

            # 3. Namespace isolation: custom agent without rental_case permission sees ZERO rental_case
            restricted = await search_relevant_wiki(
                db,
                user_id=501,
                query="并发租房档案",
                top_k=5,
                allowed_entity_types={"user_profile", "user_note"},
            )
            assert all(h.page.entity_type != "rental_case" for h in restricted)

            # 4. Explicit remember masks PII before storage
            res = await execute_explicit_memory_command(
                db, user_id=501, action="remember", target_text="房东备用手机号13812345678"
            )
            await db.commit()
            assert "13812345678" not in res.reply

            # 5. API DELETE syncs revision & removes page from search immediately
            token = create_access_token(501)
            tea_page = await get_entity_page(db, user_id=501, entity_type="user_note", entity_key="note:tea")
            assert tea_page is not None

        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            del_r = await client.delete(
                f"/api/v1/wiki/{tea_page.id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert del_r.status_code == 200

        async with factory() as db:
            hits_after_del = await search_relevant_wiki(db, user_id=501, query="无糖茉莉花茶", top_k=3)
            assert all(h.page.entity_key != "note:tea" for h in hits_after_del)
    await dispose_db()


@pytest.mark.asyncio
async def test_pgvector_sql_generation_and_embedding_query_cache():
    # 1. Verify EmbeddingService LRU query cache
    settings = Settings(llm_api_key="fake-key", embedding_enabled=True, embedding_dimensions=4)
    svc = EmbeddingService(settings)
    fake_resp = MagicMock()
    fake_resp.raise_for_status = MagicMock()
    fake_resp.json = MagicMock(return_value={"data": [{"embedding": [0.1, 0.2, 0.3, 0.4]}]})
    svc._http.post = AsyncMock(return_value=fake_resp)

    v1 = await svc.embed_text("杭州租房预算")
    v2 = await svc.embed_text("杭州租房预算")
    assert v1 == v2 and svc.cache_misses == 1 and svc.cache_hits == 1
    assert svc._http.post.await_count == 1
    await svc.aclose()

    # 2. Verify PostgreSQL pgvector HNSW SQL query branch executes `<=>` with iterative_scan
    executed_sqls: list[str] = []

    class _FakeNested:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeBind:
        dialect = type("D", (), {"name": "postgresql"})()

    class _FakeRes:
        def all(self):
            return [(1001, 0.91), (1002, 0.84)]

    class _FakePGSession:
        def get_bind(self):
            return _FakeBind()

        def begin_nested(self):
            return _FakeNested()

        async def execute(self, stmt, params=None):
            executed_sqls.append(str(stmt))
            return _FakeRes()

    q_u = normalize_vector_f32([1.0, 0.0, 0.0, 0.0])
    assert q_u is not None
    out = await _pgvector_candidate_search(
        _FakePGSession(),  # type: ignore[arg-type]
        user_id=7,
        q_unit=q_u,
        limit=32,
        allowed_entity_types={"rental_case", "user_profile"},
    )
    assert out == {1001: 0.91, 1002: 0.84}
    assert any("hnsw.iterative_scan" in s for s in executed_sqls)
    assert any("embedding <=> CAST(:qvec AS vector)" in s for s in executed_sqls)
