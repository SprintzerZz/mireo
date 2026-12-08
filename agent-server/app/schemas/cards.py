from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

CardType = Literal[
    "oauth_connect_card",
    "legal_risk_card",
    "train_plan_card",
    "weather_brief_card",
    "approval_action_card",
    "reminder_card",
    "agent_handoff_card",
]

SeverityLevel = Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]


class CardAction(BaseModel):
    type: Literal[
        "deeplink",
        "oauth",
        "approve",
        "reject",
        "prompt",
        "feedback",
        "evidence_confirm",
        "handoff",
    ]
    label: str
    url: str | None = None
    text: str | None = None
    approval_id: str | None = None
    reminder_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class CardPayload(BaseModel):
    card_id: str
    card_type: CardType
    agent_id: str
    title: str
    severity: SeverityLevel = "INFO"
    data: dict[str, Any] = Field(default_factory=dict)
    actions: list[CardAction] = Field(default_factory=list)
    feedback_enabled: bool = False


class AgentAssignment(BaseModel):
    task_id: str = ""
    agent_id: str
    objective: str
    allowed_scopes: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    required_facts: list[str] = Field(default_factory=list)
    wave_index: int = 0
    status: Literal["pending", "running", "waiting_approval", "done", "degraded", "failed"] = "pending"
    summary: str | None = None
    output_artifacts: dict[str, Any] = Field(default_factory=dict)


class TaskBlackboard(BaseModel):
    task_id: str
    user_id: int
    root_goal: str
    shared_facts: dict[str, Any] = Field(default_factory=dict)
    assignments: list[AgentAssignment] = Field(default_factory=list)
    execution_waves: list[list[str]] = Field(default_factory=list)
    pending_approvals: list[dict[str, Any]] = Field(default_factory=list)
    cards: list[CardPayload] = Field(default_factory=list)


# --- API Request / Response DTOs ---


class DevLoginRequest(BaseModel):
    phone: str = Field(default="13800138000", min_length=4, max_length=32)
    nickname: str = Field(default="测试用户", min_length=1, max_length=64)


class DevLoginResponse(BaseModel):
    user_id: str
    nickname: str
    access_token: str
    token_type: str = "Bearer"


class DeviceBindRequest(BaseModel):
    push_cid: str = Field(..., min_length=4, max_length=128)
    platform: Literal["android", "ios", "harmony"]
    app_version: str = ""


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    conversation_id: int | None = None
    preferred_agent: str | None = None


class ChatResponse(BaseModel):
    conversation_id: str
    message_id: str
    trace_id: str
    agent_id: str
    content: str
    cards: list[CardPayload] = Field(default_factory=list)
    blackboard_id: str | None = None


class SmsParseRequest(BaseModel):
    raw_text: str = Field(..., min_length=6, max_length=2000)
    linked_entity: str | None = None


class TripItemResponse(BaseModel):
    id: str
    train_no: str
    depart_station: str
    arrive_station: str
    depart_time: datetime
    arrive_time: datetime | None = None
    seat_info: str = ""
    ticket_gate: str = ""
    status: str


class SmsParseResponse(BaseModel):
    trip: TripItemResponse
    reminder_id: str
    reminder_trigger_at: datetime
    cards: list[CardPayload] = Field(default_factory=list)


class ReminderFeedbackRequest(BaseModel):
    feedback_type: Literal["done", "snooze", "remind_earlier", "mute_category", "ignored"]
    note: str = Field(default="", max_length=255)


class UserPolicyPatchRequest(BaseModel):
    quiet_start: str | None = None
    quiet_end: str | None = None
    daily_push_cap: int | None = Field(default=None, ge=0, le=20)
    train_lead_minutes: int | None = Field(default=None, ge=15, le=720)
    viewing_lead_minutes: int | None = Field(default=None, ge=15, le=720)
    rent_pay_lead_days: int | None = Field(default=None, ge=1, le=15)
    weather_mode: Literal["all", "alert_only", "off"] | None = None


class WikiUpsertRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=128)
    summary_md: str = Field(..., min_length=1, max_length=8000)
    facts_json: dict[str, Any] = Field(default_factory=dict)
    linked_keys: list[str] | None = None


class WikiLinkCreateRequest(BaseModel):
    source_ref: str = Field(..., min_length=3, max_length=164)
    target_ref: str = Field(..., min_length=3, max_length=164)
    bidirectional: bool = True


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
