from __future__ import annotations

from typing import Literal

from langchain_openai import ChatOpenAI

from app.config import Settings

ModelTier = Literal["P0_PRIMARY", "P2_FAST"]


def get_chat_model(settings: Settings, tier: ModelTier = "P0_PRIMARY") -> ChatOpenAI | None:
    """Return configured OpenAI-compatible chat model, or None when running in key-free base mode."""
    if not settings.llm_enabled:
        return None
    model_name = settings.llm_primary_model if tier == "P0_PRIMARY" else settings.llm_fast_model
    return ChatOpenAI(
        model=model_name,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout=settings.llm_timeout_seconds,
        temperature=0.2,
    )
