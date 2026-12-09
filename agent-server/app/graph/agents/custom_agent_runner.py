from __future__ import annotations

import re
from typing import Any

from app.agents.manager import list_user_agents, run_agent_daily_brief
from app.connectors.mcp_tools import match_explicit_mcp_invocation, run_dynamic_mcp_tools_for_subagent
from app.db.models import CustomAgent
from app.graph.agents.device_hand_agent import run_device_hand_subagent
from app.graph.agents.legal_agent import run_legal_subagent
from app.graph.agents.legal_analyzer import DISCLAIMER_TEXT, analyze_four_dimensional_rental
from app.graph.agents.secretary_agent import run_secretary_subagent
from app.graph.llm import get_chat_model
from app.graph.state import GraphRuntimeDeps
from app.memory.context_budget import ContextBudgetPlanner
from app.schemas.cards import CardAction, CardPayload
from app.utils.ids import next_id

_CLAUSE_PASTE_HINTS = (
    "粘贴合同", "合同条款", "甲方", "乙方", "没收押金", "不退押金", "违约金",
    "单方解除", "随时涨租", "维修责任", "概不退还", "免责条款", "滞纳金",
    "转租", "自动续约", "赔偿", "霸王条款",
)
_BOXIM_HINTS = ("anyujia", "安寓家", "租房app", "租房 app", "我的租房合同", "授权", "房东信用", "聊天记录")
_BRIEF_HINTS = ("每日简报", "今日简报", "今天行程和天气", "天气与12306", "天气与 12306", "分析今天", "每日巡检")
_CONTRACT_RENT_RE = re.compile(r"月租[金]?[：:为]?\s*(\d{3,6})\s*元?")
_CONTRACT_DEPOSIT_RE = re.compile(r"押金[：:为]?\s*(\d{3,6})\s*元?")

_HANDOFF_LEGAL_KEYWORDS = (
    "租房合同", "审合同", "审查合同", "合同风险", "合同押金", "房东", "押金",
    "霸王条款", "安寓家", "anyujia", "二房东", "退租", "违约金", "民法典", "法律风险",
)
_HANDOFF_HAND_KEYWORDS = (
    "打开手机", "在手机上", "手机屏幕", "当前屏幕", "读取界面", "看看手机",
    "替我点", "帮我点", "打开12306", "打开高德", "打开微信", "打开anyujia", "打开安寓家", "格式化手机",
)
_HANDOFF_TRAVEL_KEYWORDS = (
    "12306", "高铁", "火车", "动车", "车次", "余票", "天气", "下雨吗", "检票口",
)

_DOMAIN_META: dict[str, dict[str, Any]] = {
    "legal": {
        "engine_type": "legal",
        "cap_hints": {"contract_text_audit", "boxim_legal"},
        "fallback_key": "legal_agent",
        "fallback_name": "租房法律顾问",
        "permission_desc": "租房合同与房东私聊审查权限",
    },
    "device_hand": {
        "engine_type": "device_hand",
        "cap_hints": {"device_hand"},
        "fallback_key": "device_hand_agent",
        "fallback_name": "手机长手执行助手",
        "permission_desc": "手机屏幕读取与跨 App 操作权限",
    },
    "secretary": {
        "engine_type": "secretary",
        "cap_hints": {"weather", "train_12306", "sms_trip"},
        "fallback_key": "secretary_agent",
        "fallback_name": "出行与日程助手",
        "permission_desc": "12306 行程与天气工具权限",
    },
}


def _agent_owns_domain(agent: CustomAgent, caps: set[str], domain: str) -> bool:
    meta = _DOMAIN_META[domain]
    return agent.engine_type == meta["engine_type"] or bool(caps & meta["cap_hints"])


def _detect_requested_domains(message: str) -> list[str]:
    low = message.lower()
    domains: list[str] = []
    if any(k in low for k in _HANDOFF_LEGAL_KEYWORDS) or _looks_like_direct_contract_text(message):
        domains.append("legal")
    if any(k in low for k in _HANDOFF_HAND_KEYWORDS):
        domains.append("device_hand")
    if any(k in low for k in _HANDOFF_TRAVEL_KEYWORDS):
        domains.append("secretary")
    return domains


async def _build_handoff_card(
    *,
    agent: CustomAgent,
    domain: str,
    message: str,
    deps: GraphRuntimeDeps,
) -> tuple[str, str, CardPayload]:
    meta = _DOMAIN_META[domain]
    all_agents = await list_user_agents(deps.db, deps.user_id, enabled_only=True)
    # Prefer user-created specialized agent matching this domain, then built-in
    target_key = meta["fallback_key"]
    target_name = meta["fallback_name"]
    custom_match = next(
        (
            a
            for a in all_agents
            if not a.is_builtin
            and a.agent_key != agent.agent_key
            and (a.engine_type == meta["engine_type"] or bool(set(a.capabilities_json or []) & meta["cap_hints"]))
        ),
        None,
    )
    builtin_match = next(
        (
            a
            for a in all_agents
            if a.agent_key != agent.agent_key
            and (a.engine_type == meta["engine_type"] or bool(set(a.capabilities_json or []) & meta["cap_hints"]))
        ),
        None,
    )
    chosen = custom_match or builtin_match
    if chosen is not None:
        target_key = chosen.agent_key
        target_name = chosen.name

    reason = (
        f"当前专属智能体【{agent.name}】未获授{meta['permission_desc']}（遵循最小权限与记忆命名空间隔离），"
        f"无法越权处理此请求。点击下方按钮可将原问题安全转交给【{target_name}】或【私人总管】。"
    )
    card = CardPayload(
        card_id=f"card_{next_id()}",
        card_type="agent_handoff_card",
        agent_id=agent.agent_key,
        title=f"建议转交给【{target_name}】处理",
        severity="INFO",
        data={
            "source_agent_key": agent.agent_key,
            "source_agent_name": agent.name,
            "target_agent_key": target_key,
            "target_agent_name": target_name,
            "target_domain": domain,
            "original_message": message,
            "reason": reason,
        },
        actions=[
            CardAction(
                type="handoff",
                label=f"转交给【{target_name}】",
                payload={
                    "target_agent_key": target_key,
                    "target_agent_name": target_name,
                    "message": message,
                },
            ),
            CardAction(
                type="handoff",
                label="交由【私人总管】统一调度",
                payload={
                    "target_agent_key": "supervisor",
                    "target_agent_name": "私人总管",
                    "message": message,
                },
            ),
        ],
    )
    return target_key, target_name, card


def _looks_like_direct_contract_text(message: str) -> bool:
    """Detect when user directly pasted contract clauses rather than asking to pull from anyujia."""
    low = message.lower()
    if any(k in low for k in _BOXIM_HINTS):
        return False
    hit_count = sum(1 for kw in _CLAUSE_PASTE_HINTS if kw in message)
    return hit_count >= 2 or (len(message) >= 28 and hit_count >= 1)


def _tag_cards(cards: list[dict[str, Any]], agent_key: str) -> list[dict[str, Any]]:
    tagged: list[dict[str, Any]] = []
    for raw in cards:
        c = dict(raw)
        c["agent_id"] = agent_key
        tagged.append(c)
    return tagged


async def _audit_pasted_contract_text(
    *, message: str, agent: CustomAgent, deps: GraphRuntimeDeps
) -> dict[str, Any]:
    rent_m = _CONTRACT_RENT_RE.search(message)
    dep_m = _CONTRACT_DEPOSIT_RE.search(message)
    rent_price = int(rent_m.group(1)) if rent_m else 0
    deposit = int(dep_m.group(1)) if dep_m else 0

    synthetic_bundle = {
        "contract": {
            "contractId": "pasted_text",
            "contractNo": "粘贴文本审查",
            "status": 0,
            "rentPrice": rent_price,
            "deposit": deposit,
            "payType": "文本审查",
            "terms": message,
        },
        "house": {},
        "landlordCredit": {"verified": True, "confirmedReports": 0},
        "chatMessages": [],
    }
    analysis = analyze_four_dimensional_rental(synthetic_bundle)
    risks = [r.to_dict() for r in analysis.risks]

    # Enrich with LLM advice when API key is configured
    llm_extra = ""
    model = get_chat_model(deps.settings, tier="P0_PRIMARY")
    if model is not None:
        try:
            prompt = (
                f"{agent.system_prompt or '你是合同法律风险分析专家。'}\n"
                f"规则引擎已检出 {len(risks)} 项风险：{risks}\n"
                f"请针对用户粘贴的合同条款给出简明修改建议（不超过 220 字）：\n{message}"
            )
            resp = await model.ainvoke(prompt)
            if resp and getattr(resp, "content", None):
                llm_extra = f"\n\n【{agent.name}补充建议】\n{str(resp.content).strip()}"
        except Exception:
            pass

    card = CardPayload(
        card_id=f"card_{next_id()}",
        card_type="legal_risk_card",
        agent_id=agent.agent_key,
        title=(
            f"{agent.name} · 条款风控报告（发现 {len(risks)} 处风险）"
            if risks
            else f"{agent.name} · 条款初审完成"
        ),
        severity=analysis.overall_severity if risks else "LOW",
        data={
            "contract_id": "pasted_text",
            "contract_no": "用户粘贴条款",
            "landlord_credit": {"verified": True, "confirmedReports": 0, "maskedName": "未关联平台"},
            "house": {},
            "chat_message_count": 0,
            "risks": risks,
            "disclaimer": DISCLAIMER_TEXT,
        },
        actions=[
            CardAction(
                type="prompt",
                label="生成温和坚定的修改话术",
                text="请根据上面检出的高风险合同条款，帮我起草一段可直接发给对方的协商修改话术。",
            )
        ],
        feedback_enabled=True,
    )
    summary = f"{analysis.summary}{llm_extra}\n{DISCLAIMER_TEXT}"
    return {
        "summary": summary,
        "artifacts": {"mode": "pasted_contract_audit", "risk_count": len(risks)},
        "cards": [card.model_dump()],
        "pending_approvals": [],
    }


async def run_custom_agent(
    *,
    agent: CustomAgent,
    message: str,
    shared_facts: dict[str, Any],
    wiki_index: list[dict[str, Any]],
    recent_messages: list[dict[str, Any]],
    deps: GraphRuntimeDeps,
    allow_handoff: bool = False,
) -> dict[str, Any]:
    """Unified execution engine for any built-in or user-created specialized Agent."""
    caps = set(agent.capabilities_json or [])

    # 0. Explicit Cross-Agent Handoff Guard (only when user is speaking directly inside a sub-agent room)
    requested_domains = _detect_requested_domains(message) if allow_handoff else []
    missing_domains = [d for d in requested_domains if not _agent_owns_domain(agent, caps, d)]
    owned_requested = [d for d in requested_domains if _agent_owns_domain(agent, caps, d)]
    if missing_domains and not owned_requested:
        primary_domain = missing_domains[0]
        target_key, target_name, handoff_card = await _build_handoff_card(
            agent=agent,
            domain=primary_domain,
            message=message,
            deps=deps,
        )
        return {
            "summary": str(handoff_card.data["reason"]),
            "artifacts": {
                "handoff_suggested": True,
                "source_agent_key": agent.agent_key,
                "target_agent_key": target_key,
                "target_agent_name": target_name,
                "target_domain": primary_domain,
            },
            "cards": [handoff_card.model_dump()],
            "pending_approvals": [],
        }

    # 0.5 Explicit dynamic MCP tool invocation bound to this Agent (strictly Sentinel-gated)
    if hasattr(deps.mcp, "list_tool_descriptors"):
        bound_descs = deps.mcp.list_tool_descriptors(
            user_id=deps.user_id,
            agent_id=agent.agent_key,
            capabilities=caps,
            enabled_only=True,
            exclude_builtin_servers=True,
        )
        if bound_descs and match_explicit_mcp_invocation(message, bound_descs) is not None:
            mcp_out = await run_dynamic_mcp_tools_for_subagent(
                agent_id=agent.agent_key,
                message=message,
                deps=deps,
                capabilities=caps,
                system_prompt=agent.system_prompt or f"你是专属智能体「{agent.name}」。",
                model=None,
            )
            if mcp_out is not None:
                mcp_out["cards"] = _tag_cards(mcp_out.get("cards", []), agent.agent_key)
                return mcp_out

    # 1. Explicit daily brief trigger on an Agent with weather/trip capabilities
    if (
        any(h in message for h in _BRIEF_HINTS)
        and (caps & {"weather", "train_12306", "sms_trip"} or agent.engine_type == "secretary")
    ):
        brief = await run_agent_daily_brief(
            deps.db,
            user_id=deps.user_id,
            agent=agent,
            mcp=deps.mcp,
            hub=deps.hub,
            force=True,
        )
        return {
            "summary": brief.get("summary", ""),
            "artifacts": {"brief_reminder_id": brief.get("reminder_id")},
            "cards": _tag_cards(brief.get("cards", []), agent.agent_key),
            "pending_approvals": [],
        }

    # 2. Device-hand capability
    if "device_hand" in caps and (
        agent.engine_type == "device_hand"
        or any(
            k in message
            for k in ("打开手机", "屏幕", "当前界面", "点击", "帮我打开", "按返回", "下滑", "格式化")
        )
    ):
        out = await run_device_hand_subagent(message=message, deps=deps)
        out["cards"] = _tag_cards(out.get("cards", []), agent.agent_key)
        return out

    # 3. Contract / Legal capability
    if agent.engine_type == "legal" or (caps & {"contract_text_audit", "boxim_legal"}):
        if "contract_text_audit" in caps and _looks_like_direct_contract_text(message):
            return await _audit_pasted_contract_text(message=message, agent=agent, deps=deps)

        # If user is asking about their rental app contract or boxim_legal is enabled
        if "boxim_legal" in caps and (
            any(k in message for k in ("租房", "合同", "房东", "押金", "退租", "审查", "有没有坑"))
            or agent.agent_key == "legal_agent"
        ):
            out = await run_legal_subagent(
                message=message,
                shared_facts=shared_facts,
                deps=deps,
            )
            out["cards"] = _tag_cards(out.get("cards", []), agent.agent_key)
            return out

    # 4. Weather / 12306 / Trip Secretary capability
    if agent.engine_type == "secretary" or (caps & {"weather", "train_12306", "sms_trip"}):
        out = await run_secretary_subagent(
            message=message,
            shared_facts=shared_facts,
            wiki_index=wiki_index,
            recent_messages=recent_messages,
            deps=deps,
        )
        out["cards"] = _tag_cards(out.get("cards", []), agent.agent_key)
        if missing_domains:
            _, target_name, handoff_card = await _build_handoff_card(
                agent=agent,
                domain=missing_domains[0],
                message=message,
                deps=deps,
            )
            out["cards"].append(handoff_card.model_dump())
            out["summary"] = (
                f"{out.get('summary', '')}\n\n"
                f"（注：本消息中涉及的跨领域请求已为您生成【{target_name}】一键转交卡，点击即可在对应权限空间继续处理。）"
            ).strip()
        return out

    # 5. General / Persona-driven Agent (Dynamic Token Budget across L1 + L2 + L3 Wiki)
    planner = ContextBudgetPlanner(total_budget=deps.settings.memory_token_budget)
    packed = planner.pack(
        user_query=message,
        recent_messages=recent_messages,
        wiki_items=wiki_index,
        session_summary_md=str(shared_facts.get("session_summary_md") or ""),
    )
    wiki_lines = [
        f"- {w.get('title', '')}: {w.get('summary', '')}"
        for w in packed.wiki_items
        if w.get("title")
    ]
    model = get_chat_model(deps.settings, tier="P0_PRIMARY")
    # Inject dynamic MCP JSON Schema tools into general/custom Sub-Agent when bound
    mcp_llm_out = await run_dynamic_mcp_tools_for_subagent(
        agent_id=agent.agent_key,
        message=message,
        deps=deps,
        capabilities=caps,
        system_prompt=agent.system_prompt or f"你是用户的专属智能体「{agent.name}」，职责：{agent.role_title}。",
        context_block=(
            f"【关联用户记忆】\n{packed.render_wiki_block()}\n\n"
            f"【近期对话】\n{packed.render_history_block(assistant_label=agent.name)}"
        ),
        model=model,
    )
    if mcp_llm_out is not None:
        mcp_llm_out["cards"] = _tag_cards(mcp_llm_out.get("cards", []), agent.agent_key)
        return mcp_llm_out

    if model is not None:
        try:
            wiki_block = packed.render_wiki_block()
            hist_block = packed.render_history_block(assistant_label=agent.name)
            sys_prompt = agent.system_prompt or f"你是用户的专属智能体「{agent.name}」，职责：{agent.role_title}。"
            full_prompt = (
                f"【系统人设】\n{sys_prompt}\n\n"
                + (f"【关联用户记忆】\n{wiki_block}\n\n" if wiki_block != "暂无" else "")
                + (f"【近期对话】\n{hist_block}\n\n" if hist_block != "暂无" else "")
                + f"用户：{message}\n请以「{agent.name}」的身份给出专业、简洁的回复："
            )
            resp = await model.ainvoke(full_prompt)
            if resp and getattr(resp, "content", None):
                return {
                    "summary": str(resp.content).strip(),
                    "artifacts": {
                        "mode": "custom_llm",
                        "agent_key": agent.agent_key,
                        "context_tokens": packed.total_tokens,
                    },
                    "cards": [],
                    "pending_approvals": [],
                }
        except Exception:
            pass

    # Deterministic key-free fallback that still reflects the custom Agent's persona & memory
    cap_desc = "、".join(sorted(caps)) if caps else "通用对话"
    mem_hint = "\n\n已关联你的记忆：\n" + "\n".join(wiki_lines[:2]) if wiki_lines else ""
    summary = (
        f"你好，我是你的专属智能体【{agent.name}】。\n"
        f"- 当前职责：{agent.role_title}\n"
        f"- 已挂载技能：{cap_desc}\n"
        f"- 已收到你的请求：「{message}」\n"
        f"（提示：在 `agent-server/.env` 配置 `LLM_API_KEY` 或本地 Ollama 后，我将按你的专属人设 Prompt 提供完整大模型对话能力。）"
        f"{mem_hint}"
    )
    return {
        "summary": summary,
        "artifacts": {"mode": "custom_fallback", "agent_key": agent.agent_key},
        "cards": [],
        "pending_approvals": [],
    }
