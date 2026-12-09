from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.mcp_manager import (
    GLOBAL_MCP_OWNER_ID,
    MCPServerSpec,
    decrypt_secret_dict,
    encrypt_secret_dict,
    spec_from_db_row,
    validate_mcp_remote_url,
)
from app.connectors.mcp_tools import (
    execute_guarded_mcp_tool,
    mcp_tool_to_openai_schema,
)
from app.db.models import MCPServerConfig, MCPToolPolicyRecord, User, utc_now
from app.db.session import get_db
from app.security.auth import get_current_user, is_admin_user
from app.security.sentinel import RiskLevel

router = APIRouter(prefix="/api/v1/mcp", tags=["mcp-hotplug"])

_SERVER_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


class MCPServerUpsertRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    display_name: str = Field(default="", max_length=128)
    scope: Literal["private", "global"] = "private"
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
    scope: Literal["private", "global"] | None = None


def _serialize_server_row(
    row: MCPServerConfig, runtime_status: dict[str, Any] | None
) -> dict[str, Any]:
    rt = runtime_status or {}
    owner_uid = int(getattr(row, "owner_user_id", GLOBAL_MCP_OWNER_ID) or GLOBAL_MCP_OWNER_ID)
    return {
        "id": str(row.id),
        "owner_user_id": str(owner_uid),
        "scope": "global" if owner_uid == GLOBAL_MCP_OWNER_ID else "private",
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
        "lazy_ready": bool(rt.get("lazy_ready", False)),
        "tools": list(rt.get("tools") or []),
        "tool_count": int(rt.get("tool_count", 0)),
        "ungraded_l3_count": int(rt.get("ungraded_l3_count", 0)),
        "error": rt.get("error"),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def _resolve_server_for_mutation(
    db: AsyncSession,
    *,
    server_name: str,
    current_user: User,
    settings: Any,
    scope: Literal["private", "global"] | None = None,
) -> MCPServerConfig:
    """Resolve target MCP server row enforcing strict private vs admin-global ownership."""
    is_admin = is_admin_user(current_user, settings)

    if scope == "global":
        if not is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="仅平台管理员可管理全局 MCP 服务，普通用户请操作本人私有 MCP",
            )
        row = await db.scalar(
            select(MCPServerConfig).where(
                MCPServerConfig.owner_user_id == GLOBAL_MCP_OWNER_ID,
                MCPServerConfig.name == server_name,
            )
        )
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Global MCP server not found")
        return row

    if scope == "private":
        row = await db.scalar(
            select(MCPServerConfig).where(
                MCPServerConfig.owner_user_id == current_user.id,
                MCPServerConfig.name == server_name,
            )
        )
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Private MCP server not found")
        return row

    # Default auto-resolution: user's own private server first; fall back to global only for admins
    priv = await db.scalar(
        select(MCPServerConfig).where(
            MCPServerConfig.owner_user_id == current_user.id,
            MCPServerConfig.name == server_name,
        )
    )
    if priv is not None:
        return priv

    glob = await db.scalar(
        select(MCPServerConfig).where(
            MCPServerConfig.owner_user_id == GLOBAL_MCP_OWNER_ID,
            MCPServerConfig.name == server_name,
        )
    )
    if glob is not None:
        if not is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="无权修改平台公共 MCP 服务，请仅管理本人私有 MCP",
            )
        return glob

    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP server not found")


@router.get("/servers")
async def list_mcp_servers(
    request: Request,
    scope: Literal["all", "private", "global"] = Query(default="all"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List platform-global MCP servers and ONLY the authenticated user's private MCP servers."""
    if scope == "private":
        allowed_owners = [current_user.id]
    elif scope == "global":
        allowed_owners = [GLOBAL_MCP_OWNER_ID]
    else:
        allowed_owners = [GLOBAL_MCP_OWNER_ID, current_user.id]

    rows = list(
        (
            await db.scalars(
                select(MCPServerConfig)
                .where(MCPServerConfig.owner_user_id.in_(allowed_owners))
                .order_by(
                    MCPServerConfig.owner_user_id.asc(),
                    MCPServerConfig.is_builtin.desc(),
                    MCPServerConfig.name.asc(),
                )
            )
        ).all()
    )
    mcp = request.app.state.mcp
    return [
        _serialize_server_row(
            r, mcp.get_handle_status(r.name, owner_user_id=int(r.owner_user_id or 0))
        )
        for r in rows
    ]


@router.post("/servers", status_code=status.HTTP_201_CREATED)
async def register_mcp_server(
    req: MCPServerUpsertRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Register/update a tenant-private MCP (default) or admin-global MCP (`scope='global'`)."""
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
    is_admin = is_admin_user(current_user, settings)

    if req.scope == "global":
        if not is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="仅平台管理员可注册全局 MCP 服务，普通用户请使用 scope=private 管理私有 MCP",
            )
        owner_user_id = GLOBAL_MCP_OWNER_ID
    else:
        owner_user_id = current_user.id

    existing = await db.scalar(
        select(MCPServerConfig).where(
            MCPServerConfig.owner_user_id == owner_user_id,
            MCPServerConfig.name == req.name,
        )
    )
    is_builtin = (
        (bool(existing.is_builtin) if existing is not None else req.name in ("12306", "weather"))
        if owner_user_id == GLOBAL_MCP_OWNER_ID
        else False
    )

    if req.transport == "stdio":
        if owner_user_id != GLOBAL_MCP_OWNER_ID:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="用户私有 MCP 仅支持远程 streamable_http / sse，禁止注册本地 stdio 命令",
            )
        if not is_builtin and not settings.mcp_allow_dynamic_stdio:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Dynamic stdio MCP registration is disabled by server policy",
            )
    elif owner_user_id != GLOBAL_MCP_OWNER_ID:
        try:
            validate_mcp_remote_url(
                req.url,
                allow_private_network=not settings.mcp_ssrf_protection_enabled,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        except PermissionError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            ) from exc

    # Per-user private MCP quota enforcement (applies only on creating new private servers)
    if owner_user_id != GLOBAL_MCP_OWNER_ID and existing is None:
        max_private = max(1, int(settings.mcp_max_private_servers_per_user))
        cur_count = await db.scalar(
            select(func.count(MCPServerConfig.id)).where(
                MCPServerConfig.owner_user_id == owner_user_id
            )
        )
        if int(cur_count or 0) >= max_private:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"已达到单用户私有 MCP 数量上限（最多 {max_private} 个），请先删除不需要的服务",
            )

    targets = [str(a).strip() for a in (req.target_agents or []) if str(a).strip()] or ["*"]
    now = utc_now()

    if existing is None:
        row = MCPServerConfig(
            owner_user_id=owner_user_id,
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
        owner_user_id=owner_user_id,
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
    await db.commit()

    if spec.enabled:
        handle = await mcp.register_server(spec, db=db, broadcast=False, force=True)
        # Commit discovered tool policies BEFORE broadcasting so peer workers hydrate full schemas
        await db.commit()
        await mcp.broadcast_config_event(
            action="upsert",
            server_name=spec.name,
            owner_user_id=owner_user_id,
            revision=handle.revision,
        )
        discovered = [
            d.to_dict(include_openai_schema=True) for d in handle.tool_descriptors.values()
        ]
    else:
        await mcp.unload_server(
            spec.name,
            owner_user_id=owner_user_id,
            revision=spec.revision,
            broadcast=True,
        )
        discovered = []

    return {
        "server": _serialize_server_row(
            row, mcp.get_handle_status(row.name, owner_user_id=owner_user_id)
        ),
        "discovered_tools": discovered,
    }


@router.post("/servers/{server_name}/reload")
async def reload_mcp_server(
    server_name: str,
    request: Request,
    scope: Literal["private", "global"] | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Hot-reload a private or admin-global MCP server from DB and broadcast to peer workers."""
    row = await _resolve_server_for_mutation(
        db,
        server_name=server_name,
        current_user=current_user,
        settings=request.app.state.settings,
        scope=scope,
    )
    owner_uid = int(row.owner_user_id or GLOBAL_MCP_OWNER_ID)
    row.revision = int(row.revision or 0) + 1
    row.updated_at = utc_now()
    await db.commit()

    mcp = request.app.state.mcp
    spec = spec_from_db_row(row)
    if spec.enabled:
        handle = await mcp.register_server(spec, db=db, broadcast=False, force=True)
        await db.commit()
        await mcp.broadcast_config_event(
            action="upsert",
            server_name=spec.name,
            owner_user_id=owner_uid,
            revision=handle.revision,
        )
        discovered = [d.to_dict() for d in handle.tool_descriptors.values()]
    else:
        await mcp.unload_server(
            server_name,
            owner_user_id=owner_uid,
            revision=spec.revision,
            broadcast=True,
        )
        discovered = []

    return {
        "server": _serialize_server_row(
            row, mcp.get_handle_status(server_name, owner_user_id=owner_uid)
        ),
        "discovered_tools": discovered,
    }


@router.delete("/servers/{server_name}")
async def unload_mcp_server(
    server_name: str,
    request: Request,
    purge: bool = Query(default=False),
    scope: Literal["private", "global"] | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Hot-unload a private or admin-global MCP server and broadcast unload across all workers."""
    row = await _resolve_server_for_mutation(
        db,
        server_name=server_name,
        current_user=current_user,
        settings=request.app.state.settings,
        scope=scope,
    )
    owner_uid = int(row.owner_user_id or GLOBAL_MCP_OWNER_ID)
    next_rev = int(row.revision or 0) + 1
    is_purged = bool(purge and not row.is_builtin)
    if is_purged:
        await db.execute(
            delete(MCPToolPolicyRecord).where(
                MCPToolPolicyRecord.owner_user_id == owner_uid,
                MCPToolPolicyRecord.server_name == server_name,
            )
        )
        await db.delete(row)
    else:
        row.is_enabled = False
        row.revision = next_rev
        row.updated_at = utc_now()
    await db.commit()

    mcp = request.app.state.mcp
    await mcp.unload_server(
        server_name,
        owner_user_id=owner_uid,
        revision=next_rev,
        broadcast=True,
    )
    return {
        "unloaded": True,
        "purged": is_purged,
        "owner_user_id": str(owner_uid),
        "scope": "global" if owner_uid == GLOBAL_MCP_OWNER_ID else "private",
        "server_name": server_name,
        "revision": next_rev,
    }


@router.get("/tools")
async def list_mcp_tools(
    request: Request,
    server_name: str | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    scope: Literal["all", "private", "global"] = Query(default="all"),
    include_openai_schema: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
):
    """List live discovered MCP tools visible to current user (global + own private only)."""
    mcp = request.app.state.mcp
    if scope == "private":
        descs = mcp.list_tool_descriptors(
            server_name=server_name,
            agent_id=agent_id,
            enabled_only=False,
            owner_user_id=current_user.id,
        )
    elif scope == "global":
        descs = mcp.list_tool_descriptors(
            server_name=server_name,
            agent_id=agent_id,
            enabled_only=False,
            owner_user_id=GLOBAL_MCP_OWNER_ID,
        )
    else:
        descs = mcp.list_tool_descriptors(
            server_name=server_name,
            agent_id=agent_id,
            enabled_only=False,
            user_id=current_user.id,
            include_global=True,
        )
    return [d.to_dict(include_openai_schema=include_openai_schema) for d in descs]


@router.patch("/servers/{server_name}/tools/{tool_name}/policy")
async def grade_mcp_tool_policy(
    server_name: str,
    tool_name: str,
    req: MCPToolPolicyPatchRequest,
    request: Request,
    scope: Literal["private", "global"] | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manually grade a tool (L0~L3) on user's own private MCP or (admin-only) global MCP."""
    srv_row = await _resolve_server_for_mutation(
        db,
        server_name=server_name,
        current_user=current_user,
        settings=request.app.state.settings,
        scope=scope,
    )
    owner_uid = int(srv_row.owner_user_id or GLOBAL_MCP_OWNER_ID)

    row = await db.scalar(
        select(MCPToolPolicyRecord).where(
            MCPToolPolicyRecord.owner_user_id == owner_uid,
            MCPToolPolicyRecord.server_name == server_name,
            MCPToolPolicyRecord.tool_name == tool_name,
        )
    )
    mcp = request.app.state.mcp
    live_desc = mcp.get_tool_descriptor(server_name, tool_name, owner_user_id=owner_uid)
    if row is None and live_desc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"MCP tool {server_name}/{tool_name} not found",
        )

    if row is None:
        assert live_desc is not None
        row = MCPToolPolicyRecord(
            owner_user_id=owner_uid,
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
        owner_user_id=owner_uid,
        is_manually_graded=True,
        enabled=req.is_enabled,
        broadcast=True,
    )
    return {
        "owner_user_id": str(owner_uid),
        "scope": "global" if owner_uid == GLOBAL_MCP_OWNER_ID else "private",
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
    """Invoke a dynamic MCP tool strictly within caller's tenant boundary via SentinelGate."""
    owner_uid: int | None = None
    if req.scope == "private":
        owner_uid = current_user.id
    elif req.scope == "global":
        owner_uid = GLOBAL_MCP_OWNER_ID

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
        owner_user_id=owner_uid,
    )
    await db.commit()
    return res.to_dict()
