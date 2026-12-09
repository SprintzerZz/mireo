from __future__ import annotations

from fastapi import APIRouter, Request

from app.db.session import get_engine

router = APIRouter(tags=["health"])


@router.get("/health")
async def health(request: Request):
    settings = request.app.state.settings
    mcp = request.app.state.mcp
    registry = request.app.state.registry
    cluster = getattr(request.app.state, "cluster", None)
    rate_limiter = getattr(request.app.state, "rate_limiter", None)
    engine = get_engine()
    return {
        "status": "ok",
        "env": settings.app_env,
        "llm_enabled": settings.llm_enabled,
        "llm": {
            "provider": settings.llm_provider,
            "is_local": settings.is_local_llm,
            "model": (
                settings.local_llm_model if settings.is_local_llm else settings.llm_primary_model
            ),
            "air_gap_loopback_only": not settings.local_llm_allow_non_loopback,
        },
        "scaling": {
            "node_id": cluster.node_id if cluster is not None else "local",
            "database_dialect": engine.dialect.name,
            "checkpointer_backend": getattr(request.app.state, "checkpointer_backend", "memory"),
            "redis_cluster_active": bool(cluster.is_distributed) if cluster is not None else False,
            "ws_pubsub_channel": cluster.channel if cluster is not None else "",
            "mcp_pubsub_channel": getattr(cluster, "mcp_channel", "") if cluster is not None else "",
            "rate_limit": {
                "enabled": bool(rate_limiter.enabled) if rate_limiter is not None else False,
                "backend": rate_limiter.backend_name if rate_limiter is not None else "disabled",
                "chat_capacity": settings.rate_limit_chat_capacity,
                "chat_refill_per_sec": settings.rate_limit_chat_refill_per_sec,
            },
        },
        "memory": {
            "hybrid_retrieval": True,
            "embedding_enabled": request.app.state.embedder.enabled,
            "history_window": settings.memory_history_limit,
            "compact_threshold": settings.memory_compact_threshold,
        },
        "mcp": mcp.health_status(),
        "mcp_private_pool": (
            mcp.private_pool_summary() if hasattr(mcp, "private_pool_summary") else {}
        ),
        "sub_agents": [
            {
                "agent_id": m.agent_id,
                "display_name": m.display_name,
                "phase_status": m.phase_status,
                "required_connectors": m.required_connectors,
                "dynamic_mcp_tools": [t.name for t in m.tools if t.source == "mcp"],
            }
            for m in registry.list_all()
        ],
    }
