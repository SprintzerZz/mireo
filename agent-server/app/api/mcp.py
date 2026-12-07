from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.mcp_manager import (
    MCPServerSpec,
    decrypt_secret_dict,
    encrypt_secret_dict,
    spec_from_db_row,
)
from app.connectors.mcp_tools import (
    execute_guarded_mcp_tool,
    mcp_tool_to_openai_schema,
)
from app.db.models import MCPServerConfig, MCPToolPolicyRecord, User, utc_now
from app.db.session import get_db
from app.security.auth import get_current_user
from app.security.sentinel import RiskLevel

router = APIRouter(prefix="/api/v1/mcp", tags=["mcp-hotplug"])

_SERVER_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


class MCPServerUpsertRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=128)
    transport: Literal["stdio", "streamable_http", "sse"] = "streamable_http"
    command: str = Field(default="", max_length=256)
    args: list[str] = Field(default_factory=list)
    url: str = Field(default="", max_length=512)
    headers: dict[str, str] | None = None
    env: dict[str, str] | None = None
    target_agents: list[str] = Field(default_factory=lambda: ["*"])
    default_risk_level: RiskLevel = "L3"
    timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    is_enabled: bool = True


class MCPToolPolicyPatchRequest(BaseModel):
    risk_level: RiskLevel
    is_enabled: bool = True


class MCPToolInvokeRequest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    agent_id: str = Field(default="secretary_agent", min_length=1, max_length=48)
    thread_id: str = Field(default="mcp_direct", min_length=1, max_length=64)


def _serialize_server_row(row: MCPServerConfig, runtime_status: dict[str, Any] | None) -> dict[str, Any]:
    rt = runtime_status or {}
    return {
        "id": str(row.id),
        "name": row.name,
        "display_name": row.display_name or row.name,
        "transport": row.transport,
        "command": row.command,
        "args": list(row.args_json or []),
        "url": row.url,
        "has_headers": bool(row.headers_enc),
        "has_env": bool(row.env_enc),
        "target_agents": list(row.target_agents_json or ["*"]),
        "default_risk_level": row.default_risk_level,
        "timeout_seconds": float(row.timeout_seconds),
        "is_enabled": bool(row.is_enabled),
        "is_builtin": bool(row.is_builtin),
        "revision": int(row.revision),
        "connected": bool(rt.get("connected", False)),
        "tools": list(rt.get("tools") or []),
        "tool_count": int(rt.get("tool_count", 0)),
        "ungraded_l3_count": int(rt.get("ungraded_l3_count", 0)),
        "error": rt.get("error"),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/servers")
async def list_mcp_servers(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List persisted dynamic MCP server configs merged with live worker connection status."""
    rows = list(
        (
            await db.scalars(
                select(MCPServerConfig).order_by(
                    MCPServerConfig.is_builtin.desc(), MCPServerConfig.name.asc()
                )
            )
        ).all()
    )
    health = request.app.state.mcp.health_status()
    return [_serialize_server_row(r, health.get(r.name)) for r in rows]


@router.post("/servers", status_code=status.HTTP_201_CREATED)
async def register_mcp_server(
    req: MCPServerUpsertRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Persist an MCP server config to DB, hot-load on this worker, and broadcast via Redis Pub/Sub."""
    if not _SERVER_NAME_RE.match(req.name):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="server name must match ^[a-zA-Z0-9_-]{1,64}$",
        )
    if req.transport == "stdio" and not req.command.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="stdio transport requires a non-empty command",
        )
    if req.transport in ("streamable_http", "sse") and not req.url.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{req.transport} transport requires a non-empty url",
        )

    settings = request.app.state.settings
    existing = await db.scalar(
        select(MCPServerConfig).where(MCPServerConfig.name == req.name)
    )
    is_builtin = bool(existing.is_builtin) if existing is not None else req.name in ("12306", "weather")
    if req.transport == "stdio" and not is_builtin and not settings.mcp_allow_dynamic_stdio:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dynamic stdio MCP registration is disabled by server policy",
        )

    targets = [str(a).strip() for a in (req.target_agents or []) if str(a).strip()] or ["*"]
    now = utc_now()

    if existing is None:
        row = MCPServerConfig(
            name=req.name,
            display_name=req.display_name.strip() or req.name,
            transport=req.transport,
            command=req.command.strip(),
            args_json=[str(a) for a in req.args],
            url=req.url.strip(),
            headers_enc=encrypt_secret_dict(req.headers),
            env_enc=encrypt_secret_dict(req.env),
            target_agents_json=targets,
            default_risk_level=req.default_risk_level,
            timeout_seconds=req.timeout_seconds,
            is_enabled=req.is_enabled,
            is_builtin=is_builtin,
            revision=1,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        await db.flush()
    else:
        existing.display_name = req.display_name.strip() or existing.display_name or req.name
        existing.transport = req.transport
        existing.command = req.command.strip()
        existing.args_json = [str(a) for a in req.args]
        existing.url = req.url.strip()
        if req.headers is not None:
            existing.headers_enc = encrypt_secret_dict(req.headers)
        if req.env is not None:
            existing.env_enc = encrypt_secret_dict(req.env)
        existing.target_agents_json = targets
        existing.default_risk_level = req.default_risk_level
        existing.timeout_seconds = req.timeout_seconds
        existing.is_enabled = req.is_enabled
        existing.revision = int(existing.revision or 0) + 1
        existing.updated_at = now
        row = existing
        await db.flush()

    spec = MCPServerSpec(
        name=row.name,
        display_name=row.display_name,
        transport=row.transport,
        command=row.command,
        args=list(row.args_json or []),
        url=row.url,
        headers=decrypt_secret_dict(row.headers_enc),
        env=decrypt_secret_dict(row.env_enc),
        target_agents=list(row.target_agents_json or ["*"]),
        default_risk_level=row.default_risk_level,  # type: ignore[arg-type]
        timeout_seconds=float(row.timeout_seconds),
        enabled=bool(row.is_enabled),
        is_builtin=bool(row.is_builtin),
        revision=int(row.revision),
    )

    mcp = request.app.state.mcp
    # Commit config row first so peer workers woken by Redis Pub/Sub read the committed row immediately
    await db.commit()

    if spec.enabled:
        handle = await mcp.register_server(spec, db=db, broadcast=True, force=True)
        await db.commit()
        discovered = [d.to_dict(include_openai_schema=True) for d in handle.tool_descriptors.values()]
    else:
        await mcp.unload_server(spec.name, revision=spec.revision, broadcast=True)
        discovered = []

    health = mcp.health_status()
    return {
        "server": _serialize_server_row(row, health.get(row.name)),
        "discovered_tools": discovered,
    }


@router.post("/servers/{server_name}/reload")
async def reload_mcp_server(
    server_name: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Hot-reload a registered MCP server from DB and broadcast reload to peer workers."""
    row = await db.scalar(select(MCPServerConfig).where(MCPServerConfig.name == server_name))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP server not found")
    row.revision = int(row.revision or 0) + 1
    row.updated_at = utc_now()
    await db.commit()

    mcp = request.app.state.mcp
    spec = spec_from_db_row(row)
    if spec.enabled:
        handle = await mcp.register_server(spec, db=db, broadcast=True, force=True)
        await db.commit()
        discovered = [d.to_dict() for d in handle.tool_descriptors.values()]
    else:
        await mcp.unload_server(server_name, revision=spec.revision, broadcast=True)
        discovered = []

    return {
        "server": _serialize_server_row(row, mcp.health_status().get(server_name)),
        "discovered_tools": discovered,
    }


@router.delete("/servers/{server_name}")
async def unload_mcp_server(
    server_name: str,
    request: Request,
    purge: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Hot-unload an MCP server locally and broadcast unload across all workers via Redis Pub/Sub."""
    row = await db.scalar(select(MCPServerConfig).where(MCPServerConfig.name == server_name))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP server not found")

    next_rev = int(row.revision or 0) + 1
    is_purged = bool(purge and not row.is_builtin)
    if is_purged:
        await db.execute(
            delete(MCPToolPolicyRecord).where(MCPToolPolicyRecord.server_name == server_name)
        )
        await db.delete(row)
    else:
        row.is_enabled = False
        row.revision = next_rev
        row.updated_at = utc_now()
    await db.commit()

    mcp = request.app.state.mcp
    await mcp.unload_server(server_name, revision=next_rev, broadcast=True)
    return {
        "unloaded": True,
        "purged": is_purged,
        "server_name": server_name,
        "revision": next_rev,
    }


@router.get("/tools")
async def list_mcp_tools(
    request: Request,
    server_name: str | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    include_openai_schema: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
):
    """List live discovered MCP tools, JSON Schemas, and effective Sentinel L0~L3 risk levels."""
    mcp = request.app.state.mcp
    descs = mcp.list_tool_descriptors(
        server_name=server_name,
        agent_id=agent_id,
        enabled_only=False,
    )
    return [d.to_dict(include_openai_schema=include_openai_schema) for d in descs]


@router.patch("/servers/{server_name}/tools/{tool_name}/policy")
async def grade_mcp_tool_policy(
    server_name: str,
    tool_name: str,
    req: MCPToolPolicyPatchRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manually grade a discovered MCP tool (L0~L3) and sync live across all workers."""
    row = await db.scalar(
        select(MCPToolPolicyRecord).where(
            MCPToolPolicyRecord.server_name == server_name,
            MCPToolPolicyRecord.tool_name == tool_name,
        )
    )
    mcp = request.app.state.mcp
    live_desc = mcp.get_tool_descriptor(server_name, tool_name)
    if row is None and live_desc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"MCP tool {server_name}/{tool_name} not found",
        )

    if row is None:
        assert live_desc is not None
        row = MCPToolPolicyRecord(
            server_name=server_name,
            tool_name=tool_name,
            risk_level=req.risk_level,
            is_manually_graded=True,
            is_enabled=req.is_enabled,
            description=live_desc.description,
            input_schema_json=live_desc.input_schema,
            updated_at=utc_now(),
        )
        db.add(row)
    else:
        row.risk_level = req.risk_level
        row.is_manually_graded = True
        row.is_enabled = req.is_enabled
        row.updated_at = utc_now()
    await db.commit()

    updated = await mcp.update_tool_policy(
        server_name,
        tool_name,
        risk_level=req.risk_level,
        is_manually_graded=True,
        enabled=req.is_enabled,
        broadcast=True,
    )
    return {
        "server_name": server_name,
        "tool_name": tool_name,
        "risk_level": req.risk_level,
        "is_manually_graded": True,
        "is_enabled": req.is_enabled,
        "openai_tool": mcp_tool_to_openai_schema(updated) if updated is not None else None,
    }


@router.post("/servers/{server_name}/tools/{tool_name}/invoke")
async def invoke_mcp_tool_guarded(
    server_name: str,
    tool_name: str,
    req: MCPToolInvokeRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Invoke a dynamic MCP tool strictly through SentinelGate (ungraded tools force L3 HITL)."""
    res = await execute_guarded_mcp_tool(
        mcp=request.app.state.mcp,
        db=db,
        user_id=current_user.id,
        agent_id=req.agent_id,
        thread_id=req.thread_id,
        trace_id=None,
        server_name=server_name,
        tool_name=tool_name,
        arguments=req.arguments,
    )
    await db.commit()
    return res.to_dict()
