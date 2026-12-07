from __future__ import annotations

from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.config import Settings
from app.db.models import ExternalConnection, TaskBlackboardRecord, utc_now
from app.db.session import get_session_factory
from app.graph.dag_scheduler import (
    DAGCycleError,
    build_execution_waves,
    infer_dag_dependencies,
)
from app.main import create_app
from app.schemas.cards import AgentAssignment
from app.security.crypto import encrypt_secret


def test_kahn_topological_waves_diamond_and_cycle_detection():
    """Verify multi-wave diamond partitioning and Kahn cycle detection."""
    a = AgentAssignment(task_id="A", agent_id="legal_agent", objective="audit")
    b = AgentAssignment(task_id="B", agent_id="secretary_agent", objective="train", depends_on=["A"])
    c = AgentAssignment(task_id="C", agent_id="weather_agent", objective="weather", depends_on=["A"])
    d = AgentAssignment(task_id="D", agent_id="device_hand_agent", objective="notify", depends_on=["B", "C"])

    waves = build_execution_waves([a, b, c, d])
    assert [[x.task_id for x in w] for w in waves] == [["A"], ["B", "C"], ["D"]]
    assert a.wave_index == 0
    assert b.wave_index == 1 and c.wave_index == 1
    assert d.wave_index == 2

    # 2-node cycle raises DAGCycleError
    x = AgentAssignment(task_id="X", agent_id="legal_agent", objective="x", depends_on=["Y"])
    y = AgentAssignment(task_id="Y", agent_id="secretary_agent", objective="y", depends_on=["X"])
    with pytest.raises(DAGCycleError) as exc_info:
        build_execution_waves([x, y])
    assert set(exc_info.value.cycle_nodes) == {"X", "Y"}

    # Self-loop raises DAGCycleError
    s = AgentAssignment(task_id="S", agent_id="legal_agent", objective="s", depends_on=["S"])
    with pytest.raises(DAGCycleError):
        build_execution_waves([s])


def test_slot_gap_dependency_inference_parallel_vs_two_phase():
    """Explicit city stays Wave-0 parallel; missing city wires legal -> secretary edge."""
    # Case 1: Explicit city mentioned -> zero dependency -> single parallel wave
    a1 = AgentAssignment(agent_id="legal_agent", objective="审合同")
    a2 = AgentAssignment(agent_id="secretary_agent", objective="查高铁天气")
    inferred_parallel = infer_dag_dependencies(
        [a1, a2],
        message="周六去杭州看房，帮我审租房合同，顺便查杭州高铁和天气",
        wiki_index=[],
        followup_context={},
        agent_meta_map={},
    )
    waves_parallel = build_execution_waves(inferred_parallel)
    assert [[x.agent_id for x in w] for w in waves_parallel] == [
        ["legal_agent", "secretary_agent"]
    ]
    assert a2.depends_on == []

    # Case 2: No city mentioned + empty Wiki -> two-phase DAG (legal -> secretary)
    b1 = AgentAssignment(agent_id="legal_agent", objective="审合同")
    b2 = AgentAssignment(agent_id="secretary_agent", objective="查高铁天气")
    inferred_dag = infer_dag_dependencies(
        [b1, b2],
        message="帮我审一下新租房合同，顺便查去那套房所在城市的高铁和明天天气",
        wiki_index=[],
        followup_context={},
        agent_meta_map={},
    )
    waves_dag = build_execution_waves(inferred_dag)
    assert [[x.agent_id for x in w] for w in waves_dag] == [
        ["legal_agent"],
        ["secretary_agent"],
    ]
    assert b2.depends_on == [b1.task_id]
    assert b2.required_facts == ["target_city"]


@pytest.mark.asyncio
async def test_dag_two_phase_eliminates_first_turn_race_e2e(tmp_path):
    """First-time composite query without mentioning city runs legal Wave 0 -> secretary Wave 1."""
    db_file = tmp_path / "dag_e2e.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        weather_open_meteo_fallback=False,
        llm_api_key="",
        embedding_enabled=False,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        recorded_queries: dict[str, str] = {}

        async def _fake_list_contracts(access_token: str):
            del access_token
            return [{"contractId": 9001, "status": 0, "contractNo": "HT-HZ-9001", "houseTitle": "西湖精装两居"}]

        async def _fake_bundle(access_token: str, contract_id: int, chat_limit: int = 200):
            del access_token, contract_id, chat_limit
            return {
                "contract": {
                    "contractId": 9001,
                    "contractNo": "HT-HZ-9001",
                    "status": 0,
                    "rentPrice": 4200,
                    "deposit": 4200,
                    "payType": "押一付三",
                    "startDate": "2026-12-10",
                    "endDate": "2027-12-09",
                    "houseAddress": "杭州市西湖区文三路88号",
                    "clausesText": "提前退租没收全部押金。",
                },
                "house": {
                    "houseId": 501,
                    "city": "杭州市",
                    "district": "西湖区",
                    "title": "西湖精装两居",
                },
                "landlordCredit": {"verified": True, "confirmedReports": 0, "maskedName": "张*"},
                "chatMessages": [],
            }

        async def _fake_train(*, origin: str, destination: str, date_str: str, train_filter: str = "GD"):
            del date_str, train_filter
            recorded_queries["train_origin"] = origin
            recorded_queries["train_dest"] = destination
            return {
                "source": "12306-mcp",
                "origin": origin,
                "destination": destination,
                "date": "2026-12-05",
                "trains": [{"train_no": "G31", "depart": "08:00", "arrive": "12:28"}],
            }

        async def _fake_weather(*, city: str, date_str: str):
            del date_str
            recorded_queries["weather_city"] = city
            return {
                "source": "weather-mcp",
                "city": city,
                "date": "2026-12-05",
                "condition": "小雨",
                "temp_range": "11~15°C",
                "advice": "建议带伞",
            }

        app.state.boxim.list_contracts = _fake_list_contracts
        app.state.boxim.get_evidence_bundle = _fake_bundle
        app.state.mcp.query_12306_tickets = _fake_train
        app.state.mcp.query_weather = _fake_weather

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post("/api/v1/auth/dev-login", json={"phone": "13900008888", "nickname": "DAG"})
            uid = int(login.json()["user_id"])
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # Seed an active anyujia OAuth connection for this user
            factory = get_session_factory()
            async with factory() as db:
                db.add(
                    ExternalConnection(
                        user_id=uid,
                        provider="boxim",
                        external_user_id="ext_99",
                        scopes_json=["rent:contract.read", "rent:house.read", "rent:chat.read", "rent:landlord_credit.read"],
                        access_token_enc=encrypt_secret("mock_access_tok"),
                        refresh_token_enc=encrypt_secret("mock_refresh_tok"),
                        token_expires_at=utc_now() + timedelta(hours=2),
                        status="ACTIVE",
                    )
                )
                await db.commit()

            # First-time composite prompt WITHOUT mentioning "杭州"
            resp = await client.post(
                "/api/v1/chat/send",
                headers=headers,
                json={"message": "帮我审一下新租房合同，顺便查去那套房所在城市的高铁和明天天气"},
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["agent_id"] == "supervisor"
            card_types = {c["card_type"] for c in data["cards"]}
            assert {"legal_risk_card", "train_plan_card", "weather_brief_card"}.issubset(card_types)

            # Secretary Wave 1 received normalized "杭州" produced by Legal Wave 0!
            assert recorded_queries["train_dest"] == "杭州"
            assert recorded_queries["weather_city"] == "杭州"

            # Verify persisted TaskBlackboard recorded the 2-wave DAG topology
            async with factory() as db:
                rec = await db.scalar(
                    select(TaskBlackboardRecord).where(TaskBlackboardRecord.user_id == uid)
                )
                assert rec is not None
                state_json = rec.state_json
                assert state_json["shared_facts"]["target_city"] == "杭州"
                assert len(state_json["execution_waves"]) == 2
                assert len(state_json["execution_waves"][0]) == 1
                assert len(state_json["execution_waves"][1]) == 1


@pytest.mark.asyncio
async def test_dag_gate_gracefully_degrades_when_upstream_blocked_by_oauth(tmp_path):
    """When Legal Wave 0 requires OAuth (no target_city), Secretary Wave 1 degrades cleanly instead of guessing."""
    db_file = tmp_path / "dag_degrade.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        weather_open_meteo_fallback=False,
        llm_api_key="",
        embedding_enabled=False,
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post("/api/v1/auth/dev-login", json={"phone": "13900007777", "nickname": "Gate"})
            uid = int(login.json()["user_id"])
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # User has NOT authorized anyujia and did NOT mention any city
            resp = await client.post(
                "/api/v1/chat/send",
                headers=headers,
                json={"message": "帮我审一下新租房合同，顺便查去那套房所在城市的高铁和天气"},
            )
            assert resp.status_code == 200
            data = resp.json()
            card_types = {c["card_type"] for c in data["cards"]}
            # Legal emits OAuth card; Secretary degrades cleanly without blindly querying Shanghai
            assert "oauth_connect_card" in card_types
            assert "train_plan_card" not in card_types
            assert "自动降级" in data["content"]

            factory = get_session_factory()
            async with factory() as db:
                rec = await db.scalar(
                    select(TaskBlackboardRecord).where(TaskBlackboardRecord.user_id == uid)
                )
                assert rec is not None
                statuses = {a["agent_id"]: a["status"] for a in rec.state_json["assignments"]}
                assert statuses.get("secretary_agent") == "degraded"
