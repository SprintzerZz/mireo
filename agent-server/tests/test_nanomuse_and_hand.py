from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport

from app.config import Settings
from app.main import create_app


class MockAndroidHandWebSocket:
    """In-memory mock WebSocket simulating a real connected Android Accessibility Hand device."""

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self.accepted = False
        self.received_events: list[dict[str, Any]] = []
        self.executed_commands: list[dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted = True

    async def send_json(self, data: dict[str, Any]) -> None:
        self.received_events.append(data)
        if data.get("event") == "device_command":
            cmd_id = data["cmd_id"]
            cmd = data["command"]
            params = data.get("params") or {}
            self.executed_commands.append({"command": cmd, "params": params})

            async def _reply() -> None:
                await asyncio.sleep(0.01)
                if cmd == "device.ui_tree":
                    self.hub.resolve_command_result(
                        cmd_id,
                        {
                            "ok": True,
                            "data": {
                                "package_name": "com.MobileTicket",
                                "nodes": [
                                    {"text": "铁路12306", "clickable": False},
                                    {"text": "我的订单", "clickable": True},
                                    {"text": "G31 北京南→杭州东", "clickable": True},
                                ],
                            },
                        },
                    )
                else:
                    self.hub.resolve_command_result(
                        cmd_id,
                        {
                            "ok": True,
                            "data": {
                                "steps_executed": len(params.get("steps") or []),
                                "status": "DONE_ON_ANDROID",
                            },
                        },
                    )

            asyncio.create_task(_reply())


@pytest.mark.asyncio
async def test_nanomuse_highlights_android_notif_and_phone_hand(tmp_path: Path):
    db_file = tmp_path / "test_hand.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
        jwt_secret="pytest-hand-secret-at-least-32-bytes-long",
    )
    app = create_app(settings_override=settings)

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post(
                "/api/v1/auth/dev-login",
                json={"phone": "13600009999", "nickname": "Maker"},
            )
            assert login.status_code == 200
            uid = int(login.json()["user_id"])
            hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # 1. Connect simulated Android Hand node to DeviceHandHub
            fake_ws = MockAndroidHandWebSocket(app.state.hub)
            await app.state.hub.connect_device(
                user_id=uid,
                ws=fake_ws,
                device_id="pixel_9_pro",
                platform="android",
                capabilities=["notification_listener", "accessibility_hand"],
            )
            devs = (await client.get("/api/v1/hand/devices", headers=hdr)).json()["devices"]
            assert len(devs) == 1
            assert devs[0]["device_id"] == "pixel_9_pro"
            assert "accessibility_hand" in devs[0]["capabilities"]

            # 2. Android silent notification ingestion: 12306 ticket purchase + idempotent dedup
            n1 = await client.post(
                "/api/v1/ingest/notification",
                headers=hdr,
                json={
                    "package_name": "com.android.mms",
                    "app_name": "短信",
                    "title": "12306",
                    "text": "【铁路12306】订单EA778899，您已购11月28日G31次05车02A号，北京南08:00开，杭州东12:28到，检票口10A。",
                    "notification_key": "sms_001",
                },
            )
            assert n1.status_code == 200
            assert n1.json()["handled"] is True
            assert n1.json()["action"] == "trip_created"

            # Repeat exact same notification -> deduplicated!
            n1_dup = await client.post(
                "/api/v1/ingest/notification",
                headers=hdr,
                json={
                    "package_name": "com.android.mms",
                    "app_name": "短信",
                    "title": "12306",
                    "text": "【铁路12306】订单EA778899，您已购11月28日G31次05车02A号，北京南08:00开，杭州东12:28到，检票口10A。",
                    "notification_key": "sms_001",
                },
            )
            assert n1_dup.json()["deduplicated"] is True

            # 3. Android silent 12306 gate-change & delay alert -> updates TripItinerary.ticket_gate!
            n2 = await client.post(
                "/api/v1/ingest/notification",
                headers=hdr,
                json={
                    "package_name": "com.MobileTicket",
                    "app_name": "铁路12306",
                    "title": "列车变动提醒",
                    "text": "您乘坐的G31次检票口变更为14B，预计晚点20分钟。",
                    "notification_key": "rail_alert_001",
                },
            )
            assert n2.status_code == 200
            assert n2.json()["action"] == "rail_alert_pushed"
            trips = (await client.get("/api/v1/trips", headers=hdr)).json()
            assert trips[0]["ticket_gate"] == "14B"

            # Irrelevant app notification -> safely ignored
            n3 = await client.post(
                "/api/v1/ingest/notification",
                headers=hdr,
                json={
                    "package_name": "com.spotify.music",
                    "app_name": "Spotify",
                    "title": "Now Playing",
                    "text": "Lo-fi Beats",
                },
            )
            assert n3.json()["handled"] is False
            assert n3.json()["action"] == "ignored"

            # 4. nanoMuse-style MEMORY_OPENING_NOTE surfaces imminent G31 trip with updated gate 14B!
            note = (await client.get("/api/v1/chat/opening-note", headers=hdr)).json()
            assert note["has_note"] is True
            assert "G31" in note["greeting"]
            assert "14B" in note["greeting"]

            # 5. Explicit remember & forget commands
            rem = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "记住：我每周三晚上8点开组会"},
            )
            assert rem.status_code == 200
            assert rem.json()["agent_id"] == "memory_command"
            wiki_now = (await client.get("/api/v1/wiki", headers=hdr)).json()
            assert any("开组会" in p["summary_md"] for p in wiki_now)

            fgt = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "忘掉每周三开组会的记忆"},
            )
            assert fgt.status_code == 200
            assert "忘掉" in fgt.json()["content"]
            wiki_after_fgt = (await client.get("/api/v1/wiki", headers=hdr)).json()
            assert not any("开组会" in p["summary_md"] for p in wiki_after_fgt)

            # 6. Phone-With-Hands L1 read screen (Sentinel ALLOW -> live RPC over WS!)
            read_scr = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "帮我看看手机当前屏幕上是什么"},
            )
            assert read_scr.status_code == 200
            assert read_scr.json()["agent_id"] == "device_hand_agent"
            assert "com.MobileTicket" in read_scr.json()["content"]
            assert "我的订单" in read_scr.json()["content"]

            # 7. Phone-With-Hands L3 UI action -> Sentinel REQUIRE_APPROVAL -> Approve -> Auto-dispatched to phone!
            act = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "帮我在手机上打开12306并点击订单"},
            )
            assert act.status_code == 200
            act_cards = act.json()["cards"]
            assert len(act_cards) == 1
            assert act_cards[0]["card_type"] == "approval_action_card"
            assert act_cards[0]["severity"] == "HIGH"
            approval_id = act_cards[0]["data"]["approval_id"]

            dec = await client.post(
                f"/api/v1/approvals/{approval_id}/decide",
                headers=hdr,
                json={"decision": "APPROVED"},
            )
            assert dec.status_code == 200
            exec_res = dec.json()["execution_result"]
            assert exec_res is not None
            assert exec_res["ok"] is True
            assert exec_res["data"]["status"] == "DONE_ON_ANDROID"
            assert any(c["command"] == "device.run_plan" for c in fake_ws.executed_commands)

            # 8. Sentinel CRITICAL escalation on payment action + DENY on destructive command
            pay_act = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "帮我在手机上点击确认支付"},
            )
            assert pay_act.status_code == 200
            assert pay_act.json()["cards"][0]["severity"] == "CRITICAL"

            deny_act = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "帮我格式化手机"},
            )
            assert deny_act.status_code == 200
            assert "拒绝" in deny_act.json()["content"]
            assert deny_act.json()["cards"] == []

            # 9. Sentinel audit log captures ALLOW, REQUIRE_APPROVAL, and DENY transparently
            audits = (await client.get("/api/v1/sentinel/audit", headers=hdr)).json()
            decisions = {a["decision"] for a in audits}
            assert {"ALLOW", "REQUIRE_APPROVAL", "DENY"}.issubset(decisions)
