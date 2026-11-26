from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import Settings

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


@dataclass
class MCPServerHandle:
    name: str
    connected: bool = False
    transport: str = "disabled"
    tools: list[str] = field(default_factory=list)
    error: str | None = None
    session: Any = None


class MCPClientManager:
    """Manages persistent MCP client sessions (12306-mcp, weather-mcp) with graceful degradation."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._stack = AsyncExitStack()
        self._handles: dict[str, MCPServerHandle] = {
            "12306": MCPServerHandle(name="12306"),
            "weather": MCPServerHandle(name="weather"),
        }
        self._http = httpx.AsyncClient(timeout=settings.mcp_call_timeout_seconds)

    async def startup(self) -> None:
        if self._settings.mcp_12306_enabled:
            await self._connect_mcp(
                name="12306",
                transport=self._settings.mcp_12306_transport,
                command=self._settings.mcp_12306_command,
                args=self._settings.mcp_12306_arg_list,
                url=self._settings.mcp_12306_url,
            )
        if self._settings.mcp_weather_enabled:
            await self._connect_mcp(
                name="weather",
                transport=self._settings.mcp_weather_transport,
                command=self._settings.mcp_weather_command,
                args=self._settings.mcp_weather_arg_list,
                url=self._settings.mcp_weather_url,
            )

    async def shutdown(self) -> None:
        await self._http.aclose()
        await self._stack.aclose()

    def health_status(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for name, h in self._handles.items():
            result[name] = {
                "connected": h.connected,
                "transport": h.transport,
                "tools": h.tools,
                "error": h.error,
            }
        result["weather"]["open_meteo_fallback"] = self._settings.weather_open_meteo_fallback
        return result

    async def _connect_mcp(
        self,
        *,
        name: str,
        transport: str,
        command: str,
        args: list[str],
        url: str,
    ) -> None:
        handle = self._handles[name]
        handle.transport = transport
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client

            if transport == "stdio":
                if not command:
                    raise ValueError(f"MCP '{name}' stdio command is empty")
                params = StdioServerParameters(command=command, args=args)
                read, write = await self._stack.enter_async_context(stdio_client(params))
            elif transport == "streamable_http":
                from mcp.client.streamable_http import streamablehttp_client

                read, write, _ = await self._stack.enter_async_context(streamablehttp_client(url))
            elif transport == "sse":
                from mcp.client.sse import sse_client

                read, write = await self._stack.enter_async_context(sse_client(url))
            else:
                raise ValueError(f"Unsupported MCP transport: {transport}")

            session = await self._stack.enter_async_context(ClientSession(read, write))
            await asyncio.wait_for(session.initialize(), timeout=self._settings.mcp_call_timeout_seconds)
            listed = await asyncio.wait_for(
                session.list_tools(), timeout=self._settings.mcp_call_timeout_seconds
            )
            handle.session = session
            handle.tools = [t.name for t in listed.tools]
            handle.connected = True
            handle.error = None
            logger.info("Connected MCP '%s' (%s) with %d tools", name, transport, len(handle.tools))
        except Exception as exc:
            handle.connected = False
            handle.error = str(exc)
            logger.warning("Failed to connect MCP '%s': %s", name, exc)

    async def call_mcp_tool(self, server_name: str, tool_name: str, arguments: dict[str, Any]) -> Any:
        handle = self._handles.get(server_name)
        if not handle or not handle.connected or handle.session is None:
            raise RuntimeError(f"MCP server '{server_name}' is not connected")
        res = await asyncio.wait_for(
            handle.session.call_tool(tool_name, arguments=arguments),
            timeout=self._settings.mcp_call_timeout_seconds,
        )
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
        handle = self._handles["12306"]
        if not handle.connected:
            return {
                "source": "unconfigured" if not self._settings.mcp_12306_enabled else "degraded",
                "origin": origin,
                "destination": destination,
                "date": date_str,
                "trains": [],
                "notice": (
                    "12306 MCP 当前未启用或未连接。请在 .env 设置 MCP_12306_ENABLED=true "
                    "（本机自动通过 npx -y 12306-mcp 启动，或用 docker compose --profile mcp 启动独立服务），"
                    "当前已为你准备好一键跳转 12306 查票入口。"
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
            import re

            m = re.search(r'"station_code"\s*:\s*"([A-Z]{3})"', raw) or re.search(r"\b([A-Z]{3})\b", raw)
            if m:
                return m.group(1)
        return None

    async def query_weather(self, *, city: str, date_str: str | None = None) -> dict[str, Any]:
        """Query weather via Weather MCP if connected, otherwise fall back to keyless Open-Meteo."""
        handle = self._handles["weather"]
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
