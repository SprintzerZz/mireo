from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from app.agents.manager import get_user_agent_by_key, list_user_agents, serialize_agent
from app.connectors.mcp_tools import match_explicit_mcp_invocation
from app.db.models import ExternalConnection, TaskBlackboardRecord
from app.db.session import get_session_factory
from app.graph.agents.custom_agent_runner import run_custom_agent
from app.graph.agents.device_hand_agent import run_device_hand_subagent
from app.graph.agents.legal_agent import run_legal_subagent
from app.graph.agents.secretary_agent import run_secretary_subagent
from app.graph.checkpointer import BoundedMemorySaver
from app.graph.dag_scheduler import (
    DAGCycleError,
    build_execution_waves,
    evaluate_dependency_gate,
    infer_dag_dependencies,
)
from app.graph.state import AgentGraphState, GraphRuntimeDeps
from app.memory.conversation_memory import (
    compact_conversation_if_needed,
    infer_followup_context,
    load_recent_conversation_messages,
)
from app.memory.explicit_commands import (
    detect_explicit_memory_command,
    execute_explicit_memory_command,
)
from app.memory.extractor import apply_extracted_facts, extract_implicit_facts_rules
from app.memory.retrieval import search_relevant_wiki
from app.memory.wiki_store import get_entity_page
from app.proactive.scheduler import ensure_user_policy
from app.schemas.cards import AgentAssignment, CardPayload, TaskBlackboard
from app.security.crypto import mask_pii
from app.utils.ids import next_id

logger = logging.getLogger(__name__)

_LEGAL_KEYWORDS = (
    "租房", "合同", "房东", "押金", "退租", "违约金", "二房东", "转租",
    "霸王条款", "租客", "法律", "民法典", "房源", "聊天记录", "审查",
)
_SECRETARY_KEYWORDS = (
    "12306", "高铁", "火车", "动车", "车票", "车次", "余票", "天气",
    "下雨", "温度", "穿衣", "预报", "提醒", "日程", "出行", "看房", "检票口",
)
_HAND_KEYWORDS = (
    "打开手机", "在手机上", "手机屏幕", "当前屏幕", "当前界面", "读取界面", "看看手机",
    "替我点", "帮我点", "点击", "打开高德", "打开微信", "打开美团", "打开支付宝",
    "打开12306", "打开铁路", "启动12306", "打开anyujia", "打开安寓家", "打开设置",
    "按返回", "下滑", "格式化手机",
)


def _deps_from_config(config: RunnableConfig) -> GraphRuntimeDeps:
    return config["configurable"]["deps"]


async def _node_load_context(state: AgentGraphState, config: RunnableConfig) -> AgentGraphState:
    deps = _deps_from_config(config)
    msg = state["user_message"]

    # 1. Real-time fast implicit fact extraction so preferences stated in this turn take effect immediately
    rule_updates = extract_implicit_facts_rules(msg)
    if rule_updates:
        await apply_extracted_facts(
            deps.db, user_id=deps.user_id, updates=rule_updates, embedder=deps.embedder
        )

    # 2. L1 Multi-turn sliding window, L2 dedicated session summary & ellipsis follow-up inference
    recent_messages = await load_recent_conversation_messages(
        deps.db,
        user_id=deps.user_id,
        conversation_id=deps.conversation_id,
        limit=deps.settings.memory_history_limit,
        exclude_message_id=deps.current_user_message_id,
    )
    followup_ctx = infer_followup_context(msg, recent_messages)
    summary_page = await get_entity_page(
        deps.db,
        user_id=deps.user_id,
        entity_type="session_summary",
        entity_key=f"conv:{deps.conversation_id}",
    )
    session_summary_md = summary_page.summary_md if summary_page is not None else ""

    user_agents = [
        serialize_agent(a)
        for a in await list_user_agents(deps.db, deps.user_id, enabled_only=True)
    ]

    # Namespace isolation: restrict non-builtin custom agents from reading sensitive rental contracts
    # unless explicitly granted legal/travel capabilities
    allowed_entity_types: set[str] | None = None
    preferred = state.get("preferred_agent")
    if preferred and preferred != "supervisor":
        pref_meta = next((a for a in user_agents if a.get("agent_key") == preferred), None)
        if pref_meta is not None and not pref_meta.get("is_builtin"):
            caps = set(pref_meta.get("capabilities") or [])
            allowed = {"user_profile", "user_note", "session_summary"}
            if caps & {"contract_text_audit", "boxim_legal"} or pref_meta.get("engine_type") == "legal":
                allowed.add("rental_case")
            if caps & {"weather", "train_12306", "sms_trip"} or pref_meta.get("engine_type") == "secretary":
                allowed.add("travel_profile")
            allowed_entity_types = allowed

    # 3. L3 Hybrid retrieval (BM25 + BQ/PG-HNSW + RRF + Ebbinghaus importance + Adaptive TopK)
    hits = await search_relevant_wiki(
        deps.db,
        user_id=deps.user_id,
        query=msg,
        top_k=deps.settings.memory_wiki_max_k
        if deps.settings.memory_adaptive_top_k
        else deps.settings.memory_wiki_top_k,
        embedder=deps.embedder,
        allowed_entity_types=allowed_entity_types,
        adaptive=deps.settings.memory_adaptive_top_k,
        min_k=1,
    )
    wiki_index = [
        {
            "entity_type": h.page.entity_type,
            "entity_key": h.page.entity_key,
            "title": h.page.title,
            "summary": h.page.summary_md[:320],
            "facts": h.page.facts_json,
            "linked_keys": list(getattr(h.page, "linked_keys", None) or []),
            "version": h.page.version,
            "score": h.score,
            **({"via_link_from": h.via_link_from} if h.via_link_from is not None else {}),
        }
        for h in hits
    ]
    # Always pin core user_profile:default so home_city / profile facts stay accessible
    if not any(
        w["entity_type"] == "user_profile" and w["entity_key"] == "default"
        for w in wiki_index
    ):
        prof = await get_entity_page(
            deps.db,
            user_id=deps.user_id,
            entity_type="user_profile",
            entity_key="default",
        )
        if prof is not None:
            wiki_index.append(
                {
                    "entity_type": prof.entity_type,
                    "entity_key": prof.entity_key,
                    "title": prof.title,
                    "summary": prof.summary_md[:320],
                    "facts": prof.facts_json,
                    "version": prof.version,
                    "score": 0.5,
                }
            )

    conns = list(
        (
            await deps.db.scalars(
                select(ExternalConnection.provider).where(
                    ExternalConnection.user_id == deps.user_id,
                    ExternalConnection.status == "ACTIVE",
                )
            )
        ).all()
    )
    policy = await ensure_user_policy(deps.db, deps.user_id)
    return {
        "recent_messages": recent_messages,
        "session_summary_md": session_summary_md,
        "followup_context": followup_ctx,
        "wiki_index": wiki_index,
        "connected_providers": conns,
        "user_policy": policy.policy_json or {},
        "user_agents": user_agents,
    }


def _pick_agent_for_engine(
    user_agents: list[dict[str, Any]],
    *,
    engine_type: str,
    cap_hints: set[str],
    fallback_key: str,
) -> str:
    # Prefer user-created (non-builtin) active agents matching the domain first, then builtin
    custom_matches = [
        a
        for a in user_agents
        if not a.get("is_builtin")
        and (a.get("engine_type") == engine_type or bool(set(a.get("capabilities") or []) & cap_hints))
    ]
    if custom_matches:
        return str(custom_matches[0]["agent_key"])
    builtin_matches = [
        a
        for a in user_agents
        if a.get("engine_type") == engine_type or bool(set(a.get("capabilities") or []) & cap_hints)
    ]
    if builtin_matches:
        return str(builtin_matches[0]["agent_key"])
    return fallback_key


async def _node_plan_route(state: AgentGraphState, config: RunnableConfig) -> AgentGraphState:
    deps = _deps_from_config(config)
    msg = state["user_message"]
    preferred = state.get("preferred_agent")
    followup = state.get("followup_context") or {}
    user_agents = state.get("user_agents") or []
    user_agent_keys = {str(a["agent_key"]) for a in user_agents}

    selected: list[str] = []
    if preferred and preferred != "supervisor":
        if preferred in user_agent_keys or deps.registry.get(preferred):
            selected.append(preferred)
        else:
            # Allow addressing an agent even if temporarily toggled off by looking up directly
            direct = await get_user_agent_by_key(deps.db, deps.user_id, preferred)
            if direct is not None:
                selected.append(direct.agent_key)

    if not selected and detect_explicit_memory_command(msg) is not None:
        selected.append("memory_command")

    if not selected:
        # 1. Explicit mention of any user-created or built-in Agent name
        for a in user_agents:
            a_name = str(a.get("name") or "").strip()
            if len(a_name) >= 2 and a_name in msg:
                ak = str(a["agent_key"])
                if ak not in selected:
                    selected.append(ak)

        # 2. Domain intent routing across enabled Agents
        if any(k in msg for k in _HAND_KEYWORDS):
            hand_key = _pick_agent_for_engine(
                user_agents,
                engine_type="device_hand",
                cap_hints={"device_hand"},
                fallback_key="device_hand_agent",
            )
            if hand_key not in selected:
                selected.append(hand_key)
        if any(k in msg for k in _LEGAL_KEYWORDS):
            legal_key = _pick_agent_for_engine(
                user_agents,
                engine_type="legal",
                cap_hints={"contract_text_audit", "boxim_legal"},
                fallback_key="legal_agent",
            )
            if legal_key not in selected:
                selected.append(legal_key)
        if any(k in msg for k in _SECRETARY_KEYWORDS) and not any(
            a.get("engine_type") == "device_hand" and a.get("agent_key") in selected
            for a in user_agents
        ):
            sec_key = _pick_agent_for_engine(
                user_agents,
                engine_type="secretary",
                cap_hints={"weather", "train_12306", "sms_trip"},
                fallback_key="secretary_agent",
            )
            if sec_key not in selected:
                selected.append(sec_key)
        if not selected and hasattr(deps.mcp, "list_tool_descriptors"):
            dyn_descs = deps.mcp.list_tool_descriptors(
                user_id=deps.user_id,
                enabled_only=True,
                exclude_builtin_servers=True,
            )
            matched_mcp = match_explicit_mcp_invocation(msg, dyn_descs)
            if matched_mcp is not None:
                desc, _ = matched_mcp
                target_pick = next(
                    (
                        t
                        for t in (desc.target_agents or [])
                        if t != "*" and (t in user_agent_keys or deps.registry.get(t))
                    ),
                    None,
                )
                if target_pick is None:
                    cap_token = f"mcp:{desc.server_name}"
                    cap_agent = next(
                        (a for a in user_agents if cap_token in (a.get("capabilities") or [])),
                        None,
                    )
                    if cap_agent is not None:
                        target_pick = str(cap_agent["agent_key"])
                selected.append(target_pick or "secretary_agent")
        if not selected and followup.get("is_followup") and followup.get("last_agent_id"):
            last_aid = str(followup["last_agent_id"])
            if last_aid in user_agent_keys or deps.registry.get(last_aid):
                selected.append(last_aid)
        if not selected:
            selected.append(
                _pick_agent_for_engine(
                    user_agents,
                    engine_type="secretary",
                    cap_hints={"weather", "train_12306", "sms_trip"},
                    fallback_key="secretary_agent",
                )
            )

    agent_meta_map = {str(a["agent_key"]): a for a in user_agents}
    assignments = [
        AgentAssignment(
            agent_id=aid,
            objective=msg,
            allowed_scopes=(
                list(agent_meta_map[aid].get("capabilities") or [])
                if aid in agent_meta_map
                else ["rent:contract.read", "rent:house.read", "rent:chat.read", "rent:landlord_credit.read"]
                if aid == "legal_agent"
                else ["device:ui_tree", "device:run_plan"]
                if aid == "device_hand_agent"
                else ["public:12306", "public:weather", "local:reminder"]
            ),
            status="pending",
        )
        for aid in selected
    ]
    assignments = infer_dag_dependencies(
        assignments,
        message=msg,
        wiki_index=state.get("wiki_index") or [],
        followup_context=followup,
        agent_meta_map=agent_meta_map,
    )
    try:
        planned_waves = [[a.task_id for a in wave] for wave in build_execution_waves(assignments)]
    except DAGCycleError as exc:
        logger.error("Cycle detected during DAG planning (%s); flattening waves", exc)
        planned_waves = [[a.task_id for a in assignments]]

    board = TaskBlackboard(
        task_id=f"task_{next_id()}",
        user_id=deps.user_id,
        root_goal=mask_pii(msg),
        shared_facts=dict(followup),
        assignments=assignments,
        execution_waves=planned_waves,
    )
    return {
        "selected_agents": selected,
        "blackboard": board.model_dump(),
    }


async def _node_execute_subagents(state: AgentGraphState, config: RunnableConfig) -> AgentGraphState:
    deps = _deps_from_config(config)
    board = TaskBlackboard.model_validate(state["blackboard"])
    msg = state["user_message"]
    wiki_index = state.get("wiki_index") or []
    recent_messages = state.get("recent_messages") or []
    session_summary_md = state.get("session_summary_md") or ""
    if session_summary_md:
        board.shared_facts["session_summary_md"] = session_summary_md

    preferred = state.get("preferred_agent")
    allow_handoff = bool(preferred and preferred != "supervisor")
    is_multi_agent = len(board.assignments) > 1
    sem = asyncio.Semaphore(max(1, deps.settings.supervisor_max_parallel_agents))

    async def _dispatch_with_deps(
        assignment: AgentAssignment, local_deps: GraphRuntimeDeps
    ) -> dict[str, Any]:
        if assignment.agent_id == "memory_command":
            cmd = detect_explicit_memory_command(msg)
            assert cmd is not None
            mem_res = await execute_explicit_memory_command(
                local_deps.db,
                user_id=local_deps.user_id,
                action=cmd[0],
                target_text=cmd[1],
                embedder=local_deps.embedder,
            )
            return {
                "summary": mem_res.reply,
                "artifacts": {"action": mem_res.action, "affected_titles": mem_res.affected_titles},
                "cards": [],
                "pending_approvals": [],
            }

        custom = await get_user_agent_by_key(local_deps.db, local_deps.user_id, assignment.agent_id)
        if custom is not None:
            return await run_custom_agent(
                agent=custom,
                message=msg,
                shared_facts=board.shared_facts,
                wiki_index=wiki_index,
                recent_messages=recent_messages,
                deps=local_deps,
                allow_handoff=allow_handoff and not is_multi_agent,
            )
        if assignment.agent_id == "device_hand_agent":
            return await run_device_hand_subagent(message=msg, deps=local_deps)
        if assignment.agent_id == "secretary_agent":
            return await run_secretary_subagent(
                message=msg,
                shared_facts=board.shared_facts,
                wiki_index=wiki_index,
                recent_messages=recent_messages,
                deps=local_deps,
            )
        if assignment.agent_id == "legal_agent":
            return await run_legal_subagent(
                message=msg,
                shared_facts=board.shared_facts,
                deps=local_deps,
            )
        return {
            "summary": f"暂未找到子 Agent: {assignment.agent_id}",
            "artifacts": {},
            "cards": [],
            "pending_approvals": [],
        }

    async def _run_one(
        assignment: AgentAssignment, *, isolate_session: bool
    ) -> tuple[AgentAssignment, dict[str, Any]]:
        assignment.status = "running"
        failed = False
        async with sem:
            try:
                if isolate_session:
                    # Isolate AsyncSession per concurrent sub-agent (prevents PG asyncpg concurrent session error)
                    factory = get_session_factory()
                    async with factory() as branch_db:
                        branch_deps = replace(deps, db=branch_db)
                        out = await asyncio.wait_for(
                            _dispatch_with_deps(assignment, branch_deps),
                            timeout=25.0,
                        )
                        await branch_db.commit()
                else:
                    out = await asyncio.wait_for(
                        _dispatch_with_deps(assignment, deps),
                        timeout=25.0,
                    )
            except TimeoutError:
                failed = True
                out = {
                    "summary": f"子 Agent（{assignment.agent_id}）调用超时已自动降级。",
                    "artifacts": {"error": "TIMEOUT"},
                    "cards": [],
                    "pending_approvals": [],
                }
            except Exception as exc:
                failed = True
                out = {
                    "summary": f"子 Agent（{assignment.agent_id}）执行异常已降级：{exc}",
                    "artifacts": {"error": str(exc)},
                    "cards": [],
                    "pending_approvals": [],
                }

        assignment.summary = out.get("summary", "")
        assignment.output_artifacts = out.get("artifacts", {})
        if failed:
            assignment.status = "failed"
        elif out.get("pending_approvals"):
            assignment.status = "waiting_approval"
        else:
            assignment.status = "done"
        return assignment, out

    try:
        waves = build_execution_waves(board.assignments)
    except DAGCycleError as exc:
        logger.error("DAG cycle rejected at execution time (%s); falling back to single wave", exc)
        waves = [board.assignments]

    board.execution_waves = [[a.task_id for a in wave] for wave in waves]
    by_id = {a.task_id: a for a in board.assignments}
    merged_cards: list[CardPayload] = []

    # Execute DAG wave-by-wave: independent tasks within a wave run in parallel via asyncio.gather;
    # downstream waves wait for upstream shared_facts & pass through the dependency gate.
    for wave in waves:
        runnable: list[AgentAssignment] = []
        for assignment in wave:
            gate = evaluate_dependency_gate(
                assignment, by_id=by_id, shared_facts=board.shared_facts
            )
            if not gate.ready:
                assignment.status = "degraded"
                assignment.summary = gate.reason
                assignment.output_artifacts = {
                    "degraded_by_dag_gate": True,
                    "missing_facts": list(gate.missing_facts),
                    "blocked_upstreams": list(gate.blocked_upstreams),
                }
            else:
                runnable.append(assignment)

        if not runnable:
            continue

        isolate_session = len(runnable) > 1
        executed = await asyncio.gather(
            *(_run_one(a, isolate_session=isolate_session) for a in runnable)
        )
        for _, out in executed:
            for raw_card in out.get("cards", []):
                merged_cards.append(CardPayload.model_validate(raw_card))
            board.pending_approvals.extend(out.get("pending_approvals", []))

    board.cards = merged_cards
    return {"blackboard": board.model_dump()}


async def _node_synthesize(state: AgentGraphState, config: RunnableConfig) -> AgentGraphState:
    deps = _deps_from_config(config)
    board = TaskBlackboard.model_validate(state["blackboard"])
    agent_names = {
        str(a["agent_key"]): str(a["name"])
        for a in (state.get("user_agents") or [])
    }

    parts: list[str] = []
    for a in board.assignments:
        if not a.summary:
            continue
        if len(board.assignments) > 1:
            manifest = deps.registry.get(a.agent_id)
            label = agent_names.get(a.agent_id) or (manifest.display_name if manifest else a.agent_id)
            parts.append(f"【{label}】\n{a.summary}")
        else:
            parts.append(a.summary)

    final_text = mask_pii("\n\n".join(parts).strip() or "已收到你的请求。")
    final_agent = (
        board.assignments[0].agent_id if len(board.assignments) == 1 else "supervisor"
    )

    record = TaskBlackboardRecord(
        user_id=deps.user_id,
        conversation_id=deps.conversation_id,
        root_goal=board.root_goal,
        state_json=board.model_dump(),
        status="WAITING_APPROVAL" if board.pending_approvals else "COMPLETED",
    )
    deps.db.add(record)
    await deps.db.flush()

    # Compact long conversations lazily with watermark step guard
    await compact_conversation_if_needed(
        deps.db,
        user_id=deps.user_id,
        conversation_id=deps.conversation_id,
        threshold=deps.settings.memory_compact_threshold,
        keep_recent=deps.settings.memory_history_limit,
        compact_step=deps.settings.memory_compact_step,
        embedder=deps.embedder,
    )

    return {
        "final_agent_id": final_agent,
        "final_content": final_text,
        "final_cards": [c.model_dump() for c in board.cards],
        "blackboard": {**board.model_dump(), "db_record_id": str(record.id)},
    }


def compile_supervisor_graph(checkpointer: Any = None):
    builder = StateGraph(AgentGraphState)
    builder.add_node("load_context", _node_load_context)
    builder.add_node("plan_route", _node_plan_route)
    builder.add_node("execute_subagents", _node_execute_subagents)
    builder.add_node("synthesize", _node_synthesize)

    builder.add_edge(START, "load_context")
    builder.add_edge("load_context", "plan_route")
    builder.add_edge("plan_route", "execute_subagents")
    builder.add_edge("execute_subagents", "synthesize")
    builder.add_edge("synthesize", END)
    return builder.compile(checkpointer=checkpointer or BoundedMemorySaver(max_threads=512))
