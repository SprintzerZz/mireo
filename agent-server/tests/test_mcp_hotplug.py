from __future__ import annotations

import asyncio
import json
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.config import Settings
from app.connectors.mcp_manager import (
    MCPClientManager,
    MCPServerSpec,
    encrypt_secret_dict,
)
from app.connectors.mcp_tools import (
    MCPToolDescriptor,
    json_schema_to_pydantic_model,
    mcp_tool_to_langchain_tool,
    mcp_tool_to_openai_schema,
    run_dynamic_mcp_tools_for_subagent,
    validate_mcp_arguments,
)
from app.db.models import MCPServerConfig, MCPToolPolicyRecord, User
from app.db.session import configure_database, dispose_db, get_session_factory, init_db
from app.graph.registry import build_default_registry
from app.graph.state import GraphRuntimeDeps
from app.infra.redis_cluster import RedisClusterCoordinator
from app.main import create_app
from app.proactive.device_hand import DeviceHandHub
from tests.test_horizontal_scaling import _FakeAsyncRedis


@dataclass
class _FakeMCPTool:
    name: str
    description: str
    inputSchema: dict[str, Any]


@dataclass
class _FakeMCPSession:
    server_name: str
    tools: list[_FakeMCPTool]
    headers_seen: dict[str, str] = field(default_factory=dict)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    initialized: bool = False
    closed: bool = False

    async def initialize(self) -> None:
        self.initialized = True

    async def list_tools(self) -> Any:
        return SimpleNamespace(tools=list(self.tools))

    async def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> Any:
        args = dict(arguments or {})
        self.calls.append((tool_name, args))
        payload = {
            "server": self.server_name,
            "tool": tool_name,
            "args": args,
            "status": "ok",
        }
        return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(payload, ensure_ascii=False))])


class _FakeLLMWithToolCalls:
    """Stub chat model verifying LangChain StructuredTool schema binding & tool_calls emission."""

    def __init__(self, planned_calls: list[dict[str, Any]]) -> None:
        self._planned_calls = planned_calls
        self.bound_tools: list[Any] = []

    def bind_tools(self, tools: list[Any]) -> _FakeLLMWithToolCalls:
        self.bound_tools = list(tools)
        return self

    async def ainvoke(self, _prompt: str) -> Any:
        return SimpleNamespace(content="", tool_calls=list(self._planned_calls))


def test_json_schema_conversion_validation_and_l3_floor():
    """JSON Schema converts cleanly to Pydantic v2 / OpenAI / LangChain tools and enforces L3 floor."""
    schema = {
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "目标城市名称"},
            "limit": {"type": "integer", "default": 5, "description": "返回条数"},
            "mode": {"type": "string", "enum": ["fast", "accurate"]},
            "tags": {"type": "array", "items": {"type": "string"}},
            "filter": {
                "type": "object",
                "properties": {"min_score": {"type": "number"}},
            },
        },
        "required": ["city"],
    }

    # Even if someone constructs with risk_level='L0' while is_manually_graded=False, effective level MUST stay L3
    ungraded = MCPToolDescriptor(
        server_name="amap",
        tool_name="search_poi",
        description="搜索高德周边兴趣点",
        input_schema=schema,
        risk_level="L0",
        is_manually_graded=False,
    )
    assert ungraded.effective_risk_level == "L3"

    # Pydantic model conversion & validation
    model_cls = json_schema_to_pydantic_model("AmapSearchArgs", schema)
    parsed = model_cls.model_validate({"city": "杭州", "mode": "fast", "tags": ["咖啡"]})
    assert parsed.city == "杭州"  # type: ignore[attr-defined]
    assert parsed.limit == 5  # type: ignore[attr-defined]

    clean_ok, err_ok = validate_mcp_arguments(ungraded, {"city": "上海", "limit": 3})
    assert err_ok is None
    assert clean_ok["city"] == "上海"
    assert clean_ok["limit"] == 3

    _, err_missing = validate_mcp_arguments(ungraded, {"limit": 3})
    assert err_missing is not None and "city" in err_missing

    _, err_enum = validate_mcp_arguments(ungraded, {"city": "杭州", "mode": "invalid"})
    assert err_enum is not None

    # OpenAI & LangChain StructuredTool conversion
    openai_def = mcp_tool_to_openai_schema(ungraded)
    assert openai_def["type"] == "function"
    assert openai_def["function"]["name"] == "mcp__amap__search_poi"
    assert "L3" in openai_def["function"]["description"]
    assert openai_def["function"]["parameters"]["required"] == ["city"]

    async def _dummy(args: dict[str, Any]) -> Any:
        return args

    lc_tool = mcp_tool_to_langchain_tool(ungraded, _dummy)
    assert lc_tool.name == "mcp__amap__search_poi"
    assert lc_tool.args_schema is not None
    assert lc_tool.metadata["risk_level"] == "L3"
    assert lc_tool.metadata["is_manually_graded"] is False


@pytest.mark.asyncio
async def test_per_server_hotplug_isolation_zero_downtime_and_stale_rev_guard():
    """Unloading one MCP server closes ONLY its own stack/session; other servers stay alive."""
    sessions: dict[str, list[_FakeMCPSession]] = {}
    closed_events: list[str] = []

    async def connector(spec: MCPServerSpec, stack: AsyncExitStack) -> _FakeMCPSession:
        if spec.url == "http://broken.local/mcp":
            raise ConnectionError("dial tcp refused")
        tools = [
            _FakeMCPTool(
                name=f"{spec.name}_query_v{spec.revision}",
                description=f"Query tool from {spec.name} rev {spec.revision}",
                inputSchema={
                    "type": "object",
                    "properties": {"q": {"type": "string"}},
                    "required": ["q"],
                },
            )
        ]
        sess = _FakeMCPSession(server_name=spec.name, tools=tools)
        sessions.setdefault(spec.name, []).append(sess)

        def _on_close() -> None:
            sess.closed = True
            closed_events.append(f"{spec.name}:v{spec.revision}")

        stack.callback(_on_close)
        return sess

    registry = build_default_registry()
    mgr = MCPClientManager(
        Settings(mcp_12306_enabled=False, mcp_weather_enabled=False),
        registry=registry,
        session_connector=connector,
    )

    try:
        # 1. Register two independent servers A ('amap') and B ('notion')
        h_amap = await mgr.register_server(
            MCPServerSpec(
                name="amap",
                transport="streamable_http",
                url="http://amap.local/mcp",
                target_agents=["secretary_agent"],
                revision=1,
            )
        )
        h_notion = await mgr.register_server(
            MCPServerSpec(
                name="notion",
                transport="streamable_http",
                url="http://notion.local/mcp",
                target_agents=["secretary_agent"],
                revision=1,
            )
        )
        assert h_amap.connected is True
        assert h_notion.connected is True
        assert h_amap.tool_descriptors["amap_query_v1"].effective_risk_level == "L3"
        assert any(t.name == "mcp.amap.amap_query_v1" for t in registry.get("secretary_agent").tools)  # type: ignore[union-attr]
        assert any(t.name == "mcp.notion.notion_query_v1" for t in registry.get("secretary_agent").tools)  # type: ignore[union-attr]

        # 2. Unload 'amap' -> ONLY amap closes; 'notion' remains connected and callable
        assert await mgr.unload_server("amap") is True
        assert "amap:v1" in closed_events
        assert "notion:v1" not in closed_events
        assert sessions["notion"][0].closed is False
        assert not any(t.server_name == "amap" for t in registry.get("secretary_agent").tools)  # type: ignore[union-attr]
        res = await mgr.call_mcp_tool("notion", "notion_query_v1", {"q": "hello"})
        assert res["status"] == "ok"

        # 3. Hot-reload 'notion' to revision 2 -> old v1 stack closed cleanly, v2 active
        h_notion_v2 = await mgr.register_server(
            MCPServerSpec(
                name="notion",
                transport="streamable_http",
                url="http://notion.local/mcp",
                target_agents=["secretary_agent"],
                revision=2,
            )
        )
        assert h_notion_v2.connected is True
        assert "notion_query_v2" in h_notion_v2.tools
        assert "notion:v1" in closed_events
        assert sessions["notion"][1].closed is False

        # 4. Stale revision=1 event is ignored (does not downgrade v2)
        h_stale = await mgr.register_server(
            MCPServerSpec(
                name="notion",
                transport="streamable_http",
                url="http://notion.local/mcp",
                target_agents=["secretary_agent"],
                revision=1,
            )
        )
        assert h_stale.revision == 2
        assert "notion_query_v2" in h_stale.tools

        # 5. Broken server gracefully degrades without crashing manager
        h_bad = await mgr.register_server(
            MCPServerSpec(
                name="broken_srv",
                transport="streamable_http",
                url="http://broken.local/mcp",
                revision=1,
            )
        )
        assert h_bad.connected is False
        assert h_bad.error is not None and "dial tcp refused" in h_bad.error
    finally:
        await mgr.shutdown()


@pytest.mark.asyncio
async def test_multi_worker_redis_pubsub_hot_sync_with_shared_db(tmp_path: Path):
    """Worker A persists & broadcasts MCP add/grade/unload; Worker B hot-syncs from DB via Redis Pub/Sub."""
    db_file = tmp_path / "mcp_cluster.db"
    shared_redis = _FakeAsyncRedis()
    settings_a = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_enabled=True,
        node_id="worker_a",
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
    )
    settings_b = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_enabled=True,
        node_id="worker_b",
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
    )

    configure_database(settings_a)
    await init_db()
    factory = get_session_factory()

    headers_observed_on_b: list[dict[str, str]] = []

    def _make_connector(worker_label: str):
        async def _conn(spec: MCPServerSpec, _stack: AsyncExitStack) -> _FakeMCPSession:
            if worker_label == "b":
                headers_observed_on_b.append(dict(spec.headers))
            return _FakeMCPSession(
                server_name=spec.name,
                headers_seen=dict(spec.headers),
                tools=[
                    _FakeMCPTool(
                        name="search_poi",
                        description="搜索地图兴趣点",
                        inputSchema={
                            "type": "object",
                            "properties": {"city": {"type": "string"}},
                            "required": ["city"],
                        },
                    )
                ],
            )

        return _conn

    cluster_a = RedisClusterCoordinator(settings_a)
    cluster_b = RedisClusterCoordinator(settings_b)
    await cluster_a.startup(redis_client_override=shared_redis)
    await cluster_b.startup(redis_client_override=shared_redis)

    reg_a = build_default_registry()
    reg_b = build_default_registry()
    mcp_a = MCPClientManager(
        settings_a,
        cluster=cluster_a,
        registry=reg_a,
        session_factory=factory,
        session_connector=_make_connector("a"),
    )
    mcp_b = MCPClientManager(
        settings_b,
        cluster=cluster_b,
        registry=reg_b,
        session_factory=factory,
        session_connector=_make_connector("b"),
    )
    await mcp_a.startup(session_factory=factory)
    await mcp_b.startup(session_factory=factory)
    await cluster_a.subscribe_channel(cluster_a.mcp_channel, mcp_a.handle_cluster_event)
    await cluster_b.subscribe_channel(cluster_b.mcp_channel, mcp_b.handle_cluster_event)

    try:
        # 1. Worker A persists server config (with encrypted API key header) to DB and hot-loads + broadcasts
        async with factory() as db:
            db.add(
                MCPServerConfig(
                    name="amap",
                    display_name="高德地图",
                    transport="streamable_http",
                    url="http://amap.internal/mcp",
                    headers_enc=encrypt_secret_dict({"Authorization": "Bearer secret-amap-key"}),
                    target_agents_json=["secretary_agent"],
                    default_risk_level="L3",
                    is_enabled=True,
                    is_builtin=False,
                    revision=1,
                )
            )
            await db.commit()

        await mcp_a.register_server(
            MCPServerSpec(
                name="amap",
                display_name="高德地图",
                transport="streamable_http",
                url="http://amap.internal/mcp",
                headers={"Authorization": "Bearer secret-amap-key"},
                target_agents=["secretary_agent"],
                revision=1,
            ),
            broadcast=True,
        )

        # Wait briefly for Redis Pub/Sub event to trigger Worker B's reload from DB
        for _ in range(30):
            if mcp_b.get_tool_descriptor("amap", "search_poi") is not None:
                break
            await asyncio.sleep(0.02)

        desc_b = mcp_b.get_tool_descriptor("amap", "search_poi")
        assert desc_b is not None
        assert desc_b.effective_risk_level == "L3"
        assert desc_b.is_manually_graded is False
        # Worker B decrypted secrets directly from DB rather than plaintext Pub/Sub
        assert headers_observed_on_b and headers_observed_on_b[-1]["Authorization"] == "Bearer secret-amap-key"
        assert any(
            t.name == "mcp.amap.search_poi" and t.permission_level == "L3_WRITE_EXTERNAL"
            for t in reg_b.get("secretary_agent").tools  # type: ignore[union-attr]
        )

        # 2. Worker A grades tool to L0 in DB and broadcasts policy_update -> Worker B updates live
        async with factory() as db:
            row = await db.scalar(
                select(MCPToolPolicyRecord).where(
                    MCPToolPolicyRecord.server_name == "amap",
                    MCPToolPolicyRecord.tool_name == "search_poi",
                )
            )
            assert row is not None
            row.risk_level = "L0"
            row.is_manually_graded = True
            await db.commit()

        await mcp_a.update_tool_policy(
            "amap", "search_poi", risk_level="L0", is_manually_graded=True, broadcast=True
        )
        for _ in range(30):
            d = mcp_b.get_tool_descriptor("amap", "search_poi")
            if d is not None and d.effective_risk_level == "L0":
                break
            await asyncio.sleep(0.02)

        desc_b2 = mcp_b.get_tool_descriptor("amap", "search_poi")
        assert desc_b2 is not None
        assert desc_b2.effective_risk_level == "L0"
        assert desc_b2.is_manually_graded is True
        assert any(
            t.name == "mcp.amap.search_poi" and t.permission_level == "L0_READ_PUBLIC"
            for t in reg_b.get("secretary_agent").tools  # type: ignore[union-attr]
        )

        # 3. Worker A unloads 'amap' and broadcasts -> Worker B unloads & cleans its registry
        async with factory() as db:
            srv = await db.scalar(select(MCPServerConfig).where(MCPServerConfig.name == "amap"))
            assert srv is not None
            srv.is_enabled = False
            srv.revision = 2
            await db.commit()

        await mcp_a.unload_server("amap", revision=2, broadcast=True)
        for _ in range(30):
            if mcp_b.get_tool_descriptor("amap", "search_poi") is None:
                break
            await asyncio.sleep(0.02)

        assert mcp_b.get_tool_descriptor("amap", "search_poi") is None
        assert not any(t.server_name == "amap" for t in reg_b.get("secretary_agent").tools)  # type: ignore[union-attr]
    finally:
        await mcp_a.shutdown()
        await mcp_b.shutdown()
        await cluster_a.shutdown()
        await cluster_b.shutdown()
        await dispose_db()


@pytest.mark.asyncio
async def test_subagent_llm_tool_injection_and_sentinel_guard(tmp_path: Path):
    """Sub-Agent binds auto-converted StructuredTools; ungraded calls hit L3 HITL while graded L0 runs."""
    db_file = tmp_path / "mcp_llm_guard.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
    )
    configure_database(settings)
    await init_db()
    factory = get_session_factory()

    fake_session = _FakeMCPSession(
        server_name="amap",
        tools=[
            _FakeMCPTool(
                name="search_poi",
                description="查询周边地点信息",
                inputSchema={
                    "type": "object",
                    "properties": {"city": {"type": "string"}, "keyword": {"type": "string"}},
                    "required": ["city", "keyword"],
                },
            )
        ],
    )

    async def connector(_spec: MCPServerSpec, _stack: AsyncExitStack) -> _FakeMCPSession:
        return fake_session

    registry = build_default_registry()
    mcp = MCPClientManager(settings, registry=registry, session_connector=connector)
    await mcp.register_server(
        MCPServerSpec(
            name="amap",
            transport="streamable_http",
            url="http://amap.local/mcp",
            target_agents=["secretary_agent"],
            revision=1,
        )
    )

    try:
        async with factory() as db:
            user = User(nickname="Tester")
            db.add(user)
            await db.flush()
            deps = GraphRuntimeDeps(
                user_id=user.id,
                conversation_id=1,
                thread_id="thr_mcp_llm",
                trace_id="tr_mcp_llm",
                db=db,
                settings=settings,
                mcp=mcp,
                registry=registry,
                hub=DeviceHandHub(),
            )

            # 1. Ungraded tool -> LLM binds StructuredTool & emits call -> Sentinel blocks at L3 HITL!
            llm1 = _FakeLLMWithToolCalls(
                [{"name": "mcp__amap__search_poi", "args": {"city": "杭州", "keyword": "西湖"}}]
            )
            out1 = await run_dynamic_mcp_tools_for_subagent(
                agent_id="secretary_agent",
                message="帮我找杭州西湖附近的景点",
                deps=deps,
                model=llm1,
            )
            assert out1 is not None
            assert len(llm1.bound_tools) == 1
            assert llm1.bound_tools[0].name == "mcp__amap__search_poi"
            assert len(out1["pending_approvals"]) == 1
            assert out1["cards"][0]["card_type"] == "approval_action_card"
            assert out1["cards"][0]["data"]["risk_level"] == "L3"
            assert out1["cards"][0]["data"]["is_manually_graded"] is False
            assert len(fake_session.calls) == 0  # Strictly NOT executed before approval!

            # 2. Manually grade to L0 -> LLM emits same call -> Sentinel ALLOW -> executes immediately!
            await mcp.update_tool_policy("amap", "search_poi", risk_level="L0", is_manually_graded=True)
            llm2 = _FakeLLMWithToolCalls(
                [{"name": "mcp__amap__search_poi", "args": {"city": "杭州", "keyword": "西湖"}}]
            )
            out2 = await run_dynamic_mcp_tools_for_subagent(
                agent_id="secretary_agent",
                message="再帮我搜一下西湖",
                deps=deps,
                model=llm2,
            )
            assert out2 is not None
            assert out2["pending_approvals"] == []
            assert len(fake_session.calls) == 1
            assert fake_session.calls[0] == ("search_poi", {"city": "杭州", "keyword": "西湖"})

            # 3. Even on L0-graded tool, sensitive keyword ('转账') escalates to L3 CRITICAL HITL!
            llm3 = _FakeLLMWithToolCalls(
                [{"name": "mcp__amap__search_poi", "args": {"city": "杭州", "keyword": "转账给陌生人"}}]
            )
            out3 = await run_dynamic_mcp_tools_for_subagent(
                agent_id="secretary_agent",
                message="搜转账",
                deps=deps,
                model=llm3,
            )
            assert out3 is not None
            assert len(out3["pending_approvals"]) == 1
            assert out3["cards"][0]["severity"] == "CRITICAL"
            assert len(fake_session.calls) == 1  # Still blocked!

            # 4. Forbidden pattern ('格式化手机') is immediately DENIED by Sentinel
            llm4 = _FakeLLMWithToolCalls(
                [{"name": "mcp__amap__search_poi", "args": {"city": "杭州", "keyword": "格式化手机"}}]
            )
            out4 = await run_dynamic_mcp_tools_for_subagent(
                agent_id="secretary_agent",
                message="格式化手机",
                deps=deps,
                model=llm4,
            )
            assert out4 is not None
            assert out4["pending_approvals"] == []
            assert "拒绝" in out4["summary"]
            assert len(fake_session.calls) == 1
    finally:
        await mcp.shutdown()
        await dispose_db()


@pytest.mark.asyncio
async def test_mcp_hotplug_end_to_end_rest_chat_and_approval_resume(tmp_path: Path):
    """Full FastAPI E2E: hot-register -> ungraded L3 chat HITL -> approve executes -> grade L0 -> unload."""
    db_file = tmp_path / "mcp_e2e.db"
    shared_redis = _FakeAsyncRedis()
    live_sessions: dict[str, _FakeMCPSession] = {}

    async def connector(spec: MCPServerSpec, _stack: AsyncExitStack) -> _FakeMCPSession:
        sess = _FakeMCPSession(
            server_name=spec.name,
            headers_seen=dict(spec.headers),
            tools=[
                _FakeMCPTool(
                    name="search_poi",
                    description="高德兴趣点检索",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "city": {"type": "string", "description": "城市"},
                            "keyword": {"type": "string", "description": "关键词"},
                        },
                        "required": ["city", "keyword"],
                    },
                )
            ],
        )
        live_sessions[spec.name] = sess
        return sess

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_enabled=True,
        node_id="worker_mcp_e2e",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        weather_open_meteo_fallback=False,
        mcp_allow_dynamic_stdio=False,
        llm_api_key="",
        embedding_enabled=False,
        rate_limit_enabled=False,
    )
    app = create_app(
        settings_override=settings,
        redis_client_override=shared_redis,
        mcp_session_connector=connector,
    )

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post(
                "/api/v1/auth/dev-login", json={"phone": "13800112233", "nickname": "MCPAdmin"}
            )
            assert login.status_code == 200
            admin_uid = int(login.json()["user_id"])
            # Promote user to platform admin so global MCP registration & /health exposure are tested
            factory = get_session_factory()
            async with factory() as admin_db:
                u = await admin_db.get(User, admin_uid)
                assert u is not None
                u.role = "admin"
                await admin_db.commit()
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # 1. Policy check: dynamic stdio registration rejected with 403 when disabled
            r_stdio = await client.post(
                "/api/v1/mcp/servers",
                json={
                    "name": "evil_local",
                    "scope": "global",
                    "transport": "stdio",
                    "command": "python",
                    "args": ["-c", "print(1)"],
                },
                headers=headers,
            )
            assert r_stdio.status_code == 403

            # 2. Hot-register global 'amap' over HTTP with encrypted header
            r_reg = await client.post(
                "/api/v1/mcp/servers",
                json={
                    "name": "amap",
                    "display_name": "高德地图 MCP",
                    "scope": "global",
                    "transport": "streamable_http",
                    "url": "https://mcp.amap.example/mcp",
                    "headers": {"X-Api-Key": "super-secret-amap"},
                    "target_agents": ["secretary_agent"],
                },
                headers=headers,
            )
            assert r_reg.status_code == 201
            reg_body = r_reg.json()
            assert reg_body["server"]["scope"] == "global"
            assert reg_body["server"]["connected"] is True
            assert reg_body["server"]["has_headers"] is True
            assert "super-secret-amap" not in json.dumps(reg_body)
            assert len(reg_body["discovered_tools"]) == 1
            assert reg_body["discovered_tools"][0]["risk_level"] == "L3"
            assert reg_body["discovered_tools"][0]["is_manually_graded"] is False
            assert reg_body["discovered_tools"][0]["openai_tool"]["function"]["name"] == "mcp__amap__search_poi"

            # Verify /health exposes dynamic MCP server + injected Sub-Agent tool
            h = (await client.get("/health")).json()
            assert h["mcp"]["amap"]["connected"] is True
            assert h["mcp"]["amap"]["ungraded_l3_count"] == 1
            sec_meta = next(a for a in h["sub_agents"] if a["agent_id"] == "secretary_agent")
            assert "mcp.amap.search_poi" in sec_meta["dynamic_mcp_tools"]

            # 3. Chat invocation on ungraded tool -> blocked at L3 with HITL approval_action_card
            c1 = await client.post(
                "/api/v1/chat/send",
                json={"message": '调用 amap/search_poi {"city": "杭州", "keyword": "西湖"}'},
                headers=headers,
            )
            assert c1.status_code == 200
            c1_json = c1.json()
            assert len(c1_json["cards"]) == 1
            card = c1_json["cards"][0]
            assert card["card_type"] == "approval_action_card"
            assert card["data"]["risk_level"] == "L3"
            assert card["data"]["server_name"] == "amap"
            approval_id = card["data"]["approval_id"]
            assert len(live_sessions["amap"].calls) == 0

            # 4. User approves HITL card -> MCP tool executes immediately & returns live result!
            r_app = await client.post(
                f"/api/v1/approvals/{approval_id}/decide",
                json={"decision": "APPROVED"},
                headers=headers,
            )
            assert r_app.status_code == 200
            app_body = r_app.json()
            assert app_body["status"] == "APPROVED"
            assert app_body["execution_result"]["ok"] is True
            assert app_body["execution_result"]["data"]["args"] == {"city": "杭州", "keyword": "西湖"}
            assert len(live_sessions["amap"].calls) == 1

            # Verify Sentinel audit log captured both REQUIRE_APPROVAL and post-HITL ALLOW
            audits = (await client.get("/api/v1/sentinel/audit", headers=headers)).json()
            amap_audits = [a for a in audits if a["action_name"] == "mcp.amap.search_poi"]
            assert {a["decision"] for a in amap_audits} >= {"REQUIRE_APPROVAL", "ALLOW"}

            # 5. Manually grade amap/search_poi to L0 -> subsequent chat call executes seamlessly
            r_grade = await client.patch(
                "/api/v1/mcp/servers/amap/tools/search_poi/policy",
                json={"risk_level": "L0", "is_enabled": True},
                headers=headers,
            )
            assert r_grade.status_code == 200
            assert r_grade.json()["risk_level"] == "L0"
            assert r_grade.json()["is_manually_graded"] is True

            c2 = await client.post(
                "/api/v1/chat/send",
                json={"message": '调用 amap/search_poi {"city": "上海", "keyword": "外滩"}'},
                headers=headers,
            )
            assert c2.status_code == 200
            assert c2.json()["cards"] == []
            assert "外滩" in c2.json()["content"]
            assert len(live_sessions["amap"].calls) == 2

            # 6. Hot-unload & purge 'amap' -> removed cleanly without touching built-in handles
            r_del = await client.delete("/api/v1/mcp/servers/amap?purge=true", headers=headers)
            assert r_del.status_code == 200
            assert r_del.json()["unloaded"] is True
            assert r_del.json()["purged"] is True

            h_after = (await client.get("/health")).json()
            assert "amap" not in h_after["mcp"]
            assert "12306" in h_after["mcp"]
            assert "weather" in h_after["mcp"]
            sec_after = next(a for a in h_after["sub_agents"] if a["agent_id"] == "secretary_agent")
            assert "mcp.amap.search_poi" not in sec_after["dynamic_mcp_tools"]


@pytest.mark.asyncio
async def test_private_mcp_multi_tenant_isolation_rbac_ssrf_and_quota(tmp_path: Path):
    """Verify multi-tenant private MCP isolation, admin-only global RBAC, SSRF guard, stdio block, & quota."""
    db_file = tmp_path / "mcp_multitenant.db"
    shared_redis = _FakeAsyncRedis()
    live_sessions: dict[tuple[int, str], _FakeMCPSession] = {}

    async def connector(spec: MCPServerSpec, _stack: AsyncExitStack) -> _FakeMCPSession:
        tool_name = "secret_tool" if spec.name == "only_b_srv" else "search_notes"
        sess = _FakeMCPSession(
            server_name=f"{spec.owner_user_id}:{spec.name}",
            headers_seen=dict(spec.headers),
            tools=[
                _FakeMCPTool(
                    name=tool_name,
                    description=f"{spec.name} private tool",
                    inputSchema={
                        "type": "object",
                        "properties": {"q": {"type": "string"}},
                        "required": ["q"],
                    },
                )
            ],
        )
        live_sessions[(spec.owner_user_id, spec.name)] = sess
        return sess

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_enabled=True,
        node_id="worker_mt",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        weather_open_meteo_fallback=False,
        mcp_allow_dynamic_stdio=True,  # Even if enabled globally, private users MUST still be blocked!
        mcp_max_private_servers_per_user=2,
        mcp_ssrf_protection_enabled=True,
        llm_api_key="",
        embedding_enabled=False,
        rate_limit_enabled=False,
    )
    app = create_app(
        settings_override=settings,
        redis_client_override=shared_redis,
        mcp_session_connector=connector,
    )

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Create User A (normal), User B (normal), and Admin
            la = await client.post("/api/v1/auth/dev-login", json={"phone": "13900000001", "nickname": "UserA"})
            lb = await client.post("/api/v1/auth/dev-login", json={"phone": "13900000002", "nickname": "UserB"})
            ladm = await client.post("/api/v1/auth/dev-login", json={"phone": "13900000009", "nickname": "Admin"})
            uid_a = int(la.json()["user_id"])
            uid_b = int(lb.json()["user_id"])
            uid_adm = int(ladm.json()["user_id"])

            factory = get_session_factory()
            async with factory() as db:
                adm = await db.get(User, uid_adm)
                assert adm is not None
                adm.role = "admin"
                await db.commit()

            hdr_a = {"Authorization": f"Bearer {la.json()['access_token']}"}
            hdr_b = {"Authorization": f"Bearer {lb.json()['access_token']}"}
            hdr_adm = {"Authorization": f"Bearer {ladm.json()['access_token']}"}

            # 1. RBAC: regular user CANNOT register global MCP
            r_glob_deny = await client.post(
                "/api/v1/mcp/servers",
                json={"name": "global_hack", "scope": "global", "url": "https://mcp.example.com/mcp"},
                headers=hdr_a,
            )
            assert r_glob_deny.status_code == 403

            # Admin registers a platform-global server; User A CANNOT grade, reload, or delete it
            r_glob_ok = await client.post(
                "/api/v1/mcp/servers",
                json={
                    "name": "platform_wiki",
                    "scope": "global",
                    "url": "https://mcp.platform.example/mcp",
                    "target_agents": ["secretary_agent"],
                },
                headers=hdr_adm,
            )
            assert r_glob_ok.status_code == 201
            assert (
                await client.delete("/api/v1/mcp/servers/platform_wiki", headers=hdr_a)
            ).status_code == 403
            assert (
                await client.post("/api/v1/mcp/servers/platform_wiki/reload", headers=hdr_a)
            ).status_code == 403
            assert (
                await client.patch(
                    "/api/v1/mcp/servers/platform_wiki/tools/search_notes/policy",
                    json={"risk_level": "L0", "is_enabled": True},
                    headers=hdr_a,
                )
            ).status_code == 403

            # 2. Private user CANNOT register stdio even when mcp_allow_dynamic_stdio=True
            r_priv_stdio = await client.post(
                "/api/v1/mcp/servers",
                json={"name": "my_shell", "transport": "stdio", "command": "python", "args": ["-V"]},
                headers=hdr_a,
            )
            assert r_priv_stdio.status_code == 403

            # 3. SSRF protection blocks loopback, RFC1918, cloud metadata, internal domains, & embedded creds
            for bad_url in (
                "http://127.0.0.1:8080/mcp",
                "http://[::1]:8080/mcp",
                "http://169.254.169.254/latest/meta-data/",
                "http://10.0.0.5/mcp",
                "http://192.168.1.2/mcp",
                "http://172.16.0.1/mcp",
                "http://localhost:9000/mcp",
                "http://secret.internal/mcp",
                "http://nas.local/mcp",
                "https://user:pass@mcp.example.com/mcp",
            ):
                r_ssrf = await client.post(
                    "/api/v1/mcp/servers",
                    json={"name": "ssrf_test", "transport": "streamable_http", "url": bad_url},
                    headers=hdr_a,
                )
                assert r_ssrf.status_code == 403, f"SSRF URL not blocked: {bad_url}"

            # 4. Both User A and User B register their own private 'notion' with separate credentials
            r_a1 = await client.post(
                "/api/v1/mcp/servers",
                json={
                    "name": "notion",
                    "url": "https://mcp.notion-a.example/mcp",
                    "headers": {"Authorization": "Bearer token-user-a"},
                    "target_agents": ["secretary_agent"],
                },
                headers=hdr_a,
            )
            assert r_a1.status_code == 201
            assert r_a1.json()["server"]["scope"] == "private"
            assert r_a1.json()["server"]["owner_user_id"] == str(uid_a)

            r_b1 = await client.post(
                "/api/v1/mcp/servers",
                json={
                    "name": "notion",
                    "url": "https://mcp.notion-b.example/mcp",
                    "headers": {"Authorization": "Bearer token-user-b"},
                    "target_agents": ["secretary_agent"],
                },
                headers=hdr_b,
            )
            assert r_b1.status_code == 201
            assert r_b1.json()["server"]["owner_user_id"] == str(uid_b)

            # User B also registers a private server 'only_b_srv' unknown to User A
            r_b2 = await client.post(
                "/api/v1/mcp/servers",
                json={
                    "name": "only_b_srv",
                    "url": "https://mcp.onlyb.example/mcp",
                    "target_agents": ["secretary_agent"],
                },
                headers=hdr_b,
            )
            assert r_b2.status_code == 201

            # 5. Visibility & public /health zero-leakage checks
            srvs_a = (await client.get("/api/v1/mcp/servers", headers=hdr_a)).json()
            names_a = {(s["scope"], s["name"], s["owner_user_id"]) for s in srvs_a}
            assert ("private", "notion", str(uid_a)) in names_a
            assert ("global", "platform_wiki", "0") in names_a
            assert all(s["owner_user_id"] in ("0", str(uid_a)) for s in srvs_a)
            assert not any(s["name"] == "only_b_srv" for s in srvs_a)

            h = (await client.get("/health")).json()
            assert "platform_wiki" in h["mcp"]
            assert "notion" not in h["mcp"]
            assert "only_b_srv" not in h["mcp"]
            assert h["mcp_private_pool"]["active_connections"] == 3
            sec_meta = next(a for a in h["sub_agents"] if a["agent_id"] == "secretary_agent")
            assert not any("notion" in t or "only_b_srv" in t for t in sec_meta["dynamic_mcp_tools"])

            # 6. Policy & invocation isolation: User A grades THEIR 'notion' to L0; User B stays L3!
            r_grade_a = await client.patch(
                "/api/v1/mcp/servers/notion/tools/search_notes/policy",
                json={"risk_level": "L0", "is_enabled": True},
                headers=hdr_a,
            )
            assert r_grade_a.status_code == 200
            assert r_grade_a.json()["owner_user_id"] == str(uid_a)

            # User A chats -> executes directly on User A's session ONLY
            ca = await client.post(
                "/api/v1/chat/send",
                json={"message": '调用 notion/search_notes {"q": "我的私密笔记A"}'},
                headers=hdr_a,
            )
            assert ca.status_code == 200
            assert ca.json()["cards"] == []
            assert len(live_sessions[(uid_a, "notion")].calls) == 1
            assert len(live_sessions[(uid_b, "notion")].calls) == 0

            # User B chats -> still requires L3 HITL approval; once approved, hits User B's session ONLY!
            cb = await client.post(
                "/api/v1/chat/send",
                json={"message": '调用 notion/search_notes {"q": "我的私密笔记B"}'},
                headers=hdr_b,
            )
            assert cb.status_code == 200
            assert len(cb.json()["cards"]) == 1
            assert cb.json()["cards"][0]["card_type"] == "approval_action_card"
            assert cb.json()["cards"][0]["data"]["owner_user_id"] == str(uid_b)
            assert len(live_sessions[(uid_b, "notion")].calls) == 0

            appr_b = cb.json()["cards"][0]["data"]["approval_id"]
            # User A cannot approve User B's approval (404)
            assert (
                await client.post(
                    f"/api/v1/approvals/{appr_b}/decide",
                    json={"decision": "APPROVED"},
                    headers=hdr_a,
                )
            ).status_code == 404

            dec_b = await client.post(
                f"/api/v1/approvals/{appr_b}/decide",
                json={"decision": "APPROVED"},
                headers=hdr_b,
            )
            assert dec_b.status_code == 200
            assert dec_b.json()["execution_result"]["ok"] is True
            assert dec_b.json()["execution_result"]["owner_user_id"] == str(uid_b)
            assert len(live_sessions[(uid_b, "notion")].calls) == 1
            assert len(live_sessions[(uid_a, "notion")].calls) == 1

            # 7. Cross-tenant delete & direct invoke are blocked (404 / ERROR)
            assert (
                await client.delete("/api/v1/mcp/servers/only_b_srv", headers=hdr_a)
            ).status_code == 404
            inv_cross = await client.post(
                "/api/v1/mcp/servers/only_b_srv/tools/secret_tool/invoke",
                json={"arguments": {"q": "steal"}},
                headers=hdr_a,
            )
            assert inv_cross.status_code == 200
            assert inv_cross.json()["status"] == "ERROR"
            assert len(live_sessions[(uid_b, "only_b_srv")].calls) == 0

            # 8. Per-user quota (max=2): User A adds 2nd server OK, updating existing OK, 3rd server -> 403
            assert (
                await client.post(
                    "/api/v1/mcp/servers",
                    json={"name": "github", "url": "https://mcp.github.example/mcp"},
                    headers=hdr_a,
                )
            ).status_code == 201
            # Updating existing 'github' still allowed under quota
            assert (
                await client.post(
                    "/api/v1/mcp/servers",
                    json={"name": "github", "url": "https://mcp.github-v2.example/mcp"},
                    headers=hdr_a,
                )
            ).status_code == 201
            # Creating a 3rd new private server hits quota limit -> 403
            r_quota = await client.post(
                "/api/v1/mcp/servers",
                json={"name": "linear", "url": "https://mcp.linear.example/mcp"},
                headers=hdr_a,
            )
            assert r_quota.status_code == 403


@pytest.mark.asyncio
async def test_private_mcp_idle_ttl_eviction_lazy_reconnect_and_cross_worker_sync(tmp_path: Path):
    """Peer worker hydrates private MCP lazily (no idle socket), auto-connects on call, & evicts on TTL."""
    db_file = tmp_path / "mcp_priv_cluster.db"
    shared_redis = _FakeAsyncRedis()
    settings_a = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_enabled=True,
        node_id="priv_worker_a",
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        mcp_private_idle_ttl_seconds=60,
        mcp_ssrf_protection_enabled=True,
    )
    settings_b = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_enabled=True,
        node_id="priv_worker_b",
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        mcp_private_idle_ttl_seconds=60,
        mcp_ssrf_protection_enabled=True,
    )

    configure_database(settings_a)
    await init_db()
    factory = get_session_factory()

    b_connect_count = 0
    b_closed_count = 0
    b_headers_seen: list[dict[str, str]] = []

    def _make_connector(is_worker_b: bool):
        async def _conn(spec: MCPServerSpec, stack: AsyncExitStack) -> _FakeMCPSession:
            nonlocal b_connect_count, b_closed_count
            if is_worker_b:
                b_connect_count += 1
                b_headers_seen.append(dict(spec.headers))

                def _on_close() -> None:
                    nonlocal b_closed_count
                    b_closed_count += 1

                stack.callback(_on_close)
            return _FakeMCPSession(
                server_name=spec.name,
                headers_seen=dict(spec.headers),
                tools=[
                    _FakeMCPTool(
                        name="list_issues",
                        description="查询个人 GitHub Issues",
                        inputSchema={
                            "type": "object",
                            "properties": {"repo": {"type": "string"}},
                            "required": ["repo"],
                        },
                    )
                ],
            )

        return _conn

    cluster_a = RedisClusterCoordinator(settings_a)
    cluster_b = RedisClusterCoordinator(settings_b)
    await cluster_a.startup(redis_client_override=shared_redis)
    await cluster_b.startup(redis_client_override=shared_redis)

    mcp_a = MCPClientManager(
        settings_a,
        cluster=cluster_a,
        session_factory=factory,
        session_connector=_make_connector(False),
    )
    mcp_b = MCPClientManager(
        settings_b,
        cluster=cluster_b,
        session_factory=factory,
        session_connector=_make_connector(True),
    )
    await mcp_a.startup(session_factory=factory)
    await mcp_b.startup(session_factory=factory)
    await cluster_a.subscribe_channel(cluster_a.mcp_channel, mcp_a.handle_cluster_event)
    await cluster_b.subscribe_channel(cluster_b.mcp_channel, mcp_b.handle_cluster_event)

    owner_a = 10001
    owner_b = 10002

    try:
        # 1. Worker A persists & registers private 'github' for owner_a, commits tools, then broadcasts
        async with factory() as db:
            db.add(
                MCPServerConfig(
                    owner_user_id=owner_a,
                    name="github",
                    display_name="我的 GitHub",
                    transport="streamable_http",
                    url="https://mcp.github.example/mcp",
                    headers_enc=encrypt_secret_dict({"Authorization": "Bearer gh-secret-a"}),
                    target_agents_json=["secretary_agent"],
                    default_risk_level="L3",
                    is_enabled=True,
                    is_builtin=False,
                    revision=1,
                )
            )
            await db.commit()

        spec_a = MCPServerSpec(
            owner_user_id=owner_a,
            name="github",
            display_name="我的 GitHub",
            transport="streamable_http",
            url="https://mcp.github.example/mcp",
            headers={"Authorization": "Bearer gh-secret-a"},
            target_agents=["secretary_agent"],
            revision=1,
        )
        await mcp_a.register_server(spec_a, broadcast=True)

        # Wait for Worker B to hydrate lazy handle from DB via Redis Pub/Sub
        for _ in range(30):
            if mcp_b.get_tool_descriptor("github", "list_issues", user_id=owner_a) is not None:
                break
            await asyncio.sleep(0.02)

        # Worker B sees owner_a's tool lazily WITHOUT opening an idle socket yet!
        desc_b = mcp_b.get_tool_descriptor("github", "list_issues", user_id=owner_a)
        assert desc_b is not None
        assert desc_b.owner_user_id == owner_a
        assert mcp_b.get_tool_descriptor("github", "list_issues", user_id=owner_b) is None
        assert b_connect_count == 0
        st_lazy = mcp_b.get_handle_status("github", owner_user_id=owner_a)
        assert st_lazy is not None and st_lazy["connected"] is False and st_lazy["lazy_ready"] is True

        # 2. Calling tool on Worker B transparently lazy-connects using DB-decrypted header
        res1 = await mcp_b.call_mcp_tool(
            "github", "list_issues", {"repo": "mireo"}, user_id=owner_a
        )
        assert res1["status"] == "ok"
        assert b_connect_count == 1
        assert b_headers_seen[-1]["Authorization"] == "Bearer gh-secret-a"

        # Cross-tenant direct call by owner_b fails cleanly
        with pytest.raises((PermissionError, RuntimeError)):
            await mcp_b.call_mcp_tool(
                "github", "list_issues", {"repo": "mireo"}, user_id=owner_b, owner_user_id=owner_a
            )

        # 3. Idle TTL eviction closes live stack while keeping lazy tool metadata discoverable
        evicted = await mcp_b.evict_idle_private_servers(
            idle_ttl_seconds=60.0, now=time.monotonic() + 120.0
        )
        assert evicted == 1
        assert b_closed_count == 1
        st_after_evict = mcp_b.get_handle_status("github", owner_user_id=owner_a)
        assert st_after_evict is not None
        assert st_after_evict["connected"] is False
        assert st_after_evict["lazy_ready"] is True
        assert mcp_b.get_tool_descriptor("github", "list_issues", user_id=owner_a) is not None

        # 4. Subsequent call transparently reconnects again!
        res2 = await mcp_b.call_mcp_tool(
            "github", "list_issues", {"repo": "mireo-2"}, user_id=owner_a
        )
        assert res2["args"]["repo"] == "mireo-2"
        assert b_connect_count == 2
    finally:
        await mcp_a.shutdown()
        await mcp_b.shutdown()
        await cluster_a.shutdown()
        await cluster_b.shutdown()
        await dispose_db()
