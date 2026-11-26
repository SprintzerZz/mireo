from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import User
from app.db.session import get_db
from app.memory.opening_note import build_opening_note
from app.proactive.notification_ingest import ingest_android_notification
from app.security.auth import get_current_user
from app.security.sentinel import SentinelGate

router = APIRouter(prefix="/api/v1", tags=["device-hand-and-sentinel"])


class AndroidNotificationIn(BaseModel):
    package_name: str = Field(..., min_length=1, max_length=128)
    app_name: str = Field(default="", max_length=64)
    title: str = Field(default="", max_length=256)
    text: str = Field(default="", max_length=2000)
    notification_key: str = Field(default="", max_length=128)


@router.get("/chat/opening-note")
async def get_opening_note(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """nanoMuse-style MEMORY_OPENING_NOTE for unprompted recall on fresh session open."""
    return await build_opening_note(db, current_user.id)


@router.post("/ingest/notification")
async def ingest_notification(
    req: AndroidNotificationIn,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Receive silent Android NotificationListenerService captures (12306 / rental alerts)."""
    result = await ingest_android_notification(
        db,
        user_id=current_user.id,
        package_name=req.package_name,
        app_name=req.app_name,
        title=req.title,
        text=req.text,
        notification_key=req.notification_key,
        hub=request.app.state.hub,
        embedder=request.app.state.embedder,
    )
    await db.commit()
    return result.to_dict()


@router.get("/hand/devices")
async def list_online_hand_devices(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """List currently online Android Hand WebSocket nodes for the current user."""
    return {
        "devices": request.app.state.hub.list_online_devices(current_user.id),
    }


@router.get("/sentinel/audit")
async def get_sentinel_audit(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return recent Sentinel policy evaluations & approval decisions for full transparency."""
    rows = await SentinelGate.list_recent_audits(db, current_user.id, limit=50)
    return [
        {
            "id": str(r.id),
            "agent_id": r.agent_id,
            "action_name": r.action_name,
            "risk_level": r.risk_level,
            "decision": r.decision,
            "reason": r.reason,
            "target_summary": r.target_summary,
            "trace_id": r.trace_id,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]
