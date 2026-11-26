from __future__ import annotations

from datetime import timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.sms_parser import parse_12306_sms
from app.db.models import ApprovalRequest, TripItinerary, User, utc_now
from app.db.session import get_db
from app.memory.wiki_store import consolidate_trip_into_wiki
from app.proactive.scheduler import ensure_user_policy, schedule_trip_reminder
from app.schemas.cards import (
    CardAction,
    CardPayload,
    SmsParseRequest,
    SmsParseResponse,
    TripItemResponse,
)
from app.security.auth import get_current_user
from app.utils.ids import next_id

router = APIRouter(prefix="/api/v1/trips", tags=["trips"])
SHANGHAI_TZ = timezone(timedelta(hours=8))


@router.post("/parse-sms", response_model=SmsParseResponse)
async def parse_sms_and_schedule(
    req: SmsParseRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Parse pasted 12306 ticket SMS, create itinerary + proactive reminder + wiki entry."""
    parsed = parse_12306_sms(req.raw_text)
    if parsed is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="无法从文本中识别有效的 12306 车次与起止站信息，请粘贴完整出票短信。",
        )

    policy = await ensure_user_policy(db, current_user.id)
    trip = TripItinerary(
        user_id=current_user.id,
        trip_type="TRAIN_12306",
        train_no=parsed.train_no,
        depart_station=parsed.depart_station,
        arrive_station=parsed.arrive_station,
        depart_time=parsed.depart_time,
        arrive_time=parsed.arrive_time,
        seat_info=parsed.seat_info,
        ticket_gate=parsed.ticket_gate,
        linked_entity=req.linked_entity,
        source="TEXT_PARSE",
        status="UPCOMING",
    )
    db.add(trip)
    await db.flush()

    reminder = await schedule_trip_reminder(
        db, user_id=current_user.id, trip=trip, policy=policy
    )
    await consolidate_trip_into_wiki(
        db, current_user.id, trip, embedder=request.app.state.embedder
    )

    approval = ApprovalRequest(
        user_id=current_user.id,
        thread_id=f"sms_{trip.id}",
        agent_id="secretary_agent",
        tool_name="sync_system_calendar",
        risk_level="L2",
        action_summary=f"将 {trip.train_no}（{trip.depart_station}→{trip.arrive_station}）写入手机系统日历",
        payload_json={
            "trip_id": str(trip.id),
            "title": f"高铁 {trip.train_no} {trip.depart_station}→{trip.arrive_station}",
            "start_time": trip.depart_time.isoformat(),
            "end_time": trip.arrive_time.isoformat() if trip.arrive_time else None,
            "ticket_gate": trip.ticket_gate,
        },
        status="PENDING",
        expires_at=utc_now() + timedelta(hours=24),
    )
    db.add(approval)
    await db.commit()

    cards = [
        CardPayload(
            card_id=f"card_{next_id()}",
            card_type="reminder_card",
            agent_id="secretary_agent",
            title=f"已自动创建 12306 发车提醒 · {trip.train_no}",
            severity="INFO",
            data={
                "trip_id": str(trip.id),
                "reminder_id": str(reminder.id),
                "train_no": trip.train_no,
                "depart_station": trip.depart_station,
                "arrive_station": trip.arrive_station,
                "depart_time": trip.depart_time.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M"),
                "seat_info": trip.seat_info,
                "ticket_gate": trip.ticket_gate,
                "trigger_at": reminder.trigger_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M"),
            },
            actions=[
                CardAction(
                    type="feedback",
                    label="早点提醒",
                    reminder_id=str(reminder.id),
                    payload={"feedback_type": "remind_earlier"},
                )
            ],
            feedback_enabled=True,
        ),
        CardPayload(
            card_id=f"card_{next_id()}",
            card_type="approval_action_card",
            agent_id="secretary_agent",
            title="是否同步到手机系统日历？",
            severity="INFO",
            data={"approval_id": str(approval.id), "summary": approval.action_summary},
            actions=[
                CardAction(type="approve", label="确认写入", approval_id=str(approval.id)),
                CardAction(type="reject", label="取消", approval_id=str(approval.id)),
            ],
        ),
    ]

    return SmsParseResponse(
        trip=TripItemResponse(
            id=str(trip.id),
            train_no=trip.train_no,
            depart_station=trip.depart_station,
            arrive_station=trip.arrive_station,
            depart_time=trip.depart_time,
            arrive_time=trip.arrive_time,
            seat_info=trip.seat_info,
            ticket_gate=trip.ticket_gate,
            status=trip.status,
        ),
        reminder_id=str(reminder.id),
        reminder_trigger_at=reminder.trigger_at,
        cards=cards,
    )


@router.get("", response_model=list[TripItemResponse])
async def list_trips(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = list(
        (
            await db.scalars(
                select(TripItinerary)
                .where(TripItinerary.user_id == current_user.id)
                .order_by(TripItinerary.depart_time.asc())
                .limit(50)
            )
        ).all()
    )
    return [
        TripItemResponse(
            id=str(t.id),
            train_no=t.train_no,
            depart_station=t.depart_station,
            arrive_station=t.arrive_station,
            depart_time=t.depart_time,
            arrive_time=t.arrive_time,
            seat_info=t.seat_info,
            ticket_gate=t.ticket_gate,
            status=t.status,
        )
        for t in rows
    ]
