from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ProactiveReminder, User, default_policy_dict, utc_now
from app.db.session import get_db
from app.proactive.scheduler import ensure_user_policy, record_feedback_and_refine_policy
from app.schemas.cards import ReminderFeedbackRequest, UserPolicyPatchRequest
from app.security.auth import get_current_user

router = APIRouter(prefix="/api/v1", tags=["reminders"])


@router.get("/reminders")
async def list_reminders(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = list(
        (
            await db.scalars(
                select(ProactiveReminder)
                .where(ProactiveReminder.user_id == current_user.id)
                .order_by(ProactiveReminder.trigger_at.asc())
                .limit(100)
            )
        ).all()
    )
    return [
        {
            "reminder_id": str(r.id),
            "category": r.category,
            "priority": r.priority,
            "title": r.title,
            "payload": r.payload_json,
            "status": r.status,
            "trigger_at": r.trigger_at.isoformat(),
            "sent_at": r.sent_at.isoformat() if r.sent_at else None,
        }
        for r in rows
    ]


@router.post("/reminders/{reminder_id}/feedback")
async def submit_reminder_feedback(
    reminder_id: int,
    req: ReminderFeedbackRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    reminder = await db.scalar(
        select(ProactiveReminder).where(
            ProactiveReminder.id == reminder_id,
            ProactiveReminder.user_id == current_user.id,
        )
    )
    if reminder is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reminder not found")

    policy = await record_feedback_and_refine_policy(
        db,
        user_id=current_user.id,
        reminder=reminder,
        feedback_type=req.feedback_type,
        note=req.note,
    )
    await db.commit()
    return {
        "reminder_id": str(reminder.id),
        "reminder_status": reminder.status,
        "updated_policy": policy.policy_json,
    }


@router.get("/policy")
async def get_policy(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    policy = await ensure_user_policy(db, current_user.id)
    await db.commit()
    return {
        "quiet_start": policy.quiet_start,
        "quiet_end": policy.quiet_end,
        "daily_push_cap": policy.daily_push_cap,
        "policy": policy.policy_json,
        "last_refined_at": policy.last_refined_at.isoformat() if policy.last_refined_at else None,
    }


@router.patch("/policy")
async def patch_policy(
    req: UserPolicyPatchRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    policy = await ensure_user_policy(db, current_user.id)
    if req.quiet_start is not None:
        policy.quiet_start = req.quiet_start
    if req.quiet_end is not None:
        policy.quiet_end = req.quiet_end
    if req.daily_push_cap is not None:
        policy.daily_push_cap = req.daily_push_cap

    cfg = dict(policy.policy_json or default_policy_dict())
    if req.train_lead_minutes is not None:
        cfg["train_lead_minutes"] = req.train_lead_minutes
    if req.viewing_lead_minutes is not None:
        cfg["viewing_lead_minutes"] = req.viewing_lead_minutes
    if req.rent_pay_lead_days is not None:
        cfg["rent_pay_lead_days"] = req.rent_pay_lead_days
    if req.weather_mode is not None:
        cfg["weather_mode"] = req.weather_mode
    policy.policy_json = cfg
    policy.updated_at = utc_now()
    await db.commit()
    return {
        "quiet_start": policy.quiet_start,
        "quiet_end": policy.quiet_end,
        "daily_push_cap": policy.daily_push_cap,
        "policy": policy.policy_json,
    }
