from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApprovalRequest, User, utc_now
from app.db.session import get_db
from app.proactive.device_hand import DeviceHandHub
from app.schemas.cards import ApprovalDecisionRequest
from app.security.auth import get_current_user

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])


@router.get("")
async def list_approvals(
    status_filter: str = "PENDING",
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = list(
        (
            await db.scalars(
                select(ApprovalRequest)
                .where(
                    ApprovalRequest.user_id == current_user.id,
                    ApprovalRequest.status == status_filter,
                )
                .order_by(ApprovalRequest.created_at.desc())
                .limit(50)
            )
        ).all()
    )
    return [
        {
            "approval_id": str(a.id),
            "agent_id": a.agent_id,
            "tool_name": a.tool_name,
            "risk_level": a.risk_level,
            "action_summary": a.action_summary,
            "payload": a.payload_json,
            "status": a.status,
            "expires_at": a.expires_at.isoformat(),
        }
        for a in rows
    ]


@router.post("/{approval_id}/decide")
async def decide_approval(
    approval_id: int,
    req: ApprovalDecisionRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    approval = await db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.id == approval_id,
            ApprovalRequest.user_id == current_user.id,
        )
    )
    if approval is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval not found")
    if approval.status != "PENDING":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Approval already finalized with status {approval.status}",
        )

    approval.status = req.decision
    approval.decided_at = utc_now()
    await db.commit()

    # Auto-dispatch approved phone-hand commands over live WebSocket DeviceHandHub
    execution_result = None
    if req.decision == "APPROVED" and approval.tool_name.startswith("device."):
        hub = request.app.state.hub
        if isinstance(hub, DeviceHandHub):
            execution_result = await hub.invoke_device_command(
                user_id=current_user.id,
                command=approval.tool_name,
                params=approval.payload_json or {},
                required_capability="accessibility_hand",
                timeout_seconds=15.0,
            )

    return {
        "approval_id": str(approval.id),
        "status": approval.status,
        "tool_name": approval.tool_name,
        "payload": approval.payload_json,
        "execution_result": execution_result,
    }
