from __future__ import annotations

from datetime import timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EntityWiki, ProactiveReminder, TripItinerary, utc_now

SHANGHAI_TZ = timezone(timedelta(hours=8))


async def build_opening_note(db: AsyncSession, user_id: int) -> dict[str, Any]:
    """Build nanoMuse-style MEMORY_OPENING_NOTE: surface 1-2 highest-value memories on fresh session open."""
    now = utc_now()
    horizon = now + timedelta(days=7)

    # Slot 1: Imminent 12306 trip within next 7 days
    trips = list(
        (
            await db.scalars(
                select(TripItinerary)
                .where(
                    TripItinerary.user_id == user_id,
                    TripItinerary.status == "UPCOMING",
                    TripItinerary.depart_time >= now - timedelta(hours=1),
                    TripItinerary.depart_time <= horizon,
                )
                .order_by(TripItinerary.depart_time.asc())
                .limit(2)
            )
        ).all()
    )

    # Slot 2: Pending reminders
    reminders = list(
        (
            await db.scalars(
                select(ProactiveReminder)
                .where(
                    ProactiveReminder.user_id == user_id,
                    ProactiveReminder.status == "PENDING",
                )
                .order_by(ProactiveReminder.priority.asc(), ProactiveReminder.trigger_at.asc())
                .limit(2)
            )
        ).all()
    )

    # Slot 3: Most recently updated non-summary wiki entity
    recent_wiki = list(
        (
            await db.scalars(
                select(EntityWiki)
                .where(
                    EntityWiki.user_id == user_id,
                    EntityWiki.entity_type != "session_summary",
                )
                .order_by(EntityWiki.updated_at.desc())
                .limit(3)
            )
        ).all()
    )

    notes: list[str] = []
    suggested_prompts: list[str] = []

    if trips:
        t = trips[0]
        dep = t.depart_time.astimezone(SHANGHAI_TZ).strftime("%m月%d日 %H:%M")
        gate = f"（检票口 {t.ticket_gate}）" if t.ticket_gate else ""
        notes.append(f"近期行程：{dep} {t.train_no} {t.depart_station}→{t.arrive_station}{gate}")
        dest_city = t.arrive_station.rstrip("东南西北虹桥站")
        suggested_prompts.append(f"查一下{dest_city}明天天气")
    elif reminders:
        r = reminders[0]
        trig = r.trigger_at.astimezone(SHANGHAI_TZ).strftime("%m月%d日 %H:%M")
        notes.append(f"待办提醒：{r.title}（将于 {trig} 触发）")

    for w in recent_wiki:
        if len(notes) >= 2:
            break
        if w.entity_type == "rental_case":
            budget = (w.facts_json or {}).get("budget_max")
            city = (w.facts_json or {}).get("target_city") or ""
            detail = f"{city}租房预算 {budget} 元" if budget else w.title
            notes.append(f"租房档案：{detail}")
            suggested_prompts.append("帮我检查租房 App 合同与房东风险")
        elif w.entity_type == "user_note":
            first_line = w.summary_md.splitlines()[0].lstrip("- ").strip()[:48]
            notes.append(f"你让我记住的：{first_line}")
        elif w.entity_type == "user_profile" and (w.facts_json or {}).get("home_city"):
            home = w.facts_json["home_city"]
            notes.append(f"常驻城市：{home}")
            suggested_prompts.append(f"查一下{home}今天天气")

    if not notes:
        return {
            "has_note": False,
            "greeting": "你好，我是你的私人总管。可以查 12306、看天气、审查租房合同，或帮你在手机上操作应用。",
            "slots": [],
            "suggested_prompts": [
                "明天帮我查北京到杭州的高铁，顺便看下杭州天气",
                "记住：我每周三晚上8点开组会",
            ],
        }

    return {
        "has_note": True,
        "greeting": "欢迎回来！我为你留意了这些近况：\n" + "\n".join(f"• {n}" for n in notes[:2]),
        "slots": notes[:2],
        "suggested_prompts": list(dict.fromkeys(suggested_prompts))[:3],
    }
