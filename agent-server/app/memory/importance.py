from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

# Explicit source authority hierarchy for conflict resolution (higher wins over lower)
SOURCE_AUTHORITY: dict[str, int] = {
    "user_edit": 100,
    "user_confirm": 95,
    "explicit_remember": 90,
    "boxim_webhook": 80,
    "legal_agent": 75,
    "secretary_agent": 75,
    "agent": 70,
    "auto_extract": 60,
    "llm_extract": 55,
    "compactor": 40,
    "noise": 20,
    "bench": 50,
}

# Default base importance by entity_type / source_tag
ENTITY_BASE_IMPORTANCE: dict[str, float] = {
    "user_profile": 0.95,
    "user_note": 0.90,
    "rental_case": 0.85,
    "travel_profile": 0.82,
    "session_summary": 0.55,
    "archive_note": 0.30,
}

_HALF_LIFE_DAYS = 14.0
_LN2 = math.log(2.0)


def get_source_authority(source_tag: str) -> int:
    return SOURCE_AUTHORITY.get((source_tag or "").strip(), 60)


def infer_base_importance(entity_type: str, source_tag: str = "agent") -> float:
    base = ENTITY_BASE_IMPORTANCE.get(entity_type, 0.70)
    auth = get_source_authority(source_tag)
    if auth >= 90:
        return min(1.0, max(base, 0.92))
    if auth <= 30:
        return min(base, 0.35)
    return base


def compute_memory_strength(
    *,
    importance: float,
    access_count: int,
    updated_utc: datetime,
    last_accessed_utc: datetime | None,
    now_utc: datetime,
) -> float:
    """Ebbinghaus-inspired memory retention score combining base importance, recency, and access reinforcement.

    Returns a bounded value in [0.0, 1.0]:
        strength = 0.65 * clamp(importance) + 0.35 * exp(-ln(2) * age_days / effective_half_life)
    where effective_half_life grows logarithmically with access_count.
    """
    imp = max(0.05, min(1.0, float(importance if importance is not None else 0.70)))
    ref_time = updated_utc
    if last_accessed_utc is not None:
        if last_accessed_utc.tzinfo is None:
            last_accessed_utc = last_accessed_utc.replace(tzinfo=UTC)
        if last_accessed_utc > ref_time:
            ref_time = last_accessed_utc
    age_days = max(0.0, (now_utc - ref_time).total_seconds() / 86400.0)
    reinforcement = 1.0 + math.log1p(max(0, int(access_count or 0)))
    effective_half_life = _HALF_LIFE_DAYS * reinforcement
    decay = math.exp(-_LN2 * age_days / effective_half_life)
    return 0.65 * imp + 0.35 * decay


def can_overwrite_field(
    existing_facts: dict[str, Any],
    field_name: str,
    incoming_source: str,
) -> tuple[bool, int, int]:
    """Check whether incoming_source has sufficient authority to overwrite field_name.

    Returns (allowed, existing_authority, incoming_authority).
    Equal or higher authority may update; strictly lower authority cannot silently clobber
    user-edited or explicitly remembered facts.
    """
    field_meta = existing_facts.get("_field_meta") or {}
    meta = field_meta.get(field_name) if isinstance(field_meta, dict) else None
    existing_auth = int(meta.get("authority", 60)) if isinstance(meta, dict) else 60
    incoming_auth = get_source_authority(incoming_source)
    return (incoming_auth >= existing_auth, existing_auth, incoming_auth)


def record_field_authority(
    facts: dict[str, Any],
    field_name: str,
    source_tag: str,
) -> None:
    meta_map = dict(facts.get("_field_meta") or {})
    meta_map[field_name] = {
        "source": source_tag,
        "authority": get_source_authority(source_tag),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    facts["_field_meta"] = meta_map
