from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.connectors.boxim_client import BoxIMClient
from app.connectors.mcp_manager import MCPClientManager
from app.graph.registry import SubAgentRegistry
from app.memory.embeddings import EmbeddingService
from app.proactive.scheduler import NotificationHub


@dataclass
class GraphRuntimeDeps:
    """Trusted runtime dependencies injected strictly via LangGraph RunnableConfig (never LLM args)."""

    user_id: int
    conversation_id: int
    thread_id: str
    trace_id: str
    db: AsyncSession
    settings: Settings
    mcp: MCPClientManager
    registry: SubAgentRegistry
    hub: NotificationHub
    embedder: EmbeddingService | None = None
    boxim: BoxIMClient | None = None
    current_user_message_id: int | None = None


class AgentGraphState(TypedDict, total=False):
    user_message: str
    preferred_agent: str | None
    recent_messages: list[dict[str, Any]]
    session_summary_md: str
    followup_context: dict[str, Any]
    wiki_index: list[dict[str, Any]]
    connected_providers: list[str]
    user_policy: dict[str, Any]
    user_agents: list[dict[str, Any]]
    selected_agents: list[str]
    blackboard: dict[str, Any]
    final_agent_id: str
    final_content: str
    final_cards: list[dict[str, Any]]
