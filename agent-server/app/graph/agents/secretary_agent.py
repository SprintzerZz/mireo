from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from app.connectors.mcp_tools import run_dynamic_mcp_tools_for_subagent
from app.connectors.sms_parser import looks_like_12306_sms, parse_12306_sms
from app.db.models import TripItinerary
from app.graph.llm import get_chat_model
from app.graph.state import GraphRuntimeDeps
from app.memory.context_budget import ContextBudgetPlanner
from app.memory.wiki_store import consolidate_trip_into_wiki
from app.proactive.scheduler import ensure_user_policy, schedule_trip_reminder
from app.schemas.cards import CardAction, CardPayload
from app.security.sentinel import SentinelGate
from app.utils.ids import next_id

SHANGHAI_TZ = timezone(timedelta(hours=8))

_KNOWN_CITIES = (
    "北京", "上海", "广州", "深圳", "杭州", "南京", "苏州", "成都", "武汉",
    "西安", "重庆", "天津", "长沙", "郑州", "合肥", "青岛", "厦门", "宁波",
    "无锡", "济南", "沈阳", "大连", "哈尔滨", "福州", "昆明", "南宁", "太原",
)
_ROUTE_RE = re.compile(
    r"(?:从)?(" + "|".join(_KNOWN_CITIES) + r")(?:市|站|南|北|东|西|虹桥)?\s*(?:到|去|前往|->|→|-)\s*("
    + "|".join(_KNOWN_CITIES)
    + r")(?:市|站|南|北|东|西|虹桥)?"
)
_EXPLICIT_DATE_RE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?")
_MD_RE = re.compile(r"(\d{1,2})月(\d{1,2})日")


async def run_secretary_subagent(
    *,
    message: str,
    shared_facts: dict[str, Any],
    wiki_index: list[dict[str, Any]],
    deps: GraphRuntimeDeps,
    recent_messages: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Secretary Sub-Agent: 12306 ticket query, SMS itinerary intake, weather advisory, & reminders."""
    cards: list[CardPayload] = []
    summaries: list[str] = []
    artifacts: dict[str, Any] = {}
    pending_approvals: list[dict[str, Any]] = []

    # 1. Highest-priority branch: user pasted a 12306 ticket confirmation SMS
    if looks_like_12306_sms(message):
        parsed = parse_12306_sms(message)
        if parsed is not None:
            policy = await ensure_user_policy(deps.db, deps.user_id)
            trip = TripItinerary(
                user_id=deps.user_id,
                trip_type="TRAIN_12306",
                train_no=parsed.train_no,
                depart_station=parsed.depart_station,
                arrive_station=parsed.arrive_station,
                depart_time=parsed.depart_time,
                arrive_time=parsed.arrive_time,
                seat_info=parsed.seat_info,
                ticket_gate=parsed.ticket_gate,
                source="TEXT_PARSE",
                status="UPCOMING",
            )
            deps.db.add(trip)
            await deps.db.flush()

            reminder = await schedule_trip_reminder(
                deps.db, user_id=deps.user_id, trip=trip, policy=policy
            )
            await consolidate_trip_into_wiki(
                deps.db, deps.user_id, trip, embedder=deps.embedder
            )

            # L2 write approval routed uniformly through SentinelGate
            verdict = await SentinelGate.evaluate(
                deps.db,
                user_id=deps.user_id,
                agent_id="secretary_agent",
                thread_id=deps.thread_id,
                trace_id=deps.trace_id,
                action_name="sync_system_calendar",
                base_level="L2",
                summary=f"将 {trip.train_no}（{trip.depart_station}→{trip.arrive_station}）写入手机系统日历",
                payload={
                    "trip_id": str(trip.id),
                    "title": f"高铁 {trip.train_no} {trip.depart_station}→{trip.arrive_station}",
                    "start_time": trip.depart_time.isoformat(),
                    "end_time": trip.arrive_time.isoformat() if trip.arrive_time else None,
                    "notes": f"席位 {trip.seat_info} 检票口 {trip.ticket_gate}".strip(),
                },
            )
            approval = verdict.approval
            assert approval is not None

            lead_min = int((policy.policy_json or {}).get("train_lead_minutes", 120))
            depart_disp = trip.depart_time.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M")

            cards.append(
                CardPayload(
                    card_id=f"card_{next_id()}",
                    card_type="reminder_card",
                    agent_id="secretary_agent",
                    title=f"已建行程与发车提醒 · {trip.train_no}",
                    severity="INFO",
                    data={
                        "trip_id": str(trip.id),
                        "reminder_id": str(reminder.id),
                        "train_no": trip.train_no,
                        "depart_station": trip.depart_station,
                        "arrive_station": trip.arrive_station,
                        "depart_time": depart_disp,
                        "seat_info": trip.seat_info,
                        "ticket_gate": trip.ticket_gate,
                        "lead_minutes": lead_min,
                        "trigger_at": reminder.trigger_at.astimezone(SHANGHAI_TZ).strftime(
                            "%Y-%m-%d %H:%M"
                        ),
                    },
                    actions=[
                        CardAction(
                            type="feedback",
                            label="早点提醒我",
                            reminder_id=str(reminder.id),
                            payload={"feedback_type": "remind_earlier"},
                        ),
                        CardAction(
                            type="deeplink",
                            label="打开 12306",
                            url="railway12306://",
                        ),
                    ],
                    feedback_enabled=True,
                )
            )
            cards.append(
                CardPayload(
                    card_id=f"card_{next_id()}",
                    card_type="approval_action_card",
                    agent_id="secretary_agent",
                    title="是否同步到手机系统日历？",
                    severity="INFO",
                    data={
                        "approval_id": str(approval.id),
                        "tool_name": approval.tool_name,
                        "risk_level": "L2",
                        "summary": approval.action_summary,
                    },
                    actions=[
                        CardAction(
                            type="approve",
                            label="确认写入日历",
                            approval_id=str(approval.id),
                        ),
                        CardAction(
                            type="reject",
                            label="暂不需要",
                            approval_id=str(approval.id),
                        ),
                    ],
                )
            )
            pending_approvals.append({"approval_id": str(approval.id), "tool": "sync_system_calendar"})
            artifacts["parsed_trip"] = {"trip_id": str(trip.id), "train_no": trip.train_no}
            summaries.append(
                f"已为你解析并保存 {trip.train_no}（{depart_disp} {trip.depart_station}→{trip.arrive_station}），"
                f"已按你的策略设置发车前 {lead_min} 分钟主动提醒，并同步至个人出行 Wiki。"
            )
            return {
                "summary": "\n".join(summaries),
                "artifacts": artifacts,
                "cards": [c.model_dump() for c in cards],
                "pending_approvals": pending_approvals,
            }

    # 2. Detect 12306 query intent and/or Weather intent (supports multi-turn follow-up carry-over!)
    wants_train = any(k in message for k in ("12306", "高铁", "火车", "动车", "车票", "车次", "余票"))
    wants_weather = any(k in message for k in ("天气", "下雨", "温度", "穿衣", "带伞", "气温", "预报"))
    if (
        not wants_train
        and not wants_weather
        and shared_facts.get("is_followup")
        and shared_facts.get("last_secretary_tool")
    ):
        if shared_facts["last_secretary_tool"] == "train":
            wants_train = True
        elif shared_facts["last_secretary_tool"] == "weather":
            wants_weather = True

    date_str = _extract_target_date(message)
    origin, destination = _extract_route(message, wiki_index, shared_facts)
    weather_city = _extract_weather_city(message, destination, wiki_index, shared_facts)

    coros: list[tuple[str, Any]] = []
    if wants_train:
        coros.append(
            (
                "train",
                deps.mcp.query_12306_tickets(
                    origin=origin, destination=destination, date_str=date_str
                ),
            )
        )
    if wants_weather:
        coros.append(("weather", deps.mcp.query_weather(city=weather_city, date_str=date_str)))

    if not coros:
        # Check dynamically hot-plugged MCP tools bound to secretary_agent before general reply
        dynamic_mcp_out = await run_dynamic_mcp_tools_for_subagent(
            agent_id="secretary_agent",
            message=message,
            deps=deps,
            system_prompt="你是用户的私人秘书助手，可调用动态挂载的 MCP 工具完成查询或操作。",
            model=get_chat_model(deps.settings, tier="P0_PRIMARY"),
        )
        if dynamic_mcp_out is not None:
            return dynamic_mcp_out

        # General secretary reply (reminders / schedule guidance / preference confirmation)
        reply = await _polish_general_secretary_reply(
            message,
            wiki_index,
            recent_messages or [],
            deps,
            session_summary_md=str(shared_facts.get("session_summary_md") or ""),
        )
        return {
            "summary": reply,
            "artifacts": {"mode": "general_secretary"},
            "cards": [],
            "pending_approvals": [],
        }

    results = await asyncio.gather(*(c for _, c in coros), return_exceptions=True)
    for (kind, _), res in zip(coros, results, strict=True):
        if isinstance(res, Exception):
            summaries.append(f"{kind} 工具调用异常：{res}")
            continue

        if kind == "train":
            artifacts["train_query"] = res
            trains = res.get("trains") or []
            source = res.get("source", "unknown")
            notice = res.get("notice")
            deeplink = f"https://kyfw.12306.cn/otn/leftTicket/init?fs={quote(origin)}&ts={quote(destination)}&date={date_str}"

            cards.append(
                CardPayload(
                    card_id=f"card_{next_id()}",
                    card_type="train_plan_card",
                    agent_id="secretary_agent",
                    title=f"12306 车次 · {origin} → {destination} ({date_str})",
                    severity="INFO",
                    data={
                        "source": source,
                        "origin": origin,
                        "destination": destination,
                        "date": date_str,
                        "trains": trains,
                        "notice": notice,
                    },
                    actions=[
                        CardAction(type="deeplink", label="跳转 12306 购票/确认", url=deeplink),
                        CardAction(
                            type="prompt",
                            label="我已买票，粘贴短信建提醒",
                            text="请直接把 12306 出票短信发给我，我帮你自动建发车提醒。",
                        ),
                    ],
                )
            )
            if trains:
                summaries.append(
                    f"已通过 12306 MCP 查到 {date_str} {origin}→{destination} 共 {len(trains)} 条候选车次（详见下方卡片）。"
                )
            else:
                summaries.append(
                    notice or f"暂未查到 {date_str} {origin}→{destination} 的余票信息，可点击卡片跳转 12306 查看。"
                )

        elif kind == "weather":
            artifacts["weather_query"] = res
            source = res.get("source", "unknown")
            is_alert = bool(res.get("is_alert", False))
            cards.append(
                CardPayload(
                    card_id=f"card_{next_id()}",
                    card_type="weather_brief_card",
                    agent_id="secretary_agent",
                    title=f"{weather_city}天气预报 ({res.get('date') or date_str})",
                    severity="MEDIUM" if is_alert else "INFO",
                    data=res,
                    actions=[],
                    feedback_enabled=True,
                )
            )
            if res.get("condition"):
                summaries.append(
                    f"{weather_city}（{res.get('date')}）：{res['condition']}，"
                    f"{res.get('temp_min_c')}~{res.get('temp_max_c')}°C，"
                    f"降水概率 {res.get('rain_probability', 0)}%。建议：{res.get('advice', '')}"
                )
            else:
                summaries.append(res.get("notice") or f"已为你准备 {weather_city} 天气查询。")

    return {
        "summary": "\n".join(summaries),
        "artifacts": artifacts,
        "cards": [c.model_dump() for c in cards],
        "pending_approvals": pending_approvals,
    }


def _extract_target_date(text: str, now: datetime | None = None) -> str:
    ref = (now or datetime.now(SHANGHAI_TZ)).astimezone(SHANGHAI_TZ)
    m = _EXPLICIT_DATE_RE.search(text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    md = _MD_RE.search(text)
    if md:
        month, day = int(md.group(1)), int(md.group(2))
        year = ref.year + (1 if (month, day) < (ref.month, ref.day) else 0)
        return f"{year:04d}-{month:02d}-{day:02d}"
    if "大后天" in text:
        return (ref + timedelta(days=3)).strftime("%Y-%m-%d")
    if "后天" in text:
        return (ref + timedelta(days=2)).strftime("%Y-%m-%d")
    if "明天" in text:
        return (ref + timedelta(days=1)).strftime("%Y-%m-%d")
    weekday_map = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
    wm = re.search(r"(下)?周([一二三四五六日天])", text)
    if wm:
        target_wd = weekday_map[wm.group(2)]
        delta = (target_wd - ref.weekday()) % 7
        if wm.group(1) == "下":
            delta += 7
        elif delta == 0:
            delta = 7
        return (ref + timedelta(days=delta)).strftime("%Y-%m-%d")
    return ref.strftime("%Y-%m-%d")


def _extract_route(
    text: str, wiki_index: list[dict[str, Any]], shared_facts: dict[str, Any]
) -> tuple[str, str]:
    m = _ROUTE_RE.search(text)
    if m:
        return m.group(1), m.group(2)

    default_home = _find_home_city_from_wiki(wiki_index) or "北京"
    mentioned = [c for c in _KNOWN_CITIES if c in text]
    if len(mentioned) >= 2:
        return mentioned[0], mentioned[1]
    if len(mentioned) == 1:
        dest = mentioned[0]
        origin = "上海" if dest == default_home else default_home
        return origin, dest
    if shared_facts.get("target_city"):
        return default_home, str(shared_facts["target_city"]).rstrip("市")
    if shared_facts.get("last_origin") and shared_facts.get("last_destination"):
        return str(shared_facts["last_origin"]), str(shared_facts["last_destination"])
    return default_home, "上海"


def _extract_weather_city(
    text: str,
    fallback_dest: str,
    wiki_index: list[dict[str, Any]],
    shared_facts: dict[str, Any],
) -> str:
    m = re.search(r"(" + "|".join(_KNOWN_CITIES) + r")(?:市)?(?:的)?(?:明天|后天|今天|周[一二三四五六日天])?天气", text)
    if m:
        return m.group(1)
    mentioned = [c for c in _KNOWN_CITIES if c in text]
    if mentioned:
        return mentioned[-1]
    if shared_facts.get("target_city"):
        return str(shared_facts["target_city"]).rstrip("市")
    if any(k in text for k in ("那边", "那里", "当地")) and shared_facts.get("last_destination"):
        return str(shared_facts["last_destination"]).rstrip("东南西北虹桥站")
    if shared_facts.get("is_followup") and shared_facts.get("last_weather_city"):
        return str(shared_facts["last_weather_city"])
    return fallback_dest or _find_home_city_from_wiki(wiki_index) or "北京"


def _find_home_city_from_wiki(wiki_index: list[dict[str, Any]]) -> str | None:
    for item in wiki_index:
        facts = item.get("facts") or {}
        if facts.get("home_city"):
            return str(facts["home_city"])
    return None


async def _polish_general_secretary_reply(
    message: str,
    wiki_index: list[dict[str, Any]],
    recent_messages: list[dict[str, Any]],
    deps: GraphRuntimeDeps,
    *,
    session_summary_md: str = "",
) -> str:
    llm = get_chat_model(deps.settings, tier="P2_FAST")
    if llm is None:
        home = _find_home_city_from_wiki(wiki_index)
        hint = f"（已记住你的常驻城市：{home}）\n" if home else ""
        return (
            f"已记录并更新你的个人记忆。{hint}"
            "我是你的私人秘书助手，你可以随时让我：\n"
            "1. 查高铁/火车票（例如：「帮我查明天去杭州的高铁」）\n"
            "2. 粘贴 12306 购票短信，自动建行程并按你的偏好提前提醒\n"
            "3. 查目的地天气与出行穿衣建议（例如：「那后天那边天气呢」）\n"
            "4. 授权连接你的租房 App，让法律助手同步排查合同与房东风险"
        )
    planner = ContextBudgetPlanner(total_budget=deps.settings.memory_token_budget)
    packed = planner.pack(
        user_query=message,
        recent_messages=recent_messages,
        wiki_items=wiki_index,
        session_summary_md=session_summary_md,
    )
    wiki_ctx = packed.render_wiki_block()
    hist_ctx = packed.render_history_block(assistant_label="助手")
    prompt = (
        "你是用户的手机私人秘书助手，回复简洁、温和、可执行（不超过 180 字）。\n"
        f"召回的个人档案记忆：\n{wiki_ctx}\n"
        f"最近对话上下文：\n{hist_ctx}\n"
        f"当前用户消息：{message}"
    )
    resp = await llm.ainvoke(prompt)
    return str(resp.content).strip()
