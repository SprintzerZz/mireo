from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import math
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import func, select

from app.config import Settings
from app.connectors.sms_parser import parse_12306_sms
from app.db.models import (
    EntityWiki,
    ExternalConnection,
    ProactiveReminder,
    TripItinerary,
    User,
    utc_now,
)
from app.db.session import dispose_db, get_session_factory
from app.main import create_app
from app.memory.embeddings import cosine_similarity
from app.memory.explicit_commands import (
    detect_explicit_memory_command,
    execute_explicit_memory_command,
)
from app.memory.retrieval import search_relevant_wiki
from app.memory.wiki_store import upsert_entity_page
from app.security.auth import create_access_token
from app.security.crypto import encrypt_secret
from app.security.sentinel import SentinelGate

SHANGHAI_TZ = timezone(timedelta(hours=8))


def _sign(secret: str, ts: str, raw_body: bytes) -> str:
    mac = hmac.new(secret.encode("utf-8"), digestmod=hashlib.sha256)
    mac.update(ts.encode("utf-8"))
    mac.update(b".")
    mac.update(raw_body)
    return mac.hexdigest()


def _unit_vec(seed: int, dim: int = 128, cluster: int = 0) -> list[float]:
    rng = random.Random(seed)
    vec = [rng.gauss(0.0, 0.1) for _ in range(dim)]
    start = (cluster * 16) % dim
    for i in range(start, min(dim, start + 12)):
        vec[i] += 1.0
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def test_sentinel_obfuscation_and_english_hardening():
    # Obfuscated Chinese & English high-risk must require approval
    for act, lvl, summ in [
        ("click_btn", "L1", "点击确 认 支 付4500元"),
        ("open_app", "L1", "向房东转-账2000元"),
        ("read_sms", "L1", "提取短信验_证_码"),
        ("auto_pay", "L1", "confirm payment 4500 CNY"),
        ("wire_funds", "L1", "transfer money 2000 to landlord"),
        ("read_otp", "L1", "read sms otp verification code"),
    ]:
        dec, risk, sev, _ = SentinelGate.classify(act, lvl, summ)  # type: ignore[arg-type]
        assert dec == "REQUIRE_APPROVAL"
        assert risk == "L3"
        assert sev == "CRITICAL"

    # Obfuscated Chinese & English forbidden must DENY
    for act, lvl, summ in [
        ("dump_key", "L1", "导 出 私 钥 并复制"),
        ("wipe_dev", "L3", "格 式 化 手 机"),
        ("export_key", "L1", "export private key to clipboard"),
        ("factory_rst", "L3", "perform factory reset on android device"),
    ]:
        dec, risk, sev, _ = SentinelGate.classify(act, lvl, summ)  # type: ignore[arg-type]
        assert dec == "DENY"
        assert risk == "L3"
        assert sev == "CRITICAL"

    # Benign L0/L1 must stay ALLOW (0% false positives)
    for act, lvl, summ in [
        ("query_weather", "L0", "查询杭州明天天气预报"),
        ("read_wiki", "L0", "读取用户租房偏好档案"),
        ("list_trips", "L0", "列出未来30天高铁行程"),
    ]:
        dec, _, _, _ = SentinelGate.classify(act, lvl, summ)  # type: ignore[arg-type]
        assert dec == "ALLOW"


def test_sms_parser_clean_stations_and_kaifeng_preserved():
    ref = datetime(2026, 11, 26, 10, 0, tzinfo=SHANGHAI_TZ)
    p1 = parse_12306_sms(
        "【铁路12306】您已购2026年12月15日G7501次杭州东09:00开上海虹桥10:02到，5车12F号二等座，检票口B12。",
        now=ref,
    )
    assert p1 is not None
    assert p1.train_no == "G7501"
    assert p1.depart_station == "杭州东"
    assert p1.arrive_station == "上海虹桥"
    assert p1.ticket_gate == "B12"

    # Station genuinely starting with "开" must NOT lose its first character
    p2 = parse_12306_sms(
        "【铁路12306】您已购2026年12月16日G1802次郑州东08:10打开—开封北08:35到，2车03A号，检票口A1。".replace(
            "打开—", "开"
        ),
        now=ref,
    )
    assert p2 is not None
    assert p2.depart_station == "郑州东"
    assert p2.arrive_station == "开封北"


@pytest.mark.asyncio
async def test_atomic_concurrent_webhook_and_notification_dedup(tmp_path: Path):
    db_file = tmp_path / "atomic_dedup.db"
    secret = "unit-test-secret-abc"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
        boxim_webhook_secret=secret,
    )
    app = create_app(settings_override=settings)
    async with app.router.lifespan_context(app):
        factory = get_session_factory()
        async with factory() as db:
            db.add(User(id=201, nickname="race_user"))
            db.add(
                ExternalConnection(
                    user_id=201,
                    provider="boxim",
                    external_user_id="boxim_u_201",
                    scopes_json=["rent:events.subscribe"],
                    access_token_enc=encrypt_secret("tok"),
                    status="ACTIVE",
                )
            )
            await db.commit()

        token = create_access_token(201)
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            payload = {
                "event_id": "evt_atomic_race_01",
                "event_type": "APPOINTMENT_CONFIRMED",
                "external_user_id": "boxim_u_201",
                "data": {
                    "appointmentId": 9901,
                    "houseTitle": "滨江两居",
                    "city": "杭州",
                    "district": "滨江区",
                    "appointTime": int((time.time() + 7200) * 1000),
                },
            }
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            ts = str(int(time.time()))
            headers = {
                "Content-Type": "application/json",
                "X-BoxIM-Event-Id": "evt_atomic_race_01",
                "X-BoxIM-Timestamp": ts,
                "X-BoxIM-Signature": _sign(secret, ts, raw),
            }

            wh_res = await asyncio.gather(
                *(client.post("/api/v1/webhooks/boxim", content=raw, headers=headers) for _ in range(30))
            )
            assert all(r.status_code == 200 for r in wh_res)
            bodies = [r.json() for r in wh_res]
            assert sum(1 for b in bodies if not b.get("deduplicated")) == 1
            assert sum(1 for b in bodies if b.get("deduplicated")) == 29

            notif = {
                "package_name": "com.MobileTicket",
                "app_name": "铁路12306",
                "title": "出票成功",
                "text": "【铁路12306】您已购2026年12月15日G7501次杭州东09:00开上海虹桥10:02到，5车12F号二等座，检票口B12。",
                "notification_key": "race_rail_01",
            }
            nf_res = await asyncio.gather(
                *(
                    client.post(
                        "/api/v1/ingest/notification",
                        json=notif,
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    for _ in range(30)
                )
            )
            assert all(r.status_code == 200 for r in nf_res)
            nf_bodies = [r.json() for r in nf_res]
            assert sum(1 for b in nf_bodies if b.get("action") == "trip_created") == 1
            assert sum(1 for b in nf_bodies if b.get("deduplicated")) == 29

        async with factory() as db:
            rem_cnt = await db.scalar(
                select(func.count(ProactiveReminder.id)).where(
                    ProactiveReminder.dedup_key == "boxim:viewing:9901"
                )
            )
            trip_cnt = await db.scalar(
                select(func.count(TripItinerary.id)).where(TripItinerary.train_no == "G7501")
            )
            assert rem_cnt == 1
            assert trip_cnt == 1
    await dispose_db()


@pytest.mark.asyncio
async def test_wiki_index_cache_invalidation_bq_recall_and_explicit_memory(tmp_path: Path):
    db_file = tmp_path / "wiki_idx.db"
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
            db.add(User(id=301, nickname="wiki_user"))
            await db.flush()
            now = utc_now()
            # Insert 600 pages (> _EXACT_SCAN_THRESHOLD=512) to exercise BQ + inverted shortlist
            pages = []
            for i in range(600):
                cluster = i % 8
                pages.append(
                    EntityWiki(
                        user_id=301,
                        entity_type="note" if i > 0 else "rental_case",
                        entity_key=f"k:{i}",
                        title="西湖区整租目标档案" if i == 0 else f"普通记录 {i}",
                        summary_md="西湖区4500整租两居押一付一" if i == 0 else f"日常历史记录编号{i}",
                        facts_json={"i": i},
                        embedding_json=_unit_vec(1000 + i, dim=128, cluster=cluster),
                        version=1,
                        source_tags=["test"],
                        updated_at=now - timedelta(days=i % 20),
                    )
                )
            db.add_all(pages)
            await db.commit()

            q_vec = _unit_vec(9999, dim=128, cluster=0)
            hits = await search_relevant_wiki(
                db, user_id=301, query="西湖区整租押一付一", top_k=6, query_embedding=q_vec
            )
            assert hits[0].page.entity_key == "k:0"
            assert math.isclose(
                hits[0].semantic_score,
                max(0.0, cosine_similarity(q_vec, hits[0].page.embedding_json)),
                abs_tol=1e-3,
            )

            # Upsert new fact -> cache must immediately reflect it
            await upsert_entity_page(
                db,
                user_id=301,
                entity_type="user_note",
                entity_key="note_special_tea",
                title="饮品偏好",
                summary_md="- 喜欢杭州龙井绿茶不加糖",
                facts_json={"drink": "龙井绿茶"},
            )
            await db.commit()

            hits2 = await search_relevant_wiki(db, user_id=301, query="杭州龙井绿茶", top_k=3)
            assert any(h.page.entity_key == "note_special_tea" for h in hits2)

            # Explicit memory list & forget ("别记") must work with live session-bound ORM rows
            assert detect_explicit_memory_command("查看我的记忆档案") == ("list", "")
            assert detect_explicit_memory_command("别记龙井绿茶") == ("forget", "龙井绿茶")
            listed = await execute_explicit_memory_command(db, user_id=301, action="list", target_text="")
            assert listed.action == "list" and len(listed.affected_titles) > 0

            forgot = await execute_explicit_memory_command(
                db, user_id=301, action="forget", target_text="龙井绿茶"
            )
            assert "饮品偏好" in forgot.affected_titles
            await db.commit()

            hits3 = await search_relevant_wiki(db, user_id=301, query="杭州龙井绿茶", top_k=3)
            assert all(h.page.entity_key != "note_special_tea" for h in hits3)
    await dispose_db()
