from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(request: Request):
    settings = request.app.state.settings
    mcp = request.app.state.mcp
    registry = request.app.state.registry
    return {
        "status": "ok",
        "env": settings.app_env,
        "llm_enabled": settings.llm_enabled,
        "memory": {
            "hybrid_retrieval": True,
            "embedding_enabled": request.app.state.embedder.enabled,
            "history_window": settings.memory_history_limit,
            "compact_threshold": settings.memory_compact_threshold,
        },
        "mcp": mcp.health_status(),
        "sub_agents": [
            {
                "agent_id": m.agent_id,
                "display_name": m.display_name,
                "phase_status": m.phase_status,
                "required_connectors": m.required_connectors,
            }
            for m in registry.list_all()
        ],
    }
