from __future__ import annotations

import logging
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta, timezone
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import WebSocket
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.idempotency import dialect_insert
from app.db.models import (
    ProactiveFeedback,
    ProactiveReminder,
    TripItinerary,
    UserPolicy,
    default_policy_dict,
    utc_now,
)
from app.db.session import get_session_factory

logger = logging.getLogger(__name__)
SHANGHAI_TZ = timezone(timedelta(hours=8))


class NotificationHub:
    """WebSocket connection hub with optional Redis Pub/Sub cross-node fan-out."""

    def __init__(self, cluster: Any | None = None) -> None:
        self._sockets: dict[int, set[WebSocket]] = defaultdict(set)
        self._cluster = cluster

    def attach_cluster(self, cluster: Any | None) -> None:
        self._cluster = cluster

    async def connect(self, user_id: int, ws: WebSocket) -> None:
        await ws.accept()
        self._sockets[user_id].add(ws)

    def disconnect(self, user_id: int, ws: WebSocket) -> None:
        self._sockets[user_id].discard(ws)
        if not self._sockets[user_id]:
            self._sockets.pop(user_id, None)

    async def deliver_local(self, user_id: int, event: dict[str, Any]) -> int:
        sockets = list(self._sockets.get(user_id, ()))
        delivered = 0
        for ws in sockets:
            try:
                await ws.send_json(event)
                delivered += 1
            except Exception:
                self.disconnect(user_id, ws)
        return delivered

    async def push_to_user(self, user_id: int, event: dict[str, Any]) -> int:
        delivered = await self.deliver_local(user_id, event)
        if self._cluster is not None and self._cluster.is_distributed:
            await self._cluster.publish_bus_message(
                {"type": "user_push", "user_id": user_id, "event": event}
            )
        return delivered

    async def handle_cluster_message(self, msg: dict[str, Any]) -> None:
        if msg.get("type") == "user_push" and msg.get("user_id") is not None:
            await self.deliver_local(int(msg["user_id"]), dict(msg.get("event") or {}))


async def ensure_user_policy(db: AsyncSession, user_id: int) -> UserPolicy:
    policy = await db.get(UserPolicy, user_id)
    if policy is not None:
        return policy
    stmt = (
        dialect_insert(db, UserPolicy)
        .values(
            user_id=user_id,
            quiet_start="22:30",
            quiet_end="07:30",
            daily_push_cap=3,
            policy_json=default_policy_dict(),
            updated_at=utc_now(),
        )
        .on_conflict_do_nothing(index_elements=["user_id"])
    )
    await db.execute(stmt)
    await db.flush()
    policy = await db.get(UserPolicy, user_id)
    assert policy is not None
    return policy


async def schedule_trip_reminder(
    db: AsyncSession,
    *,
    user_id: int,
    trip: TripItinerary,
    policy: UserPolicy,
) -> ProactiveReminder:
    lead_minutes = int((policy.policy_json or {}).get("train_lead_minutes", 120))
    trigger_at = trip.depart_time - timedelta(minutes=lead_minutes)
    now = utc_now()
    if trigger_at < now:
        trigger_at = now + timedelta(minutes=1)

    dedup_key = f"trip:{trip.train_no}:{trip.depart_time.strftime('%Y%m%d%H%M')}"
    existing = await db.scalar(
        select(ProactiveReminder).where(
            ProactiveReminder.user_id == user_id,
            ProactiveReminder.dedup_key == dedup_key,
        )
    )
    payload = {
        "trip_id": str(trip.id),
        "train_no": trip.train_no,
        "depart_station": trip.depart_station,
        "arrive_station": trip.arrive_station,
        "depart_time": trip.depart_time.isoformat(),
        "ticket_gate": trip.ticket_gate,
        "seat_info": trip.seat_info,
        "lead_minutes": lead_minutes,
    }
    title = f"发车提醒：{trip.train_no} ({trip.depart_station}→{trip.arrive_station})"
    if existing is not None:
        existing.trigger_at = trigger_at
        existing.payload_json = payload
        existing.title = title
        existing.status = "PENDING"
        await db.flush()
        return existing

    reminder = ProactiveReminder(
        user_id=user_id,
        category="train_12306",
        dedup_key=dedup_key,
        priority=1,  # Train departure is high priority
        trigger_at=trigger_at,
        title=title,
        payload_json=payload,
        status="PENDING",
    )
    db.add(reminder)
    await db.flush()
    return reminder


def is_in_quiet_hours(now_local: datetime, quiet_start: str, quiet_end: str) -> bool:
    try:
        sh, sm = (int(x) for x in quiet_start.split(":"))
        eh, em = (int(x) for x in quiet_end.split(":"))
    except Exception:
        return False
    cur = now_local.time()
    start_t, end_t = time(sh, sm), time(eh, em)
    if start_t <= end_t:
        return start_t <= cur <= end_t
    return cur >= start_t or cur <= end_t


async def scan_due_reminders(db: AsyncSession, hub: NotificationHub) -> int:
    """Scan pending due reminders, enforce user quiet hours & daily push caps, and dispatch."""
    now_utc = utc_now()
    now_local = now_utc.astimezone(SHANGHAI_TZ)
    stmt = (
        select(ProactiveReminder)
        .where(ProactiveReminder.status == "PENDING", ProactiveReminder.trigger_at <= now_utc)
        .order_by(ProactiveReminder.priority.asc(), ProactiveReminder.trigger_at.asc())
        .limit(50)
    )
    due_list = list((await db.scalars(stmt)).all())
    dispatched = 0

    for reminder in due_list:
        policy = await ensure_user_policy(db, reminder.user_id)
        muted = set((policy.policy_json or {}).get("muted_categories", []))
        if reminder.category in muted and reminder.priority > 1:
            reminder.status = "CANCELLED"
            continue

        if reminder.priority > 1 and is_in_quiet_hours(now_local, policy.quiet_start, policy.quiet_end):
            continue

        day_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        sent_today = await db.scalar(
            select(func.count(ProactiveReminder.id)).where(
                ProactiveReminder.user_id == reminder.user_id,
                ProactiveReminder.status == "SENT",
                ProactiveReminder.sent_at >= day_start,
            )
        )
        if reminder.priority > 1 and (sent_today or 0) >= policy.daily_push_cap:
            continue

        await hub.push_to_user(
            reminder.user_id,
            {
                "event": "proactive_reminder",
                "reminder_id": str(reminder.id),
                "category": reminder.category,
                "priority": reminder.priority,
                "title": reminder.title,
                "payload": reminder.payload_json,
            },
        )
        reminder.status = "SENT"
        reminder.sent_at = now_utc
        dispatched += 1

    if due_list:
        await db.commit()
    return dispatched


async def record_feedback_and_refine_policy(
    db: AsyncSession,
    *,
    user_id: int,
    reminder: ProactiveReminder,
    feedback_type: str,
    note: str = "",
) -> UserPolicy:
    """Record light user feedback and evolve per-user proactive rules (Linger-style refinement)."""
    fb = ProactiveFeedback(
        user_id=user_id,
        reminder_id=reminder.id,
        category=reminder.category,
        feedback_type=feedback_type,
        note=note,
        processed=True,
    )
    db.add(fb)

    policy = await ensure_user_policy(db, user_id)
    cfg = dict(policy.policy_json or default_policy_dict())

    if feedback_type == "done":
        reminder.status = "CANCELLED"
    elif feedback_type == "snooze":
        reminder.status = "PENDING"
        reminder.trigger_at = utc_now() + timedelta(minutes=30)
    elif feedback_type == "remind_earlier":
        if reminder.category == "train_12306":
            cfg["train_lead_minutes"] = min(360, int(cfg.get("train_lead_minutes", 120)) + 30)
        elif reminder.category == "viewing":
            cfg["viewing_lead_minutes"] = min(360, int(cfg.get("viewing_lead_minutes", 120)) + 30)
        elif reminder.category == "rental_pay":
            cfg["rent_pay_lead_days"] = min(14, int(cfg.get("rent_pay_lead_days", 3)) + 1)
    elif feedback_type == "mute_category":
        muted = list(cfg.get("muted_categories", []))
        if reminder.category not in muted:
            muted.append(reminder.category)
        cfg["muted_categories"] = muted
        if reminder.category == "weather":
            cfg["weather_mode"] = "off"
        reminder.status = "CANCELLED"

    policy.policy_json = cfg
    policy.last_refined_at = utc_now()
    policy.updated_at = utc_now()
    await db.flush()
    return policy


class ProactiveSchedulerService:
    def __init__(
        self,
        hub: NotificationHub,
        interval_seconds: int = 30,
        settings: Any = None,
        embedder: Any = None,
        mcp: Any = None,
        cluster: Any = None,
    ) -> None:
        self._hub = hub
        self._interval = interval_seconds
        self._settings = settings
        self._embedder = embedder
        self._mcp = mcp
        self._cluster = cluster
        self._scheduler = AsyncIOScheduler()

    def start(self) -> None:
        if not self._scheduler.running:
            self._scheduler.add_job(
                self._tick,
                trigger="interval",
                seconds=self._interval,
                id="proactive_reminder_scan",
                replace_existing=True,
            )
            if self._settings is not None:
                self._scheduler.add_job(
                    self._nightly_tick,
                    trigger="cron",
                    hour=self._settings.nightly_consolidation_hour,
                    minute=self._settings.nightly_consolidation_minute,
                    timezone=SHANGHAI_TZ,
                    id="nightly_memory_consolidation",
                    replace_existing=True,
                )
            self._scheduler.start()

    def shutdown(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    async def _tick(self) -> None:
        if self._cluster is not None:
            lock_ttl = (
                int(self._settings.scheduler_lock_ttl_seconds)
                if self._settings is not None
                else max(10, self._interval - 2)
            )
            async with self._cluster.distributed_lock("scheduler:tick", ttl_seconds=lock_ttl) as acquired:
                if not acquired:
                    logger.debug("Skipped scheduler tick: distributed lock held by peer node")
                    return
                await self._run_tick_body()
            return
        await self._run_tick_body()

    async def _run_tick_body(self) -> None:
        from app.agents.manager import normalize_schedule, run_agent_daily_brief
        from app.db.models import CustomAgent

        factory = get_session_factory()
        try:
            if self._mcp is not None and hasattr(self._mcp, "evict_idle_private_servers"):
                evicted = await self._mcp.evict_idle_private_servers()
                if evicted:
                    logger.info("Evicted %d idle private MCP sessions", evicted)
            async with factory() as db:
                count = await scan_due_reminders(db, self._hub)
                if count:
                    logger.info("Dispatched %d due proactive reminders", count)

                # Scan per-agent daily proactive schedules (e.g. Personal Assistant 08:00 weather + 12306)
                now_local = utc_now().astimezone(SHANGHAI_TZ)
                today_str = now_local.strftime("%Y-%m-%d")
                now_hm = now_local.strftime("%H:%M")
                agents = list(
                    (
                        await db.scalars(
                            select(CustomAgent).where(CustomAgent.is_enabled.is_(True))
                        )
                    ).all()
                )
                ran_agents = 0
                for agent in agents:
                    sched = normalize_schedule(agent.proactive_schedule_json)
                    if not sched.get("enabled"):
                        continue
                    if sched.get("last_run_date") == today_str:
                        continue
                    if now_hm >= sched.get("daily_time", "08:00"):
                        await run_agent_daily_brief(
                            db,
                            user_id=agent.user_id,
                            agent=agent,
                            mcp=self._mcp,
                            hub=self._hub,
                            force=False,
                        )
                        ran_agents += 1
                if ran_agents:
                    await db.commit()
                    logger.info("Executed %d scheduled custom agent daily briefs", ran_agents)
        except Exception:
            logger.exception("Proactive reminder scan error")

    async def _nightly_tick(self) -> None:
        if self._cluster is not None:
            nightly_ttl = (
                int(self._settings.nightly_lock_ttl_seconds)
                if self._settings is not None
                else 1800
            )
            async with self._cluster.distributed_lock(
                "scheduler:nightly", ttl_seconds=nightly_ttl
            ) as acquired:
                if not acquired:
                    logger.info("Skipped nightly consolidation: distributed lock held by peer node")
                    return
                await self._run_nightly_body()
            return
        await self._run_nightly_body()

    async def _run_nightly_body(self) -> None:
        from app.memory.nightly_consolidator import run_nightly_consolidation_all_users

        factory = get_session_factory()
        try:
            if self._mcp is not None and hasattr(self._mcp, "evict_idle_private_servers"):
                evicted = await self._mcp.evict_idle_private_servers()
                if evicted:
                    logger.info("Evicted %d idle private MCP sessions", evicted)
            async with factory() as db:
                reports = await run_nightly_consolidation_all_users(
                    db, settings=self._settings, embedder=self._embedder
                )
                logger.info("Nightly memory consolidation finished for %d users", len(reports))
        except Exception:
            logger.exception("Nightly memory consolidation error")
