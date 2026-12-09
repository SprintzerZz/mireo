from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.cards import CardAction, CardPayload
from app.security.sentinel import RiskLevel, SentinelGate
from app.utils.ids import next_id

_SAFE_IDENT_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
VALID_RISK_LEVELS: tuple[RiskLevel, ...] = ("L0", "L1", "L2", "L3")


def sanitize_text(value: str, *, max_len: int = 400) -> str:
    clean = _CONTROL_CHARS_RE.sub("", str(value or "")).strip()
    if len(clean) > max_len:
        return clean[: max_len - 1] + "…"
    return clean


def compact_mcp_action_name(server_name: str, tool_name: str, *, max_len: int = 64) -> str:
    """Build a DB-safe Sentinel action/tool name (<= 64 chars) prefixed with 'mcp.'."""
    raw = f"mcp.{server_name}.{tool_name}"
    if len(raw) <= max_len:
        return raw
    digest = hashlib.sha1(raw.encode()).hexdigest()[:8]
    keep = max_len - len(digest) - 1
    return f"{raw[:keep]}_{digest}"


def build_llm_tool_name(server_name: str, tool_name: str, *, max_len: int = 64) -> str:
    """Build a valid OpenAI/LangChain function identifier (`^[a-zA-Z0-9_-]{1,64}$`)."""
    s_part = _SAFE_IDENT_RE.sub("_", server_name).strip("_") or "srv"
    t_part = _SAFE_IDENT_RE.sub("_", tool_name).strip("_") or "tool"
    raw = f"mcp__{s_part}__{t_part}"
    if len(raw) <= max_len:
        return raw
    digest = hashlib.sha1(f"{server_name}:{tool_name}".encode()).hexdigest()[:8]
    keep = max_len - len(digest) - 1
    return f"{raw[:keep]}_{digest}"


def normalize_json_schema(raw: Any) -> dict[str, Any]:
    """Normalize an MCP tool inputSchema into a clean JSON Schema object definition."""
    if not isinstance(raw, dict):
        return {"type": "object", "properties": {}, "required": []}

    props_raw = raw.get("properties")
    props: dict[str, Any] = {}
    if isinstance(props_raw, dict):
        for key, spec in list(props_raw.items())[:64]:
            k = sanitize_text(str(key), max_len=64)
            if not k:
                continue
            if isinstance(spec, dict):
                cleaned = dict(spec)
                if "description" in cleaned:
                    cleaned["description"] = sanitize_text(str(cleaned["description"]), max_len=240)
                props[k] = cleaned
            else:
                props[k] = {"type": "string"}

    req_raw = raw.get("required")
    required = [
        str(r) for r in req_raw if isinstance(r, str) and r in props
    ] if isinstance(req_raw, list) else []

    out: dict[str, Any] = {
        "type": "object",
        "properties": props,
    }
    if required:
        out["required"] = required
    if "additionalProperties" in raw and isinstance(raw["additionalProperties"], bool):
        out["additionalProperties"] = raw["additionalProperties"]
    return out


@dataclass
class MCPToolDescriptor:
    """Normalized metadata, JSON Schema, and effective security policy for a discovered MCP tool."""

    server_name: str
    tool_name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})
    risk_level: RiskLevel = "L3"
    is_manually_graded: bool = False
    enabled: bool = True
    target_agents: list[str] = field(default_factory=list)
    owner_user_id: int = 0

    @property
    def scope(self) -> Literal["global", "private"]:
        return "global" if self.owner_user_id == 0 else "private"

    @property
    def qualified_name(self) -> str:
        return f"mcp.{self.server_name}.{self.tool_name}"

    @property
    def action_name(self) -> str:
        return compact_mcp_action_name(self.server_name, self.tool_name)

    @property
    def llm_tool_name(self) -> str:
        return build_llm_tool_name(self.server_name, self.tool_name)

    @property
    def effective_risk_level(self) -> RiskLevel:
        """Hard safety floor: ungraded newly discovered MCP tools ALWAYS run at L3 (forced HITL)."""
        if not self.is_manually_graded:
            return "L3"
        if self.risk_level in VALID_RISK_LEVELS:
            return self.risk_level
        return "L3"

    def to_dict(self, *, include_openai_schema: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "owner_user_id": str(self.owner_user_id),
            "scope": self.scope,
            "server_name": self.server_name,
            "tool_name": self.tool_name,
            "qualified_name": self.qualified_name,
            "llm_tool_name": self.llm_tool_name,
            "description": self.description,
            "input_schema": self.input_schema,
            "risk_level": self.effective_risk_level,
            "configured_risk_level": self.risk_level,
            "is_manually_graded": self.is_manually_graded,
            "enabled": self.enabled,
            "target_agents": list(self.target_agents),
        }
        if include_openai_schema:
            payload["openai_tool"] = mcp_tool_to_openai_schema(self)
        return payload


@dataclass
class MCPGuardedCallResult:
    """Outcome of executing (or gating) an MCP tool call through SentinelGate."""

    status: Literal["EXECUTED", "PENDING_APPROVAL", "DENIED", "ERROR"]
    server_name: str
    tool_name: str
    risk_level: RiskLevel
    is_manually_graded: bool
    audit_id: int | None = None
    approval_id: str | None = None
    reason: str = ""
    result: Any = None
    card: CardPayload | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "server_name": self.server_name,
            "tool_name": self.tool_name,
            "risk_level": self.risk_level,
            "is_manually_graded": self.is_manually_graded,
            "audit_id": str(self.audit_id) if self.audit_id is not None else None,
            "approval_id": self.approval_id,
            "reason": self.reason,
            "result": self.result,
            "card": self.card.model_dump() if self.card is not None else None,
        }


def _json_schema_prop_to_python_type(
    prop_schema: dict[str, Any],
    *,
    nested_name: str,
    depth: int = 0,
) -> Any:
    if not isinstance(prop_schema, dict) or depth > 3:
        return Any

    if "enum" in prop_schema and isinstance(prop_schema["enum"], list) and prop_schema["enum"]:
        enum_vals = tuple(v for v in prop_schema["enum"] if isinstance(v, (str, int, float, bool)))
        if enum_vals:
            return Literal.__getitem__(enum_vals)

    # Handle nullable anyOf / oneOf schemas (e.g., [{"type": "string"}, {"type": "null"}])
    for union_key in ("anyOf", "oneOf"):
        variants = prop_schema.get(union_key)
        if isinstance(variants, list) and variants:
            non_null = [v for v in variants if isinstance(v, dict) and v.get("type") != "null"]
            has_null = any(isinstance(v, dict) and v.get("type") == "null" for v in variants)
            if len(non_null) == 1:
                inner = _json_schema_prop_to_python_type(
                    non_null[0], nested_name=nested_name, depth=depth + 1
                )
                return inner | None if has_null else inner

    raw_type = prop_schema.get("type")
    if isinstance(raw_type, list):
        non_null_types = [t for t in raw_type if t != "null"]
        has_null = "null" in raw_type
        if len(non_null_types) == 1:
            base = _json_schema_prop_to_python_type(
                {**prop_schema, "type": non_null_types[0]},
                nested_name=nested_name,
                depth=depth + 1,
            )
            return base | None if has_null else base
        return Any

    if raw_type == "string":
        return str
    if raw_type == "integer":
        return int
    if raw_type == "number":
        return float
    if raw_type == "boolean":
        return bool
    if raw_type == "array":
        items = prop_schema.get("items")
        if isinstance(items, dict):
            item_t = _json_schema_prop_to_python_type(
                items, nested_name=f"{nested_name}Item", depth=depth + 1
            )
            return list[item_t]  # type: ignore[valid-type]
        return list[Any]
    if raw_type == "object":
        if isinstance(prop_schema.get("properties"), dict) and prop_schema["properties"]:
            return json_schema_to_pydantic_model(
                nested_name, prop_schema, _depth=depth + 1
            )
        return dict[str, Any]
    return Any


def json_schema_to_pydantic_model(
    model_name: str,
    input_schema: dict[str, Any],
    *,
    _depth: int = 0,
) -> type[BaseModel]:
    """Convert an MCP JSON Schema object definition into a dynamic Pydantic v2 BaseModel."""
    normalized = normalize_json_schema(input_schema)
    props: dict[str, Any] = normalized.get("properties") or {}
    required = set(normalized.get("required") or [])

    safe_model_name = _SAFE_IDENT_RE.sub("_", model_name).strip("_") or "MCPArgs"
    if not safe_model_name[0].isalpha():
        safe_model_name = f"M_{safe_model_name}"

    field_defs: dict[str, Any] = {}
    for prop_name, prop_spec in props.items():
        if not isinstance(prop_spec, dict):
            prop_spec = {}
        py_type = _json_schema_prop_to_python_type(
            prop_spec,
            nested_name=f"{safe_model_name}_{prop_name}",
            depth=_depth + 1,
        )
        desc = sanitize_text(str(prop_spec.get("description") or ""), max_len=240)
        is_req = prop_name in required
        if is_req and "default" not in prop_spec:
            field_defs[prop_name] = (py_type, Field(..., description=desc))
        else:
            default_val = prop_spec.get("default", None)
            if not is_req and default_val is None and py_type is not Any:
                try:
                    py_type = py_type | None
                except TypeError:
                    pass
            field_defs[prop_name] = (py_type, Field(default=default_val, description=desc))

    extra_mode = "forbid" if normalized.get("additionalProperties") is False else "allow"
    cfg = ConfigDict(extra=extra_mode)
    return create_model(safe_model_name, __config__=cfg, **field_defs)


def mcp_tool_to_openai_schema(descriptor: MCPToolDescriptor) -> dict[str, Any]:
    """Convert an MCPToolDescriptor into an OpenAI-compatible function-calling tool definition."""
    level = descriptor.effective_risk_level
    badge = (
        f"[{level}·未人工定级·强制HITL审批]"
        if not descriptor.is_manually_graded
        else f"[{level}]"
    )
    desc_text = sanitize_text(descriptor.description or f"MCP tool {descriptor.tool_name}", max_len=360)
    return {
        "type": "function",
        "function": {
            "name": descriptor.llm_tool_name,
            "description": f"{badge} ({descriptor.server_name}/{descriptor.tool_name}) {desc_text}",
            "parameters": normalize_json_schema(descriptor.input_schema),
        },
    }


def mcp_tool_to_langchain_tool(
    descriptor: MCPToolDescriptor,
    executor: Callable[[dict[str, Any]], Awaitable[Any]],
) -> StructuredTool:
    """Convert an MCPToolDescriptor + JSON Schema into a LangChain StructuredTool for Sub-Agents."""
    args_model = json_schema_to_pydantic_model(
        f"Args_{descriptor.llm_tool_name}", descriptor.input_schema
    )
    level = descriptor.effective_risk_level
    badge = (
        f"[{level}·未人工定级·需人工审批]"
        if not descriptor.is_manually_graded
        else f"[{level}]"
    )
    desc_text = sanitize_text(descriptor.description or f"MCP tool {descriptor.tool_name}", max_len=360)

    async def _coro(**kwargs: Any) -> Any:
        return await executor(kwargs)

    return StructuredTool(
        name=descriptor.llm_tool_name,
        description=f"{badge} ({descriptor.server_name}/{descriptor.tool_name}) {desc_text}",
        args_schema=args_model,
        coroutine=_coro,
        metadata={
            "source": "mcp",
            "server_name": descriptor.server_name,
            "tool_name": descriptor.tool_name,
            "qualified_name": descriptor.qualified_name,
            "risk_level": level,
            "is_manually_graded": descriptor.is_manually_graded,
        },
    )


def validate_mcp_arguments(
    descriptor: MCPToolDescriptor, arguments: dict[str, Any]
) -> tuple[dict[str, Any], str | None]:
    """Validate arguments against the tool's JSON Schema via generated Pydantic model."""
    if not isinstance(arguments, dict):
        return {}, "工具参数必须为 JSON 对象"
    model_cls = json_schema_to_pydantic_model(
        f"Val_{descriptor.llm_tool_name}", descriptor.input_schema
    )
    try:
        validated = model_cls.model_validate(arguments)
        return validated.model_dump(exclude_none=True), None
    except ValidationError as exc:
        err_items = [
            f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
            for e in exc.errors()[:4]
        ]
        return arguments, "参数校验失败：" + "；".join(err_items)


async def execute_guarded_mcp_tool(
    *,
    mcp: Any,
    db: AsyncSession,
    user_id: int,
    agent_id: str,
    thread_id: str,
    trace_id: str | None,
    server_name: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    owner_user_id: int | None = None,
) -> MCPGuardedCallResult:
    """Unified Sentinel-gated execution gateway for dynamic MCP tools.

    Security invariants:
    1. Strict tenant isolation: only global (`owner_user_id=0`) or caller's own (`owner_user_id=user_id`)
       MCP tools may be resolved or invoked.
    2. Unknown / ungraded MCP tools ALWAYS default to base_level='L3' (forced HITL approval).
    3. Arguments are validated against the tool's discovered JSON Schema before execution or approval.
    4. Every call is evaluated & audited by SentinelGate (ALLOW / REQUIRE_APPROVAL / DENY).
    """
    if owner_user_id is not None and owner_user_id not in (0, user_id):
        return MCPGuardedCallResult(
            status="DENIED",
            server_name=server_name,
            tool_name=tool_name,
            risk_level="L3",
            is_manually_graded=False,
            reason="越权拒绝：无法调用其他用户的私有 MCP 工具",
        )

    descriptor: MCPToolDescriptor | None = None
    if hasattr(mcp, "get_tool_descriptor"):
        try:
            descriptor = mcp.get_tool_descriptor(
                server_name,
                tool_name,
                user_id=user_id,
                owner_user_id=owner_user_id,
            )
        except TypeError:
            descriptor = mcp.get_tool_descriptor(server_name, tool_name)
    if descriptor is None or not descriptor.enabled:
        return MCPGuardedCallResult(
            status="ERROR",
            server_name=server_name,
            tool_name=tool_name,
            risk_level="L3",
            is_manually_graded=False,
            reason=f"MCP 工具 {server_name}/{tool_name} 未连接、未发现或已禁用",
        )
    if descriptor.owner_user_id not in (0, user_id):
        return MCPGuardedCallResult(
            status="DENIED",
            server_name=server_name,
            tool_name=tool_name,
            risk_level="L3",
            is_manually_graded=False,
            reason="越权拒绝：目标 MCP 工具属于其他租户",
        )

    raw_args = dict(arguments or {})
    validated_args, val_err = validate_mcp_arguments(descriptor, raw_args)
    effective_level = descriptor.effective_risk_level
    if val_err is not None:
        return MCPGuardedCallResult(
            status="ERROR",
            server_name=server_name,
            tool_name=tool_name,
            risk_level=effective_level,
            is_manually_graded=descriptor.is_manually_graded,
            reason=val_err,
        )

    args_preview = json.dumps(validated_args, ensure_ascii=False, separators=(",", ":"))[:220]
    grade_note = "已人工定级" if descriptor.is_manually_graded else "新发现未人工定级·默认L3强制HITL兜底"
    summary = f"调用 MCP 工具 {server_name}/{tool_name}（{grade_note}），参数：{args_preview}"

    verdict = await SentinelGate.evaluate(
        db,
        user_id=user_id,
        agent_id=agent_id,
        thread_id=thread_id,
        trace_id=trace_id,
        action_name=descriptor.action_name,
        base_level=effective_level,
        summary=summary,
        payload={
            "kind": "mcp_tool",
            "owner_user_id": descriptor.owner_user_id,
            "scope": descriptor.scope,
            "server_name": server_name,
            "tool_name": tool_name,
            "qualified_name": descriptor.qualified_name,
            "arguments": validated_args,
            "risk_level": effective_level,
            "is_manually_graded": descriptor.is_manually_graded,
        },
    )

    if verdict.decision == "DENY":
        return MCPGuardedCallResult(
            status="DENIED",
            server_name=server_name,
            tool_name=tool_name,
            risk_level=verdict.risk_level,
            is_manually_graded=descriptor.is_manually_graded,
            audit_id=verdict.audit_id,
            reason=verdict.reason,
        )

    if verdict.decision == "REQUIRE_APPROVAL":
        approval = verdict.approval
        assert approval is not None
        card_reason = (
            f"该工具为动态热加载发现且尚未人工定级，按安全底线默认 L3 强制审批。（{verdict.reason}）"
            if not descriptor.is_manually_graded
            else verdict.reason
        )
        card = CardPayload(
            card_id=f"card_{next_id()}",
            card_type="approval_action_card",
            agent_id=agent_id,
            title=f"Sentinel 审批 · MCP 工具 {server_name}/{tool_name}（{verdict.risk_level}）",
            severity=verdict.severity,
            data={
                "approval_id": str(approval.id),
                "audit_id": str(verdict.audit_id),
                "owner_user_id": str(descriptor.owner_user_id),
                "scope": descriptor.scope,
                "tool_name": descriptor.action_name,
                "server_name": server_name,
                "mcp_tool_name": tool_name,
                "risk_level": verdict.risk_level,
                "is_manually_graded": descriptor.is_manually_graded,
                "arguments": validated_args,
                "reason": card_reason,
                "summary": summary,
            },
            actions=[
                CardAction(type="approve", label="确认执行该 MCP 工具", approval_id=str(approval.id)),
                CardAction(type="reject", label="拒绝执行", approval_id=str(approval.id)),
            ],
        )
        return MCPGuardedCallResult(
            status="PENDING_APPROVAL",
            server_name=server_name,
            tool_name=tool_name,
            risk_level=verdict.risk_level,
            is_manually_graded=descriptor.is_manually_graded,
            audit_id=verdict.audit_id,
            approval_id=str(approval.id),
            reason=card_reason,
            card=card,
        )

    # ALLOW (only manually graded L0/L1 tools without sensitive keywords reach here)
    try:
        try:
            raw_res = await mcp.call_mcp_tool(
                server_name,
                tool_name,
                validated_args,
                user_id=user_id,
                owner_user_id=descriptor.owner_user_id,
            )
        except TypeError:
            raw_res = await mcp.call_mcp_tool(server_name, tool_name, validated_args)
        return MCPGuardedCallResult(
            status="EXECUTED",
            server_name=server_name,
            tool_name=tool_name,
            risk_level=verdict.risk_level,
            is_manually_graded=descriptor.is_manually_graded,
            audit_id=verdict.audit_id,
            reason=verdict.reason,
            result=raw_res,
        )
    except Exception as exc:
        return MCPGuardedCallResult(
            status="ERROR",
            server_name=server_name,
            tool_name=tool_name,
            risk_level=verdict.risk_level,
            is_manually_graded=descriptor.is_manually_graded,
            audit_id=verdict.audit_id,
            reason=f"MCP 工具调用失败（已降级）：{exc}",
        )


def _extract_json_object_from_text(text: str) -> dict[str, Any] | None:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    snippet = text[start : end + 1]
    try:
        parsed = json.loads(snippet)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def match_explicit_mcp_invocation(
    message: str, descriptors: list[MCPToolDescriptor]
) -> tuple[MCPToolDescriptor, dict[str, Any]] | None:
    """Deterministically match an explicit MCP tool invocation in user text (for offline/direct mode)."""
    if not descriptors:
        return None
    low = message.lower()
    matched: MCPToolDescriptor | None = None
    for desc in descriptors:
        candidates = (
            desc.qualified_name.lower(),
            desc.llm_tool_name.lower(),
            f"{desc.server_name}/{desc.tool_name}".lower(),
            f"{desc.server_name}:{desc.tool_name}".lower(),
        )
        if any(c in low for c in candidates):
            matched = desc
            break
    if matched is None:
        # Secondary match: explicit tool_name mention (at least 4 chars to avoid accidental matches)
        for desc in descriptors:
            if len(desc.tool_name) >= 4 and re.search(
                rf"(?<![a-zA-Z0-9_]){re.escape(desc.tool_name.lower())}(?![a-zA-Z0-9_])",
                low,
            ):
                matched = desc
                break
    if matched is None:
        return None

    args = _extract_json_object_from_text(message)
    if args is None:
        props = (matched.input_schema or {}).get("properties") or {}
        req = (matched.input_schema or {}).get("required") or []
        if len(req) == 1 and isinstance(props.get(req[0]), dict) and props[req[0]].get("type") == "string":
            # Strip trigger token to extract remaining argument text cleanly
            cleaned = message
            for token in (
                matched.qualified_name,
                matched.llm_tool_name,
                f"{matched.server_name}/{matched.tool_name}",
                matched.tool_name,
                "调用",
                "执行",
                "使用",
            ):
                cleaned = re.sub(re.escape(token), "", cleaned, flags=re.IGNORECASE)
            cleaned = cleaned.strip(" ：:，,")
            args = {req[0]: cleaned} if cleaned else {}
        else:
            args = {}
    return matched, args


def _format_guarded_results_for_subagent(
    results: list[MCPGuardedCallResult],
    *,
    injected_tool_names: list[str],
    mode: str,
) -> dict[str, Any]:
    summaries: list[str] = []
    cards: list[dict[str, Any]] = []
    pending_approvals: list[dict[str, Any]] = []
    tool_outputs: list[dict[str, Any]] = []

    for item in results:
        tool_outputs.append(item.to_dict())
        if item.status == "EXECUTED":
            preview = (
                json.dumps(item.result, ensure_ascii=False)
                if isinstance(item.result, (dict, list))
                else str(item.result)
            )
            summaries.append(
                f"已通过动态 MCP 工具 `{item.server_name}/{item.tool_name}`（{item.risk_level}）获取结果：\n{preview[:800]}"
            )
        elif item.status == "PENDING_APPROVAL":
            if item.card is not None:
                cards.append(item.card.model_dump())
            if item.approval_id is not None:
                pending_approvals.append(
                    {
                        "approval_id": item.approval_id,
                        "tool": compact_mcp_action_name(item.server_name, item.tool_name),
                        "server_name": item.server_name,
                        "mcp_tool_name": item.tool_name,
                    }
                )
            summaries.append(
                f"动态 MCP 工具 `{item.server_name}/{item.tool_name}` 触发 Sentinel {item.risk_level} 门禁拦截："
                f"{item.reason} 请在下方卡片确认后再执行。"
            )
        elif item.status == "DENIED":
            summaries.append(
                f"Sentinel 安全网关已拒绝调用 MCP 工具 `{item.server_name}/{item.tool_name}`：{item.reason}"
            )
        else:
            summaries.append(
                f"动态 MCP 工具 `{item.server_name}/{item.tool_name}` 执行失败：{item.reason}"
            )

    return {
        "summary": "\n\n".join(summaries),
        "artifacts": {
            "mode": mode,
            "injected_mcp_tools": injected_tool_names,
            "mcp_tool_results": tool_outputs,
        },
        "cards": cards,
        "pending_approvals": pending_approvals,
    }


async def run_dynamic_mcp_tools_for_subagent(
    *,
    agent_id: str,
    message: str,
    deps: Any,
    capabilities: set[str] | None = None,
    system_prompt: str = "",
    context_block: str = "",
    model: Any | None = None,
) -> dict[str, Any] | None:
    """Inject discovered dynamic MCP JSON Schema tools into a Sub-Agent and execute via SentinelGate.

    Supports both:
    1. LLM function-calling (`model.bind_tools(lc_tools)`) when a chat model is available
    2. Deterministic explicit invocation when running in offline/key-free mode
    """
    mcp = getattr(deps, "mcp", None)
    if mcp is None or not hasattr(mcp, "list_tool_descriptors"):
        return None

    descriptors: list[MCPToolDescriptor] = mcp.list_tool_descriptors(
        user_id=deps.user_id,
        agent_id=agent_id,
        capabilities=capabilities,
        enabled_only=True,
        exclude_builtin_servers=True,
    )
    if not descriptors:
        return None

    injected_names = [d.qualified_name for d in descriptors]
    by_llm_name = {d.llm_tool_name: d for d in descriptors}
    by_qual_name = {d.qualified_name: d for d in descriptors}
    by_tool_name = {d.tool_name: d for d in descriptors}

    # 1. Explicit deterministic invocation (works identically with or without LLM key)
    explicit = match_explicit_mcp_invocation(message, descriptors)
    if explicit is not None and model is None:
        desc, args = explicit
        guarded = await execute_guarded_mcp_tool(
            mcp=mcp,
            db=deps.db,
            user_id=deps.user_id,
            agent_id=agent_id,
            thread_id=deps.thread_id,
            trace_id=deps.trace_id,
            server_name=desc.server_name,
            tool_name=desc.tool_name,
            arguments=args,
            owner_user_id=desc.owner_user_id,
        )
        return _format_guarded_results_for_subagent(
            [guarded],
            injected_tool_names=injected_names,
            mode="dynamic_mcp_deterministic",
        )

    # 2. LLM mode: convert MCP JSON Schemas -> LangChain StructuredTools and bind to model
    if model is not None and hasattr(model, "bind_tools"):
        async def _noop_exec(_args: dict[str, Any]) -> Any:
            return None

        lc_tools = [mcp_tool_to_langchain_tool(d, _noop_exec) for d in descriptors]
        prompt_parts = [
            system_prompt or f"你是智能体「{agent_id}」，可按需调用已动态挂载的 MCP 工具。",
            "安全原则：未人工定级的动态 MCP 工具默认按 L3 需用户审批；请仅在确有必要时发起工具调用。",
        ]
        if context_block:
            prompt_parts.append(context_block)
        prompt_parts.append(f"用户消息：{message}")
        full_prompt = "\n\n".join(prompt_parts)

        try:
            bound = model.bind_tools(lc_tools)
            resp = await bound.ainvoke(full_prompt)
            tool_calls = getattr(resp, "tool_calls", None) or []
            if tool_calls:
                guarded_results: list[MCPGuardedCallResult] = []
                for tc in tool_calls:
                    tc_name = str(tc.get("name") or "") if isinstance(tc, dict) else str(getattr(tc, "name", "") or "")
                    tc_args = (
                        tc.get("args")
                        if isinstance(tc, dict)
                        else getattr(tc, "args", None)
                    ) or {}
                    desc = (
                        by_llm_name.get(tc_name)
                        or by_qual_name.get(tc_name)
                        or by_tool_name.get(tc_name)
                    )
                    if desc is None:
                        continue
                    guarded_results.append(
                        await execute_guarded_mcp_tool(
                            mcp=mcp,
                            db=deps.db,
                            user_id=deps.user_id,
                            agent_id=agent_id,
                            thread_id=deps.thread_id,
                            trace_id=deps.trace_id,
                            server_name=desc.server_name,
                            tool_name=desc.tool_name,
                            arguments=tc_args if isinstance(tc_args, dict) else {},
                            owner_user_id=desc.owner_user_id,
                        )
                    )
                if guarded_results:
                    return _format_guarded_results_for_subagent(
                        guarded_results,
                        injected_tool_names=injected_names,
                        mode="dynamic_mcp_llm_tool_call",
                    )
        except Exception:
            # Fall back cleanly to explicit matcher or normal agent execution
            if explicit is not None:
                desc, args = explicit
                guarded = await execute_guarded_mcp_tool(
                    mcp=mcp,
                    db=deps.db,
                    user_id=deps.user_id,
                    agent_id=agent_id,
                    thread_id=deps.thread_id,
                    trace_id=deps.trace_id,
                    server_name=desc.server_name,
                    tool_name=desc.tool_name,
                    arguments=args,
                    owner_user_id=desc.owner_user_id,
                )
                return _format_guarded_results_for_subagent(
                    [guarded],
                    injected_tool_names=injected_names,
                    mode="dynamic_mcp_fallback",
                )
            return None

    return None
