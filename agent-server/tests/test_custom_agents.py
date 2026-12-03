from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.main import create_app


@pytest.mark.asyncio
async def test_custom_agents_hub_legal_and_daily_assistant_e2e(tmp_path: Path):
    db_path = tmp_path / "test_custom_agents.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        weather_open_meteo_fallback=False,
        llm_api_key="",
        allow_dev_login=True,
    )
    app = create_app(settings_override=settings)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            login = await client.post(
                "/api/v1/auth/dev-login",
                json={"phone": "13900001234", "nickname": "测试总管用户"},
            )
            assert login.status_code == 200
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # 1. Default team seeded + catalog available
            cat_resp = await client.get("/api/v1/agents/catalog", headers=headers)
            assert cat_resp.status_code == 200
            cat = cat_resp.json()
            assert any(t["template_id"] == "legal_contract" for t in cat["templates"])
            assert any(t["template_id"] == "personal_assistant" for t in cat["templates"])

            list_resp = await client.get("/api/v1/agents", headers=headers)
            assert list_resp.status_code == 200
            defaults = list_resp.json()
            assert {a["agent_key"] for a in defaults} >= {
                "secretary_agent",
                "legal_agent",
                "device_hand_agent",
            }

            # 2. Create a dedicated Legal Contract Agent
            create_legal = await client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "name": "租房合同法务专员",
                    "role_title": "专门分析合同霸王条款与押金风险",
                    "avatar_icon": "gavel",
                    "accent_color": "#D97706",
                    "engine_type": "legal",
                    "system_prompt": "严格按《民法典》审查合同条款。",
                    "capabilities": ["contract_text_audit", "boxim_legal", "memory_wiki"],
                },
            )
            assert create_legal.status_code == 201
            legal_agent = create_legal.json()
            legal_key = legal_agent["agent_key"]
            assert legal_key.startswith("ag_")
            assert legal_agent["is_builtin"] is False

            # Send pasted contract clauses directly into this Legal Agent's isolated room
            audit_resp = await client.post(
                "/api/v1/chat/send",
                headers=headers,
                json={
                    "message": "粘贴合同条款：提前退租没收全部押金，家电自然老化维修由租客承担，合同期内甲方有权随时涨租。",
                    "preferred_agent": legal_key,
                },
            )
            assert audit_resp.status_code == 200
            audit_data = audit_resp.json()
            assert audit_data["agent_id"] == legal_key
            assert len(audit_data["cards"]) == 1
            assert audit_data["cards"][0]["card_type"] == "legal_risk_card"
            assert audit_data["cards"][0]["agent_id"] == legal_key
            assert len(audit_data["cards"][0]["data"]["risks"]) >= 2

            # Verify dedicated conversation isolation
            conv_legal = await client.get(
                f"/api/v1/conversations/by-agent/{legal_key}", headers=headers
            )
            assert conv_legal.status_code == 200
            assert conv_legal.json()["agent_key"] == legal_key
            assert len(conv_legal.json()["messages"]) == 2

            # 3. Create a dedicated Personal Assistant Agent (daily weather + 12306 trip analysis)
            create_pa = await client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "name": "杭州出行私人助手",
                    "role_title": "每天早上看杭州天气并分析我的12306行程",
                    "avatar_icon": "train",
                    "accent_color": "#2563EB",
                    "engine_type": "secretary",
                    "capabilities": ["weather", "train_12306", "sms_trip", "memory_wiki"],
                    "proactive_schedule": {
                        "enabled": True,
                        "daily_time": "08:00",
                        "task_type": "daily_weather_and_trip",
                        "city": "杭州",
                    },
                },
            )
            assert create_pa.status_code == 201
            pa_key = create_pa.json()["agent_key"]

            # Add an upcoming 12306 trip via SMS parse
            sms_resp = await client.post(
                "/api/v1/trips/parse-sms",
                headers=headers,
                json={
                    "raw_text": "【铁路12306】您已购2026年12月05日G31次05车02A号，北京南08:00开，杭州东12:28到，检票口10A。"
                },
            )
            assert sms_resp.status_code == 200

            # Trigger this Personal Assistant's daily weather + 12306 brief
            brief_resp = await client.post(
                f"/api/v1/agents/{pa_key}/run-brief", headers=headers
            )
            assert brief_resp.status_code == 200
            brief = brief_resp.json()
            assert brief["skipped"] is False
            assert "杭州" in brief["summary"]
            assert "G31" in brief["summary"]
            card_types = {c["card_type"] for c in brief["cards"]}
            assert "weather_brief_card" in card_types
            assert "reminder_card" in card_types

            # 4. Talk to Personal Supervisor mentioning custom Agent by name -> auto-routed!
            sup_resp = await client.post(
                "/api/v1/chat/send",
                headers=headers,
                json={"message": "让租房合同法务专员帮我审查：提前退租没收全部押金且违约金三个月。"},
            )
            assert sup_resp.status_code == 200
            assert sup_resp.json()["agent_id"] == legal_key

            # 5. Cross-Agent Explicit Handoff: asking legal questions inside non-legal agents
            # NEVER escalates privileges silently; returns an explicit agent_handoff_card instead!
            create_eng = await client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "name": "英语口语助手",
                    "role_title": "专注日常英语口语对话练习",
                    "avatar_icon": "school",
                    "accent_color": "#059669",
                    "engine_type": "general",
                    "capabilities": ["memory_wiki"],
                },
            )
            assert create_eng.status_code == 201
            eng_key = create_eng.json()["agent_key"]

            handoff_resp = await client.post(
                "/api/v1/chat/send",
                headers=headers,
                json={
                    "message": "粘贴合同条款：提前退租没收全部押金，家电维修全部由租客承担。",
                    "preferred_agent": eng_key,
                },
            )
            assert handoff_resp.status_code == 200
            h_body = handoff_resp.json()
            assert h_body["agent_id"] == eng_key
            assert len(h_body["cards"]) == 1
            h_card = h_body["cards"][0]
            assert h_card["card_type"] == "agent_handoff_card"
            assert h_card["data"]["target_agent_key"] == legal_key
            assert h_card["data"]["target_domain"] == "legal"
            handoff_actions = [a for a in h_card["actions"] if a["type"] == "handoff"]
            assert len(handoff_actions) == 2
            assert handoff_actions[0]["payload"]["target_agent_key"] == legal_key
            assert handoff_actions[1]["payload"]["target_agent_key"] == "supervisor"

            # Asking legal question inside built-in secretary_agent also yields explicit handoff card
            sec_handoff = await client.post(
                "/api/v1/chat/send",
                headers=headers,
                json={
                    "message": "帮我审查一下安寓家租房合同的押金有没有坑",
                    "preferred_agent": "secretary_agent",
                },
            )
            assert sec_handoff.status_code == 200
            assert sec_handoff.json()["cards"][0]["card_type"] == "agent_handoff_card"
            assert sec_handoff.json()["cards"][0]["data"]["target_agent_key"] == legal_key

            # User clicks the handoff button -> forwarded to target legal agent cleanly!
            fwd_payload = handoff_actions[0]["payload"]
            fwd_resp = await client.post(
                "/api/v1/chat/send",
                headers=headers,
                json={
                    "message": fwd_payload["message"],
                    "preferred_agent": fwd_payload["target_agent_key"],
                },
            )
            assert fwd_resp.status_code == 200
            assert fwd_resp.json()["agent_id"] == legal_key
            assert fwd_resp.json()["cards"][0]["card_type"] == "legal_risk_card"

            # 6. Patch & Delete custom agent
            patch_resp = await client.patch(
                f"/api/v1/agents/{pa_key}",
                headers=headers,
                json={"name": "杭州每日助手", "is_enabled": False},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["name"] == "杭州每日助手"
            assert patch_resp.json()["is_enabled"] is False

            del_resp = await client.delete(f"/api/v1/agents/{pa_key}", headers=headers)
            assert del_resp.status_code == 200
            after_keys = {a["agent_key"] for a in (await client.get("/api/v1/agents", headers=headers)).json()}
            assert pa_key not in after_keys
