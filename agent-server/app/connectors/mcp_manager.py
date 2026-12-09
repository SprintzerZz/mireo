from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.connectors.mcp_tools import (
    VALID_RISK_LEVELS,
    MCPToolDescriptor,
    mcp_tool_to_openai_schema,
    normalize_json_schema,
    sanitize_text,
)
from app.db.models import MCPServerConfig, MCPToolPolicyRecord, utc_now
from app.security.crypto import decrypt_secret, encrypt_secret
from app.security.sentinel import RiskLevel

logger = logging.getLogger(__name__)

# Minimal WMO weather code mapping for Open-Meteo fallback
_WMO_ZH: dict[int, tuple[str, str]] = {
    0: ("晴", "天气晴朗，正常着装，注意防晒"),
    1: ("晴间多云", "体感舒适，适合外出"),
    2: ("多云", "多云天气，建议备一件轻便外套"),
    3: ("阴", "天空阴沉，可备薄外套"),
    45: ("雾", "能见度较低，出行注意交通安全"),
    48: ("雾凇", "路面可能湿滑，注意防滑保暖"),
    51: ("小毛毛雨", "有轻微降水，建议带折叠伞"),
    53: ("毛毛雨", "有降水，出门请携带雨具"),
    61: ("小雨", "有小雨，建议带伞并预留通勤时间"),
    63: ("中雨", "中雨天气，建议携带雨具、穿防水鞋并提前出发"),
    65: ("大雨", "大雨预警，请务必提前规划出行并注意积水"),
    71: ("小雪", "降雪天气，注意防寒防滑"),
    73: ("中雪", "中雪天气，道路易结冰，建议优先选轨交/高铁"),
    75: ("大雪", "大雪预警，出行前确认列车晚点信息"),
    80: ("阵雨", "阵雨多变，出门请随身带伞"),
    81: ("强阵雨", "强阵雨，建议预留额外通勤时间"),
    95: ("雷阵雨", "雷阵雨天气，注意避雷防风并关注列车晚点"),
}

# Built-in quick coordinate cache for top Chinese cities (reduces geocoding RTT)
_CITY_COORDS: dict[str, tuple[float, float]] = {
    "北京": (39.9042, 116.4074),
    "上海": (31.2304, 121.4737),
    "广州": (23.1291, 113.2644),
    "深圳": (22.5431, 114.0579),
    "杭州": (30.2741, 120.1551),
    "南京": (32.0603, 118.7969),
    "苏州": (31.2990, 120.5853),
    "成都": (30.5728, 104.0668),
    "武汉": (30.5928, 114.3055),
    "西安": (34.3416, 108.9398),
    "重庆": (29.5630, 106.5516),
    "天津": (39.3434, 117.3616),
    "长沙": (28.2282, 112.9388),
    "郑州": (34.7466, 113.6253),
    "合肥": (31.8206, 117.2272),
    "青岛": (36.0671, 120.3826),
    "厦门": (24.4798, 118.0894),
}

# Code-registered safe read-only baseline for built-in MCP servers.
# Every tool NOT listed here (and not manually graded in DB) strictly defaults to L3 HITL.
_BUILTIN_SAFE_TOOL_POLICIES: dict[tuple[str, str], RiskLevel] = {
    ("12306", "get-tickets"): "L0",
    ("12306", "query_tickets"): "L0",
    ("12306", "get_tickets"): "L0",
    ("12306", "get-station-code-of-citys"): "L0",
    ("12306", "get-station-code-by-names"): "L0",
    ("12306", "get_station_code"): "L0",
    ("12306", "get-current-date"): "L0",
    ("12306", "get-train-route-stations"): "L0",
    ("12306", "get-interline-tickets"): "L0",
    ("weather", "get_forecast"): "L0",
    ("weather", "get-weather"): "L0",
    ("weather", "weather"): "L0",
    ("weather", "forecast"): "L0",
    ("weather", "get_alerts"): "L0",
}

GLOBAL_MCP_OWNER_ID: int = 0
MCPServerKey = tuple[int, str]

_SERVER_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
SessionConnector = Callable[["MCPServerSpec", AsyncExitStack], Awaitable[Any]]

_BLOCKED_SSRF_HOSTS = frozenset(
    {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
    }
)
_BLOCKED_SSRF_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home.arpa",
)


_FAKE_IP_PROXY_NET = ipaddress.ip_network("198.18.0.0/15")
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def _is_public_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_dns_fake_ip: bool = False,
) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if isinstance(ip_obj, ipaddress.IPv4Address):
        if allow_dns_fake_ip and ip_obj in _FAKE_IP_PROXY_NET:
            return True
        if ip_obj in _CGNAT_NET:
            return False
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False
    return bool(ip_obj.is_global)


def validate_mcp_remote_url(url: str, *, allow_private_network: bool = False) -> str:
    """Validate a remote HTTP/SSE MCP endpoint and block SSRF targets for user-private MCPs.

    Raises:
        ValueError: if URL syntax or scheme is invalid.
        PermissionError: if URL targets loopback, RFC1918 private, link-local/metadata,
            or internal hostnames when `allow_private_network=False`.
    """
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("MCP URL 必须为合法的 http:// 或 https:// 地址")
    if parsed.username or parsed.password:
        raise PermissionError("MCP URL 不允许内嵌明文用户名或密码，请使用加密 headers 传递凭证")

    if allow_private_network:
        return cleaned

    host = parsed.hostname.strip().lower().rstrip(".")
    if host in _BLOCKED_SSRF_HOSTS or any(host.endswith(suf) for suf in _BLOCKED_SSRF_SUFFIXES):
        raise PermissionError(f"SSRF 安全拦截：用户私有 MCP 禁止访问本机或内网域名 ({host})")

    try:
        ip_lit = ipaddress.ip_address(host)
    except ValueError:
        ip_lit = None

    if ip_lit is not None:
        if not _is_public_ip(ip_lit, allow_dns_fake_ip=False):
            raise PermissionError(f"SSRF 安全拦截：用户私有 MCP 禁止访问内网/回环/元数据 IP ({host})")
        return cleaned

    # Best-effort DNS resolution guard against DNS rebinding / internal A/AAAA records
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        for info in infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            resolved_ip = ipaddress.ip_address(sockaddr[0])
            if not _is_public_ip(resolved_ip, allow_dns_fake_ip=True):
                raise PermissionError(
                    f"SSRF 安全拦截：域名 {host} 解析到非公网地址 ({resolved_ip})"
                )
    except PermissionError:
        raise
    except OSError:
        # Unresolvable synthetic domain in offline/test env; real network connect will fail safely later
        pass
    return cleaned


def encrypt_secret_dict(data: dict[str, str] | None) -> str | None:
    if not data:
        return None
    clean = {str(k): str(v) for k, v in data.items() if str(k).strip()}
    if not clean:
        return None
    return encrypt_secret(json.dumps(clean, ensure_ascii=False, separators=(",", ":")))


def decrypt_secret_dict(token: str | None) -> dict[str, str]:
    if not token:
        return {}
    try:
        raw = decrypt_secret(token)
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {str(k): str(v) for k, v in parsed.items()}
    except Exception as exc:
        logger.warning("Failed to decrypt MCP secret dict: %s", exc)
    return {}


@dataclass
class MCPServerSpec:
    """Declarative specification for registering/reloading an MCP server."""

    name: str
    transport: str = "streamable_http"  # stdio | streamable_http | sse
    command: str = ""
    args: list[str] = field(default_factory=list)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    target_agents: list[str] = field(default_factory=lambda: ["*"])
    default_risk_level: RiskLevel = "L3"
    timeout_seconds: float = 20.0
    enabled: bool = True
    is_builtin: bool = False
    display_name: str = ""
    revision: int = 1
    owner_user_id: int = GLOBAL_MCP_OWNER_ID

    @property
    def scope(self) -> Literal["global", "private"]:
        return "global" if self.owner_user_id == GLOBAL_MCP_OWNER_ID else "private"

    @property
    def key(self) -> MCPServerKey:
        return (self.owner_user_id, self.name)

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize spec WITHOUT secrets (safe for API responses or DB-less Pub/Sub)."""
        return {
            "owner_user_id": self.owner_user_id,
            "scope": self.scope,
            "name": self.name,
            "display_name": self.display_name or self.name,
            "transport": self.transport,
            "command": self.command,
            "args": list(self.args),
            "url": self.url,
            "target_agents": list(self.target_agents),
            "default_risk_level": self.default_risk_level,
            "timeout_seconds": self.timeout_seconds,
            "enabled": self.enabled,
            "is_builtin": self.is_builtin,
            "revision": self.revision,
        }


def spec_from_db_row(row: MCPServerConfig) -> MCPServerSpec:
    level = row.default_risk_level if row.default_risk_level in VALID_RISK_LEVELS else "L3"
    targets = [str(a).strip() for a in (row.target_agents_json or []) if str(a).strip()]
    owner_uid = int(getattr(row, "owner_user_id", GLOBAL_MCP_OWNER_ID) or GLOBAL_MCP_OWNER_ID)
    return MCPServerSpec(
        name=row.name,
        display_name=row.display_name or row.name,
        transport=row.transport,
        command=row.command or "",
        args=[str(a) for a in (row.args_json or [])],
        url=row.url or "",
        headers=decrypt_secret_dict(row.headers_enc),
        env=decrypt_secret_dict(row.env_enc),
        target_agents=targets or ["*"],
        default_risk_level=level,  # type: ignore[arg-type]
        timeout_seconds=float(row.timeout_seconds or 20.0),
        enabled=bool(row.is_enabled),
        is_builtin=bool(row.is_builtin) and owner_uid == GLOBAL_MCP_OWNER_ID,
        revision=int(row.revision or 1),
        owner_user_id=owner_uid,
    )


@dataclass
class MCPToolPolicyState:
    risk_level: RiskLevel = "L3"
    is_manually_graded: bool = False
    enabled: bool = True


@dataclass
class MCPServerHandle:
    name: str
    display_name: str = ""
    owner_user_id: int = GLOBAL_MCP_OWNER_ID
    connected: bool = False
    lazy_ready: bool = False
    transport: str = "disabled"
    tools: list[str] = field(default_factory=list)
    tool_descriptors: dict[str, MCPToolDescriptor] = field(default_factory=dict)
    target_agents: list[str] = field(default_factory=lambda: ["*"])
    is_builtin: bool = False
    revision: int = 0
    error: str | None = None
    session: Any = None
    stack: AsyncExitStack | None = None
    spec: MCPServerSpec | None = None
    last_used_at: float = field(default_factory=time.monotonic)

    @property
    def scope(self) -> Literal["global", "private"]:
        return "global" if self.owner_user_id == GLOBAL_MCP_OWNER_ID else "private"

    @property
    def key(self) -> MCPServerKey:
        return (self.owner_user_id, self.name)

    @property
    def is_usable(self) -> bool:
        return self.connected or self.lazy_ready


class MCPClientManager:
    """Hot-pluggable MCP client manager with per-server lifecycle, DB config, & Redis Pub/Sub sync.

    Features:
    - Dynamic DB config (`pa_mcp_server_config`) with `.env` bootstrap compatibility
    - Per-server `AsyncExitStack` & locks enabling zero-impact `register_server` / `unload_server`
    - Multi-worker Redis Pub/Sub synchronization with monotonic `revision` staleness guard
    - Automatic `list_tools()` JSON Schema capture & Sub-Agent registry sync
    - Strict L3 (HITL approval) safety default for any newly discovered ungraded MCP tool
    """

    def __init__(
        self,
        settings: Settings,
        *,
        cluster: Any | None = None,
        registry: Any | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        session_connector: SessionConnector | None = None,
    ) -> None:
        self._settings = settings
        self._cluster = cluster
        self._registry = registry
        self._session_factory = session_factory
        self._session_connector = session_connector
        self._server_locks: dict[MCPServerKey, asyncio.Lock] = {}
        self._tool_policies: dict[tuple[int, str, str], MCPToolPolicyState] = {
            (GLOBAL_MCP_OWNER_ID, srv, tool): MCPToolPolicyState(
                risk_level=v, is_manually_graded=True, enabled=True
            )
            for (srv, tool), v in _BUILTIN_SAFE_TOOL_POLICIES.items()
        }
        self._handles: dict[MCPServerKey, MCPServerHandle] = {
            (GLOBAL_MCP_OWNER_ID, "12306"): MCPServerHandle(
                name="12306",
                display_name="12306 高铁查询",
                owner_user_id=GLOBAL_MCP_OWNER_ID,
                target_agents=["secretary_agent"],
                is_builtin=True,
            ),
            (GLOBAL_MCP_OWNER_ID, "weather"): MCPServerHandle(
                name="weather",
                display_name="天气预报",
                owner_user_id=GLOBAL_MCP_OWNER_ID,
                target_agents=["secretary_agent"],
                is_builtin=True,
            ),
        }
        self._http = httpx.AsyncClient(timeout=settings.mcp_call_timeout_seconds)

    def bind_runtime(
        self,
        *,
        cluster: Any | None = None,
        registry: Any | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        session_connector: SessionConnector | None = None,
    ) -> None:
        if cluster is not None:
            self._cluster = cluster
        if registry is not None:
            self._registry = registry
        if session_factory is not None:
            self._session_factory = session_factory
        if session_connector is not None:
            self._session_connector = session_connector

    def _get_lock(
        self, server_name: str, owner_user_id: int = GLOBAL_MCP_OWNER_ID
    ) -> asyncio.Lock:
        key: MCPServerKey = (owner_user_id, server_name)
        lock = self._server_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._server_locks[key] = lock
        return lock

    async def startup(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        """Load built-in .env defaults + dynamic DB MCP server configs on worker startup."""
        if session_factory is not None:
            self._session_factory = session_factory

        if self._session_factory is not None:
            await self._seed_builtin_configs_to_db()
            await self.sync_from_db()
            return

        # Standalone fallback without DB session factory (legacy unit tests)
        if self._settings.mcp_12306_enabled:
            await self.register_server(self._build_env_12306_spec())
        if self._settings.mcp_weather_enabled:
            await self.register_server(self._build_env_weather_spec())

    def _build_env_12306_spec(self) -> MCPServerSpec:
        return MCPServerSpec(
            name="12306",
            display_name="12306 高铁查询",
            transport=self._settings.mcp_12306_transport,
            command=self._settings.mcp_12306_command,
            args=self._settings.mcp_12306_arg_list,
            url=self._settings.mcp_12306_url,
            target_agents=["secretary_agent"],
            default_risk_level="L3",
            timeout_seconds=self._settings.mcp_call_timeout_seconds,
            enabled=self._settings.mcp_12306_enabled,
            is_builtin=True,
            revision=1,
        )

    def _build_env_weather_spec(self) -> MCPServerSpec:
        return MCPServerSpec(
            name="weather",
            display_name="天气预报",
            transport=self._settings.mcp_weather_transport,
            command=self._settings.mcp_weather_command,
            args=self._settings.mcp_weather_arg_list,
            url=self._settings.mcp_weather_url,
            target_agents=["secretary_agent"],
            default_risk_level="L3",
            timeout_seconds=self._settings.mcp_call_timeout_seconds,
            enabled=self._settings.mcp_weather_enabled,
            is_builtin=True,
            revision=1,
        )

    async def _seed_builtin_configs_to_db(self) -> None:
        if self._session_factory is None:
            return
        async with self._session_factory() as db:
            for spec in (self._build_env_12306_spec(), self._build_env_weather_spec()):
                existing = await db.scalar(
                    select(MCPServerConfig).where(
                        MCPServerConfig.owner_user_id == GLOBAL_MCP_OWNER_ID,
                        MCPServerConfig.name == spec.name,
                    )
                )
                if existing is None:
                    db.add(
                        MCPServerConfig(
                            owner_user_id=GLOBAL_MCP_OWNER_ID,
                            name=spec.name,
                            display_name=spec.display_name,
                            transport=spec.transport,
                            command=spec.command,
                            args_json=list(spec.args),
                            url=spec.url,
                            target_agents_json=list(spec.target_agents),
                            default_risk_level="L3",
                            timeout_seconds=spec.timeout_seconds,
                            is_enabled=spec.enabled,
                            is_builtin=True,
                            revision=1,
                        )
                    )
            await db.commit()

    def _descriptors_from_policy_rows(
        self, spec: MCPServerSpec, policy_rows: list[MCPToolPolicyRecord]
    ) -> dict[str, MCPToolDescriptor]:
        descriptors: dict[str, MCPToolDescriptor] = {}
        for row in policy_rows:
            lvl = row.risk_level if row.risk_level in VALID_RISK_LEVELS else "L3"
            eff: RiskLevel = lvl if row.is_manually_graded else "L3"  # type: ignore[assignment]
            descriptors[row.tool_name] = MCPToolDescriptor(
                server_name=spec.name,
                tool_name=row.tool_name,
                description=sanitize_text(row.description or "", max_len=400),
                input_schema=normalize_json_schema(row.input_schema_json or {}),
                risk_level=eff,
                is_manually_graded=bool(row.is_manually_graded),
                enabled=bool(row.is_enabled),
                target_agents=list(spec.target_agents or ["*"]),
                owner_user_id=spec.owner_user_id,
            )
        return descriptors

    def _hydrate_lazy_private_handle(
        self, spec: MCPServerSpec, policy_rows: list[MCPToolPolicyRecord]
    ) -> MCPServerHandle:
        """Hydrate a tenant-private MCP handle from DB metadata without opening an idle connection."""
        descriptors = self._descriptors_from_policy_rows(spec, policy_rows)
        handle = MCPServerHandle(
            name=spec.name,
            display_name=spec.display_name or spec.name,
            owner_user_id=spec.owner_user_id,
            connected=False,
            lazy_ready=True,
            transport=spec.transport,
            tools=list(descriptors.keys()),
            tool_descriptors=descriptors,
            target_agents=list(spec.target_agents or ["*"]),
            is_builtin=False,
            revision=spec.revision,
            error=None,
            session=None,
            stack=None,
            spec=spec,
            last_used_at=time.monotonic(),
        )
        self._handles[spec.key] = handle
        return handle

    async def sync_from_db(self) -> None:
        """Synchronize tool policies and enabled MCP server sessions from DB.

        Global servers (`owner_user_id=0`) connect eagerly on startup.
        Tenant-private servers (`owner_user_id>0`) hydrate lazily from DB tool cache and connect
        on first invocation to avoid holding thousands of idle sockets for offline users.
        """
        if self._session_factory is None:
            return
        policies_by_server: dict[MCPServerKey, list[MCPToolPolicyRecord]] = {}
        async with self._session_factory() as db:
            policy_rows = list((await db.scalars(select(MCPToolPolicyRecord))).all())
            for prow in policy_rows:
                owner_uid = int(getattr(prow, "owner_user_id", GLOBAL_MCP_OWNER_ID) or 0)
                level = prow.risk_level if prow.risk_level in VALID_RISK_LEVELS else "L3"
                self._tool_policies[(owner_uid, prow.server_name, prow.tool_name)] = (
                    MCPToolPolicyState(
                        risk_level=level,  # type: ignore[arg-type]
                        is_manually_graded=bool(prow.is_manually_graded),
                        enabled=bool(prow.is_enabled),
                    )
                )
                policies_by_server.setdefault((owner_uid, prow.server_name), []).append(prow)
            server_rows = list((await db.scalars(select(MCPServerConfig))).all())

        for row in server_rows:
            spec = spec_from_db_row(row)
            if spec.owner_user_id == GLOBAL_MCP_OWNER_ID:
                if spec.enabled:
                    await self.register_server(spec, broadcast=False, force=True)
                elif spec.key in self._handles and self._handles[spec.key].connected:
                    await self.unload_server(
                        spec.name,
                        owner_user_id=GLOBAL_MCP_OWNER_ID,
                        revision=spec.revision,
                        broadcast=False,
                    )
            else:
                if spec.enabled:
                    self._hydrate_lazy_private_handle(
                        spec, policies_by_server.get(spec.key, [])
                    )
                elif spec.key in self._handles:
                    await self.unload_server(
                        spec.name,
                        owner_user_id=spec.owner_user_id,
                        revision=spec.revision,
                        broadcast=False,
                    )

    async def shutdown(self) -> None:
        await self._http.aclose()
        for key in list(self._handles.keys()):
            handle = self._handles.get(key)
            if handle is not None and handle.stack is not None:
                await self._close_stack_safely(handle.stack, f"{key[0]}:{key[1]}")
                handle.stack = None
                handle.session = None
                handle.connected = False
                handle.lazy_ready = False

    async def _close_stack_safely(self, stack: AsyncExitStack | None, name: str) -> None:
        if stack is None:
            return
        try:
            await stack.aclose()
        except Exception as exc:
            logger.debug("Ignoring cleanup error while closing MCP '%s': %s", name, exc)

    async def _open_session(self, spec: MCPServerSpec, stack: AsyncExitStack) -> Any:
        if self._session_connector is not None:
            return await self._session_connector(spec, stack)

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        if spec.transport == "stdio":
            if not spec.command:
                raise ValueError(f"MCP '{spec.name}' stdio command is empty")
            params = StdioServerParameters(
                command=spec.command,
                args=list(spec.args),
                env=dict(spec.env) if spec.env else None,
            )
            read, write = await stack.enter_async_context(stdio_client(params))
        elif spec.transport == "streamable_http":
            if not spec.url:
                raise ValueError(f"MCP '{spec.name}' streamable_http url is empty")
            import mcp.client.streamable_http as sh_mod

            if hasattr(sh_mod, "streamable_http_client"):
                http_client = None
                if spec.headers:
                    http_client = await stack.enter_async_context(
                        sh_mod.create_mcp_http_client(headers=dict(spec.headers))
                    )
                read, write, _ = await stack.enter_async_context(
                    sh_mod.streamable_http_client(spec.url, http_client=http_client)
                )
            else:
                read, write, _ = await stack.enter_async_context(
                    sh_mod.streamablehttp_client(spec.url, headers=dict(spec.headers) or None)
                )
        elif spec.transport == "sse":
            if not spec.url:
                raise ValueError(f"MCP '{spec.name}' sse url is empty")
            from mcp.client.sse import sse_client

            read, write = await stack.enter_async_context(
                sse_client(spec.url, headers=dict(spec.headers) or None)
            )
        else:
            raise ValueError(f"Unsupported MCP transport: {spec.transport}")

        return await stack.enter_async_context(ClientSession(read, write))

    def _resolve_tool_policy(
        self,
        server_name: str,
        tool_name: str,
        *,
        owner_user_id: int = GLOBAL_MCP_OWNER_ID,
    ) -> MCPToolPolicyState:
        existing = self._tool_policies.get((owner_user_id, server_name, tool_name))
        if existing is not None:
            return existing
        # Unseen / ungraded tool -> strict L3 default (forced HITL approval)
        return MCPToolPolicyState(risk_level="L3", is_manually_graded=False, enabled=True)

    def _build_descriptors(
        self, spec: MCPServerSpec, raw_tools: list[Any]
    ) -> dict[str, MCPToolDescriptor]:
        descriptors: dict[str, MCPToolDescriptor] = {}
        for tool in raw_tools:
            t_name = str(getattr(tool, "name", "") or "").strip()
            if not t_name:
                continue
            raw_desc = str(getattr(tool, "description", "") or "")
            raw_schema = (
                getattr(tool, "inputSchema", None)
                or getattr(tool, "input_schema", None)
                or {"type": "object", "properties": {}}
            )
            policy = self._resolve_tool_policy(
                spec.name, t_name, owner_user_id=spec.owner_user_id
            )
            # Enforce L3 floor whenever is_manually_graded is False
            eff_risk: RiskLevel = policy.risk_level if policy.is_manually_graded else "L3"
            descriptors[t_name] = MCPToolDescriptor(
                server_name=spec.name,
                tool_name=t_name,
                description=sanitize_text(raw_desc, max_len=400),
                input_schema=normalize_json_schema(raw_schema),
                risk_level=eff_risk,
                is_manually_graded=policy.is_manually_graded,
                enabled=policy.enabled,
                target_agents=list(spec.target_agents or ["*"]),
                owner_user_id=spec.owner_user_id,
            )
        return descriptors

    async def _persist_discovered_tools(
        self,
        owner_user_id: int,
        server_name: str,
        descriptors: dict[str, MCPToolDescriptor],
        *,
        db: AsyncSession | None = None,
    ) -> None:
        if db is None and self._session_factory is None:
            return

        async def _upsert_all(session: AsyncSession) -> None:
            existing_rows = list(
                (
                    await session.scalars(
                        select(MCPToolPolicyRecord).where(
                            MCPToolPolicyRecord.owner_user_id == owner_user_id,
                            MCPToolPolicyRecord.server_name == server_name,
                        )
                    )
                ).all()
            )
            by_name = {r.tool_name: r for r in existing_rows}
            for t_name, desc in descriptors.items():
                row = by_name.get(t_name)
                if row is None:
                    session.add(
                        MCPToolPolicyRecord(
                            owner_user_id=owner_user_id,
                            server_name=server_name,
                            tool_name=t_name,
                            risk_level=desc.effective_risk_level,
                            is_manually_graded=desc.is_manually_graded,
                            is_enabled=desc.enabled,
                            description=desc.description,
                            input_schema_json=desc.input_schema,
                        )
                    )
                else:
                    # Keep human-graded risk_level/is_enabled intact; refresh schema & description
                    row.description = desc.description
                    row.input_schema_json = desc.input_schema
                    row.updated_at = utc_now()
                    desc.is_manually_graded = bool(row.is_manually_graded)
                    desc.risk_level = (
                        row.risk_level
                        if row.is_manually_graded and row.risk_level in VALID_RISK_LEVELS
                        else "L3"
                    )  # type: ignore[assignment]
                    desc.enabled = bool(row.is_enabled)
                    self._tool_policies[(owner_user_id, server_name, t_name)] = (
                        MCPToolPolicyState(
                            risk_level=desc.effective_risk_level,
                            is_manually_graded=desc.is_manually_graded,
                            enabled=desc.enabled,
                        )
                    )
            await session.flush()

        if db is not None:
            await _upsert_all(db)
        else:
            assert self._session_factory is not None
            async with self._session_factory() as own_db:
                await _upsert_all(own_db)
                await own_db.commit()

    def _sync_registry_for_handle(self, handle: MCPServerHandle) -> None:
        # Strict tenant isolation: only platform-global servers (`owner_user_id=0`) enter the
        # process-global SubAgentRegistry / public /health catalog.
        if handle.owner_user_id != GLOBAL_MCP_OWNER_ID:
            return
        if self._registry is None or not hasattr(self._registry, "sync_mcp_server_tools"):
            return
        if handle.connected and handle.tool_descriptors:
            self._registry.sync_mcp_server_tools(
                handle.name,
                handle.target_agents,
                list(handle.tool_descriptors.values()),
            )
        else:
            self._registry.remove_mcp_server_tools(handle.name)

    async def register_server(
        self,
        spec: MCPServerSpec,
        *,
        db: AsyncSession | None = None,
        broadcast: bool = False,
        force: bool = False,
    ) -> MCPServerHandle:
        """Hot-register or reload an MCP server with per-(owner, name) lifecycle & tool discovery."""
        if not _SERVER_NAME_RE.match(spec.name):
            raise ValueError(f"Invalid MCP server name: {spec.name!r}")

        is_private = spec.owner_user_id != GLOBAL_MCP_OWNER_ID
        if spec.transport == "stdio":
            if is_private:
                raise PermissionError(
                    "用户私有 MCP 仅支持远程 streamable_http / sse，禁止注册本地 stdio 命令"
                )
            if not spec.is_builtin and not self._settings.mcp_allow_dynamic_stdio:
                raise PermissionError(
                    "Dynamic stdio MCP registration is disabled by server policy"
                )
        elif is_private and spec.transport in ("streamable_http", "sse"):
            validate_mcp_remote_url(
                spec.url,
                allow_private_network=not self._settings.mcp_ssrf_protection_enabled,
            )

        key = spec.key
        lock = self._get_lock(spec.name, spec.owner_user_id)
        async with lock:
            existing = self._handles.get(key)
            if (
                not force
                and existing is not None
                and existing.revision > spec.revision
                and spec.revision > 0
            ):
                logger.info(
                    "Ignoring stale MCP register event for '%s:%s' (rev %d < local rev %d)",
                    spec.owner_user_id,
                    spec.name,
                    spec.revision,
                    existing.revision,
                )
                return existing

            old_stack = existing.stack if existing is not None else None
            # For stdio, terminate previous child process first to avoid port/resource conflicts
            if spec.transport == "stdio" and old_stack is not None:
                await self._close_stack_safely(old_stack, f"{spec.owner_user_id}:{spec.name}")
                if existing is not None:
                    existing.stack = None
                    existing.session = None
                    existing.connected = False
                old_stack = None

            new_stack = AsyncExitStack()
            timeout = float(spec.timeout_seconds or self._settings.mcp_call_timeout_seconds)
            is_builtin_srv = (
                spec.owner_user_id == GLOBAL_MCP_OWNER_ID
                and (spec.is_builtin or spec.name in ("12306", "weather"))
            )
            try:
                session = await self._open_session(spec, new_stack)
                await asyncio.wait_for(session.initialize(), timeout=timeout)
                listed = await asyncio.wait_for(session.list_tools(), timeout=timeout)
                raw_tools = list(getattr(listed, "tools", []) or [])
                descriptors = self._build_descriptors(spec, raw_tools)
                await self._persist_discovered_tools(
                    spec.owner_user_id, spec.name, descriptors, db=db
                )

                handle = MCPServerHandle(
                    name=spec.name,
                    display_name=spec.display_name or spec.name,
                    owner_user_id=spec.owner_user_id,
                    connected=True,
                    lazy_ready=False,
                    transport=spec.transport,
                    tools=list(descriptors.keys()),
                    tool_descriptors=descriptors,
                    target_agents=list(spec.target_agents or ["*"]),
                    is_builtin=is_builtin_srv,
                    revision=max(spec.revision, (existing.revision if existing else 0)),
                    error=None,
                    session=session,
                    stack=new_stack,
                    spec=spec,
                    last_used_at=time.monotonic(),
                )
                self._handles[key] = handle
                self._sync_registry_for_handle(handle)

                # Zero-downtime swap cleanup for HTTP/SSE transports
                if old_stack is not None:
                    await self._close_stack_safely(old_stack, f"{spec.owner_user_id}:{spec.name}")

                logger.info(
                    "Registered MCP '%s' (owner=%d, %s, rev=%d) with %d tools (%d ungraded->L3)",
                    spec.name,
                    spec.owner_user_id,
                    spec.transport,
                    handle.revision,
                    len(descriptors),
                    sum(1 for d in descriptors.values() if not d.is_manually_graded),
                )
            except Exception as exc:
                await self._close_stack_safely(new_stack, f"{spec.owner_user_id}:{spec.name}")
                if old_stack is not None:
                    await self._close_stack_safely(old_stack, f"{spec.owner_user_id}:{spec.name}")
                handle = MCPServerHandle(
                    name=spec.name,
                    display_name=spec.display_name or spec.name,
                    owner_user_id=spec.owner_user_id,
                    connected=False,
                    lazy_ready=False,
                    transport=spec.transport,
                    tools=[],
                    tool_descriptors={},
                    target_agents=list(spec.target_agents or ["*"]),
                    is_builtin=is_builtin_srv,
                    revision=max(spec.revision, (existing.revision if existing else 0)),
                    error=str(exc),
                    session=None,
                    stack=None,
                    spec=spec,
                    last_used_at=time.monotonic(),
                )
                self._handles[key] = handle
                self._sync_registry_for_handle(handle)
                logger.warning(
                    "Failed to register MCP '%s' (owner=%d): %s",
                    spec.name,
                    spec.owner_user_id,
                    exc,
                )

        if broadcast:
            await self.broadcast_config_event(
                action="upsert",
                server_name=spec.name,
                owner_user_id=spec.owner_user_id,
                revision=handle.revision,
                spec=None if self._session_factory is not None else spec.to_public_dict(),
            )
        return handle

    async def broadcast_config_event(
        self,
        *,
        action: str,
        server_name: str,
        owner_user_id: int = GLOBAL_MCP_OWNER_ID,
        revision: int = 0,
        spec: dict[str, Any] | None = None,
        policy: dict[str, Any] | None = None,
    ) -> bool:
        return await self._publish_config_event(
            action=action,
            server_name=server_name,
            owner_user_id=owner_user_id,
            revision=revision,
            spec=spec,
            policy=policy,
        )

    async def unload_server(
        self,
        name: str,
        *,
        owner_user_id: int = GLOBAL_MCP_OWNER_ID,
        revision: int | None = None,
        broadcast: bool = False,
    ) -> bool:
        """Hot-unload a single (owner, server) handle without affecting any other tenant or server."""
        key: MCPServerKey = (owner_user_id, name)
        lock = self._get_lock(name, owner_user_id)
        removed_or_reset = False
        eff_rev = revision or 0
        async with lock:
            handle = self._handles.get(key)
            if handle is None:
                return False
            if revision is not None and revision > 0 and handle.revision > revision:
                logger.info(
                    "Ignoring stale MCP unload event for '%d:%s' (rev %d < local rev %d)",
                    owner_user_id,
                    name,
                    revision,
                    handle.revision,
                )
                return False

            eff_rev = max(eff_rev, handle.revision + 1)
            old_stack = handle.stack
            handle.stack = None
            handle.session = None
            handle.connected = False
            handle.lazy_ready = False
            handle.tools = []
            handle.tool_descriptors = {}
            handle.error = None
            handle.revision = eff_rev

            if owner_user_id == GLOBAL_MCP_OWNER_ID and name in ("12306", "weather"):
                handle.transport = "disabled"
            else:
                self._handles.pop(key, None)

            if (
                owner_user_id == GLOBAL_MCP_OWNER_ID
                and self._registry is not None
                and hasattr(self._registry, "remove_mcp_server_tools")
            ):
                self._registry.remove_mcp_server_tools(name)

            await self._close_stack_safely(old_stack, f"{owner_user_id}:{name}")
            removed_or_reset = True
            logger.info(
                "Unloaded MCP server '%s' (owner=%d, rev=%d)", name, owner_user_id, eff_rev
            )

        if broadcast and removed_or_reset:
            await self._publish_config_event(
                action="unload",
                server_name=name,
                owner_user_id=owner_user_id,
                revision=eff_rev,
            )
        return removed_or_reset

    async def evict_idle_private_servers(
        self,
        *,
        idle_ttl_seconds: float | None = None,
        now: float | None = None,
    ) -> int:
        """Close idle tenant-private MCP connections while retaining lazy tool descriptors."""
        ttl = float(
            idle_ttl_seconds
            if idle_ttl_seconds is not None
            else self._settings.mcp_private_idle_ttl_seconds
        )
        if ttl <= 0:
            return 0
        ref_now = time.monotonic() if now is None else float(now)
        evicted = 0
        for key, handle in list(self._handles.items()):
            owner_uid, srv_name = key
            if owner_uid == GLOBAL_MCP_OWNER_ID:
                continue
            if not handle.connected or handle.stack is None:
                continue
            if (ref_now - handle.last_used_at) < ttl:
                continue
            lock = self._get_lock(srv_name, owner_uid)
            async with lock:
                cur = self._handles.get(key)
                if cur is None or not cur.connected or cur.stack is None:
                    continue
                if (ref_now - cur.last_used_at) < ttl:
                    continue
                old_stack = cur.stack
                cur.stack = None
                cur.session = None
                cur.connected = False
                cur.lazy_ready = bool(cur.spec is not None and cur.spec.enabled)
                await self._close_stack_safely(old_stack, f"{owner_uid}:{srv_name}")
                evicted += 1
        return evicted

    async def update_tool_policy(
        self,
        server_name: str,
        tool_name: str,
        *,
        risk_level: RiskLevel,
        owner_user_id: int = GLOBAL_MCP_OWNER_ID,
        is_manually_graded: bool = True,
        enabled: bool = True,
        broadcast: bool = False,
    ) -> MCPToolDescriptor | None:
        """Apply a manual risk-level grade (L0~L3) or enablement override live across workers."""
        safe_level: RiskLevel = risk_level if risk_level in VALID_RISK_LEVELS else "L3"
        eff_level: RiskLevel = safe_level if is_manually_graded else "L3"
        self._tool_policies[(owner_user_id, server_name, tool_name)] = MCPToolPolicyState(
            risk_level=eff_level,
            is_manually_graded=is_manually_graded,
            enabled=enabled,
        )

        updated_desc: MCPToolDescriptor | None = None
        handle = self._handles.get((owner_user_id, server_name))
        if handle is not None:
            desc = handle.tool_descriptors.get(tool_name)
            if desc is not None:
                desc.risk_level = eff_level
                desc.is_manually_graded = is_manually_graded
                desc.enabled = enabled
                updated_desc = desc
                self._sync_registry_for_handle(handle)

        if broadcast:
            await self._publish_config_event(
                action="policy_update",
                server_name=server_name,
                owner_user_id=owner_user_id,
                revision=(handle.revision if handle else 0),
                policy={
                    "tool_name": tool_name,
                    "risk_level": eff_level,
                    "is_manually_graded": is_manually_graded,
                    "enabled": enabled,
                },
            )
        return updated_desc

    async def _publish_config_event(
        self,
        *,
        action: str,
        server_name: str,
        owner_user_id: int = GLOBAL_MCP_OWNER_ID,
        revision: int = 0,
        spec: dict[str, Any] | None = None,
        policy: dict[str, Any] | None = None,
    ) -> bool:
        if self._cluster is None or not getattr(self._cluster, "is_distributed", False):
            return False
        channel = getattr(self._cluster, "mcp_channel", "pa:mcp:config")
        payload: dict[str, Any] = {
            "type": "mcp_config_changed",
            "action": action,
            "owner_user_id": owner_user_id,
            "server_name": server_name,
            "revision": revision,
        }
        if spec is not None:
            payload["spec"] = spec
        if policy is not None:
            payload["policy"] = policy
        return await self._cluster.publish_channel_message(channel, payload)

    async def handle_cluster_event(self, payload: dict[str, Any]) -> None:
        """Process Redis Pub/Sub MCP config broadcasts on peer workers."""
        if payload.get("type") != "mcp_config_changed":
            return
        action = str(payload.get("action") or "")
        server_name = str(payload.get("server_name") or "").strip()
        owner_user_id = int(payload.get("owner_user_id") or GLOBAL_MCP_OWNER_ID)
        revision = int(payload.get("revision") or 0)
        if not server_name:
            return

        if action == "unload":
            await self.unload_server(
                server_name,
                owner_user_id=owner_user_id,
                revision=revision,
                broadcast=False,
            )
            return

        if action == "policy_update":
            if self._session_factory is not None:
                await self._refresh_server_policies_from_db(
                    server_name, owner_user_id=owner_user_id
                )
                return
            pol = payload.get("policy")
            if isinstance(pol, dict) and pol.get("tool_name"):
                lvl = str(pol.get("risk_level") or "L3")
                safe_lvl: RiskLevel = lvl if lvl in VALID_RISK_LEVELS else "L3"  # type: ignore[assignment]
                await self.update_tool_policy(
                    server_name,
                    str(pol["tool_name"]),
                    risk_level=safe_lvl,
                    owner_user_id=owner_user_id,
                    is_manually_graded=bool(pol.get("is_manually_graded", False)),
                    enabled=bool(pol.get("enabled", True)),
                    broadcast=False,
                )
            return

        if action == "upsert":
            if self._session_factory is not None:
                await self.reload_server_from_db(server_name, owner_user_id=owner_user_id)
                return
            raw_spec = payload.get("spec")
            if isinstance(raw_spec, dict):
                lvl = str(raw_spec.get("default_risk_level") or "L3")
                safe_lvl: RiskLevel = lvl if lvl in VALID_RISK_LEVELS else "L3"  # type: ignore[assignment]
                spec = MCPServerSpec(
                    name=server_name,
                    display_name=str(raw_spec.get("display_name") or server_name),
                    transport=str(raw_spec.get("transport") or "streamable_http"),
                    command=str(raw_spec.get("command") or ""),
                    args=[str(a) for a in (raw_spec.get("args") or [])],
                    url=str(raw_spec.get("url") or ""),
                    target_agents=[str(a) for a in (raw_spec.get("target_agents") or ["*"])],
                    default_risk_level=safe_lvl,
                    timeout_seconds=float(raw_spec.get("timeout_seconds") or 20.0),
                    enabled=bool(raw_spec.get("enabled", True)),
                    is_builtin=bool(raw_spec.get("is_builtin", False)),
                    revision=revision or int(raw_spec.get("revision") or 1),
                    owner_user_id=int(raw_spec.get("owner_user_id") or owner_user_id),
                )
                if spec.enabled:
                    await self.register_server(spec, broadcast=False)
                else:
                    await self.unload_server(
                        server_name,
                        owner_user_id=spec.owner_user_id,
                        revision=spec.revision,
                        broadcast=False,
                    )

    async def reload_server_from_db(
        self,
        server_name: str,
        *,
        owner_user_id: int = GLOBAL_MCP_OWNER_ID,
    ) -> MCPServerHandle | None:
        """Reload a single (owner, server) authoritative config & tool policies from DB."""
        key: MCPServerKey = (owner_user_id, server_name)
        if self._session_factory is None:
            return self._handles.get(key)
        async with self._session_factory() as db:
            row = await db.scalar(
                select(MCPServerConfig).where(
                    MCPServerConfig.owner_user_id == owner_user_id,
                    MCPServerConfig.name == server_name,
                )
            )
            policy_rows = list(
                (
                    await db.scalars(
                        select(MCPToolPolicyRecord).where(
                            MCPToolPolicyRecord.owner_user_id == owner_user_id,
                            MCPToolPolicyRecord.server_name == server_name,
                        )
                    )
                ).all()
            )
        for prow in policy_rows:
            lvl = prow.risk_level if prow.risk_level in VALID_RISK_LEVELS else "L3"
            self._tool_policies[(owner_user_id, prow.server_name, prow.tool_name)] = (
                MCPToolPolicyState(
                    risk_level=lvl,  # type: ignore[arg-type]
                    is_manually_graded=bool(prow.is_manually_graded),
                    enabled=bool(prow.is_enabled),
                )
            )

        if row is None or not row.is_enabled:
            rev = int(row.revision) if row is not None else None
            await self.unload_server(
                server_name,
                owner_user_id=owner_user_id,
                revision=rev,
                broadcast=False,
            )
            return self._handles.get(key)

        spec = spec_from_db_row(row)
        existing = self._handles.get(key)
        if existing is not None and existing.revision > spec.revision and spec.revision > 0:
            return existing

        # Global servers connect eagerly; private servers reconnect eagerly only if already live on
        # this worker, otherwise hydrate lazily from DB metadata and connect on first tool call.
        if owner_user_id != GLOBAL_MCP_OWNER_ID and (existing is None or not existing.connected):
            return self._hydrate_lazy_private_handle(spec, policy_rows)

        return await self.register_server(spec, broadcast=False)

    async def _refresh_server_policies_from_db(
        self,
        server_name: str,
        *,
        owner_user_id: int = GLOBAL_MCP_OWNER_ID,
    ) -> None:
        if self._session_factory is None:
            return
        async with self._session_factory() as db:
            rows = list(
                (
                    await db.scalars(
                        select(MCPToolPolicyRecord).where(
                            MCPToolPolicyRecord.owner_user_id == owner_user_id,
                            MCPToolPolicyRecord.server_name == server_name,
                        )
                    )
                ).all()
            )
        handle = self._handles.get((owner_user_id, server_name))
        for row in rows:
            lvl = row.risk_level if row.risk_level in VALID_RISK_LEVELS else "L3"
            eff: RiskLevel = lvl if row.is_manually_graded else "L3"  # type: ignore[assignment]
            self._tool_policies[(owner_user_id, server_name, row.tool_name)] = (
                MCPToolPolicyState(
                    risk_level=eff,
                    is_manually_graded=bool(row.is_manually_graded),
                    enabled=bool(row.is_enabled),
                )
            )
            if handle is not None and row.tool_name in handle.tool_descriptors:
                desc = handle.tool_descriptors[row.tool_name]
                desc.risk_level = eff
                desc.is_manually_graded = bool(row.is_manually_graded)
                desc.enabled = bool(row.is_enabled)
        if handle is not None:
            self._sync_registry_for_handle(handle)

    def _resolve_handle(
        self,
        server_name: str,
        *,
        user_id: int | None = None,
        owner_user_id: int | None = None,
    ) -> MCPServerHandle | None:
        """Resolve a server handle strictly within caller's tenant boundary."""
        if owner_user_id is not None:
            return self._handles.get((owner_user_id, server_name))
        if user_id is not None and user_id != GLOBAL_MCP_OWNER_ID:
            priv = self._handles.get((user_id, server_name))
            if priv is not None and priv.is_usable:
                return priv
        return self._handles.get((GLOBAL_MCP_OWNER_ID, server_name))

    def get_tool_descriptor(
        self,
        server_name: str,
        tool_name: str,
        *,
        user_id: int | None = None,
        owner_user_id: int | None = None,
    ) -> MCPToolDescriptor | None:
        handle = self._resolve_handle(
            server_name, user_id=user_id, owner_user_id=owner_user_id
        )
        if handle is None or not handle.is_usable:
            return None
        return handle.tool_descriptors.get(tool_name)

    def find_tool_by_llm_name(
        self, llm_tool_name: str, *, user_id: int | None = None
    ) -> MCPToolDescriptor | None:
        owner_order = (
            [user_id, GLOBAL_MCP_OWNER_ID]
            if user_id is not None and user_id != GLOBAL_MCP_OWNER_ID
            else [GLOBAL_MCP_OWNER_ID]
        )
        for owner_uid in owner_order:
            for (h_owner, _), handle in self._handles.items():
                if h_owner != owner_uid or not handle.is_usable:
                    continue
                for desc in handle.tool_descriptors.values():
                    if desc.llm_tool_name == llm_tool_name or desc.qualified_name == llm_tool_name:
                        return desc
        return None

    def list_tool_descriptors(
        self,
        *,
        server_name: str | None = None,
        agent_id: str | None = None,
        capabilities: set[str] | None = None,
        enabled_only: bool = True,
        exclude_builtin_servers: bool = False,
        user_id: int | None = None,
        owner_user_id: int | None = None,
        include_global: bool = True,
    ) -> list[MCPToolDescriptor]:
        out: list[MCPToolDescriptor] = []
        caps = capabilities or set()
        if owner_user_id is not None:
            owner_order = [owner_user_id]
        elif user_id is not None and user_id != GLOBAL_MCP_OWNER_ID:
            owner_order = [user_id, GLOBAL_MCP_OWNER_ID] if include_global else [user_id]
        else:
            owner_order = [GLOBAL_MCP_OWNER_ID]

        seen_tool_pairs: set[tuple[str, str]] = set()
        for owner_uid in owner_order:
            for (h_owner, name), handle in self._handles.items():
                if h_owner != owner_uid or not handle.is_usable:
                    continue
                if server_name is not None and name != server_name:
                    continue
                if (
                    exclude_builtin_servers
                    and h_owner == GLOBAL_MCP_OWNER_ID
                    and name in ("12306", "weather")
                ):
                    continue
                if agent_id is not None:
                    targets = handle.target_agents or ["*"]
                    cap_token = f"mcp:{name}"
                    if "*" not in targets and agent_id not in targets and cap_token not in caps:
                        continue
                for desc in handle.tool_descriptors.values():
                    if enabled_only and not desc.enabled:
                        continue
                    pair = (desc.server_name, desc.tool_name)
                    if pair in seen_tool_pairs:
                        continue
                    seen_tool_pairs.add(pair)
                    out.append(desc)
        return out

    def get_openai_tools_for_agent(
        self,
        agent_id: str,
        *,
        user_id: int | None = None,
        capabilities: set[str] | None = None,
        exclude_builtin_servers: bool = False,
    ) -> list[dict[str, Any]]:
        descs = self.list_tool_descriptors(
            user_id=user_id,
            agent_id=agent_id,
            capabilities=capabilities,
            enabled_only=True,
            exclude_builtin_servers=exclude_builtin_servers,
        )
        return [mcp_tool_to_openai_schema(d) for d in descs]

    def list_connected_dynamic_servers(
        self, *, user_id: int | None = None
    ) -> list[dict[str, Any]]:
        allowed_owners = (
            {GLOBAL_MCP_OWNER_ID, user_id}
            if user_id is not None
            else {GLOBAL_MCP_OWNER_ID}
        )
        items: list[dict[str, Any]] = []
        for (owner_uid, name), h in self._handles.items():
            if owner_uid not in allowed_owners or not h.is_usable:
                continue
            if owner_uid == GLOBAL_MCP_OWNER_ID and name in ("12306", "weather"):
                continue
            items.append(
                {
                    "owner_user_id": str(owner_uid),
                    "scope": h.scope,
                    "name": name,
                    "display_name": h.display_name or name,
                    "transport": h.transport,
                    "connected": h.connected,
                    "lazy_ready": h.lazy_ready,
                    "target_agents": list(h.target_agents),
                    "tool_count": len(h.tool_descriptors),
                    "tools": list(h.tools),
                }
            )
        return items

    def _serialize_handle_status(self, h: MCPServerHandle) -> dict[str, Any]:
        ungraded = sum(
            1 for d in h.tool_descriptors.values() if not d.is_manually_graded
        )
        return {
            "owner_user_id": str(h.owner_user_id),
            "scope": h.scope,
            "connected": h.connected,
            "lazy_ready": h.lazy_ready,
            "transport": h.transport,
            "tools": list(h.tools),
            "tool_count": len(h.tool_descriptors),
            "ungraded_l3_count": ungraded,
            "target_agents": list(h.target_agents),
            "is_builtin": h.is_builtin,
            "revision": h.revision,
            "error": h.error,
        }

    def get_handle_status(
        self,
        server_name: str,
        *,
        owner_user_id: int = GLOBAL_MCP_OWNER_ID,
    ) -> dict[str, Any] | None:
        h = self._handles.get((owner_user_id, server_name))
        if h is None:
            return None
        return self._serialize_handle_status(h)

    def private_pool_summary(self) -> dict[str, int]:
        """Aggregate anonymous counts of tenant-private MCP servers (safe for public /health)."""
        active = 0
        lazy = 0
        for (owner_uid, _), h in self._handles.items():
            if owner_uid == GLOBAL_MCP_OWNER_ID:
                continue
            if h.connected:
                active += 1
            elif h.lazy_ready:
                lazy += 1
        return {
            "active_connections": active,
            "lazy_cached": lazy,
            "idle_ttl_seconds": int(self._settings.mcp_private_idle_ttl_seconds),
            "max_per_user": int(self._settings.mcp_max_private_servers_per_user),
        }

    def health_status(self) -> dict[str, dict[str, Any]]:
        """Public health summary exposing platform-global MCP servers ONLY (zero tenant leakage)."""
        result: dict[str, dict[str, Any]] = {}
        for (owner_uid, name), h in self._handles.items():
            if owner_uid != GLOBAL_MCP_OWNER_ID:
                continue
            result[name] = self._serialize_handle_status(h)
        if "weather" in result:
            result["weather"]["open_meteo_fallback"] = self._settings.weather_open_meteo_fallback
        return result

    async def call_mcp_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        user_id: int | None = None,
        owner_user_id: int | None = None,
    ) -> Any:
        if (
            owner_user_id is not None
            and user_id is not None
            and owner_user_id not in (GLOBAL_MCP_OWNER_ID, user_id)
        ):
            raise PermissionError("Cross-tenant MCP tool invocation denied")

        handle = self._resolve_handle(
            server_name, user_id=user_id, owner_user_id=owner_user_id
        )
        if handle is None:
            raise RuntimeError(f"MCP server '{server_name}' is not connected")

        # Transparent lazy reconnect for idle-evicted or peer-synced private MCP servers
        if (not handle.connected or handle.session is None) and handle.lazy_ready and handle.spec is not None:
            handle = await self.register_server(handle.spec, broadcast=False, force=True)

        if not handle.connected or handle.session is None:
            raise RuntimeError(f"MCP server '{server_name}' is not connected")

        handle.last_used_at = time.monotonic()
        timeout = (
            float(handle.spec.timeout_seconds)
            if handle.spec is not None and handle.spec.timeout_seconds
            else self._settings.mcp_call_timeout_seconds
        )
        res = await asyncio.wait_for(
            handle.session.call_tool(tool_name, arguments=arguments),
            timeout=timeout,
        )
        handle.last_used_at = time.monotonic()
        texts = [
            getattr(item, "text", str(item))
            for item in getattr(res, "content", [])
        ]
        combined = "\n".join(texts).strip()
        try:
            return json.loads(combined)
        except Exception:
            return combined

    async def query_12306_tickets(
        self,
        *,
        origin: str,
        destination: str,
        date_str: str,
        train_filter: str = "GD",
    ) -> dict[str, Any]:
        """Query live 12306 tickets via 12306-mcp; transparently report degraded mode if offline."""
        handle = self._handles[(GLOBAL_MCP_OWNER_ID, "12306")]
        if not handle.connected:
            return {
                "source": "unconfigured" if not self._settings.mcp_12306_enabled else "degraded",
                "origin": origin,
                "destination": destination,
                "date": date_str,
                "trains": [],
                "notice": (
                    "12306 MCP 当前未启用或未连接。可通过 /api/v1/mcp/servers 动态热接入或在 .env 设置 "
                    "MCP_12306_ENABLED=true，当前已为你准备好一键跳转 12306 查票入口。"
                    if not handle.error
                    else f"12306 MCP 连接异常：{handle.error}"
                ),
            }

        try:
            from_code = await self._resolve_12306_station_code(origin, handle.tools)
            to_code = await self._resolve_12306_station_code(destination, handle.tools)
            ticket_tool = _pick_tool(handle.tools, ["get-tickets", "query_tickets", "get_tickets"])
            if not ticket_tool:
                raise RuntimeError(f"No ticket tool found in 12306 MCP tools: {handle.tools}")

            payload = {
                "date": date_str,
                "fromStation": from_code or origin,
                "toStation": to_code or destination,
            }
            if train_filter:
                payload["trainFilterFlags"] = train_filter
            raw = await self.call_mcp_tool("12306", ticket_tool, payload)
            return {
                "source": "12306-mcp",
                "origin": origin,
                "destination": destination,
                "date": date_str,
                "from_station_code": from_code,
                "to_station_code": to_code,
                "raw_result": raw,
                "trains": _extract_trains_preview(raw),
            }
        except Exception as exc:
            logger.warning("12306 MCP query failed: %s", exc)
            return {
                "source": "degraded",
                "origin": origin,
                "destination": destination,
                "date": date_str,
                "trains": [],
                "notice": f"实时查询 12306 失败（{exc}），你可以点击卡片直接跳转 12306 App 查询。",
            }

    async def _resolve_12306_station_code(self, city_or_station: str, tools: list[str]) -> str | None:
        tool = _pick_tool(
            tools,
            ["get-station-code-of-citys", "get-station-code-by-names", "get_station_code"],
        )
        if not tool:
            return None
        arg_key = "citys" if "city" in tool else "stationNames"
        raw = await self.call_mcp_tool("12306", tool, {arg_key: city_or_station})
        if isinstance(raw, dict):
            val = raw.get(city_or_station)
            if isinstance(val, dict) and "station_code" in val:
                return str(val["station_code"])
            for item in raw.values():
                if isinstance(item, dict) and "station_code" in item:
                    return str(item["station_code"])
        if isinstance(raw, str):
            m = re.search(r'"station_code"\s*:\s*"([A-Z]{3})"', raw) or re.search(r"\b([A-Z]{3})\b", raw)
            if m:
                return m.group(1)
        return None

    async def query_weather(self, *, city: str, date_str: str | None = None) -> dict[str, Any]:
        """Query weather via Weather MCP if connected, otherwise fall back to keyless Open-Meteo."""
        handle = self._handles[(GLOBAL_MCP_OWNER_ID, "weather")]
        if handle.connected:
            tool = _pick_tool(handle.tools, ["get_forecast", "get-weather", "weather", "forecast"])
            if tool:
                try:
                    raw = await self.call_mcp_tool(
                        "weather", tool, {"city": city, "date": date_str or ""}
                    )
                    return {
                        "source": "weather-mcp",
                        "city": city,
                        "date": date_str,
                        "raw_result": raw,
                    }
                except Exception as exc:
                    logger.warning("Weather MCP failed, falling back: %s", exc)

        if not self._settings.weather_open_meteo_fallback:
            return {
                "source": "unconfigured",
                "city": city,
                "date": date_str,
                "notice": "天气 MCP 未连接且已关闭 Open-Meteo 降级。",
            }

        try:
            lat, lon = await self._resolve_city_coords(city)
            resp = await self._http.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                    "timezone": "Asia/Shanghai",
                    "forecast_days": 7,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            daily = data.get("daily", {})
            dates = daily.get("time", [])
            idx = dates.index(date_str) if date_str and date_str in dates else 0
            code = int(daily.get("weather_code", [0])[idx])
            tmax = daily.get("temperature_2m_max", [None])[idx]
            tmin = daily.get("temperature_2m_min", [None])[idx]
            rain_prob = daily.get("precipitation_probability_max", [0])[idx]
            condition, advice = _WMO_ZH.get(code, ("多云", "请关注临近天气变化"))
            return {
                "source": "open-meteo",
                "city": city,
                "date": dates[idx] if dates else date_str,
                "condition": condition,
                "temp_min_c": tmin,
                "temp_max_c": tmax,
                "rain_probability": rain_prob,
                "advice": advice,
                "is_alert": rain_prob >= 50 or code >= 61,
            }
        except Exception as exc:
            logger.warning("Open-Meteo weather lookup failed for %s: %s", city, exc)
            return {
                "source": "degraded",
                "city": city,
                "date": date_str,
                "notice": f"当前环境无法联网获取 {city} 实时天气（{exc}），部署到可联网环境或接入天气 MCP 后自动恢复。",
            }

    async def _resolve_city_coords(self, city: str) -> tuple[float, float]:
        clean = city.rstrip("市区县")
        if clean in _CITY_COORDS:
            return _CITY_COORDS[clean]
        resp = await self._http.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": clean, "count": 1, "language": "zh", "format": "json"},
        )
        resp.raise_for_status()
        results = resp.json().get("results") or []
        if not results:
            raise ValueError(f"City not found: {city}")
        return float(results[0]["latitude"]), float(results[0]["longitude"])


def _pick_tool(available: list[str], candidates: list[str]) -> str | None:
    lower_map = {t.lower(): t for t in available}
    for cand in candidates:
        if cand.lower() in lower_map:
            return lower_map[cand.lower()]
    for cand in candidates:
        for t in available:
            if cand.lower() in t.lower():
                return t
    return None


def _extract_trains_preview(raw: Any, limit: int = 8) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [item if isinstance(item, dict) else {"raw": str(item)} for item in raw[:limit]]
    if isinstance(raw, dict):
        for key in ("trains", "data", "tickets", "results"):
            val = raw.get(key)
            if isinstance(val, list):
                return [item if isinstance(item, dict) else {"raw": str(item)} for item in val[:limit]]
    if isinstance(raw, str) and raw.strip():
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        return [{"summary": line} for line in lines[:limit]]
    return []
