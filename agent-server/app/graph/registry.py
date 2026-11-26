from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

PermissionLevel = Literal["L0_READ_PUBLIC", "L1_READ_PRIVATE", "L2_WRITE_LOCAL", "L3_WRITE_EXTERNAL"]


class ToolPolicy(BaseModel):
    name: str
    description: str
    permission_level: PermissionLevel


class SubAgentManifest(BaseModel):
    agent_id: str
    display_name: str
    description: str
    required_connectors: list[str] = Field(default_factory=list)
    tools: list[ToolPolicy] = Field(default_factory=list)
    card_types: list[str] = Field(default_factory=list)
    phase_status: Literal["ACTIVE", "PREVIEW"] = "ACTIVE"


class SubAgentRegistry:
    """Dynamic registry of pluggable Sub-Agents; keeps Supervisor catalog prompts compact."""

    def __init__(self) -> None:
        self._agents: dict[str, SubAgentManifest] = {}

    def register(self, manifest: SubAgentManifest) -> None:
        self._agents[manifest.agent_id] = manifest

    def get(self, agent_id: str) -> SubAgentManifest | None:
        return self._agents.get(agent_id)

    def list_all(self) -> list[SubAgentManifest]:
        return list(self._agents.values())

    def compact_catalog_text(self) -> str:
        lines = []
        for m in self._agents.values():
            lines.append(f"- {m.agent_id} ({m.display_name}): {m.description}")
        return "\n".join(lines)


def build_default_registry() -> SubAgentRegistry:
    reg = SubAgentRegistry()
    reg.register(
        SubAgentManifest(
            agent_id="secretary_agent",
            display_name="秘书助手",
            description="负责 12306 高铁车次/余票查询、12306 购票短信解析建行程、天气预报与穿衣/通勤提醒、个人日程管理。",
            required_connectors=[],
            tools=[
                ToolPolicy(
                    name="mcp_12306_query",
                    description="通过 12306 MCP 查询高铁/动车车次与余票",
                    permission_level="L0_READ_PUBLIC",
                ),
                ToolPolicy(
                    name="mcp_weather_query",
                    description="查询目标城市天气与出行建议",
                    permission_level="L0_READ_PUBLIC",
                ),
                ToolPolicy(
                    name="parse_12306_sms",
                    description="解析 12306 购票短信并自动创建发车提醒",
                    permission_level="L2_WRITE_LOCAL",
                ),
                ToolPolicy(
                    name="sync_system_calendar",
                    description="将行程或提醒写入手机系统日历（需用户卡片确认）",
                    permission_level="L2_WRITE_LOCAL",
                ),
            ],
            card_types=["train_plan_card", "weather_brief_card", "reminder_card", "approval_action_card"],
            phase_status="ACTIVE",
        )
    )
    reg.register(
        SubAgentManifest(
            agent_id="legal_agent",
            display_name="法律助手",
            description="连接授权的租房 App (box-im)，综合房东脱敏信用、房源、合同条款与私聊记录进行法律风险分析。",
            required_connectors=["boxim"],
            tools=[
                ToolPolicy(
                    name="boxim_fetch_evidence_bundle",
                    description="拉取授权租房合同、房源、私聊与脱敏房东信用四维证据包",
                    permission_level="L1_READ_PRIVATE",
                ),
                ToolPolicy(
                    name="rental_legal_audit",
                    description="执行租房合同冲突核验与民法典法规比对",
                    permission_level="L1_READ_PRIVATE",
                ),
            ],
            card_types=["oauth_connect_card", "legal_risk_card"],
            phase_status="ACTIVE",
        )
    )
    reg.register(
        SubAgentManifest(
            agent_id="device_hand_agent",
            display_name="手机长手",
            description="通过 Android 无障碍节点读取当前屏幕界面，或在 Sentinel 审批确认后替用户在手机上打开 App、点击按钮与输入文字。",
            required_connectors=["android_hand"],
            tools=[
                ToolPolicy(
                    name="device.ui_tree",
                    description="读取当前手机前台应用与无障碍控件树快照",
                    permission_level="L1_READ_PRIVATE",
                ),
                ToolPolicy(
                    name="device.run_plan",
                    description="经 Sentinel 审批后在 Android 手机上执行打开 App/点击/输入/滚动动作序列",
                    permission_level="L3_WRITE_EXTERNAL",
                ),
            ],
            card_types=["approval_action_card"],
            phase_status="ACTIVE",
        )
    )
    return reg
