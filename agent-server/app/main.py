from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    agents,
    approvals,
    auth,
    chat,
    connectors,
    device_hand,
    health,
    local_llm,
    reminders,
    trips,
    wiki,
)
from app.api import mcp as mcp_api
from app.config import Settings, get_settings
from app.connectors.boxim_client import BoxIMClient
from app.connectors.mcp_manager import MCPClientManager, SessionConnector
from app.db.session import configure_database, dispose_db, get_session_factory, init_db
from app.graph.checkpointer import build_checkpointer
from app.graph.registry import build_default_registry
from app.graph.supervisor import compile_supervisor_graph
from app.infra.redis_cluster import RedisClusterCoordinator
from app.memory.embeddings import EmbeddingService
from app.proactive.device_hand import DeviceHandHub
from app.proactive.scheduler import ProactiveSchedulerService
from app.security.auth import decode_access_token
from app.security.rate_limit import UserTokenBucketLimiter

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(
    settings_override: Settings | None = None,
    *,
    redis_client_override=None,
    mcp_session_connector: SessionConnector | None = None,
) -> FastAPI:
    settings = settings_override or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_database(settings)
        await init_db()

        cluster = RedisClusterCoordinator(settings)
        await cluster.startup(redis_client_override=redis_client_override)

        registry = build_default_registry()
        session_factory = get_session_factory()
        mcp = MCPClientManager(
            settings,
            cluster=cluster,
            registry=registry,
            session_factory=session_factory,
            session_connector=mcp_session_connector,
        )
        await mcp.startup(session_factory=session_factory)

        boxim = BoxIMClient(settings)
        embedder = EmbeddingService(settings)
        hub = DeviceHandHub(cluster=cluster)
        if cluster.is_distributed:
            await cluster.start_subscriber(hub.handle_cluster_message)
            await cluster.subscribe_channel(cluster.mcp_channel, mcp.handle_cluster_event)

        checkpointer, checkpointer_backend = build_checkpointer(
            settings, redis_client=cluster.client
        )
        rate_limiter = UserTokenBucketLimiter(
            enabled=settings.rate_limit_enabled,
            capacity=settings.rate_limit_chat_capacity,
            refill_per_sec=settings.rate_limit_chat_refill_per_sec,
            redis_client=cluster.client,
        )
        scheduler = ProactiveSchedulerService(
            hub=hub,
            interval_seconds=settings.scheduler_interval_seconds,
            settings=settings,
            embedder=embedder,
            mcp=mcp,
            cluster=cluster,
        )
        if settings.scheduler_enabled:
            scheduler.start()

        app.state.settings = settings
        app.state.cluster = cluster
        app.state.mcp = mcp
        app.state.boxim = boxim
        app.state.embedder = embedder
        app.state.registry = registry
        app.state.checkpointer = checkpointer
        app.state.checkpointer_backend = checkpointer_backend
        app.state.rate_limiter = rate_limiter
        app.state.graph = compile_supervisor_graph(checkpointer=checkpointer)
        app.state.hub = hub
        app.state.scheduler = scheduler

        try:
            yield
        finally:
            scheduler.shutdown()
            await cluster.shutdown()
            await embedder.aclose()
            await boxim.aclose()
            await mcp.shutdown()
            await dispose_db()

    app = FastAPI(
        title="Personal Agent Server",
        version="0.4.0",
        description="Multi-agent Personal Agent backend (FastAPI + LangGraph + MCP + Android Hand)",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(chat.router)
    app.include_router(trips.router)
    app.include_router(reminders.router)
    app.include_router(wiki.router)
    app.include_router(approvals.router)
    app.include_router(device_hand.router)
    app.include_router(connectors.router)
    app.include_router(agents.router)
    app.include_router(mcp_api.router)
    app.include_router(local_llm.router)

    @app.websocket("/ws/notifications")
    async def ws_notifications(
        websocket: WebSocket,
        token: str,
        device_id: str = "mobile_default",
        platform: str = "android",
        capabilities: str = "",
    ):
        """Bidirectional WebSocket: proactive pushes (server->phone) + Android Hand RPC (server<->phone)."""
        try:
            user_id = decode_access_token(token)
        except Exception:
            await websocket.close(code=4401)
            return

        cap_list = [c.strip() for c in capabilities.split(",") if c.strip()]
        hub: DeviceHandHub = app.state.hub
        await hub.connect_device(
            user_id=user_id,
            ws=websocket,
            device_id=device_id,
            platform=platform,
            capabilities=cap_list,
        )
        try:
            while True:
                raw = await websocket.receive_text()
                if raw == "ping":
                    await websocket.send_text("pong")
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                mtype = msg.get("type")
                if mtype == "capabilities":
                    hub.update_device_capabilities(
                        user_id,
                        websocket,
                        capabilities=list(msg.get("capabilities") or []),
                        platform=msg.get("platform"),
                    )
                elif mtype == "device_command_result" and msg.get("cmd_id"):
                    await hub.resolve_command_result_distributed(str(msg["cmd_id"]), msg)
        except WebSocketDisconnect:
            hub.disconnect(user_id, websocket)

    return app


app = create_app()
