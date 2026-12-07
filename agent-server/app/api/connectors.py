from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.idempotency import try_claim_event
from app.db.models import (
    ExternalConnection,
    ProactiveReminder,
    User,
    utc_now,
)
from app.db.session import get_db
from app.graph.agents.legal_agent import REQUIRED_BOXIM_SCOPES
from app.graph.agents.legal_analyzer import analyze_four_dimensional_rental
from app.memory.wiki_store import get_entity_page, upsert_entity_page
from app.proactive.scheduler import ensure_user_policy
from app.security.auth import get_current_user
from app.security.crypto import encrypt_secret, verify_webhook_signature

router = APIRouter(prefix="/api/v1", tags=["connectors-and-webhooks"])
SHANGHAI_TZ = timezone(timedelta(hours=8))


class BoxIMOAuthCallbackRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=256)
    state: str = Field(default="", max_length=128)
    redirect_uri: str | None = None
    code_verifier: str | None = None


class EvidenceConfirmRequest(BaseModel):
    message_id: str = Field(..., min_length=1, max_length=64)
    verdict: Literal["CONFIRMED_TARGET", "OTHER_HOUSE_DISMISSED"]
    risk_code: str = Field(default="", max_length=100)
    note: str = Field(default="", max_length=300)


@router.post("/legal/contracts/{contract_id}/evidence-confirm")
async def confirm_legal_chat_evidence(
    contract_id: int,
    req: EvidenceConfirmRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Persist human-in-the-loop confirmation for ambiguous multi-house chat evidence into Entity Wiki."""
    entity_key = f"boxim:contract:{contract_id}"
    existing = await get_entity_page(
        db,
        user_id=current_user.id,
        entity_type="rental_case",
        entity_key=entity_key,
    )
    existing_facts = dict(existing.facts_json or {}) if existing is not None else {}
    confirmations = dict(existing_facts.get("evidence_confirmations") or {})
    confirmations[req.message_id] = req.verdict

    history = list(existing_facts.get("confirmation_history") or [])
    history.append(
        {
            "message_id": req.message_id,
            "risk_code": req.risk_code,
            "verdict": req.verdict,
            "note": req.note,
            "confirmed_at": utc_now().isoformat(),
        }
    )

    label = (
        "已确认属于本套房源承诺（升为高置信冲突）"
        if req.verdict == "CONFIRMED_TARGET"
        else "已排除为其他房源对话（后续审查不再误报）"
    )
    base_summary = existing.summary_md if existing is not None else f"- 合同 #{contract_id} 租房法律档案"
    new_line = f"\n- 人工证据核实（消息#{req.message_id}）：{label}"
    updated_summary = base_summary if new_line.strip() in base_summary else base_summary + new_line

    await upsert_entity_page(
        db,
        user_id=current_user.id,
        entity_type="rental_case",
        entity_key=entity_key,
        title=existing.title if existing is not None else f"租房合同档案 · #{contract_id}",
        summary_md=updated_summary,
        facts_json={
            "contract_id": str(contract_id),
            "evidence_confirmations": confirmations,
            "confirmation_history": history[-20:],
        },
        source_tag="user_confirm",
        embedder=getattr(request.app.state, "embedder", None),
    )
    await db.commit()
    return {
        "ok": True,
        "contract_id": str(contract_id),
        "message_id": req.message_id,
        "verdict": req.verdict,
        "label": label,
        "evidence_confirmations": confirmations,
    }


@router.post("/connectors/boxim/start")
async def start_boxim_oauth(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Generate PKCE challenge & consent URL to link anyujia rental app."""
    boxim = request.app.state.boxim
    settings = request.app.state.settings
    state, _, challenge = boxim.create_pkce_state(current_user.id)
    params = urlencode(
        {
            "response_type": "code",
            "client_id": settings.boxim_oauth_client_id,
            "redirect_uri": settings.boxim_oauth_redirect_uri,
            "scope": " ".join(s for s, _ in REQUIRED_BOXIM_SCOPES),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
    )
    return {
        "provider": "boxim",
        "provider_name": "anyujia",
        "state": state,
        "authorize_url": f"{settings.boxim_oauth_authorize_url}?{params}",
        "web_authorize_url": f"{settings.boxim_oauth_web_consent_url}?{params}",
        "scopes": [{"scope": s, "description": d} for s, d in REQUIRED_BOXIM_SCOPES],
    }


@router.post("/connectors/boxim/callback")
async def boxim_oauth_callback(
    req: BoxIMOAuthCallbackRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Exchange OAuth2 PKCE code for tokens and persist encrypted in pa_external_connection."""
    boxim = request.app.state.boxim
    verifier = req.code_verifier or (
        boxim.pop_pkce_verifier(req.state, current_user.id) if req.state else None
    )
    try:
        token_data = await boxim.exchange_code(
            code=req.code,
            redirect_uri=req.redirect_uri,
            code_verifier=verifier,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"OAuth 换取令牌失败：{exc}",
        ) from exc

    access_token = str(token_data["access_token"])
    refresh_token = token_data.get("refresh_token")
    expires_in = int(token_data.get("expires_in", 7200))
    scopes = [s for s in str(token_data.get("scope") or "").split() if s]
    ext_uid = str(token_data.get("external_user_id") or f"boxim_u_{current_user.id}")

    now = utc_now()
    existing = await db.scalar(
        select(ExternalConnection).where(
            ExternalConnection.user_id == current_user.id,
            ExternalConnection.provider == "boxim",
        )
    )
    if existing is None:
        conn = ExternalConnection(
            user_id=current_user.id,
            provider="boxim",
            external_user_id=ext_uid,
            scopes_json=scopes,
            access_token_enc=encrypt_secret(access_token),
            refresh_token_enc=encrypt_secret(str(refresh_token)) if refresh_token else None,
            token_expires_at=now + timedelta(seconds=expires_in),
            status="ACTIVE",
            last_synced_at=now,
        )
        db.add(conn)
    else:
        existing.external_user_id = ext_uid
        existing.scopes_json = scopes
        existing.access_token_enc = encrypt_secret(access_token)
        if refresh_token:
            existing.refresh_token_enc = encrypt_secret(str(refresh_token))
        existing.token_expires_at = now + timedelta(seconds=expires_in)
        existing.status = "ACTIVE"
        existing.last_synced_at = now
        existing.updated_at = now

    await db.commit()
    return {
        "connected": True,
        "provider": "boxim",
        "external_user_id": ext_uid,
        "scopes": scopes,
    }


@router.delete("/connectors/boxim")
async def disconnect_boxim(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conn = await db.scalar(
        select(ExternalConnection).where(
            ExternalConnection.user_id == current_user.id,
            ExternalConnection.provider == "boxim",
        )
    )
    if conn is not None:
        conn.status = "REVOKED"
        conn.updated_at = utc_now()
        await db.commit()
    return {"disconnected": True, "provider": "boxim"}


@router.post("/webhooks/boxim")
async def receive_boxim_webhook(
    request: Request,
    x_boxim_event_id: str = Header(..., alias="X-BoxIM-Event-Id"),
    x_boxim_timestamp: str = Header(..., alias="X-BoxIM-Timestamp"),
    x_boxim_signature: str = Header(..., alias="X-BoxIM-Signature"),
    db: AsyncSession = Depends(get_db),
):
    """Receive HMAC-SHA256 signed business events from anyujia and trigger proactive agent actions."""
    settings = request.app.state.settings
    raw_body = await request.body()

    # 1. Verify timestamp replay window (+/- 5 minutes) and HMAC-SHA256 signature
    try:
        ts_val = int(x_boxim_timestamp)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid timestamp") from exc
    if abs(int(time.time()) - ts_val) > 300:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Stale webhook timestamp")
    if not verify_webhook_signature(
        settings.boxim_webhook_secret, x_boxim_timestamp, raw_body, x_boxim_signature
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature")

    # 2. Atomic idempotent event claim (ON CONFLICT DO NOTHING -> zero 500 under concurrent duplicate storms)
    payload = await request.json()
    event_type = str(payload.get("event_type") or "")
    ext_uid = str(payload.get("external_user_id") or "")
    data = payload.get("data") or {}

    claimed = await try_claim_event(
        db,
        event_id=x_boxim_event_id,
        provider="boxim",
        event_type=event_type,
        payload_hash=hashlib.sha256(raw_body).hexdigest(),
    )
    if not claimed:
        await db.rollback()
        return {"received": True, "deduplicated": True, "event_id": x_boxim_event_id}

    conn = await db.scalar(
        select(ExternalConnection).where(
            ExternalConnection.provider == "boxim",
            ExternalConnection.external_user_id == ext_uid,
            ExternalConnection.status == "ACTIVE",
        )
    )
    if conn is None:
        await db.commit()
        return {"received": True, "handled": False, "reason": "No active user connection"}

    user_id = conn.user_id
    policy = await ensure_user_policy(db, user_id)
    hub = request.app.state.hub
    embedder = request.app.state.embedder

    if event_type == "CONTRACT_PENDING_SIGN":
        contract_id = int(data.get("contractId") or 0)
        house_title = str(data.get("houseTitle") or "租房合同")
        risk_summary = f"房东发起了「{house_title}」待签电子合同，建议签约前先完成四维法律审查。"
        risk_count = 0

        # Proactively run silent 4D pre-audit if anyujia API is reachable
        if contract_id > 0:
            try:
                from app.connectors.boxim_client import get_valid_boxim_token

                _, tok = await get_valid_boxim_token(db, user_id, request.app.state.boxim)
                if tok:
                    bundle = await request.app.state.boxim.get_evidence_bundle(tok, contract_id)
                    existing_case = await get_entity_page(
                        db,
                        user_id=user_id,
                        entity_type="rental_case",
                        entity_key=f"boxim:contract:{contract_id}",
                    )
                    saved_confirms = (
                        dict((existing_case.facts_json or {}).get("evidence_confirmations") or {})
                        if existing_case is not None
                        else {}
                    )
                    analysis = analyze_four_dimensional_rental(bundle, confirmations=saved_confirms)
                    risk_count = len(analysis.risks)
                    risk_summary = analysis.summary
            except Exception:
                pass

        title = (
            f"签约前预警：「{house_title}」检出 {risk_count} 项法律风险"
            if risk_count > 0
            else f"待签合同提醒：{house_title}"
        )
        rem = ProactiveReminder(
            user_id=user_id,
            category="rental_legal",
            dedup_key=f"boxim:pending_sign:{contract_id}:{x_boxim_event_id[:10]}",
            priority=1,
            trigger_at=utc_now(),
            title=title,
            payload_json={
                "contract_id": str(contract_id),
                "house_title": house_title,
                "risk_count": risk_count,
                "summary": risk_summary,
            },
            status="SENT",
            sent_at=utc_now(),
        )
        db.add(rem)
        await db.flush()
        await hub.push_to_user(
            user_id,
            {
                "event": "proactive_reminder",
                "reminder_id": str(rem.id),
                "category": "rental_legal",
                "priority": 1,
                "title": title,
                "payload": rem.payload_json,
            },
        )
        await db.commit()
        return {"received": True, "handled": True, "reminder_id": str(rem.id), "risk_count": risk_count}

    if event_type == "CONTRACT_SIGNED":
        contract_id = int(data.get("contractId") or 0)
        house_title = str(data.get("houseTitle") or "租赁合同")
        end_date_str = str(data.get("endDate") or "")
        lead_days = int((policy.policy_json or {}).get("rent_pay_lead_days", 3))
        trigger_at = utc_now() + timedelta(days=max(1, 30 - lead_days))
        if end_date_str:
            try:
                end_dt = datetime.fromisoformat(end_date_str).replace(hour=9, tzinfo=SHANGHAI_TZ)
                expire_trigger = end_dt - timedelta(days=30)
                if expire_trigger > utc_now():
                    trigger_at = expire_trigger
            except Exception:
                pass

        rem = ProactiveReminder(
            user_id=user_id,
            category="rental_expire",
            dedup_key=f"boxim:expire:{contract_id}",
            priority=2,
            trigger_at=trigger_at,
            title=f"租期到期前 30 天提醒：{house_title}",
            payload_json=data,
            status="PENDING",
        )
        db.add(rem)
        await upsert_entity_page(
            db,
            user_id=user_id,
            entity_type="rental_case",
            entity_key=f"boxim:contract:{contract_id}",
            title=f"已签租房合同 · {house_title}",
            summary_md=(
                f"- 房源：{house_title}\n"
                f"- 租金：{data.get('rentPrice', 0)}元/月（{data.get('payType', '')}）\n"
                f"- 租期：{data.get('startDate', '')} 至 {end_date_str}"
            ),
            facts_json=data,
            source_tag="boxim_webhook",
            embedder=embedder,
        )
        await db.commit()
        return {"received": True, "handled": True, "reminder_id": str(rem.id)}

    if event_type == "APPOINTMENT_CONFIRMED":
        appt_id = int(data.get("appointmentId") or 0)
        house_title = str(data.get("houseTitle") or "看房预约")
        appoint_ms = data.get("appointTime")
        lead_min = int((policy.policy_json or {}).get("viewing_lead_minutes", 120))
        if appoint_ms:
            appoint_dt = datetime.fromtimestamp(int(appoint_ms) / 1000.0, tz=SHANGHAI_TZ)
            trigger_at = max(utc_now() + timedelta(minutes=1), appoint_dt - timedelta(minutes=lead_min))
        else:
            trigger_at = utc_now() + timedelta(minutes=5)

        title = f"看房预约已确认：{house_title}（{data.get('city', '')}{data.get('district', '')}）"
        rem = ProactiveReminder(
            user_id=user_id,
            category="viewing",
            dedup_key=f"boxim:viewing:{appt_id}",
            priority=1,
            trigger_at=trigger_at,
            title=title,
            payload_json=data,
            status="PENDING",
        )
        db.add(rem)
        await db.flush()
        await hub.push_to_user(
            user_id,
            {
                "event": "proactive_reminder",
                "reminder_id": str(rem.id),
                "category": "viewing",
                "priority": 1,
                "title": title,
                "payload": data,
            },
        )
        await db.commit()
        return {"received": True, "handled": True, "reminder_id": str(rem.id)}

    await db.commit()
    return {"received": True, "handled": False, "event_type": event_type}
