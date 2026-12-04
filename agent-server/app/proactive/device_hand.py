from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import WebSocket

from app.db.models import utc_now
from app.proactive.scheduler import NotificationHub


@dataclass
class HandDeviceSession:
    user_id: int
    ws: WebSocket
    device_id: str
    platform: str = "android"
    capabilities: set[str] = field(default_factory=set)
    connected_at: datetime = field(default_factory=utc_now)


class DeviceHandHub(NotificationHub):
    """Bidirectional WebSocket hub supporting proactive pushes AND cross-node Android Hand RPC."""

    def __init__(self, cluster: Any | None = None) -> None:
        super().__init__(cluster=cluster)
        self._devices: dict[int, dict[WebSocket, HandDeviceSession]] = {}
        self._pending_cmds: dict[str, asyncio.Future[dict[str, Any]]] = {}

    async def connect_device(
        self,
        *,
        user_id: int,
        ws: WebSocket,
        device_id: str,
        platform: str = "android",
        capabilities: list[str] | None = None,
    ) -> HandDeviceSession:
        await self.connect(user_id, ws)
        session = HandDeviceSession(
            user_id=user_id,
            ws=ws,
            device_id=device_id,
            platform=platform,
            capabilities=set(capabilities or []),
        )
        self._devices.setdefault(user_id, {})[ws] = session
        return session

    def update_device_capabilities(
        self, user_id: int, ws: WebSocket, capabilities: list[str], platform: str | None = None
    ) -> None:
        dev = self._devices.get(user_id, {}).get(ws)
        if dev is None:
            return
        dev.capabilities = set(capabilities)
        if platform:
            dev.platform = platform

    def disconnect(self, user_id: int, ws: WebSocket) -> None:
        super().disconnect(user_id, ws)
        user_devs = self._devices.get(user_id)
        if user_devs is not None:
            user_devs.pop(ws, None)
            if not user_devs:
                self._devices.pop(user_id, None)

    def list_online_devices(self, user_id: int) -> list[dict[str, Any]]:
        devs = list(self._devices.get(user_id, {}).values())
        return [
            {
                "device_id": d.device_id,
                "platform": d.platform,
                "capabilities": sorted(d.capabilities),
                "connected_at": d.connected_at.isoformat(),
            }
            for d in devs
        ]

    def pick_hand_device(
        self, user_id: int, required_capability: str | None = None
    ) -> HandDeviceSession | None:
        devs = list(self._devices.get(user_id, {}).values())
        if not devs:
            return None
        if required_capability:
            for d in devs:
                if required_capability in d.capabilities:
                    return d
        return devs[0]

    def resolve_command_result(self, cmd_id: str, payload: dict[str, Any]) -> bool:
        fut = self._pending_cmds.pop(cmd_id, None)
        if fut is not None and not fut.done():
            fut.set_result(payload)
            return True
        return False

    async def resolve_command_result_distributed(
        self, cmd_id: str, payload: dict[str, Any]
    ) -> bool:
        if self.resolve_command_result(cmd_id, payload):
            return True
        if self._cluster is not None and self._cluster.is_distributed:
            await self._cluster.publish_bus_message(
                {"type": "device_rpc_res", "cmd_id": cmd_id, "payload": payload}
            )
            return True
        return False

    async def handle_cluster_message(self, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")
        if mtype == "user_push":
            await super().handle_cluster_message(msg)
            return
        if mtype == "device_rpc_req":
            user_id = int(msg["user_id"])
            required_cap = msg.get("required_capability")
            device = self.pick_hand_device(user_id, required_capability=required_cap)
            if device is None:
                return
            frame = {
                "event": "device_command",
                "cmd_id": str(msg["cmd_id"]),
                "command": str(msg["command"]),
                "params": dict(msg.get("params") or {}),
            }
            try:
                await device.ws.send_json(frame)
            except Exception as exc:
                self.disconnect(user_id, device.ws)
                if self._cluster is not None:
                    await self._cluster.publish_bus_message(
                        {
                            "type": "device_rpc_res",
                            "cmd_id": str(msg["cmd_id"]),
                            "payload": {"ok": False, "error": f"REMOTE_SEND_FAILED: {exc}"},
                        }
                    )
            return
        if mtype == "device_rpc_res" and msg.get("cmd_id"):
            self.resolve_command_result(str(msg["cmd_id"]), dict(msg.get("payload") or {}))

    async def invoke_device_command(
        self,
        *,
        user_id: int,
        command: str,
        params: dict[str, Any] | None = None,
        required_capability: str | None = "accessibility_hand",
        timeout_seconds: float = 15.0,
    ) -> dict[str, Any]:
        device = self.pick_hand_device(user_id, required_capability=required_capability)
        if device is None:
            # In multi-node Redis Pub/Sub mode, relay RPC to the peer node hosting this user's phone
            if self._cluster is not None and self._cluster.is_distributed:
                cmd_id = f"cmd_{uuid.uuid4().hex[:12]}"
                loop = asyncio.get_running_loop()
                fut: asyncio.Future[dict[str, Any]] = loop.create_future()
                self._pending_cmds[cmd_id] = fut
                await self._cluster.publish_bus_message(
                    {
                        "type": "device_rpc_req",
                        "user_id": user_id,
                        "cmd_id": cmd_id,
                        "command": command,
                        "params": params or {},
                        "required_capability": required_capability,
                    }
                )
                try:
                    result = await asyncio.wait_for(fut, timeout=timeout_seconds)
                    return {
                        "ok": bool(result.get("ok", True)),
                        "cmd_id": cmd_id,
                        "device_id": str(result.get("device_id") or "remote_peer_device"),
                        "data": result.get("data", {}),
                        "error": result.get("error"),
                    }
                except TimeoutError:
                    self._pending_cmds.pop(cmd_id, None)
                    return {
                        "ok": False,
                        "cmd_id": cmd_id,
                        "error": "NO_ONLINE_DEVICE_OR_TIMEOUT",
                        "message": f"未找到在线手机节点或跨节点执行 {command} 超时（>{timeout_seconds}s）。",
                    }
            return {
                "ok": False,
                "error": "NO_ONLINE_DEVICE",
                "message": "当前没有在线的手机执行节点，请先在 Android 手机上打开 Personal Agent App 并保持前台/后台在线。",
            }

        cmd_id = f"cmd_{uuid.uuid4().hex[:12]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_cmds[cmd_id] = fut

        frame = {
            "event": "device_command",
            "cmd_id": cmd_id,
            "command": command,
            "params": params or {},
        }
        try:
            await device.ws.send_json(frame)
            result = await asyncio.wait_for(fut, timeout=timeout_seconds)
            return {
                "ok": bool(result.get("ok", True)),
                "cmd_id": cmd_id,
                "device_id": device.device_id,
                "data": result.get("data", {}),
                "error": result.get("error"),
            }
        except TimeoutError:
            self._pending_cmds.pop(cmd_id, None)
            return {
                "ok": False,
                "cmd_id": cmd_id,
                "device_id": device.device_id,
                "error": "TIMEOUT",
                "message": f"手机节点执行 {command} 超时（>{timeout_seconds}s）。",
            }
        except Exception as exc:
            self._pending_cmds.pop(cmd_id, None)
            self.disconnect(user_id, device.ws)
            return {
                "ok": False,
                "cmd_id": cmd_id,
                "error": "SEND_FAILED",
                "message": f"向手机节点下发指令失败：{exc}",
            }
