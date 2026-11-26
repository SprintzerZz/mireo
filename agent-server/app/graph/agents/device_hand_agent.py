from __future__ import annotations

import re
from typing import Any

from app.graph.state import GraphRuntimeDeps
from app.proactive.device_hand import DeviceHandHub
from app.schemas.cards import CardAction, CardPayload
from app.security.sentinel import SentinelGate
from app.utils.ids import next_id

_APP_PACKAGE_MAP: list[tuple[str, str, str]] = [
    ("12306", "com.MobileTicket", "铁路12306"),
    ("铁路", "com.MobileTicket", "铁路12306"),
    ("高德", "com.autonavi.minimap", "高德地图"),
    ("百度地图", "com.baidu.BaiduMap", "百度地图"),
    ("微信", "com.tencent.mm", "微信"),
    ("美团", "com.sankuai.meituan", "美团"),
    ("支付宝", "com.eg.android.AlipayGphone", "支付宝"),
    ("anyujia", "com.anyujia.app", "anyujia 租房 App"),
    ("安寓家", "com.anyujia.app", "anyujia 租房 App"),
    ("租房", "com.anyujia.app", "anyujia 租房 App"),
    ("盒子", "com.anyujia.app", "anyujia 租房 App"),
    ("设置", "com.android.settings", "系统设置"),
]

_TAP_RE = re.compile(r"(?:点击|点一下|点开|按一下)\s*[「「\"']?([\u4e00-\u9fffA-Za-z0-9_]{1,16})[」」\"']?")
_INPUT_RE = re.compile(r"(?:搜索|输入|填入)\s*[「「\"']?([\u4e00-\u9fffA-Za-z0-9_\-]{1,32})[」」\"']?")


async def run_device_hand_subagent(
    *,
    message: str,
    deps: GraphRuntimeDeps,
) -> dict[str, Any]:
    """Android Mobile Hand Sub-Agent: reads live UI tree (L1) or plans Sentinel-gated UI actions (L3)."""
    hub = deps.hub
    if not isinstance(hub, DeviceHandHub):
        return {
            "summary": "当前服务端未启用双向手机执行通道（DeviceHandHub）。",
            "artifacts": {},
            "cards": [],
            "pending_approvals": [],
        }

    # 1. Read-only inspection: read foreground screen UI tree (L1 -> Sentinel ALLOW)
    wants_read_screen = any(
        k in message for k in ("看屏幕", "当前屏幕", "当前界面", "屏幕上", "读取界面", "看看手机")
    ) and not any(k in message for k in ("打开", "点击", "输入", "搜索", "返回", "滑动"))

    if wants_read_screen:
        verdict = await SentinelGate.evaluate(
            deps.db,
            user_id=deps.user_id,
            agent_id="device_hand_agent",
            thread_id=deps.thread_id,
            trace_id=deps.trace_id,
            action_name="device.ui_tree",
            base_level="L1",
            summary=f"读取手机当前前台界面控件树（{message[:80]}）",
        )
        if verdict.decision == "DENY":
            return {
                "summary": f"Sentinel 安全网关拦截了该操作：{verdict.reason}",
                "artifacts": {"sentinel_decision": "DENY"},
                "cards": [],
                "pending_approvals": [],
            }

        res = await hub.invoke_device_command(
            user_id=deps.user_id,
            command="device.ui_tree",
            params={"max_nodes": 40},
            required_capability="accessibility_hand",
            timeout_seconds=10.0,
        )
        if not res.get("ok"):
            return {
                "summary": res.get("message") or f"无法读取手机界面：{res.get('error')}",
                "artifacts": {"device_result": res},
                "cards": [],
                "pending_approvals": [],
            }

        data = res.get("data") or {}
        pkg = data.get("package_name") or "未知应用"
        nodes = data.get("nodes") or []
        texts = [str(n.get("text") or n.get("desc") or "").strip() for n in nodes if isinstance(n, dict)]
        visible = [t for t in texts if t][:12]
        preview = "、".join(visible) if visible else "未检测到可见文字控件"
        return {
            "summary": f"已通过无障碍节点读取当前手机屏幕（前台应用：`{pkg}`）：\n可见元素：{preview}",
            "artifacts": {"ui_tree": data, "audit_id": str(verdict.audit_id)},
            "cards": [],
            "pending_approvals": [],
        }

    # 2. Mutating UI actions: build explicit step plan -> SentinelGate L3 approval
    plan_steps, human_desc = _build_action_plan(message)
    online_devices = hub.list_online_devices(deps.user_id)

    verdict = await SentinelGate.evaluate(
        deps.db,
        user_id=deps.user_id,
        agent_id="device_hand_agent",
        thread_id=deps.thread_id,
        trace_id=deps.trace_id,
        action_name="device.run_plan",
        base_level="L3",
        summary=human_desc,
        payload={
            "command": "device.run_plan",
            "steps": plan_steps,
            "raw_request": message[:240],
        },
    )

    if verdict.decision == "DENY":
        return {
            "summary": f"Sentinel 安全门禁已直接拒绝该手机操控请求：{verdict.reason}",
            "artifacts": {"sentinel_decision": "DENY", "audit_id": str(verdict.audit_id)},
            "cards": [],
            "pending_approvals": [],
        }

    approval = verdict.approval
    assert approval is not None
    online_hint = (
        f"当前在线设备：{online_devices[0]['device_id']}（点击确认后将立即下发执行）"
        if online_devices
        else "提示：当前未检测到在线 Android 长手节点，请先在手机端打开 Personal Agent App 并开启无障碍服务后再点确认。"
    )

    card = CardPayload(
        card_id=f"card_{next_id()}",
        card_type="approval_action_card",
        agent_id="device_hand_agent",
        title=f"Sentinel 审批 · 手机长手操控（{verdict.risk_level}）",
        severity=verdict.severity,
        data={
            "approval_id": str(approval.id),
            "audit_id": str(verdict.audit_id),
            "tool_name": "device.run_plan",
            "risk_level": verdict.risk_level,
            "reason": verdict.reason,
            "summary": f"{human_desc}\n{online_hint}",
            "steps": plan_steps,
            "device_online": bool(online_devices),
        },
        actions=[
            CardAction(type="approve", label="确认下发手机执行", approval_id=str(approval.id)),
            CardAction(type="reject", label="拒绝执行", approval_id=str(approval.id)),
        ],
    )
    return {
        "summary": (
            f"已为手机长手规划 {len(plan_steps)} 步操作：{human_desc}。\n"
            f"Sentinel 安全评估：{verdict.reason}，请在下方卡片确认后再下发手机执行。"
        ),
        "artifacts": {"steps": plan_steps, "approval_id": str(approval.id), "device_online": bool(online_devices)},
        "cards": [card.model_dump()],
        "pending_approvals": [{"approval_id": str(approval.id), "tool": "device.run_plan"}],
    }


def _build_action_plan(message: str) -> tuple[list[dict[str, Any]], str]:
    steps: list[dict[str, Any]] = []
    labels: list[str] = []

    for kw, pkg, app_label in _APP_PACKAGE_MAP:
        if kw in message and any(v in message for v in ("打开", "启动", "切到", "进入", "帮我")):
            steps.append({"command": "device.open_app", "params": {"package_name": pkg, "app_name": app_label}})
            labels.append(f"打开 {app_label}")
            break

    input_m = _INPUT_RE.search(message)
    if input_m:
        query = input_m.group(1).strip()
        steps.append({"command": "device.input_text", "params": {"text": query}})
        labels.append(f"输入「{query}」")

    tap_m = _TAP_RE.search(message)
    if tap_m:
        target = tap_m.group(1).strip()
        steps.append({"command": "device.tap", "params": {"text": target}})
        labels.append(f"点击「{target}」")

    if "返回" in message and "上一页" in message or "按返回" in message:
        steps.append({"command": "device.back", "params": {}})
        labels.append("返回上一页")
    elif any(k in message for k in ("下滑", "往下滑", "滚动")):
        steps.append({"command": "device.scroll", "params": {"direction": "down"}})
        labels.append("向下滚动页面")

    if not steps:
        steps.append({"command": "device.ui_tree", "params": {"max_nodes": 30}})
        labels.append(f"检查界面并准备执行：{message[:40]}")

    return steps, " → ".join(labels)
