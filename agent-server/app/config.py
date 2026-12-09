from __future__ import annotations

import shlex
from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    cors_origins: str = "*"

    # Storage & Cache
    database_url: str = "sqlite+aiosqlite:///./personal_agent_dev.db"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    redis_url: str = "redis://localhost:6379/0"
    redis_enabled: bool = False
    redis_ws_channel: str = "pa:ws:broadcast"
    redis_mcp_channel: str = "pa:mcp:config"
    node_id: str = ""

    # LangGraph Checkpointer ("auto" -> PG if postgresql, Redis if redis_enabled, else BoundedMemory)
    checkpointer_backend: Literal["auto", "postgres", "redis", "memory"] = "auto"
    checkpointer_redis_ttl_seconds: int = 604800
    checkpointer_memory_max_threads: int = 512

    # Per-User Token Bucket Rate Limiting (protects LLM quota)
    rate_limit_enabled: bool = True
    rate_limit_chat_capacity: int = 20
    rate_limit_chat_refill_per_sec: float = 0.5

    # Auth & Security
    jwt_secret: str = "dev-only-change-me-in-production-32bytes-min"
    jwt_expire_hours: int = 168
    token_encryption_key: str = ""
    allow_dev_login: bool = True
    admin_user_ids: str = ""

    # LLM Multi-tier Routing (Cloud OpenAI-compatible / DashScope OR Local Tarkh / llama.cpp)
    llm_provider: Literal["cloud", "local_tarkh", "local_llama"] = "cloud"
    llm_api_key: str = ""
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_primary_model: str = "qwen-plus"
    llm_fast_model: str = "qwen-turbo"
    llm_timeout_seconds: float = 30.0

    # On-Device / Local Offline LLM (Tarkh quanta_core USB-C / loopback OpenAI-compatible server, default 256E-Q2-PV)
    local_llm_base_url: str = "http://127.0.0.1:18099/v1"
    local_llm_model: str = "Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV"
    local_llm_api_key: str = "tarkh-local"
    local_llm_timeout_seconds: float = 90.0
    local_llm_allow_non_loopback: bool = False

    # Memory, Embeddings & Nightly Consolidation
    embedding_enabled: bool = False
    embedding_model: str = "text-embedding-v3"
    embedding_dimensions: int = 1024
    memory_history_limit: int = 12
    memory_compact_threshold: int = 20
    memory_compact_step: int = 8
    memory_wiki_top_k: int = 6
    memory_wiki_max_k: int = 10
    memory_token_budget: int = 2048
    memory_adaptive_top_k: bool = True
    memory_max_cache_mb: int = 256
    supervisor_max_parallel_agents: int = 4
    nightly_consolidation_hour: int = 2
    nightly_consolidation_minute: int = 15

    # 12306 MCP
    mcp_12306_enabled: bool = False
    mcp_12306_transport: Literal["stdio", "streamable_http", "sse"] = "stdio"
    mcp_12306_command: str = "npx"
    mcp_12306_args: str = "-y 12306-mcp"
    mcp_12306_url: str = "http://localhost:8081/mcp"
    mcp_call_timeout_seconds: float = 20.0

    # Weather MCP & Open-Meteo fallback
    mcp_weather_enabled: bool = False
    mcp_weather_transport: Literal["stdio", "streamable_http", "sse"] = "streamable_http"
    mcp_weather_command: str = ""
    mcp_weather_args: str = ""
    mcp_weather_url: str = ""
    weather_open_meteo_fallback: bool = True
    mcp_allow_dynamic_stdio: bool = False
    mcp_max_private_servers_per_user: int = 5
    mcp_private_idle_ttl_seconds: int = 600
    mcp_ssrf_protection_enabled: bool = True

    # anyujia Open Platform (Phase 2 integration)
    boxim_base_url: str = "http://localhost:8888"
    boxim_oauth_authorize_url: str = "anyujia://oauth/authorize"
    boxim_oauth_web_consent_url: str = "http://10.0.2.2:8888/open/oauth/consent"
    boxim_oauth_client_id: str = "personal-agent-mobile"
    boxim_oauth_client_secret: str = "dev-personal-agent-secret"
    boxim_oauth_redirect_uri: str = "personalagent://oauth/boxim/callback"
    boxim_webhook_secret: str = "dev-boxim-webhook-secret"

    # Proactive Scheduler
    scheduler_enabled: bool = True
    scheduler_interval_seconds: int = 30
    scheduler_lock_ttl_seconds: int = 25
    nightly_lock_ttl_seconds: int = 1800

    @property
    def is_local_llm(self) -> bool:
        return self.llm_provider in ("local_tarkh", "local_llama")

    @property
    def llm_enabled(self) -> bool:
        if self.is_local_llm:
            return bool(self.local_llm_base_url.strip())
        return bool(self.llm_api_key.strip())

    @property
    def effective_llm_base_url(self) -> str:
        return self.local_llm_base_url if self.is_local_llm else self.llm_base_url

    @property
    def effective_llm_api_key(self) -> str:
        if self.is_local_llm:
            return self.local_llm_api_key.strip() or "tarkh-local"
        return self.llm_api_key

    @property
    def effective_llm_timeout_seconds(self) -> float:
        return self.local_llm_timeout_seconds if self.is_local_llm else self.llm_timeout_seconds

    @property
    def cors_origin_list(self) -> list[str]:
        if self.cors_origins.strip() == "*":
            return ["*"]
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def mcp_12306_arg_list(self) -> list[str]:
        return shlex.split(self.mcp_12306_args) if self.mcp_12306_args.strip() else []

    @property
    def admin_user_id_set(self) -> set[int]:
        out: set[int] = set()
        for tok in self.admin_user_ids.split(","):
            raw = tok.strip()
            if raw.isdigit():
                out.add(int(raw))
        return out

    @property
    def mcp_weather_arg_list(self) -> list[str]:
        return shlex.split(self.mcp_weather_args) if self.mcp_weather_args.strip() else []


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
