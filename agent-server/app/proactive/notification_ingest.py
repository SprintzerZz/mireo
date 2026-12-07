from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.sms_parser import looks_like_12306_sms, parse_12306_sms
from app.db.idempotency import try_claim_event
from app.db.models import ProactiveReminder, TripItinerary, utc_now
from app.memory.embeddings import EmbeddingService
from app.memory.wiki_store import consolidate_trip_into_wiki
from app.proactive.device_hand import DeviceHandHub
from app.proactive.scheduler import ensure_user_policy, schedule_trip_reminder
from app.security.crypto import mask_pii

_TRAIN_NO_RE = re.compile(r"(?<![A-Za-z0-9])([GDCZTKYL]\d{1,5})(?!\d)\s*次?", re.IGNORECASE)
_GATE_CHANGE_RE = re.compile(r"检票口(?:变更为|调整为|改为|[:：\s]+)([A-Za-z0-9\-]+)")
_DELAY_RE = re.compile(r"(?:晚点|延误)(?:约|预计)?\s*(\d{1,3})\s*分钟")

_RAIL_PACKAGES = (
    "com.MobileTicket",
    "com.android.mms",
    "com.google.android.apps.messaging",
    "com.huawei.mms",
    "com.xiaomi.mms",
    "com.coloros.mms",
    "com.vivo.message",
    "com.samsung.android.messaging",
)


@dataclass(slots=True)
class NotificationIngestResult:
    handled: bool
    action: str
    summary: str
    trip_id: str | None = None
    reminder_id: str | None = None
    deduplicated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "handled": self.handled,
            "action": self.action,
            "summary": self.summary,
            "trip_id": self.trip_id,
            "reminder_id": self.reminder_id,
            "deduplicated": self.deduplicated,
        }


async def ingest_android_notification(
    db: AsyncSession,
    *,
    user_id: int,
    package_name: str,
    app_name: str,
    title: str,
    text: str,
    notification_key: str = "",
    hub: DeviceHandHub | None = None,
    embedder: EmbeddingService | None = None,
) -> NotificationIngestResult:
    """Silently process Android NotificationListenerService events into trips, alerts & wiki."""
    combined = f"{title} {text}".strip()
    if not combined:
        return NotificationIngestResult(handled=False, action="ignored", summary="空通知已忽略")

    # 1. Deterministic SHA-256 fingerprint for atomic idempotent dedup
    raw_sig = f"{user_id}|{package_name}|{notification_key or ''}|{title}|{text}"
    digest = hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()
    event_id = f"and_{digest[:40]}"

    is_rail_source = (
        any(pkg.lower() in package_name.lower() for pkg in _RAIL_PACKAGES)
        or "12306" in combined
        or "铁路" in combined
    )

    # 2. Case A: 12306 ticket purchase confirmation -> create trip + reminder + wiki
    if is_rail_source and looks_like_12306_sms(combined):
        parsed = parse_12306_sms(combined)
        if parsed is not None:
            claimed = await try_claim_event(
                db,
                event_id=event_id,
                provider="android_notif",
                event_type="RAIL_TICKET_SMS",
                payload_hash=digest,
            )
            if not claimed:
                return NotificationIngestResult(
                    handled=False,
                    action="deduplicated",
                    summary="重复通知已去重忽略",
                    deduplicated=True,
                )
            policy = await ensure_user_policy(db, user_id)
            trip = TripItinerary(
                user_id=user_id,
                trip_type="TRAIN_12306",
                train_no=parsed.train_no,
                depart_station=parsed.depart_station,
                arrive_station=parsed.arrive_station,
                depart_time=parsed.depart_time,
                arrive_time=parsed.arrive_time,
                seat_info=parsed.seat_info,
                ticket_gate=parsed.ticket_gate,
                source="NOTIF_CAPTURE",
                status="UPCOMING",
            )
            db.add(trip)
            await db.flush()

            reminder = await schedule_trip_reminder(
                db, user_id=user_id, trip=trip, policy=policy
            )
            await consolidate_trip_into_wiki(db, user_id, trip, embedder=embedder)

            summary = (
                f"已无感捕获 12306 出票通知：{trip.train_no}（{trip.depart_station}→{trip.arrive_station}），"
                "已自动创建发车提醒并更新个人出行 Wiki。"
            )
            if hub is not None:
                await hub.push_to_user(
                    user_id,
                    {
                        "event": "proactive_reminder",
                        "reminder_id": str(reminder.id),
                        "category": "train_12306",
                        "priority": 1,
                        "title": summary,
                        "payload": reminder.payload_json,
                    },
                )
            return NotificationIngestResult(
                handled=True,
                action="trip_created",
                summary=summary,
                trip_id=str(trip.id),
                reminder_id=str(reminder.id),
            )

    # 3. Case B: 12306 Gate Change or Delay Alert -> update trip + CRITICAL immediate push
    train_m = _TRAIN_NO_RE.search(combined)
    gate_m = _GATE_CHANGE_RE.search(combined)
    delay_m = _DELAY_RE.search(combined)
    if is_rail_source and train_m and (gate_m or delay_m):
        train_no = train_m.group(1).upper()
        claimed = await try_claim_event(
            db,
            event_id=event_id,
            provider="android_notif",
            event_type="RAIL_STATUS_ALERT",
            payload_hash=digest,
        )
        if not claimed:
            return NotificationIngestResult(
                handled=False,
                action="deduplicated",
                summary="重复通知已去重忽略",
                deduplicated=True,
            )
        trip = await db.scalar(
            select(TripItinerary)
            .where(
                TripItinerary.user_id == user_id,
                TripItinerary.train_no == train_no,
                TripItinerary.status == "UPCOMING",
            )
            .order_by(TripItinerary.depart_time.desc())
        )
        changes: list[str] = []
        if gate_m:
            new_gate = gate_m.group(1).strip()
            changes.append(f"检票口变更为 {new_gate}")
            if trip is not None:
                trip.ticket_gate = new_gate
        if delay_m:
            changes.append(f"预计晚点 {delay_m.group(1)} 分钟")

        alert_title = f"紧急列车变动：{train_no} {'，'.join(changes)}"
        rem = ProactiveReminder(
            user_id=user_id,
            category="train_12306",
            dedup_key=f"rail_alert:{train_no}:{digest[:12]}",
            priority=1,
            trigger_at=utc_now(),
            title=alert_title,
            payload_json={
                "train_no": train_no,
                "raw_summary": mask_pii(combined)[:240],
                "trip_id": str(trip.id) if trip else None,
            },
            status="SENT",
            sent_at=utc_now(),
        )
        db.add(rem)
        await db.flush()
        if trip is not None:
            await consolidate_trip_into_wiki(db, user_id, trip, embedder=embedder)

        if hub is not None:
            await hub.push_to_user(
                user_id,
                {
                    "event": "proactive_reminder",
                    "reminder_id": str(rem.id),
                    "category": "train_12306",
                    "priority": 1,
                    "title": alert_title,
                    "payload": rem.payload_json,
                },
            )
        return NotificationIngestResult(
            handled=True,
            action="rail_alert_pushed",
            summary=alert_title,
            trip_id=str(trip.id) if trip else None,
            reminder_id=str(rem.id),
        )

    # 4. Case C: anyujia rental contract / viewing appointment notification bridge
    is_rental = (
        "boxim" in package_name.lower()
        or "box.im" in package_name.lower()
        or any(k in combined for k in ("电子租赁合同", "待签署合同", "预约看房", "房东确认看房"))
    )
    if is_rental:
        claimed = await try_claim_event(
            db,
            event_id=event_id,
            provider="android_notif",
            event_type="RENTAL_APP_NOTIF",
            payload_hash=digest,
        )
        if not claimed:
            return NotificationIngestResult(
                handled=False,
                action="deduplicated",
                summary="重复通知已去重忽略",
                deduplicated=True,
            )
        category = "rental_legal" if "合同" in combined else "viewing"
        alert_title = (
            f"租房合同提醒：{mask_pii(title or text)[:60]}"
            if category == "rental_legal"
            else f"看房动态提醒：{mask_pii(title or text)[:60]}"
        )
        rem = ProactiveReminder(
            user_id=user_id,
            category=category,
            dedup_key=f"rental_notif:{digest[:16]}",
            priority=1 if category == "rental_legal" else 2,
            trigger_at=utc_now() + timedelta(seconds=5),
            title=alert_title,
            payload_json={
                "app_name": app_name,
                "package_name": package_name,
                "summary": mask_pii(combined)[:280],
            },
            status="PENDING",
        )
        db.add(rem)
        await db.flush()
        if hub is not None:
            await hub.push_to_user(
                user_id,
                {
                    "event": "proactive_reminder",
                    "reminder_id": str(rem.id),
                    "category": category,
                    "priority": rem.priority,
                    "title": alert_title,
                    "payload": rem.payload_json,
                },
            )
        return NotificationIngestResult(
            handled=True,
            action="rental_reminder_created",
            summary=alert_title,
            reminder_id=str(rem.id),
        )

    return NotificationIngestResult(
        handled=False,
        action="ignored",
        summary=f"非关注类别通知（{app_name or package_name}），未落库以保护隐私",
    )
