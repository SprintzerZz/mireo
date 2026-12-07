from __future__ import annotations

import re
import uuid
from datetime import timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.mcp_manager import MCPClientManager
from app.db.models import CustomAgent, ProactiveReminder, TripItinerary, utc_now
from app.proactive.scheduler import NotificationHub
from app.schemas.cards import CardAction, CardPayload
from app.utils.ids import next_id

SHANGHAI_TZ = timezone(timedelta(hours=8))

CAPABILITY_CATALOG: list[dict[str, str]] = [
    {
        "id": "weather",
        "label": "实时天气与穿衣建议",
        "description": "查询城市天气预报、恶劣天气预警与穿衣/带伞提醒",
        "category": "life",
    },
    {
        "id": "train_12306",
        "label": "12306 高铁车次与行程",
        "description": "查询 12306 高铁余票并跟踪本人已购车次行程",
        "category": "life",
    },
    {
        "id": "sms_trip",
        "label": "12306 短信解析与发车提醒",
        "description": "自动解析 12306 出票短信并创建发车前提醒",
        "category": "life",
    },
    {
        "id": "contract_text_audit",
        "label": "合同文本条款法律审查",
        "description": "对直接粘贴的合同条款进行民法典比对、霸王条款与风险点标注",
        "category": "legal",
    },
    {
        "id": "boxim_legal",
        "label": "租房 App 四维证据取证",
        "description": "经 OAuth 授权拉取 anyujia 房东信用、房源、合同与私聊进行交叉审合同",
        "category": "legal",
    },
    {
        "id": "device_hand",
        "label": "Android 手机长手操控",
        "description": "读取手机屏幕控件树，经 Sentinel 审批后打开 App 与点击操作",
        "category": "device",
    },
    {
        "id": "memory_wiki",
        "label": "共享个人记忆 Wiki",
        "description": "按需检索与更新你的长期偏好、居住地与重要档案",
        "category": "memory",
    },
]

VALID_CAPABILITIES = {item["id"] for item in CAPABILITY_CATALOG}

AGENT_TEMPLATES: list[dict[str, Any]] = [
    {
        "template_id": "legal_contract",
        "name": "法律合同 Agent",
        "role_title": "专注合同条款审查、民法典风控、霸王条款识别与协商话术",
        "avatar_icon": "gavel",
        "accent_color": "#D97706",
        "engine_type": "legal",
        "system_prompt": (
            "你是一位严谨、站在用户权益立场的合同法律风险顾问 Agent。"
            "重点核查押金退还、单方解约、违约金比例、维修责任、隐性费用与口头承诺冲突，"
            "逐条引用《民法典》依据并给出可直接发送给对方的协商修改话术（附非执业律师免责声明）。"
        ),
        "capabilities": ["contract_text_audit", "boxim_legal", "memory_wiki"],
        "quick_prompts": [
            "帮我审查我的租房合同有没有坑",
            "粘贴合同条款：提前退租没收全部押金，家电自然老化维修由租客承担，合同期内房东有权随时涨租。",
            "帮我起草一份温和但坚定的押金退还补充条款",
        ],
        "proactive_schedule": {
            "enabled": False,
            "daily_time": "09:00",
            "task_type": "legal_watch",
            "city": "",
        },
    },
    {
        "template_id": "personal_assistant",
        "name": "私人助手 Agent",
        "role_title": "每天看天气与穿衣建议、查 12306 高铁车次并分析近期行程",
        "avatar_icon": "train",
        "accent_color": "#2563EB",
        "engine_type": "secretary",
        "system_prompt": (
            "你是一位贴心、高效的私人生活与出行助手 Agent。"
            "负责每天关注目标城市天气变化、分析用户 12306 高铁行程、提供穿衣/带伞与提前出发建议，并主动管理日程提醒。"
        ),
        "capabilities": ["weather", "train_12306", "sms_trip", "memory_wiki"],
        "quick_prompts": [
            "生成今天的天气与 12306 行程分析简报",
            "明天杭州天气怎么样，要带伞吗？",
            "帮我查明天北京到上海的高铁",
        ],
        "proactive_schedule": {
            "enabled": True,
            "daily_time": "08:00",
            "task_type": "daily_weather_and_trip",
            "city": "杭州",
        },
    },
    {
        "template_id": "phone_hand",
        "name": "手机长手 Agent",
        "role_title": "读取 Android 屏幕界面，经审批后替你打开 App 和点击操作",
        "avatar_icon": "smartphone",
        "accent_color": "#059669",
        "engine_type": "device_hand",
        "system_prompt": (
            "你是用户的 Android 手机端侧执行助手，严格遵守 Sentinel 安全护栏："
            "只读看屏可自动执行，任何点击/输入/打开 App 均需审批确认，绝不执行转账或危险操作。"
        ),
        "capabilities": ["device_hand", "memory_wiki"],
        "quick_prompts": [
            "看一下手机当前屏幕有什么",
            "帮我打开手机设置",
            "帮我打开12306",
        ],
        "proactive_schedule": {
            "enabled": False,
            "daily_time": "08:30",
            "task_type": "none",
            "city": "",
        },
    },
    {
        "template_id": "custom_blank",
        "name": "自定义专属 Agent",
        "role_title": "自定义职责、人设 Prompt 与所需技能工具",
        "avatar_icon": "auto_awesome",
        "accent_color": "#7C3AED",
        "engine_type": "general",
        "system_prompt": "你是用户的专属智能体，请结合用户长期记忆给出清晰、结构化、可落地的建议。",
        "capabilities": ["memory_wiki"],
        "quick_prompts": [
            "介绍一下你能帮我做什么",
            "结合我的记忆给我今天的建议",
        ],
        "proactive_schedule": {
            "enabled": False,
            "daily_time": "08:30",
            "task_type": "daily_custom_brief",
            "city": "",
        },
    },
]

_BUILTIN_SEEDS: list[dict[str, Any]] = [
    {
        "agent_key": "secretary_agent",
        "name": "私人助手",
        "role_title": "每天看天气与穿衣建议、12306 高铁查票及行程分析",
        "avatar_icon": "train",
        "accent_color": "#2563EB",
        "engine_type": "secretary",
        "system_prompt": AGENT_TEMPLATES[1]["system_prompt"],
        "capabilities": ["weather", "train_12306", "sms_trip", "memory_wiki"],
        "quick_prompts": AGENT_TEMPLATES[1]["quick_prompts"],
        "proactive_schedule": {
            "enabled": True,
            "daily_time": "08:00",
            "task_type": "daily_weather_and_trip",
            "city": "杭州",
        },
        "sort_order": 10,
    },
    {
        "agent_key": "legal_agent",
        "name": "法律顾问",
        "role_title": "租房/合同条款法律风险分析、民法典比对与四维取证",
        "avatar_icon": "gavel",
        "accent_color": "#D97706",
        "engine_type": "legal",
        "system_prompt": AGENT_TEMPLATES[0]["system_prompt"],
        "capabilities": ["contract_text_audit", "boxim_legal", "memory_wiki"],
        "quick_prompts": AGENT_TEMPLATES[0]["quick_prompts"],
        "proactive_schedule": {
            "enabled": False,
            "daily_time": "09:00",
            "task_type": "legal_watch",
            "city": "",
        },
        "sort_order": 20,
    },
    {
        "agent_key": "device_hand_agent",
        "name": "手机长手",
        "role_title": "Android 读屏与 Sentinel 审批后自动操作手机 App",
        "avatar_icon": "smartphone",
        "accent_color": "#059669",
        "engine_type": "device_hand",
        "system_prompt": AGENT_TEMPLATES[2]["system_prompt"],
        "capabilities": ["device_hand", "memory_wiki"],
        "quick_prompts": AGENT_TEMPLATES[2]["quick_prompts"],
        "proactive_schedule": {
            "enabled": False,
            "daily_time": "08:30",
            "task_type": "none",
            "city": "",
        },
        "sort_order": 30,
    },
]

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def normalize_capabilities(raw: list[str] | None, engine_type: str) -> list[str]:
    if raw is None:
        if engine_type == "legal":
            return ["contract_text_audit", "boxim_legal", "memory_wiki"]
        if engine_type == "secretary":
            return ["weather", "train_12306", "sms_trip", "memory_wiki"]
        if engine_type == "device_hand":
            return ["device_hand", "memory_wiki"]
        return ["memory_wiki"]
    seen: list[str] = []
    for cap in raw:
        c = str(cap).strip()
        is_dynamic_mcp = c.startswith("mcp:") and len(c) > 4 and len(c) <= 68
        if (c in VALID_CAPABILITIES or is_dynamic_mcp) and c not in seen:
            seen.append(c)
    return seen or ["memory_wiki"]


def normalize_schedule(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = dict(raw or {})
    daily_time = str(src.get("daily_time") or "08:00").strip()
    if not _TIME_RE.match(daily_time):
        daily_time = "08:00"
    return {
        "enabled": bool(src.get("enabled", False)),
        "daily_time": daily_time,
        "task_type": str(src.get("task_type") or "daily_weather_and_trip").strip()[:48],
        "city": str(src.get("city") or "").strip()[:32],
        "last_run_date": str(src.get("last_run_date") or "").strip()[:16],
    }


def serialize_agent(agent: CustomAgent) -> dict[str, Any]:
    return {
        "id": str(agent.id),
        "agent_key": agent.agent_key,
        "name": agent.name,
        "role_title": agent.role_title,
        "avatar_icon": agent.avatar_icon,
        "accent_color": agent.accent_color,
        "engine_type": agent.engine_type,
        "system_prompt": agent.system_prompt,
        "capabilities": list(agent.capabilities_json or []),
        "quick_prompts": list(agent.quick_prompts_json or []),
        "proactive_schedule": dict(agent.proactive_schedule_json or {}),
        "is_builtin": bool(agent.is_builtin),
        "is_enabled": bool(agent.is_enabled),
        "sort_order": int(agent.sort_order),
        "updated_at": agent.updated_at.isoformat() if agent.updated_at else None,
    }


async def ensure_default_agents(db: AsyncSession, user_id: int) -> list[CustomAgent]:
    existing = list(
        (
            await db.scalars(
                select(CustomAgent)
                .where(CustomAgent.user_id == user_id)
                .order_by(CustomAgent.sort_order.asc(), CustomAgent.created_at.asc())
            )
        ).all()
    )
    if existing:
        return existing

    created: list[CustomAgent] = []
    for seed in _BUILTIN_SEEDS:
        row = CustomAgent(
            user_id=user_id,
            agent_key=seed["agent_key"],
            name=seed["name"],
            role_title=seed["role_title"],
            avatar_icon=seed["avatar_icon"],
            accent_color=seed["accent_color"],
            engine_type=seed["engine_type"],
            system_prompt=seed["system_prompt"],
            capabilities_json=list(seed["capabilities"]),
            quick_prompts_json=list(seed["quick_prompts"]),
            proactive_schedule_json=dict(seed["proactive_schedule"]),
            is_builtin=True,
            is_enabled=True,
            sort_order=seed["sort_order"],
        )
        db.add(row)
        created.append(row)
    await db.flush()
    return created


async def list_user_agents(
    db: AsyncSession, user_id: int, *, enabled_only: bool = False
) -> list[CustomAgent]:
    agents = await ensure_default_agents(db, user_id)
    if enabled_only:
        return [a for a in agents if a.is_enabled]
    return agents


async def get_user_agent_by_key(
    db: AsyncSession, user_id: int, agent_key: str
) -> CustomAgent | None:
    await ensure_default_agents(db, user_id)
    return await db.scalar(
        select(CustomAgent).where(
            CustomAgent.user_id == user_id,
            CustomAgent.agent_key == agent_key,
        )
    )


async def create_custom_agent(
    db: AsyncSession,
    *,
    user_id: int,
    name: str,
    role_title: str = "",
    avatar_icon: str = "auto_awesome",
    accent_color: str = "#2563EB",
    engine_type: str = "general",
    system_prompt: str = "",
    capabilities: list[str] | None = None,
    quick_prompts: list[str] | None = None,
    proactive_schedule: dict[str, Any] | None = None,
) -> CustomAgent:
    existing = await ensure_default_agents(db, user_id)
    clean_caps = normalize_capabilities(capabilities, engine_type)

    # Infer engine_type intelligently when caller chose capabilities directly
    inferred_engine = engine_type
    if inferred_engine not in {"legal", "secretary", "device_hand", "general"}:
        inferred_engine = "general"
    if inferred_engine == "general":
        if "boxim_legal" in clean_caps or "contract_text_audit" in clean_caps:
            inferred_engine = "legal"
        elif any(c in clean_caps for c in ("weather", "train_12306", "sms_trip")):
            inferred_engine = "secretary"
        elif "device_hand" in clean_caps:
            inferred_engine = "device_hand"

    default_prompts = quick_prompts
    if not default_prompts:
        if inferred_engine == "legal":
            default_prompts = list(AGENT_TEMPLATES[0]["quick_prompts"])
        elif inferred_engine == "secretary":
            default_prompts = list(AGENT_TEMPLATES[1]["quick_prompts"])
        elif inferred_engine == "device_hand":
            default_prompts = list(AGENT_TEMPLATES[2]["quick_prompts"])
        else:
            default_prompts = [f"介绍一下 {name} 能帮我做什么", "结合我的长期记忆给我今日建议"]

    agent = CustomAgent(
        user_id=user_id,
        agent_key=f"ag_{uuid.uuid4().hex[:10]}",
        name=name.strip(),
        role_title=role_title.strip() or f"专属 {name.strip()} 任务智能体",
        avatar_icon=avatar_icon.strip() or "auto_awesome",
        accent_color=accent_color.strip() or "#2563EB",
        engine_type=inferred_engine,
        system_prompt=system_prompt.strip(),
        capabilities_json=clean_caps,
        quick_prompts_json=[str(p).strip() for p in default_prompts if str(p).strip()][:5],
        proactive_schedule_json=normalize_schedule(proactive_schedule),
        is_builtin=False,
        is_enabled=True,
        sort_order=100 + len(existing) * 10,
    )
    db.add(agent)
    await db.flush()
    return agent


async def run_agent_daily_brief(
    db: AsyncSession,
    *,
    user_id: int,
    agent: CustomAgent,
    mcp: MCPClientManager | None = None,
    hub: NotificationHub | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Execute an Agent's daily proactive analysis (e.g. weather + 12306 trip analysis)."""
    now_local = utc_now().astimezone(SHANGHAI_TZ)
    today_str = now_local.strftime("%Y-%m-%d")
    sched = normalize_schedule(agent.proactive_schedule_json)
    caps = set(agent.capabilities_json or [])

    if not force and sched.get("last_run_date") == today_str:
        return {"skipped": True, "reason": "already_ran_today"}

    sections: list[str] = []
    cards: list[dict[str, Any]] = []
    city = sched.get("city") or "杭州"

    # 1. Weather brief if enabled on this Agent
    if "weather" in caps or agent.engine_type == "secretary":
        weather_data = (
            await mcp.query_weather(city=city, date_str=today_str)
            if mcp is not None
            else {
                "city": city,
                "condition": "多云",
                "temp_min_c": 14,
                "temp_max_c": 22,
                "advisory": "早晚微凉，建议备薄外套。",
                "source": "fallback",
            }
        )
        sections.append(
            f"【今日天气 · {weather_data.get('city', city)}】"
            f"{weather_data.get('condition', '多云')}，"
            f"{weather_data.get('temp_min_c', '-')}~{weather_data.get('temp_max_c', '-')}℃。"
            f"{weather_data.get('advisory', '')}"
        )
        cards.append(
            CardPayload(
                card_id=f"card_{next_id()}",
                card_type="weather_brief_card",
                agent_id=agent.agent_key,
                title=f"{agent.name} · {weather_data.get('city', city)}每日天气",
                severity="INFO",
                data=weather_data,
            ).model_dump()
        )

    # 2. 12306 upcoming trips analysis
    if "train_12306" in caps or "sms_trip" in caps or agent.engine_type == "secretary":
        upcoming = list(
            (
                await db.scalars(
                    select(TripItinerary)
                    .where(
                        TripItinerary.user_id == user_id,
                        TripItinerary.status == "UPCOMING",
                    )
                    .order_by(TripItinerary.depart_time.asc())
                    .limit(5)
                )
            ).all()
        )
        if upcoming:
            lines = []
            for t in upcoming:
                dt_local = (
                    t.depart_time.astimezone(SHANGHAI_TZ).strftime("%m-%d %H:%M")
                    if t.depart_time.tzinfo
                    else t.depart_time.strftime("%m-%d %H:%M")
                )
                gate = f" · 检票口{t.ticket_gate}" if t.ticket_gate else ""
                lines.append(f"{t.train_no} ({t.depart_station}→{t.arrive_station} {dt_local}{gate})")
            sections.append("【12306 待出行分析】近期共 " + str(len(upcoming)) + " 趟车次：" + "；".join(lines))
            first = upcoming[0]
            cards.append(
                CardPayload(
                    card_id=f"card_{next_id()}",
                    card_type="reminder_card",
                    agent_id=agent.agent_key,
                    title=f"{agent.name} · 12306 行程巡检（近期 {len(upcoming)} 趟）",
                    severity="INFO",
                    data={
                        "train_no": first.train_no,
                        "route": f"{first.depart_station}→{first.arrive_station}",
                        "depart_time": first.depart_time.isoformat(),
                        "ticket_gate": first.ticket_gate,
                        "upcoming_count": len(upcoming),
                    },
                    actions=[
                        CardAction(
                            type="prompt",
                            label="查看详细换乘与出发建议",
                            text=f"帮我分析 {first.train_no} 从{first.depart_station}到{first.arrive_station}的出发准备和目的地天气",
                        )
                    ],
                ).model_dump()
            )
        else:
            sections.append("【12306 待出行分析】当前暂无待出行高铁车次；收到 12306 短信后我会自动解析建提醒。")

    if not sections:
        sections.append(f"【{agent.name}每日巡检】当前状态正常，随时待命为你处理「{agent.role_title}」。")

    summary = "\n".join(sections)
    title = f"[{agent.name}] {today_str} 每日简报"
    dedup_key = f"agent_brief:{agent.agent_key}:{today_str}"

    existing_rem = await db.scalar(
        select(ProactiveReminder).where(
            ProactiveReminder.user_id == user_id,
            ProactiveReminder.dedup_key == dedup_key,
        )
    )
    if existing_rem is not None:
        existing_rem.title = title
        existing_rem.payload_json = {
            "agent_key": agent.agent_key,
            "agent_name": agent.name,
            "summary": summary,
            "cards": cards,
        }
        existing_rem.status = "SENT"
        existing_rem.sent_at = utc_now()
        reminder = existing_rem
    else:
        reminder = ProactiveReminder(
            user_id=user_id,
            category=f"agent_{agent.engine_type}"[:32],
            dedup_key=dedup_key,
            priority=2,
            trigger_at=utc_now(),
            title=title,
            payload_json={
                "agent_key": agent.agent_key,
                "agent_name": agent.name,
                "summary": summary,
                "cards": cards,
            },
            status="SENT",
            sent_at=utc_now(),
        )
        db.add(reminder)

    sched["last_run_date"] = today_str
    agent.proactive_schedule_json = sched
    agent.updated_at = utc_now()
    await db.flush()

    if hub is not None:
        await hub.push_to_user(
            user_id,
            {
                "event": "proactive_reminder",
                "reminder_id": str(reminder.id),
                "category": reminder.category,
                "priority": reminder.priority,
                "title": title,
                "payload": reminder.payload_json,
            },
        )

    return {
        "skipped": False,
        "agent_key": agent.agent_key,
        "agent_name": agent.name,
        "reminder_id": str(reminder.id),
        "title": title,
        "summary": summary,
        "cards": cards,
    }
