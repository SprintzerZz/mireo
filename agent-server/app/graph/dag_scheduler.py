from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any

from app.schemas.cards import AgentAssignment

_KNOWN_CITIES = (
    "北京", "上海", "广州", "深圳", "杭州", "南京", "苏州", "成都", "武汉",
    "西安", "重庆", "天津", "长沙", "郑州", "合肥", "青岛", "厦门", "宁波",
    "无锡", "济南", "沈阳", "大连", "哈尔滨", "福州", "昆明", "南宁", "太原",
)

_TRAVEL_OR_WEATHER_CUES = (
    "12306", "高铁", "火车", "动车", "车票", "车次", "余票",
    "天气", "下雨", "温度", "穿衣", "带伞", "气温", "预报",
)

# Pronouns indicating the downstream task explicitly refers to the entity discovered upstream
_UPSTREAM_REF_CUES = (
    "那套房", "合同里", "那儿", "那边", "那里", "当地", "所在城市", "房子所在", "看房城市",
)


class DAGCycleError(ValueError):
    """Raised when AgentAssignment.depends_on contains a circular dependency."""

    def __init__(self, cycle_nodes: list[str]) -> None:
        self.cycle_nodes = cycle_nodes
        super().__init__(f"Circular dependency detected in Agent DAG: {cycle_nodes}")


@dataclass(slots=True)
class GateCheckResult:
    ready: bool
    reason: str = ""
    missing_facts: tuple[str, ...] = ()
    blocked_upstreams: tuple[str, ...] = ()


def _resolve_domain(
    agent_id: str,
    agent_meta_map: dict[str, dict[str, Any]],
) -> str:
    meta = agent_meta_map.get(agent_id) or {}
    engine = str(meta.get("engine_type") or "")
    caps = set(meta.get("capabilities") or [])
    if engine == "legal" or agent_id == "legal_agent" or bool(caps & {"boxim_legal", "contract_text_audit"}):
        return "legal"
    if engine == "secretary" or agent_id == "secretary_agent" or bool(caps & {"weather", "train_12306", "sms_trip"}):
        return "secretary"
    if engine == "device_hand" or agent_id == "device_hand_agent" or "device_hand" in caps:
        return "device_hand"
    return "general"


def _has_known_target_city(
    message: str,
    wiki_index: list[dict[str, Any]],
    followup_context: dict[str, Any],
) -> tuple[bool, bool]:
    """Return (explicit_in_message, available_from_memory)."""
    explicit = any(city in message for city in _KNOWN_CITIES)
    if explicit:
        return True, True
    if followup_context.get("last_destination") or followup_context.get("last_weather_city"):
        return False, True
    for item in wiki_index:
        if item.get("entity_type") == "rental_case":
            facts = item.get("facts") or {}
            if facts.get("target_city"):
                return False, True
    return False, False


def infer_dag_dependencies(
    assignments: list[AgentAssignment],
    *,
    message: str,
    wiki_index: list[dict[str, Any]],
    followup_context: dict[str, Any],
    agent_meta_map: dict[str, dict[str, Any]],
) -> list[AgentAssignment]:
    """Assign deterministic task_ids and infer cross-agent slot dependencies (DAG edges).

    Slot-gap rule (fast path, 0ms LLM overhead):
    - `legal` tasks produce `target_city` (from audited contract / house info).
    - `secretary` tasks querying 12306/weather require `target_city`.
    - When both appear in the same turn:
      * If user explicitly named a city (e.g. "去杭州看房"), both stay wave-0 parallel (depends_on=[]).
      * If user omitted the city AND either (a) no city exists in memory OR (b) user explicitly refers
        to the contract's location ("那套房所在城市/那儿/合同里"), attach `depends_on=[legal_task_id]`
        and `required_facts=["target_city"]` so Wave 2 runs deterministically after Wave 1 finishes.
    """
    seen_ids: set[str] = set()
    for idx, item in enumerate(assignments):
        if not item.task_id:
            base = f"task_{item.agent_id}"
            tid = base if base not in seen_ids else f"{base}_{idx}"
            item.task_id = tid
        seen_ids.add(item.task_id)

    if len(assignments) <= 1:
        return assignments

    legal_tasks = [
        a for a in assignments if _resolve_domain(a.agent_id, agent_meta_map) == "legal"
    ]
    secretary_tasks = [
        a for a in assignments if _resolve_domain(a.agent_id, agent_meta_map) == "secretary"
    ]

    if not legal_tasks or not secretary_tasks:
        return assignments

    explicit_city, memory_city = _has_known_target_city(message, wiki_index, followup_context)
    wants_travel_or_weather = any(cue in message for cue in _TRAVEL_OR_WEATHER_CUES)
    references_upstream_entity = any(cue in message for cue in _UPSTREAM_REF_CUES)

    # Wire legal -> secretary edge only when downstream genuinely needs upstream's target_city
    if wants_travel_or_weather and not explicit_city and (not memory_city or references_upstream_entity):
        legal_ids = [t.task_id for t in legal_tasks]
        for sec in secretary_tasks:
            for lid in legal_ids:
                if lid != sec.task_id and lid not in sec.depends_on:
                    sec.depends_on.append(lid)
            if "target_city" not in sec.required_facts:
                sec.required_facts.append("target_city")

    return assignments


def build_execution_waves(assignments: list[AgentAssignment]) -> list[list[AgentAssignment]]:
    """Partition assignments into topological execution waves using Kahn's algorithm.

    Raises DAGCycleError if a cyclic dependency exists among assignments.
    """
    if not assignments:
        return []

    by_id: dict[str, AgentAssignment] = {}
    order_index: dict[str, int] = {}
    for idx, a in enumerate(assignments):
        if not a.task_id:
            a.task_id = f"task_{a.agent_id}_{idx}"
        by_id[a.task_id] = a
        order_index[a.task_id] = idx

    in_degree: dict[str, int] = {tid: 0 for tid in by_id}
    children: dict[str, list[str]] = {tid: [] for tid in by_id}

    for tid, a in by_id.items():
        # Deduplicate & ignore dangling dependencies not in this blackboard
        unique_deps = [d for d in dict.fromkeys(a.depends_on) if d in by_id]
        for dep in unique_deps:
            if dep == tid:
                raise DAGCycleError([tid])
            in_degree[tid] += 1
            children[dep].append(tid)

    ready = deque(
        sorted((tid for tid, deg in in_degree.items() if deg == 0), key=lambda t: order_index[t])
    )
    waves: list[list[AgentAssignment]] = []
    processed = 0

    while ready:
        wave_size = len(ready)
        wave_ids = [ready.popleft() for _ in range(wave_size)]
        wave_idx = len(waves)
        wave_nodes: list[AgentAssignment] = []
        next_ready: list[str] = []

        for tid in wave_ids:
            node = by_id[tid]
            node.wave_index = wave_idx
            wave_nodes.append(node)
            processed += 1
            for child in children[tid]:
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    next_ready.append(child)

        waves.append(wave_nodes)
        for tid in sorted(next_ready, key=lambda t: order_index[t]):
            ready.append(tid)

    if processed < len(by_id):
        cycle_nodes = [tid for tid, deg in in_degree.items() if deg > 0]
        raise DAGCycleError(cycle_nodes)

    return waves


def evaluate_dependency_gate(
    assignment: AgentAssignment,
    *,
    by_id: dict[str, AgentAssignment],
    shared_facts: dict[str, Any],
) -> GateCheckResult:
    """Check whether all upstream tasks succeeded and required shared_facts are populated."""
    if not assignment.depends_on:
        return GateCheckResult(ready=True)

    blocked: list[str] = []
    for dep_id in assignment.depends_on:
        upstream = by_id.get(dep_id)
        if upstream is None:
            continue
        if upstream.status in ("failed", "degraded", "waiting_approval"):
            blocked.append(dep_id)
        elif upstream.output_artifacts.get("requires_oauth") or upstream.output_artifacts.get("oauth_required"):
            blocked.append(dep_id)

    missing = [fact for fact in assignment.required_facts if not shared_facts.get(fact)]
    if missing:
        if blocked:
            reason = (
                f"上游任务（{', '.join(blocked)}）尚未产出必需信息（{', '.join(missing)}），"
                "已自动降级等待补充或授权后再查询，避免按错误默认城市盲查。"
            )
        else:
            reason = (
                f"上游任务已完成，但未解析出必需字段（{', '.join(missing)}），"
                "请补充具体城市后再为你查询。"
            )
        return GateCheckResult(
            ready=False,
            reason=reason,
            missing_facts=tuple(missing),
            blocked_upstreams=tuple(blocked),
        )

    return GateCheckResult(ready=True)
