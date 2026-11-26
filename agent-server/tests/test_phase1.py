from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport

from app.config import Settings
from app.connectors.sms_parser import looks_like_12306_sms, parse_12306_sms
from app.main import create_app
from app.proactive.scheduler import is_in_quiet_hours
from app.security.crypto import decrypt_secret, encrypt_secret, mask_pii, verify_webhook_signature

SHANGHAI_TZ = timezone(timedelta(hours=8))


class FakeMCPClientManager:
    """Deterministic stub for offline automated tests of Secretary MCP tool calls."""

    def health_status(self) -> dict[str, Any]:
        return {
            "12306": {"connected": True, "transport": "mock", "tools": ["get-tickets"], "error": None},
            "weather": {
                "connected": False,
                "transport": "disabled",
                "tools": [],
                "error": None,
                "open_meteo_fallback": True,
            },
        }

    async def query_12306_tickets(
        self, *, origin: str, destination: str, date_str: str, train_filter: str = "GD"
    ) -> dict[str, Any]:
        return {
            "source": "12306-mcp",
            "origin": origin,
            "destination": destination,
            "date": date_str,
            "trains": [
                {
                    "train_no": "G31",
                    "depart": "08:00",
                    "arrive": "12:28",
                    "second_class": "有",
                },
                {
                    "train_no": "G33",
                    "depart": "10:05",
                    "arrive": "14:36",
                    "second_class": "12张",
                },
            ],
        }

    async def query_weather(self, *, city: str, date_str: str | None = None) -> dict[str, Any]:
        return {
            "source": "open-meteo",
            "city": city,
            "date": date_str or "2026-11-26",
            "condition": "小雨",
            "temp_min_c": 9.5,
            "temp_max_c": 15.0,
            "rain_probability": 70,
            "advice": "有小雨，建议带伞并预留通勤时间",
            "is_alert": True,
        }


def test_crypto_pii_and_webhook_signature():
    secret_val = "boxim_oauth_access_token_xyz_123"
    enc = encrypt_secret(secret_val)
    assert enc != secret_val
    assert decrypt_secret(enc) == secret_val

    raw = "租客电话 13812345678，身份证 11010119950101123X，卡号 6222021234567890123"
    masked = mask_pii(raw)
    assert "138****5678" in masked
    assert "1101**********123X" in masked
    assert "13812345678" not in masked
    assert "11010119950101123X" not in masked

    import hashlib
    import hmac

    ts = "1764000000"
    body = b'{"event_type":"CONTRACT_PENDING_SIGN"}'
    sig = hmac.new(b"test-secret", ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert verify_webhook_signature("test-secret", ts, body, sig) is True
    assert verify_webhook_signature("test-secret", ts, body, "bad-sig") is False


def test_12306_sms_parser_and_quiet_hours():
    sms = "【铁路12306】订单EA987654，您已购11月28日G123次3车05F号，北京南08:00开，杭州东12:30到，检票口12B。"
    assert looks_like_12306_sms(sms) is True
    parsed = parse_12306_sms(sms, now=datetime(2026, 11, 25, 10, 0, tzinfo=SHANGHAI_TZ))
    assert parsed is not None
    assert parsed.train_no == "G123"
    assert parsed.depart_station == "北京南"
    assert parsed.arrive_station == "杭州东"
    assert parsed.depart_time == datetime(2026, 11, 28, 8, 0, tzinfo=SHANGHAI_TZ)
    assert parsed.arrive_time == datetime(2026, 11, 28, 12, 30, tzinfo=SHANGHAI_TZ)
    assert parsed.seat_info == "3车05F号"
    assert parsed.ticket_gate == "12B"

    assert looks_like_12306_sms("明天杭州天气怎么样") is False

    late = datetime(2026, 11, 25, 23, 15, tzinfo=SHANGHAI_TZ)
    early = datetime(2026, 11, 26, 6, 45, tzinfo=SHANGHAI_TZ)
    noon = datetime(2026, 11, 25, 12, 0, tzinfo=SHANGHAI_TZ)
    assert is_in_quiet_hours(late, "22:30", "07:30") is True
    assert is_in_quiet_hours(early, "22:30", "07:30") is True
    assert is_in_quiet_hours(noon, "22:30", "07:30") is False


@pytest.mark.asyncio
async def test_phase1_end_to_end_flows(tmp_path: Path):
    db_file = tmp_path / "test_pa.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
        jwt_secret="pytest-secret-key-at-least-32-bytes-long",
    )
    app = create_app(settings_override=settings)

    async with app.router.lifespan_context(app):
        # Swap MCP manager with deterministic fake for offline verification
        app.state.mcp = FakeMCPClientManager()
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Health check
            h = await client.get("/health")
            assert h.status_code == 200
            h_json = h.json()
            assert h_json["status"] == "ok"
            agent_ids = {a["agent_id"] for a in h_json["sub_agents"]}
            assert {"secretary_agent", "legal_agent"}.issubset(agent_ids)

            # 2. Dev login for User A and User B (for multi-tenant isolation test)
            login_a = await client.post(
                "/api/v1/auth/dev-login", json={"phone": "13900001111", "nickname": "Alice"}
            )
            assert login_a.status_code == 200
            token_a = login_a.json()["access_token"]
            hdr_a = {"Authorization": f"Bearer {token_a}"}

            login_b = await client.post(
                "/api/v1/auth/dev-login", json={"phone": "13900002222", "nickname": "Bob"}
            )
            token_b = login_b.json()["access_token"]
            hdr_b = {"Authorization": f"Bearer {token_b}"}

            # Bind Flutter push device
            dev_res = await client.post(
                "/api/v1/devices/bind",
                headers=hdr_a,
                json={"push_cid": "flutter_cid_alice_01", "platform": "ios", "app_version": "0.1.0"},
            )
            assert dev_res.status_code == 200
            assert dev_res.json()["bound"] is True

            # 3. Secretary Sub-Agent concurrent 12306 + Weather query
            chat1 = await client.post(
                "/api/v1/chat/send",
                headers=hdr_a,
                json={"message": "明天帮我查北京到杭州的高铁，顺便看下杭州天气"},
            )
            assert chat1.status_code == 200
            c1 = chat1.json()
            assert c1["agent_id"] == "secretary_agent"
            card_types_1 = {c["card_type"] for c in c1["cards"]}
            assert card_types_1 == {"train_plan_card", "weather_brief_card"}
            assert "小雨" in c1["content"]
            conv_id = c1["conversation_id"]

            # 4. Multi-tenant isolation: User B cannot read User A's conversation
            forbidden = await client.get(
                f"/api/v1/conversations/{conv_id}/messages", headers=hdr_b
            )
            assert forbidden.status_code == 404

            # 5. Cross-Agent parallel synergy: Legal (on-demand OAuth card) + Secretary (12306 + Weather)
            chat2 = await client.post(
                "/api/v1/chat/send",
                headers=hdr_a,
                json={
                    "conversation_id": int(conv_id),
                    "message": "周六去杭州看房，帮我查租房合同押金风险，再查北京到杭州高铁和天气",
                },
            )
            assert chat2.status_code == 200
            c2 = chat2.json()
            assert c2["agent_id"] == "supervisor"
            card_types_2 = {c["card_type"] for c in c2["cards"]}
            assert {"oauth_connect_card", "train_plan_card", "weather_brief_card"} == card_types_2

            # 6. SSE streaming endpoint verification
            sse_resp = await client.post(
                "/api/v1/chat/stream",
                headers=hdr_a,
                json={"message": "查一下杭州明天天气"},
            )
            assert sse_resp.status_code == 200
            body_text = sse_resp.text
            assert "event: meta" in body_text
            assert "event: delta" in body_text
            assert "event: cards" in body_text
            assert "event: done" in body_text

            # 7. 12306 SMS parsing -> Trip + Reminder + Entity Wiki + L2 Calendar Approval
            sms_resp = await client.post(
                "/api/v1/trips/parse-sms",
                headers=hdr_a,
                json={
                    "raw_text": "【铁路12306】订单EA555666，您已购12月01日G31次05车02A号，北京南08:00开，杭州东12:28到，检票口10A。"
                },
            )
            assert sms_resp.status_code == 200
            sms_data = sms_resp.json()
            assert sms_data["trip"]["train_no"] == "G31"
            reminder_id = sms_data["reminder_id"]
            approval_card = next(
                c for c in sms_data["cards"] if c["card_type"] == "approval_action_card"
            )
            approval_id = approval_card["data"]["approval_id"]

            # Approve L2 calendar sync, verify idempotent conflict on replay
            dec1 = await client.post(
                f"/api/v1/approvals/{approval_id}/decide",
                headers=hdr_a,
                json={"decision": "APPROVED"},
            )
            assert dec1.status_code == 200
            assert dec1.json()["status"] == "APPROVED"

            dec2 = await client.post(
                f"/api/v1/approvals/{approval_id}/decide",
                headers=hdr_a,
                json={"decision": "REJECTED"},
            )
            assert dec2.status_code == 409

            # 8. Linger-style proactive feedback -> self-evolving policy refinement
            fb_res = await client.post(
                f"/api/v1/reminders/{reminder_id}/feedback",
                headers=hdr_a,
                json={"feedback_type": "remind_earlier", "note": "想提前更早出门"},
            )
            assert fb_res.status_code == 200
            assert fb_res.json()["updated_policy"]["train_lead_minutes"] == 150

            # 9. Personal Entity Wiki automatically contains parsed trip & supports user edits
            wiki_list = await client.get("/api/v1/wiki", headers=hdr_a)
            assert wiki_list.status_code == 200
            pages = wiki_list.json()
            assert any("G31" in p["title"] for p in pages)

            put_wiki = await client.put(
                "/api/v1/wiki/user_profile/default",
                headers=hdr_a,
                json={
                    "title": "个人基础偏好",
                    "summary_md": "- 常驻城市：上海\n- 高铁偏好：靠窗二等座",
                    "facts_json": {"home_city": "上海"},
                },
            )
            assert put_wiki.status_code == 200
            assert put_wiki.json()["version"] == 1
