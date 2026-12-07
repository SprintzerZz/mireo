from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from app.config import Settings
from app.connectors.boxim_client import BoxIMClient
from app.db.models import ExternalConnection
from app.db.session import get_session_factory
from app.main import create_app


class FakeBoxIMClient(BoxIMClient):
    """Deterministic stub mimicking anyujia Open Platform OAuth2 + 4D evidence bundle."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.exchanged_codes: list[dict[str, Any]] = []

    async def exchange_code(
        self,
        *,
        code: str,
        redirect_uri: str | None = None,
        code_verifier: str | None = None,
    ) -> dict[str, Any]:
        self.exchanged_codes.append({"code": code, "code_verifier": code_verifier})
        return {
            "access_token": "bxoa_live_token_secret_001",
            "refresh_token": "bxor_live_refresh_secret_001",
            "token_type": "Bearer",
            "expires_in": 7200,
            "scope": (
                "rent:profile.read rent:contract.read rent:house.read "
                "rent:chat.read rent:landlord_credit.read rent:appointment.read rent:events.subscribe"
            ),
            "external_user_id": "boxim_u_101",
        }

    async def list_contracts(self, access_token: str) -> list[dict[str, Any]]:
        assert access_token == "bxoa_live_token_secret_001"
        return [
            {
                "contractId": 500,
                "contractNo": "ZL202611250001",
                "houseId": 88,
                "landlordId": 202,
                "status": 0,
            }
        ]

    async def get_evidence_bundle(
        self, access_token: str, contract_id: int, chat_limit: int = 200
    ) -> dict[str, Any]:
        assert access_token == "bxoa_live_token_secret_001"
        assert contract_id == 500
        return {
            "contract": {
                "contractId": 500,
                "contractNo": "ZL202611250001",
                "houseAddress": "浙江省杭州市西湖区文三路小区",
                "houseLayout": "2室1厅1卫,68平方米",
                "rentPrice": 4500,
                "deposit": 9000,
                "payType": "押二付三",
                "startDate": "2026-12-01",
                "endDate": "2027-11-30",
                "terms": "提前退租没收全部押金；租赁期间家电及房屋维修全部由租客承担。",
                "status": 0,
            },
            "house": {
                "houseId": 88,
                "title": "西湖区精装两居近地铁",
                "city": "杭州",
                "district": "西湖区",
                "price": 4200,
                "payType": "押一付一",
            },
            "landlordCredit": {
                "landlordOpenId": "boxim_u_202",
                "maskedName": "王**",
                "isVerifiedLandlord": True,
                "isBanned": False,
                "applyStatus": 1,
                "hasProofSubmitted": True,
                "totalReports": 2,
                "confirmedReports": 1,
                "reportReasons": {"价格不实": 1, "其他": 1},
                "reviewCount": 3,
                "avgRating": 2.3,
                "lowRatingCount": 2,
                "frequentTags": ["克扣押金", "回复慢"],
            },
            "chatMessages": [
                {
                    "messageId": 9001,
                    "seqNo": 11,
                    "senderRole": "LANDLORD",
                    "content": "放心签吧，提前15天说好就全额退押金，家电坏了我修。",
                },
                {
                    "messageId": 9002,
                    "seqNo": 12,
                    "senderRole": "LANDLORD",
                    "content": "你先私下转给我2000定金，不用走平台。",
                },
            ],
            "chatMessageCount": 2,
        }


def _sign_webhook(secret: str, ts: str, raw_body: bytes) -> str:
    return hmac.new(
        secret.encode("utf-8"), ts.encode("utf-8") + b"." + raw_body, hashlib.sha256
    ).hexdigest()


@pytest.mark.asyncio
async def test_phase2_boxim_oauth_4d_legal_analysis_and_webhooks(tmp_path: Path):
    db_file = tmp_path / "test_phase2.db"
    webhook_secret = "dev-boxim-webhook-secret"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
        boxim_webhook_secret=webhook_secret,
        jwt_secret="pytest-phase2-secret-at-least-32-bytes-long",
    )
    app = create_app(settings_override=settings)
    fake_boxim = FakeBoxIMClient(settings)

    async with app.router.lifespan_context(app):
        app.state.boxim = fake_boxim
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post(
                "/api/v1/auth/dev-login",
                json={"phone": "13500001234", "nickname": "TenantA"},
            )
            assert login.status_code == 200
            uid = int(login.json()["user_id"])
            hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # 1. Before OAuth linking -> legal_agent returns on-demand PKCE oauth_connect_card
            c0 = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "帮我审查一下我在租房 App 里的合同风险"},
            )
            assert c0.status_code == 200
            assert c0.json()["cards"][0]["card_type"] == "oauth_connect_card"
            state = c0.json()["cards"][0]["data"]["state"]
            assert "code_challenge=" in c0.json()["cards"][0]["actions"][0]["url"]

            # 2. Complete OAuth2 PKCE callback -> encrypted token stored in pa_external_connection
            cb = await client.post(
                "/api/v1/connectors/boxim/callback",
                headers=hdr,
                json={"code": "mock_code_abc123", "state": state},
            )
            assert cb.status_code == 200
            assert cb.json()["connected"] is True
            assert fake_boxim.exchanged_codes[-1]["code_verifier"]

            # Verify token is stored encrypted, NEVER plaintext
            async with get_session_factory()() as db:
                conn = await db.scalar(
                    select(ExternalConnection).where(
                        ExternalConnection.user_id == uid, ExternalConnection.provider == "boxim"
                    )
                )
                assert conn is not None
                assert "bxoa_live_token_secret_001" not in conn.access_token_enc

            # 3. After OAuth linking -> legal_agent runs FULL 4D cross-dimensional legal audit!
            c1 = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "帮我全面分析一下合同、房源、房东信用和聊天记录的法律风险"},
            )
            assert c1.status_code == 200
            body = c1.json()
            assert body["agent_id"] == "legal_agent"
            risk_card = body["cards"][0]
            assert risk_card["card_type"] == "legal_risk_card"
            assert risk_card["severity"] == "HIGH"
            risk_codes = {r["risk_code"] for r in risk_card["data"]["risks"]}
            assert {
                "LANDLORD_CONFIRMED_REPORTS",
                "LANDLORD_LOW_RATING",
                "PRICE_HIGHER_THAN_LISTING",
                "PAY_TYPE_MISMATCH",
                "DEPOSIT_FORFEITURE_CLAUSE",
                "REPAIR_DUTY_SHIFT",
                "CHAT_VS_CONTRACT_DEPOSIT_CONFLICT",
                "CHAT_VS_CONTRACT_REPAIR_CONFLICT",
                "CHAT_OFF_PLATFORM_PAYMENT",
            }.issubset(risk_codes)
            assert risk_card["data"]["landlord_credit"]["maskedName"] == "王**"
            assert "不构成正式律师意见" in risk_card["data"]["disclaimer"]

            # Shared Entity Wiki automatically recorded rental_case!
            wiki = (await client.get("/api/v1/wiki", headers=hdr)).json()
            assert any(p["entity_type"] == "rental_case" and p["entity_key"] == "boxim:contract:500" for p in wiki)

            # 4. Signed Webhook Receiver: reject bad signature (401)
            ts = str(int(time.time()))
            wh_payload = {
                "event_id": "bxevt_test_pending_01",
                "event_type": "CONTRACT_PENDING_SIGN",
                "external_user_id": "boxim_u_101",
                "data": {"contractId": 500, "houseTitle": "西湖区精装两居近地铁"},
            }
            raw_wh = json.dumps(wh_payload, ensure_ascii=False).encode("utf-8")

            bad_wh = await client.post(
                "/api/v1/webhooks/boxim",
                content=raw_wh,
                headers={
                    "Content-Type": "application/json",
                    "X-BoxIM-Event-Id": "bxevt_test_pending_01",
                    "X-BoxIM-Timestamp": ts,
                    "X-BoxIM-Signature": "0" * 64,
                },
            )
            assert bad_wh.status_code == 401

            # Valid signed CONTRACT_PENDING_SIGN webhook -> runs 4D pre-audit + creates reminder!
            good_sig = _sign_webhook(webhook_secret, ts, raw_wh)
            ok_wh = await client.post(
                "/api/v1/webhooks/boxim",
                content=raw_wh,
                headers={
                    "Content-Type": "application/json",
                    "X-BoxIM-Event-Id": "bxevt_test_pending_01",
                    "X-BoxIM-Timestamp": ts,
                    "X-BoxIM-Signature": good_sig,
                },
            )
            assert ok_wh.status_code == 200
            assert ok_wh.json()["handled"] is True
            assert ok_wh.json()["risk_count"] >= 8

            # Replay same event_id -> deduplicated!
            dup_wh = await client.post(
                "/api/v1/webhooks/boxim",
                content=raw_wh,
                headers={
                    "Content-Type": "application/json",
                    "X-BoxIM-Event-Id": "bxevt_test_pending_01",
                    "X-BoxIM-Timestamp": ts,
                    "X-BoxIM-Signature": good_sig,
                },
            )
            assert dup_wh.json()["deduplicated"] is True

            # Valid signed APPOINTMENT_CONFIRMED webhook -> creates viewing reminder
            appt_payload = {
                "event_id": "bxevt_test_appt_01",
                "event_type": "APPOINTMENT_CONFIRMED",
                "external_user_id": "boxim_u_101",
                "data": {
                    "appointmentId": 77,
                    "houseTitle": "西湖区精装两居近地铁",
                    "city": "杭州",
                    "district": "西湖区",
                    "appointTime": int((time.time() + 86400) * 1000),
                },
            }
            raw_appt = json.dumps(appt_payload, ensure_ascii=False).encode("utf-8")
            appt_wh = await client.post(
                "/api/v1/webhooks/boxim",
                content=raw_appt,
                headers={
                    "Content-Type": "application/json",
                    "X-BoxIM-Event-Id": "bxevt_test_appt_01",
                    "X-BoxIM-Timestamp": ts,
                    "X-BoxIM-Signature": _sign_webhook(webhook_secret, ts, raw_appt),
                },
            )
            assert appt_wh.status_code == 200
            assert appt_wh.json()["handled"] is True

            # 5. Revoke connection -> next legal query prompts OAuth card again
            disc = await client.delete("/api/v1/connectors/boxim", headers=hdr)
            assert disc.status_code == 200
            c2 = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "帮我再查一次租房合同"},
            )
            assert c2.json()["cards"][0]["card_type"] == "oauth_connect_card"


class FakeMultiHouseSubLandlordClient(FakeBoxIMClient):
    """Simulates a professional sub-landlord (4 houses) with ambiguous chat + cross-house fraud."""

    async def get_evidence_bundle(
        self, access_token: str, contract_id: int, chat_limit: int = 200
    ) -> dict[str, Any]:
        return {
            "contract": {
                "contractId": contract_id,
                "contractNo": "ZL202611260088",
                "houseAddress": "杭州市西湖区文三路1203室",
                "houseLayout": "2室1厅1卫,68平方米",
                "rentPrice": 4200,
                "deposit": 4200,
                "payType": "押一付一",
                "startDate": "2026-12-01",
                "endDate": "2027-11-30",
                "terms": "提前退租没收全部押金。",
                "status": 0,
            },
            "house": {
                "houseId": 88,
                "title": "西湖区文三路1203两居",
                "city": "杭州",
                "district": "西湖区",
                "price": 4200,
                "payType": "押一付一",
            },
            "landlordCredit": {
                "landlordOpenId": "boxim_u_202",
                "maskedName": "赵**",
                "isVerifiedLandlord": True,
                "isBanned": False,
                "applyStatus": 1,
                "hasProofSubmitted": False,
                "totalReports": 0,
                "confirmedReports": 0,
                "reportReasons": {},
                "reviewCount": 0,
                "avgRating": 0.0,
                "lowRatingCount": 0,
                "frequentTags": [],
                "totalHouseCount": 4,
                "activeHouseCount": 3,
                "suspectedSubLandlord": True,
            },
            "chatMessages": [
                {
                    "messageId": 9105,
                    "seqNo": 25,
                    "senderRole": "LANDLORD",
                    "content": "放心，提前15天说好就全额退押金。",
                    "attribution": "AMBIGUOUS",
                    "attributionSource": "UNANCHORED_MULTI_HOUSE",
                    "contextMessages": [
                        "[房源卡片: 滨江区江景802一居]",
                        "租客：那押金退还怎么算？",
                        "房东：放心，提前15天说好就全额退押金。",
                    ],
                },
            ],
            "chatMessageCount": 1,
            "crossHouseSignals": [
                {
                    "signalType": "OFF_PLATFORM_PAYMENT",
                    "messageId": 9102,
                    "seqNo": 12,
                    "attributedHouseId": 89,
                    "attributedHouseTitle": "滨江区江景802一居",
                    "attributionSource": "CARD_ANCHOR",
                    "content": "802那套你先微信直接转2000定金，不用走平台。",
                }
            ],
            "chatAttribution": {
                "targetHouseId": 88,
                "multiHouseContext": True,
                "matchedCount": 0,
                "ambiguousCount": 1,
                "excludedOtherHouseCount": 2,
                "refHouseIdCount": 0,
                "cardAnchorCount": 2,
                "anchorCount": 2,
                "seenHouseIds": [88, 89],
            },
        }


@pytest.mark.asyncio
async def test_multi_house_sub_landlord_confidence_grading_and_human_confirmation_loop(tmp_path: Path):
    db_file = tmp_path / "test_multihouse.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
        jwt_secret="pytest-multihouse-secret-at-least-32-bytes",
    )
    app = create_app(settings_override=settings)
    fake_boxim = FakeMultiHouseSubLandlordClient(settings)

    async with app.router.lifespan_context(app):
        app.state.boxim = fake_boxim
        transport = ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post(
                "/api/v1/auth/dev-login",
                json={"phone": "13500009999", "nickname": "MultiTenant"},
            )
            hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # Link OAuth
            start = await client.post("/api/v1/connectors/boxim/start", headers=hdr)
            state = start.json()["state"]
            cb = await client.post(
                "/api/v1/connectors/boxim/callback",
                headers=hdr,
                json={"code": "mock_code_multi", "state": state},
            )
            assert cb.status_code == 200

            # 1. First audit: sub-landlord risk + cross-house off-platform fraud + AMBIGUOUS deposit downgraded to MEDIUM
            r1 = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "帮我审查合同 #500 的风险"},
            )
            assert r1.status_code == 200
            card1 = r1.json()["cards"][0]
            risks1 = {r["risk_code"]: r for r in card1["data"]["risks"]}

            assert "SUSPECTED_SUB_LANDLORD" in risks1
            assert risks1["SUSPECTED_SUB_LANDLORD"]["level"] == "HIGH"
            assert "第716条" in risks1["SUSPECTED_SUB_LANDLORD"]["legal_basis"]

            assert "CROSS_HOUSE_OFF_PLATFORM_PAYMENT" in risks1
            assert risks1["CROSS_HOUSE_OFF_PLATFORM_PAYMENT"]["level"] == "HIGH"
            assert risks1["CROSS_HOUSE_OFF_PLATFORM_PAYMENT"]["attribution_status"] == "CROSS_HOUSE_ENTITY_RISK"

            dep1 = risks1["CHAT_VS_CONTRACT_DEPOSIT_CONFLICT"]
            assert dep1["level"] == "MEDIUM"
            assert dep1["confidence"] == "MEDIUM_AMBIGUOUS"
            assert dep1["needs_confirmation"] is True
            assert dep1["evidence_message_id"] == "9105"
            assert len(dep1["context_messages"]) == 3
            assert any(a["type"] == "evidence_confirm" for a in card1["actions"])

            # 2. Tenant dismisses message 9105 as belonging to another house -> false positive suppressed!
            dismiss = await client.post(
                "/api/v1/legal/contracts/500/evidence-confirm",
                headers=hdr,
                json={
                    "message_id": "9105",
                    "risk_code": "CHAT_VS_CONTRACT_DEPOSIT_CONFLICT",
                    "verdict": "OTHER_HOUSE_DISMISSED",
                },
            )
            assert dismiss.status_code == 200
            assert dismiss.json()["ok"] is True

            r2 = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "再帮我复审一下合同 #500"},
            )
            risks2 = {r["risk_code"]: r for r in r2.json()["cards"][0]["data"]["risks"]}
            assert "CHAT_VS_CONTRACT_DEPOSIT_CONFLICT" not in risks2
            assert "SUSPECTED_SUB_LANDLORD" in risks2
            assert "CROSS_HOUSE_OFF_PLATFORM_PAYMENT" in risks2

            # 3. Tenant instead confirms message 9105 belongs to target house -> upgraded to HIGH USER_CONFIRMED!
            confirm = await client.post(
                "/api/v1/legal/contracts/500/evidence-confirm",
                headers=hdr,
                json={
                    "message_id": "9105",
                    "risk_code": "CHAT_VS_CONTRACT_DEPOSIT_CONFLICT",
                    "verdict": "CONFIRMED_TARGET",
                },
            )
            assert confirm.status_code == 200

            r3 = await client.post(
                "/api/v1/chat/send",
                headers=hdr,
                json={"message": "重新审查合同 #500"},
            )
            risks3 = {r["risk_code"]: r for r in r3.json()["cards"][0]["data"]["risks"]}
            dep3 = risks3["CHAT_VS_CONTRACT_DEPOSIT_CONFLICT"]
            assert dep3["level"] == "HIGH"
            assert dep3["confidence"] == "HIGH"
            assert dep3["attribution_status"] == "USER_CONFIRMED"
            assert dep3["needs_confirmation"] is False
