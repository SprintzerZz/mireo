from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import update

from app.config import Settings
from app.db.models import EntityWiki
from app.db.session import get_session_factory
from app.main import create_app
from app.memory.retrieval import search_relevant_wiki
from app.memory.wiki_lint import run_wiki_lint
from app.memory.wiki_store import get_entity_page, upsert_entity_page


@pytest.mark.asyncio
async def test_p1_bidirectional_links_1hop_expansion_and_namespace_isolation(tmp_path: Path):
    db_file = tmp_path / "p1_links.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        llm_api_key="",
    )
    app = create_app(settings_override=settings)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post(
                "/api/v1/auth/dev-login",
                json={"phone": "13911112222", "nickname": "图谱测试"},
            )
            assert login.status_code == 200
            uid = int(login.json()["user_id"])
            hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # 1. Create target page (travel_profile)
            r1 = await client.put(
                "/api/v1/wiki/travel_profile/hangzhou_commute",
                headers=hdr,
                json={
                    "title": "杭州早高峰通勤备忘",
                    "summary_md": "地铁2号线直达学院路，全程约25分钟。",
                    "facts_json": {"metro_line": "2号线"},
                },
            )
            assert r1.status_code == 200

            # 2. Create rental page referencing target via Obsidian [[type:key]] inline syntax
            r2 = await client.put(
                "/api/v1/wiki/rental_case/cuiyuan_101",
                headers=hdr,
                json={
                    "title": "翠苑三区101室租房合同",
                    "summary_md": "月租4200元，押一付三，通勤参考 [[travel_profile:hangzhou_commute]]。",
                    "facts_json": {"rent": 4200, "district": "西湖区"},
                },
            )
            assert r2.status_code == 200
            assert "travel_profile:hangzhou_commute" in r2.json()["linked_keys"]

            # 3. Verify automatic bidirectional backlink on target page
            pages = (await client.get("/api/v1/wiki", headers=hdr)).json()
            commute = next(p for p in pages if p["entity_key"] == "hangzhou_commute")
            assert "rental_case:cuiyuan_101" in commute["linked_keys"]

            # 4. Hybrid search with 1-hop link expansion pulls in linked commute page
            hits = (
                await client.get(
                    "/api/v1/wiki/search",
                    headers=hdr,
                    params={"q": "翠苑三区租房合同", "top_k": 1, "expand_links": "true"},
                )
            ).json()
            keys = [h["entity_key"] for h in hits]
            assert "cuiyuan_101" in keys
            assert "hangzhou_commute" in keys
            linked_hit = next(h for h in hits if h["entity_key"] == "hangzhou_commute")
            assert linked_hit["via_link_from"] == "rental_case:cuiyuan_101"

            # 5. Namespace isolation: custom agent allowed only {"rental_case"} MUST NOT leak travel_profile via 1-hop
            factory = get_session_factory()
            async with factory() as db:
                scoped_hits = await search_relevant_wiki(
                    db,
                    user_id=uid,
                    query="翠苑三区租房合同",
                    top_k=1,
                    allowed_entity_types={"rental_case"},
                    expand_links=True,
                )
                assert all(h.page.entity_type == "rental_case" for h in scoped_hits)

            # 6. GET /api/v1/wiki/index compiles LLM-Wiki style index.md
            idx_resp = await client.get("/api/v1/wiki/index", headers=hdr)
            assert idx_resp.status_code == 200
            idx_data = idx_resp.json()
            assert idx_data["page_count"] == 2
            assert idx_data["edge_count"] == 1
            assert "[[rental_case:cuiyuan_101]]" in idx_data["index_md"]
            assert "[[travel_profile:hangzhou_commute]]" in idx_data["index_md"]


@pytest.mark.asyncio
async def test_p0_l4_wiki_lint_repairs_graph_archives_trips_merges_dups_and_flags_conflicts(
    tmp_path: Path,
):
    db_file = tmp_path / "p0_lint.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        llm_api_key="",
    )
    app = create_app(settings_override=settings)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post(
                "/api/v1/auth/dev-login",
                json={"phone": "13933334444", "nickname": "Lint测试"},
            )
            uid = int(login.json()["user_id"])
            hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

            factory = get_session_factory()
            async with factory() as db:
                # A. Two pages with conflicting `home_city`
                p_prof = await upsert_entity_page(
                    db,
                    user_id=uid,
                    entity_type="user_profile",
                    entity_key="default",
                    title="个人基础画像",
                    summary_md="- 常驻城市：北京",
                    facts_json={"home_city": "北京"},
                    source_tag="user_edit",
                )
                await upsert_entity_page(
                    db,
                    user_id=uid,
                    entity_type="rental_case",
                    entity_key="preferences",
                    title="租房偏好",
                    summary_md="- 搬到上海工作，看房预算5000",
                    facts_json={"home_city": "上海", "budget_max": 5000},
                    linked_keys=["user_profile:default", "user_note:deleted_ghost"],
                    sync_backlinks=False,  # intentionally leave asymmetric backlink + broken link for Lint!
                    source_tag="auto_extract",
                )

                # B. Stale 12306 trip from 20 days ago
                old_depart = (datetime.now(UTC) - timedelta(days=20)).isoformat()
                await upsert_entity_page(
                    db,
                    user_id=uid,
                    entity_type="travel_profile",
                    entity_key="trip:G31:20261110",
                    title="12306 行程 · G31 (北京南→杭州东)",
                    summary_md="- 旧行程 G31",
                    facts_json={"train_no": "G31", "depart_time": old_depart},
                    source_tag="secretary_agent",
                )

                # C. Two near-duplicate user_note pages (Jaccard >= 0.80)
                await upsert_entity_page(
                    db,
                    user_id=uid,
                    entity_type="user_note",
                    entity_key="note_old",
                    title="租房签约注意事项清单",
                    summary_md="签约前务必核验不动产权证原件、房东身份证原件以及水电表底数拍照留证。",
                    source_tag="user_edit",
                )
                await upsert_entity_page(
                    db,
                    user_id=uid,
                    entity_type="user_note",
                    entity_key="note_new",
                    title="租房签约注意事项清单",
                    summary_md="签约前务必核验不动产权证原件、房东身份证原件以及水电表底数拍照留证，切勿私下转定金。",
                    source_tag="user_edit",
                )
                # Ensure p_prof has empty linked_keys so backlink repair is verified cleanly
                await db.execute(
                    update(EntityWiki)
                    .where(EntityWiki.id == p_prof.id)
                    .values(linked_keys=[])
                )
                await db.commit()

            # 1. Dry-run lint reports all issues without mutating DB
            dry_resp = await client.post(
                "/api/v1/wiki/lint",
                headers=hdr,
                params={"apply_fixes": "false"},
            )
            assert dry_resp.status_code == 200
            dry = dry_resp.json()
            codes = {i["code"] for i in dry["issues"]}
            assert "broken_link" in codes
            assert "missing_backlink" in codes
            assert "stale_trip" in codes
            assert "duplicate_note" in codes
            assert "cross_page_conflict" in codes
            assert dry["broken_links_pruned"] == 0

            # 2. Live lint applies safe repairs & preserves authoritative conflict warning
            live_resp = await client.post(
                "/api/v1/wiki/lint",
                headers=hdr,
                params={"apply_fixes": "true"},
            )
            assert live_resp.status_code == 200
            live = live_resp.json()
            assert live["broken_links_pruned"] == 1
            assert live["backlinks_repaired"] >= 1
            assert live["stale_trips_archived"] == 1
            assert live["duplicate_notes_merged"] == 1
            assert live["conflicts_detected"] >= 1

            async with factory() as db:
                prof = await get_entity_page(
                    db, user_id=uid, entity_type="user_profile", entity_key="default"
                )
                prefs = await get_entity_page(
                    db, user_id=uid, entity_type="rental_case", entity_key="preferences"
                )
                trip = await get_entity_page(
                    db, user_id=uid, entity_type="travel_profile", entity_key="trip:G31:20261110"
                )
                assert prof is not None and prefs is not None and trip is not None
                # Broken link pruned & reverse backlink repaired
                assert "user_note:deleted_ghost" not in prefs.linked_keys
                assert "rental_case:preferences" in prof.linked_keys
                # Stale trip archived & importance lowered
                assert trip.facts_json.get("archived") is True
                assert trip.importance <= 0.25
                # Authoritative user_edit home_city preserved, conflict flagged in _lint_warnings
                assert prof.facts_json["home_city"] == "北京"
                assert prof.facts_json.get("_lint_warnings")

                # Re-running lint now has zero broken links / stale trips / dups
                second = await run_wiki_lint(db, user_id=uid, settings=settings, apply_fixes=True)
                assert second.broken_links_pruned == 0
                assert second.stale_trips_archived == 0
                assert second.duplicate_notes_merged == 0

            # 3. Manual consolidation endpoint includes lint_report
            cons = (await client.post("/api/v1/wiki/consolidate", headers=hdr)).json()
            assert "lint_report" in cons
            assert cons["lint_report"]["pages_scanned"] >= 3
