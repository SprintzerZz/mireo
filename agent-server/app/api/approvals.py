from __future__ import annotations

from datetime import UTC

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApprovalRequest, SentinelAuditLog, User, utc_now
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

    now = utc_now()
    exp = approval.expires_at
    if exp is not None:
        exp_utc = exp if exp.tzinfo is not None else exp.replace(tzinfo=UTC)
        if exp_utc < now:
            approval.status = "EXPIRED"
            approval.decided_at = now
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval request has expired",
            )

    approval.status = req.decision
    approval.decided_at = now
    await db.commit()

    # Auto-dispatch approved phone-hand commands over live WebSocket DeviceHandHub
    execution_result = None
    payload = approval.payload_json or {}
    if req.decision == "APPROVED" and approval.tool_name.startswith("device."):
        hub = request.app.state.hub
        if isinstance(hub, DeviceHandHub):
            execution_result = await hub.invoke_device_command(
                user_id=current_user.id,
                command=approval.tool_name,
                params=payload,
                required_capability="accessibility_hand",
                timeout_seconds=15.0,
            )
    elif req.decision == "APPROVED" and (
        approval.tool_name.startswith("mcp.") or payload.get("kind") == "mcp_tool"
    ):
        server_name = str(payload.get("server_name") or "")
        mcp_tool_name = str(payload.get("tool_name") or "")
        arguments = dict(payload.get("arguments") or {})
        raw_owner = payload.get("owner_user_id")
        owner_uid = int(raw_owner) if raw_owner is not None else 0
        if owner_uid not in (0, current_user.id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cross-tenant MCP approval execution denied",
            )
        mcp = request.app.state.mcp
        try:
            raw_res = await mcp.call_mcp_tool(
                server_name,
                mcp_tool_name,
                arguments,
                user_id=current_user.id,
                owner_user_id=owner_uid,
            )
            execution_result = {
                "ok": True,
                "owner_user_id": str(owner_uid),
                "server_name": server_name,
                "tool_name": mcp_tool_name,
                "data": raw_res,
            }
            audit_reason = f"用户 HITL 审批通过（approval_id={approval.id}），已执行 MCP 工具"
        except Exception as exc:
            execution_result = {
                "ok": False,
                "owner_user_id": str(owner_uid),
                "server_name": server_name,
                "tool_name": mcp_tool_name,
                "error": str(exc),
            }
            audit_reason = f"用户 HITL 审批通过（approval_id={approval.id}），执行失败：{exc}"
        db.add(
            SentinelAuditLog(
                user_id=current_user.id,
                agent_id=approval.agent_id,
                action_name=approval.tool_name,
                risk_level=approval.risk_level,
                decision="ALLOW" if execution_result["ok"] else "ERROR",
                reason=audit_reason[:512],
                target_summary=approval.action_summary[:512],
                trace_id=None,
            )
        )
        await db.commit()

    return {
        "approval_id": str(approval.id),
        "status": approval.status,
        "tool_name": approval.tool_name,
        "payload": payload,
        "execution_result": execution_result,
    }
