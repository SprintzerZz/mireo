from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.manager import (
    AGENT_TEMPLATES,
    CAPABILITY_CATALOG,
    create_custom_agent,
    get_user_agent_by_key,
    list_user_agents,
    normalize_capabilities,
    normalize_schedule,
    run_agent_daily_brief,
    serialize_agent,
)
from app.db.models import User, utc_now
from app.db.session import get_db
from app.security.auth import get_current_user

router = APIRouter(prefix="/api/v1/agents", tags=["agents"])


class AgentCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    role_title: str = Field(default="", max_length=160)
    avatar_icon: str = Field(default="auto_awesome", max_length=32)
    accent_color: str = Field(default="#2563EB", max_length=16)
    engine_type: str = Field(default="general", max_length=24)
    system_prompt: str = Field(default="", max_length=4000)
    capabilities: list[str] | None = None
    quick_prompts: list[str] | None = None
    proactive_schedule: dict[str, Any] | None = None


class AgentPatchRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    role_title: str | None = Field(default=None, max_length=160)
    avatar_icon: str | None = Field(default=None, max_length=32)
    accent_color: str | None = Field(default=None, max_length=16)
    engine_type: str | None = Field(default=None, max_length=24)
    system_prompt: str | None = Field(default=None, max_length=4000)
    capabilities: list[str] | None = None
    quick_prompts: list[str] | None = None
    proactive_schedule: dict[str, Any] | None = None
    is_enabled: bool | None = None


@router.get("/catalog")
async def get_agent_catalog(
    request: Request,
    current_user: User = Depends(get_current_user),
):
    """Return selectable capabilities (including live dynamic MCP servers) and Agent templates."""
    mcp = getattr(request.app.state, "mcp", None)
    dynamic_caps = []
    if mcp is not None and hasattr(mcp, "list_connected_dynamic_servers"):
        for srv in mcp.list_connected_dynamic_servers():
            dynamic_caps.append(
                {
                    "id": f"mcp:{srv['name']}",
                    "label": f"MCP · {srv['display_name']}",
                    "description": f"动态热加载 MCP 服务（{srv['tool_count']} 个工具：{', '.join(srv['tools'][:4])}）",
                    "category": "mcp",
                }
            )
    return {
        "capabilities": CAPABILITY_CATALOG + dynamic_caps,
        "templates": AGENT_TEMPLATES,
    }


@router.get("")
async def list_agents(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    agents = await list_user_agents(db, current_user.id)
    await db.commit()
    return [serialize_agent(a) for a in agents]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_agent(
    payload: AgentCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    agent = await create_custom_agent(
        db,
        user_id=current_user.id,
        name=payload.name,
        role_title=payload.role_title,
        avatar_icon=payload.avatar_icon,
        accent_color=payload.accent_color,
        engine_type=payload.engine_type,
        system_prompt=payload.system_prompt,
        capabilities=payload.capabilities,
        quick_prompts=payload.quick_prompts,
        proactive_schedule=payload.proactive_schedule,
    )
    await db.commit()
    return serialize_agent(agent)


@router.patch("/{agent_key}")
async def update_agent(
    agent_key: str,
    payload: AgentPatchRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    agent = await get_user_agent_by_key(db, current_user.id, agent_key)
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    if payload.name is not None:
        agent.name = payload.name.strip()
    if payload.role_title is not None:
        agent.role_title = payload.role_title.strip()
    if payload.avatar_icon is not None:
        agent.avatar_icon = payload.avatar_icon.strip()
    if payload.accent_color is not None:
        agent.accent_color = payload.accent_color.strip()
    if payload.engine_type is not None and payload.engine_type in {
        "legal",
        "secretary",
        "device_hand",
        "general",
    }:
        agent.engine_type = payload.engine_type
    if payload.system_prompt is not None:
        agent.system_prompt = payload.system_prompt.strip()
    if payload.capabilities is not None:
        agent.capabilities_json = normalize_capabilities(payload.capabilities, agent.engine_type)
    if payload.quick_prompts is not None:
        agent.quick_prompts_json = [
            str(p).strip() for p in payload.quick_prompts if str(p).strip()
        ][:5]
    if payload.proactive_schedule is not None:
        merged = dict(agent.proactive_schedule_json or {})
        merged.update(payload.proactive_schedule)
        agent.proactive_schedule_json = normalize_schedule(merged)
    if payload.is_enabled is not None:
        agent.is_enabled = payload.is_enabled

    agent.updated_at = utc_now()
    await db.commit()
    return serialize_agent(agent)


@router.delete("/{agent_key}")
async def delete_agent(
    agent_key: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    agent = await get_user_agent_by_key(db, current_user.id, agent_key)
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    await db.delete(agent)
    await db.commit()
    return {"status": "deleted", "agent_key": agent_key}


@router.post("/{agent_key}/run-brief")
async def trigger_agent_brief(
    agent_key: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manually trigger an Agent's daily brief (e.g. today's weather + 12306 trip analysis)."""
    agent = await get_user_agent_by_key(db, current_user.id, agent_key)
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    result = await run_agent_daily_brief(
        db,
        user_id=current_user.id,
        agent=agent,
        mcp=request.app.state.mcp,
        hub=request.app.state.hub,
        force=True,
    )
    await db.commit()
    return result
