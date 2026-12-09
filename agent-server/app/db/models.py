from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.utils.ids import next_id

PortableJSON = JSON().with_variant(JSONB(), "postgresql")


def utc_now() -> datetime:
    return datetime.now(UTC)


def default_policy_dict() -> dict:
    return {
        "train_lead_minutes": 120,
        "viewing_lead_minutes": 120,
        "rent_pay_lead_days": 3,
        "weather_mode": "alert_only",
        "muted_categories": [],
    }


class User(Base):
    __tablename__ = "pa_user"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    phone_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    nickname: Mapped[str] = mapped_column(String(64), nullable=False)
    avatar_url: Mapped[str] = mapped_column(String(512), default="")
    timezone: Mapped[str] = mapped_column(String(32), default="Asia/Shanghai")
    role: Mapped[str] = mapped_column(String(16), default="user", nullable=False)
    status: Mapped[int] = mapped_column(SmallInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class UserDevice(Base):
    __tablename__ = "pa_user_device"
    __table_args__ = (Index("idx_pa_device_user", "user_id", "is_active"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("pa_user.id", ondelete="CASCADE"), nullable=False
    )
    push_cid: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    app_version: Mapped[str] = mapped_column(String(32), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ExternalConnection(Base):
    __tablename__ = "pa_external_connection"
    __table_args__ = (UniqueConstraint("user_id", "provider", name="uk_pa_conn_user_provider"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("pa_user.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    scopes_json: Mapped[list] = mapped_column(PortableJSON, default=list)
    access_token_enc: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Conversation(Base):
    __tablename__ = "pa_conversation"
    __table_args__ = (
        Index("idx_pa_conv_user", "user_id", "updated_at"),
        Index("idx_pa_conv_user_agent", "user_id", "agent_key", "updated_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("pa_user.id", ondelete="CASCADE"), nullable=False
    )
    agent_key: Mapped[str] = mapped_column(String(48), default="supervisor", nullable=False)
    title: Mapped[str] = mapped_column(String(128), default="私人总管")
    thread_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Message(Base):
    __tablename__ = "pa_message"
    __table_args__ = (Index("idx_pa_msg_conv", "conversation_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("pa_conversation.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    agent_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    content: Mapped[str] = mapped_column(Text, default="")
    cards_json: Mapped[list] = mapped_column(PortableJSON, default=list)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class TaskBlackboardRecord(Base):
    __tablename__ = "pa_task_blackboard"
    __table_args__ = (Index("idx_pa_board_user", "user_id", "status", "updated_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    conversation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    root_goal: Mapped[str] = mapped_column(Text, nullable=False)
    state_json: Mapped[dict] = mapped_column(PortableJSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="RUNNING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class EntityWiki(Base):
    __tablename__ = "pa_entity_wiki"
    __table_args__ = (
        UniqueConstraint("user_id", "entity_type", "entity_key", name="uk_pa_wiki_user_entity"),
        Index("idx_pa_wiki_user_type", "user_id", "entity_type"),
        Index("idx_pa_wiki_user_ver_upd", "user_id", "updated_at", "version"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_key: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    summary_md: Mapped[str] = mapped_column(Text, nullable=False)
    facts_json: Mapped[dict] = mapped_column(PortableJSON, default=dict)
    embedding_json: Mapped[list | None] = mapped_column(PortableJSON, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    source_tags: Mapped[list] = mapped_column(PortableJSON, default=list)
    linked_keys: Mapped[list] = mapped_column(PortableJSON, default=list)
    importance: Mapped[float] = mapped_column(Float, default=0.7)
    access_count: Mapped[int] = mapped_column(Integer, default=0)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class UserWikiMeta(Base):
    """Per-user monotonic revision row for O(1) Wiki index freshness validation."""

    __tablename__ = "pa_user_wiki_meta"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger, default=1, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ApprovalRequest(Base):
    __tablename__ = "pa_approval_request"
    __table_args__ = (Index("idx_pa_approval_user", "user_id", "status", "expires_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    thread_id: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(32), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(8), nullable=False)
    action_summary: Mapped[str] = mapped_column(String(512), nullable=False)
    payload_json: Mapped[dict] = mapped_column(PortableJSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ProactiveReminder(Base):
    __tablename__ = "pa_proactive_reminder"
    __table_args__ = (
        UniqueConstraint("user_id", "dedup_key", name="uk_pa_reminder_user_dedup"),
        Index("idx_pa_reminder_scan", "status", "trigger_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(128), nullable=False)
    priority: Mapped[int] = mapped_column(SmallInteger, default=2)
    trigger_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[dict] = mapped_column(PortableJSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class TripItinerary(Base):
    __tablename__ = "pa_trip_itinerary"
    __table_args__ = (Index("idx_pa_trip_user_time", "user_id", "depart_time"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    trip_type: Mapped[str] = mapped_column(String(16), default="TRAIN_12306")
    train_no: Mapped[str] = mapped_column(String(16), nullable=False)
    depart_station: Mapped[str] = mapped_column(String(64), nullable=False)
    arrive_station: Mapped[str] = mapped_column(String(64), nullable=False)
    depart_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    arrive_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seat_info: Mapped[str] = mapped_column(String(64), default="")
    ticket_gate: Mapped[str] = mapped_column(String(32), default="")
    linked_entity: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="TEXT_PARSE")
    status: Mapped[str] = mapped_column(String(16), default="UPCOMING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class UserPolicy(Base):
    __tablename__ = "pa_user_policy"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("pa_user.id", ondelete="CASCADE"), primary_key=True
    )
    quiet_start: Mapped[str] = mapped_column(String(8), default="22:30")
    quiet_end: Mapped[str] = mapped_column(String(8), default="07:30")
    daily_push_cap: Mapped[int] = mapped_column(SmallInteger, default=3)
    policy_json: Mapped[dict] = mapped_column(PortableJSON, default=default_policy_dict)
    last_refined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_consolidated_msg_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ProactiveFeedback(Base):
    __tablename__ = "pa_proactive_feedback"
    __table_args__ = (Index("idx_pa_fb_nightly", "processed", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reminder_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    feedback_type: Mapped[str] = mapped_column(String(24), nullable=False)
    note: Mapped[str] = mapped_column(String(255), default="")
    processed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class WebhookEventLog(Base):
    __tablename__ = "pa_webhook_event_log"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="RECEIVED")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class SentinelAuditLog(Base):
    __tablename__ = "pa_sentinel_audit"
    __table_args__ = (Index("idx_pa_sentinel_user_time", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    agent_id: Mapped[str] = mapped_column(String(32), nullable=False)
    action_name: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    decision: Mapped[str] = mapped_column(String(24), nullable=False)  # ALLOW | REQUIRE_APPROVAL | DENY
    reason: Mapped[str] = mapped_column(String(512), default="")
    target_summary: Mapped[str] = mapped_column(String(512), default="")
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class CustomAgent(Base):
    """Per-user specialized Sub-Agent managed under Personal Supervisor."""

    __tablename__ = "pa_custom_agent"
    __table_args__ = (
        UniqueConstraint("user_id", "agent_key", name="uk_pa_agent_user_key"),
        Index("idx_pa_agent_user_enabled", "user_id", "is_enabled", "sort_order"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("pa_user.id", ondelete="CASCADE"), nullable=False
    )
    agent_key: Mapped[str] = mapped_column(String(48), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    role_title: Mapped[str] = mapped_column(String(160), default="")
    avatar_icon: Mapped[str] = mapped_column(String(32), default="auto_awesome")
    accent_color: Mapped[str] = mapped_column(String(16), default="#2563EB")
    engine_type: Mapped[str] = mapped_column(String(24), default="general")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    capabilities_json: Mapped[list] = mapped_column(PortableJSON, default=list)
    quick_prompts_json: Mapped[list] = mapped_column(PortableJSON, default=list)
    proactive_schedule_json: Mapped[dict] = mapped_column(PortableJSON, default=dict)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class GraphCheckpoint(Base):
    """Externalized LangGraph checkpoint storage (PostgreSQL / SQLite) for stateless horizontal scaling."""

    __tablename__ = "pa_langgraph_checkpoint"
    __table_args__ = (
        Index("idx_pa_ckpt_thread_ns", "thread_id", "checkpoint_ns", "checkpoint_id"),
    )

    thread_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(128), primary_key=True, default="")
    checkpoint_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    checkpoint_type: Mapped[str] = mapped_column(String(32), nullable=False)
    checkpoint_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    metadata_type: Mapped[str] = mapped_column(String(32), nullable=False)
    metadata_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class GraphCheckpointWrite(Base):
    """Pending task writes associated with a persisted LangGraph checkpoint."""

    __tablename__ = "pa_langgraph_write"
    __table_args__ = (
        Index("idx_pa_ckpt_write_lookup", "thread_id", "checkpoint_ns", "checkpoint_id"),
    )

    thread_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(128), primary_key=True, default="")
    checkpoint_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    idx: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel: Mapped[str] = mapped_column(String(128), nullable=False)
    value_type: Mapped[str] = mapped_column(String(32), nullable=False)
    value_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    task_path: Mapped[str] = mapped_column(String(256), default="")


class MCPServerConfig(Base):
    """Dynamic MCP server registry persisted in DB (replaces static-only .env MCP fields).

    Multi-tenant scoping via `owner_user_id`:
    - `0` (`GLOBAL_MCP_OWNER_ID`): platform-shared global MCP server (admin-managed).
    - `> 0`: tenant-private MCP server managed exclusively by that user.
    """

    __tablename__ = "pa_mcp_server_config"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "name", name="uk_pa_mcp_srv_owner_name"),
        Index("idx_pa_mcp_srv_owner_enabled", "owner_user_id", "is_enabled", "updated_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    owner_user_id: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    transport: Mapped[str] = mapped_column(String(24), default="streamable_http", nullable=False)
    command: Mapped[str] = mapped_column(String(256), default="")
    args_json: Mapped[list] = mapped_column(PortableJSON, default=list)
    url: Mapped[str] = mapped_column(String(512), default="")
    headers_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    env_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_agents_json: Mapped[list] = mapped_column(PortableJSON, default=list)
    default_risk_level: Mapped[str] = mapped_column(String(8), default="L3", nullable=False)
    timeout_seconds: Mapped[float] = mapped_column(Float, default=20.0, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class MCPToolPolicyRecord(Base):
    """Per-tool security grading & discovered JSON Schema cache for dynamic MCP tools.

    Scoped by `(owner_user_id, server_name, tool_name)` where `owner_user_id=0` is platform global.
    Any newly discovered tool with is_manually_graded=False defaults strictly to L3 (HITL approval).
    """

    __tablename__ = "pa_mcp_tool_policy"
    __table_args__ = (
        UniqueConstraint(
            "owner_user_id",
            "server_name",
            "tool_name",
            name="uk_pa_mcp_tool_owner_policy",
        ),
        Index("idx_pa_mcp_tool_owner_server", "owner_user_id", "server_name", "is_enabled"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, default=next_id)
    owner_user_id: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    server_name: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(8), default="L3", nullable=False)
    is_manually_graded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    input_schema_json: Mapped[dict] = mapped_column(PortableJSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )
