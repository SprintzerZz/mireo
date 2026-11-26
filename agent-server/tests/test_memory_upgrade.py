from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport

from app.config import Settings
from app.main import create_app
from app.memory.embeddings import cosine_similarity
from app.memory.extractor import extract_implicit_facts_rules
from app.memory.retrieval import tokenize_mixed

SHANGHAI_TZ = timezone(timedelta(hours=8))


class RecordingMCPStub:
    """Records exact MCP parameters so tests verify multi-turn context & wiki carry-over."""

    def __init__(self) -> None:
        self.train_calls: list[dict[str, Any]] = []
        self.weather_calls: list[dict[str, Any]] = []

    def health_status(self) -> dict[str, Any]:
        return {
            "12306": {"connected": True, "transport": "mock", "tools": ["get-tickets"], "error": None},
            "weather": {"connected": False, "transport": "disabled", "tools": [], "error": None, "open_meteo_fallback": True},
        }

    async def query_12306_tickets(
        self, *, origin: str, destination: str, date_str: str, train_filter: str = "GD"
    ) -> dict[str, Any]:
        self.train_calls.append({"origin": origin, "destination": destination, "date": date_str})
        return {
            "source": "12306-mcp",
            "origin": origin,
            "destination": destination,
            "date": date_str,
            "trains": [{"train_no": "G7501", "depart": "09:00", "arrive": "10:02", "second_class": "有"}],
        }

    async def query_weather(self, *, city: str, date_str: str | None = None) -> dict[str, Any]:
        self.weather_calls.append({"city": city, "date": date_str})
        return {
            "source": "open-meteo",
            "city": city,
            "date": date_str or "2026-11-27",
            "condition": "多云",
            "temp_min_c": 10.0,
            "temp_max_c": 17.0,
            "rain_probability": 20,
            "advice": "多云天气，适合外出",
            "is_alert": False,
        }


class DeterministicFakeEmbedder:
    """Offline deterministic 4D embedder to test semantic cosine similarity ranking."""

    enabled = True

    async def aclose(self) -> None:
        return None

    async def embed_text(self, text: str) -> list[float]:
        return [
            1.0 if any(k in text for k in ("租房", "预算", "电梯", "合同", "西湖")) else 0.05,
            1.0 if any(k in text for k in ("高铁", "12306", "靠窗", "二等座", "行程")) else 0.05,
            1.0 if any(k in text for k in ("常驻", "杭州", "上海", "北京")) else 0.05,
            0.1,
        ]


def test_tokenizer_cosine_and_implicit_rule_extractor():
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    toks = tokenize_mixed("杭州西湖区租房预算4500")
    assert "杭州" in toks and "西湖" in toks and "租房" in toks and "4500" in toks

    updates = extract_implicit_facts_rules(
        "我搬到杭州西湖区了，租房预算4500整租，不要隔断有电梯，平时坐高铁喜欢靠窗二等座不坐早班车"
    )
    by_type = {u.entity_type: u.facts for u in updates}
    assert by_type["user_profile"]["home_city"] == "杭州"
    assert by_type["user_profile"]["district"] == "西湖区"
    assert by_type["rental_case"]["budget_max"] == 4500
    assert by_type["rental_case"]["rent_type"] == "整租"
    assert "不要隔断房" in by_type["rental_case"]["requirements"]
    assert by_type["travel_profile"]["seat_pref"] == "靠窗"
    assert by_type["travel_profile"]["avoid_early_train"] is True


@pytest.mark.asyncio
async def test_memory_upgrade_full_lifecycle(tmp_path: Path):
    db_file = tmp_path / "test_memory.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
        memory_compact_threshold=4,
        memory_history_limit=6,
        jwt_secret="pytest-memory-secret-at-least-32-bytes-long",
    )
    app = create_app(settings_override=settings)
    fake_mcp = RecordingMCPStub()

    async with app.router.lifespan_context(app):
        app.state.mcp = fake_mcp
        app.state.embedder = DeterministicFakeEmbedder()
        transport = ASGITransport(app=app)

        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Login User A & User B
            tok_a = (
                await client.post(
                    "/api/v1/auth/dev-login", json={"phone": "13700001111", "nickname": "Alice"}
                )
            ).json()["access_token"]
            hdr_a = {"Authorization": f"Bearer {tok_a}"}

            tok_b = (
                await client.post(
                    "/api/v1/auth/dev-login", json={"phone": "13700002222", "nickname": "Bob"}
                )
            ).json()["access_token"]
            hdr_b = {"Authorization": f"Bearer {tok_b}"}

            # 1. Implicit fact extraction (Turn 1: Beijing + budget 4000)
            r1 = await client.post(
                "/api/v1/chat/send",
                headers=hdr_a,
                json={"message": "我住在北京朝阳区，租房预算4000整租，坐高铁喜欢靠窗二等座"},
            )
            assert r1.status_code == 200
            conv_id = int(r1.json()["conversation_id"])

            # 2. Conflict resolution (Turn 2: moved to Hangzhou + budget raised to 5500)
            r2 = await client.post(
                "/api/v1/chat/send",
                headers=hdr_a,
                json={
                    "conversation_id": conv_id,
                    "message": "我搬到杭州西湖区了，租房预算5500以内，必须有电梯近地铁",
                },
            )
            assert r2.status_code == 200

            wiki_pages = (await client.get("/api/v1/wiki", headers=hdr_a)).json()
            by_key = {f"{p['entity_type']}:{p['entity_key']}": p for p in wiki_pages}
            profile = by_key["user_profile:default"]
            rental = by_key["rental_case:preferences"]
            assert profile["facts"]["home_city"] == "杭州"
            assert profile["facts"]["district"] == "西湖区"
            assert profile["version"] == 2
            profile_conflicts = {c["field"]: c for c in profile["facts"]["_conflict_history"]}
            assert profile_conflicts["home_city"]["old"] == "北京"
            assert profile_conflicts["home_city"]["new"] == "杭州"
            assert profile_conflicts["district"]["old"] == "朝阳区"
            assert profile_conflicts["district"]["new"] == "西湖区"
            assert rental["facts"]["budget_max"] == 5500
            rental_conflicts = {c["field"]: c for c in rental["facts"]["_conflict_history"]}
            assert rental_conflicts["budget_max"]["old"] == 4000
            assert rental_conflicts["budget_max"]["new"] == 5500
            assert rental_conflicts["target_city"]["old"] == "北京"
            assert rental_conflicts["target_city"]["new"] == "杭州"
            assert rental_conflicts["target_district"]["old"] == "朝阳区"
            assert rental_conflicts["target_district"]["new"] == "西湖区"

            # 3. Cross-agent wiki reuse: ask train to Shanghai WITHOUT mentioning origin -> uses home_city=杭州!
            r3 = await client.post(
                "/api/v1/chat/send",
                headers=hdr_a,
                json={"conversation_id": conv_id, "message": "明天帮我查去上海的高铁"},
            )
            assert r3.status_code == 200
            assert fake_mcp.train_calls[-1]["origin"] == "杭州"
            assert fake_mcp.train_calls[-1]["destination"] == "上海"

            # 4. Multi-turn ellipsis follow-up: "那后天呢？" -> inherits 杭州->上海 and shifts date to day+2!
            r4 = await client.post(
                "/api/v1/chat/send",
                headers=hdr_a,
                json={"conversation_id": conv_id, "message": "那后天呢？"},
            )
            assert r4.status_code == 200
            day_plus_2 = (datetime.now(SHANGHAI_TZ) + timedelta(days=2)).strftime("%Y-%m-%d")
            assert fake_mcp.train_calls[-1]["origin"] == "杭州"
            assert fake_mcp.train_calls[-1]["destination"] == "上海"
            assert fake_mcp.train_calls[-1]["date"] == day_plus_2

            # 5. Cross-tool follow-up: "顺便看下那边天气" -> resolves "那边" = 上海!
            r5 = await client.post(
                "/api/v1/chat/send",
                headers=hdr_a,
                json={"conversation_id": conv_id, "message": "顺便看下那边天气"},
            )
            assert r5.status_code == 200
            assert fake_mcp.weather_calls[-1]["city"] == "上海"

            # 6. Long conversation auto-compaction created session_summary wiki page
            wiki_after = (await client.get("/api/v1/wiki", headers=hdr_a)).json()
            assert any(p["entity_type"] == "session_summary" for p in wiki_after)

            # 7. 3-Signal hybrid search endpoint (lexical + semantic cosine > 0)
            search_res = await client.get(
                "/api/v1/wiki/search",
                headers=hdr_a,
                params={"q": "租房预算电梯", "top_k": 3},
            )
            assert search_res.status_code == 200
            hits = search_res.json()
            assert len(hits) >= 1
            assert hits[0]["entity_type"] == "rental_case"
            assert hits[0]["semantic_score"] > 0.7
            assert hits[0]["lexical_score"] > 0.3

            # Multi-tenant isolation: User B searching User A's wiki gets empty list
            b_hits = (
                await client.get(
                    "/api/v1/wiki/search",
                    headers=hdr_b,
                    params={"q": "西湖区租房预算5500"},
                )
            ).json()
            assert b_hits == []

            # 8. Manual / Nightly consolidation endpoint is incremental & idempotent
            c1 = (await client.post("/api/v1/wiki/consolidate", headers=hdr_a)).json()
            assert c1["messages_scanned"] == 5
            c2 = (await client.post("/api/v1/wiki/consolidate", headers=hdr_a)).json()
            assert c2["messages_scanned"] == 0
