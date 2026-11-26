from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.idempotency import dialect_insert
from app.db.models import EntityWiki, utc_now
from app.graph.llm import get_chat_model
from app.memory.embeddings import EmbeddingService
from app.memory.importance import (
    can_overwrite_field,
    infer_base_importance,
    record_field_authority,
)
from app.memory.wiki_store import (
    bump_user_wiki_revision,
    get_entity_page,
    sync_pgvector_embedding,
)
from app.security.crypto import mask_pii
from app.utils.ids import next_id

logger = logging.getLogger(__name__)

_CITIES = (
    "北京", "上海", "广州", "深圳", "杭州", "南京", "苏州", "成都", "武汉",
    "西安", "重庆", "天津", "长沙", "郑州", "合肥", "青岛", "厦门", "宁波",
    "无锡", "济南", "沈阳", "大连", "哈尔滨", "福州", "昆明", "南宁", "太原",
)
_CITY_ALT = "|".join(_CITIES)

_HOME_CITY_RE = re.compile(
    rf"(?:我(?:现在|目前|平时|最近)?(?:住|搬到|搬去|定居|生活|常驻|工作|上班|在)(?:在|到|去)?|"
    rf"常驻(?:城市)?[:：为是]?)\s*({_CITY_ALT})(?:市)?"
)
_NEGATION_BEFORE_RE = re.compile(r"(?:不是|并非|并不|没|没有|不再|不住|不打算|并不是)$")
_DISTRICT_AFTER_CITY_RE = re.compile(r"^\s*([\u4e00-\u9fff]{2,4}(?:新区|区|县))")
_DISTRICT_IN_TEXT_RE = re.compile(rf"(?:{_CITY_ALT})?(?:市)?([\u4e00-\u9fff]{{2,3}}(?:新区|区|县))")
_BUDGET_RE = re.compile(
    r"(?:租房预算|月租预算|房租预算|预算|月租(?:不超过|以内|上限)?)\s*(?:大概|大约|在|是|为|不超过)?\s*(\d{3,5})\s*(?:元|块|以内|左右)?"
)
_FAV_STATION_RE = re.compile(r"(?:常用|一般从|平时从|经常从)\s*([\u4e00-\u9fff]{2,6}站)")

_RENT_REQUIREMENT_KEYWORDS = (
    ("不要隔断", "不要隔断房"),
    ("有电梯", "需要电梯"),
    ("近地铁", "近地铁"),
    ("地铁旁", "近地铁"),
    ("养宠", "允许养宠物"),
    ("民水民电", "民水民电"),
    ("押一付一", "倾向押一付一"),
    ("朝南", "主卧/客厅朝南"),
)


@dataclass(slots=True)
class ExtractedFactUpdate:
    entity_type: str
    entity_key: str
    title: str
    facts: dict[str, Any] = field(default_factory=dict)
    source_tag: str = "auto_extract"


def _is_negated(text: str, match_start: int) -> bool:
    prefix = text[max(0, match_start - 8) : match_start].strip()
    return bool(_NEGATION_BEFORE_RE.search(prefix))


def extract_implicit_facts_rules(text: str) -> list[ExtractedFactUpdate]:
    """Fast zero-LLM deterministic extractor with negation guard for implicit user facts."""
    if not text or not text.strip():
        return []
    updates: list[ExtractedFactUpdate] = []

    # 1. Home city & living district -> user_profile:default (negation-safe)
    profile_facts: dict[str, Any] = {}
    home_m = _HOME_CITY_RE.search(text)
    if home_m and not _is_negated(text, home_m.start()) and not re.search(
        r"(?:不是|并非|并不|不再|没)(?:住|生活|常驻|定居|工作|在)",
        text[max(0, home_m.start() - 4) : home_m.start() + 6],
    ):
        profile_facts["home_city"] = home_m.group(1)
        dist_m = _DISTRICT_AFTER_CITY_RE.search(text[home_m.end() : home_m.end() + 8])
        if dist_m:
            profile_facts["district"] = dist_m.group(1)
    if profile_facts:
        updates.append(
            ExtractedFactUpdate(
                entity_type="user_profile",
                entity_key="default",
                title="个人基础画像",
                facts=profile_facts,
            )
        )

    # 2. Rental preferences -> rental_case:preferences
    rental_facts: dict[str, Any] = {}
    budget_m = _BUDGET_RE.search(text)
    if budget_m and not _is_negated(text, budget_m.start()):
        val = int(budget_m.group(1))
        if 300 <= val <= 50000:
            rental_facts["budget_max"] = val
    if "整租" in text and "不整租" not in text and "不是整租" not in text:
        rental_facts["rent_type"] = "整租"
    elif "合租" in text and "不合租" not in text and "不要合租" not in text:
        rental_facts["rent_type"] = "合租"
    reqs = [label for kw, label in _RENT_REQUIREMENT_KEYWORDS if kw in text]
    if reqs:
        rental_facts["requirements"] = sorted(set(reqs))
    if any(k in text for k in ("租房", "找房", "看房")):
        for c in _CITIES:
            if c in text:
                rental_facts["target_city"] = c
                break
        dist_m = _DISTRICT_IN_TEXT_RE.search(text)
        if dist_m:
            rental_facts["target_district"] = dist_m.group(1)
    if rental_facts:
        updates.append(
            ExtractedFactUpdate(
                entity_type="rental_case",
                entity_key="preferences",
                title="租房偏好与预算",
                facts=rental_facts,
            )
        )

    # 3. Travel / 12306 preferences -> travel_profile:preferences
    travel_facts: dict[str, Any] = {}
    if "靠窗" in text and "不靠窗" not in text:
        travel_facts["seat_pref"] = "靠窗"
    elif ("靠过道" in text or "过道" in text) and "不要过道" not in text:
        travel_facts["seat_pref"] = "靠过道"
    for cls in ("商务座", "一等座", "二等座"):
        if cls in text:
            travel_facts["seat_class"] = cls
            break
    if any(k in text for k in ("不坐早班", "讨厌红眼", "不想太早出发", "不要太早的车")):
        travel_facts["avoid_early_train"] = True
    st_m = _FAV_STATION_RE.search(text)
    if st_m:
        travel_facts["favorite_station"] = st_m.group(1)
    if travel_facts:
        updates.append(
            ExtractedFactUpdate(
                entity_type="travel_profile",
                entity_key="preferences",
                title="出行与高铁偏好",
                facts=travel_facts,
            )
        )

    return updates


async def extract_implicit_facts_llm(
    text: str, settings: Settings
) -> list[ExtractedFactUpdate]:
    """Optional P2_FAST LLM extractor for nuanced preferences when LLM_API_KEY is configured."""
    llm = get_chat_model(settings, tier="P2_FAST")
    if llm is None or len(text.strip()) < 6:
        return []

    safe_text = mask_pii(text)
    prompt = (
        "从用户这句话中抽取值得长期记住的个人稳定事实/偏好（如常驻城市、租房预算/户型偏好、高铁座位/作息偏好）。\n"
        "如果没有明确长期事实，返回空数组 []。不要猜测或编造。\n"
        "严格输出 JSON 数组，每项格式："
        '{"entity_type":"user_profile|rental_case|travel_profile","entity_key":"default|preferences","title":"...","facts":{...}}\n'
        f"用户消息：{safe_text}"
    )
    try:
        resp = await llm.ainvoke(prompt)
        raw = str(resp.content).strip()
        start, end = raw.find("["), raw.rfind("]")
        if start == -1 or end == -1:
            return []
        items = json.loads(raw[start : end + 1])
        out: list[ExtractedFactUpdate] = []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("facts"), dict):
                continue
            etype = str(item.get("entity_type", "")).strip()
            ekey = str(item.get("entity_key", "")).strip()
            if etype not in {"user_profile", "rental_case", "travel_profile"} or not ekey:
                continue
            out.append(
                ExtractedFactUpdate(
                    entity_type=etype,
                    entity_key=ekey,
                    title=str(item.get("title") or etype),
                    facts=item["facts"],
                    source_tag="llm_extract",
                )
            )
        return out
    except Exception as exc:
        logger.debug("LLM implicit fact extraction skipped: %s", exc)
        return []


def render_facts_markdown(title: str, facts: dict[str, Any]) -> str:
    label_map = {
        "home_city": "常驻城市",
        "district": "所在区域",
        "budget_max": "租房预算上限(元/月)",
        "rent_type": "租房方式",
        "target_city": "意向租房城市",
        "target_district": "意向租房区域",
        "requirements": "租房硬性要求",
        "seat_pref": "座位偏好",
        "seat_class": "席别偏好",
        "avoid_early_train": "避开早班/红眼车",
        "favorite_station": "常用出发站",
    }
    lines: list[str] = []
    for k, v in facts.items():
        if k.startswith("_") or v is None or v == "":
            continue
        label = label_map.get(k, k)
        if isinstance(v, list):
            val_str = "、".join(str(x) for x in v)
        elif isinstance(v, bool):
            val_str = "是" if v else "否"
        else:
            val_str = str(v)
        lines.append(f"- {label}：{val_str}")
    return "\n".join(lines) if lines else f"- {title}（已初始化）"


async def apply_extracted_facts(
    db: AsyncSession,
    *,
    user_id: int,
    updates: list[ExtractedFactUpdate],
    embedder: EmbeddingService | None = None,
) -> tuple[list[EntityWiki], list[dict[str, Any]]]:
    """Merge extracted facts into EntityWiki with authority-gated conflict resolution,
    CAS optimistic locking, O(1) revision bump, and incremental cache patching.
    """
    from app.memory.retrieval import patch_wiki_cache_page

    touched: list[EntityWiki] = []
    conflicts: list[dict[str, Any]] = []

    for upd in updates:
        if not upd.facts:
            continue

        for _attempt in range(4):
            existing = await get_entity_page(
                db,
                user_id=user_id,
                entity_type=upd.entity_type,
                entity_key=upd.entity_key,
            )
            now = utc_now()

            if existing is None:
                init_facts = dict(upd.facts)
                for k in list(init_facts.keys()):
                    if not str(k).startswith("_"):
                        record_field_authority(init_facts, str(k), upd.source_tag)
                summary_md = render_facts_markdown(upd.title, init_facts)
                emb = (
                    await embedder.embed_text(f"{upd.title}\n{summary_md}")
                    if embedder is not None and embedder.enabled
                    else None
                )
                new_id = next_id()
                ins_stmt = (
                    dialect_insert(db, EntityWiki)
                    .values(
                        id=new_id,
                        user_id=user_id,
                        entity_type=upd.entity_type,
                        entity_key=upd.entity_key,
                        title=upd.title,
                        summary_md=summary_md,
                        facts_json=init_facts,
                        embedding_json=emb,
                        version=1,
                        source_tags=[upd.source_tag],
                        importance=infer_base_importance(upd.entity_type, upd.source_tag),
                        access_count=0,
                        last_accessed_at=None,
                        updated_at=now,
                    )
                    .on_conflict_do_nothing(
                        index_elements=["user_id", "entity_type", "entity_key"]
                    )
                )
                res = await db.execute(ins_stmt)
                if (res.rowcount or 0) == 1:
                    page = await db.get(EntityWiki, new_id)
                    assert page is not None
                    await sync_pgvector_embedding(db, page.id, emb)
                    new_rev = await bump_user_wiki_revision(db, user_id)
                    patch_wiki_cache_page(db, user_id, page, new_rev)
                    touched.append(page)
                    break
                continue

            expected_ver = int(existing.version or 1)
            merged = dict(existing.facts_json or {})
            history = list(merged.get("_conflict_history") or [])
            changed = False
            local_conflicts: list[dict[str, Any]] = []

            for k, new_val in upd.facts.items():
                if k.startswith("_") or new_val is None:
                    continue
                old_val = merged.get(k)
                if isinstance(old_val, list) and isinstance(new_val, list):
                    combined = sorted({*old_val, *new_val}, key=str)
                    if combined != old_val:
                        merged[k] = combined
                        record_field_authority(merged, k, upd.source_tag)
                        changed = True
                elif old_val != new_val:
                    allowed, old_auth, new_auth = can_overwrite_field(merged, k, upd.source_tag)
                    if old_val is not None and not allowed:
                        blocked_entry = {
                            "entity": f"{upd.entity_type}:{upd.entity_key}",
                            "field": k,
                            "old": old_val,
                            "new": new_val,
                            "resolution": "blocked_low_authority",
                            "existing_authority": old_auth,
                            "incoming_authority": new_auth,
                            "changed_at": datetime.now(UTC).isoformat(),
                        }
                        history.append(blocked_entry)
                        local_conflicts.append(blocked_entry)
                        changed = True
                        continue

                    if old_val is not None:
                        conflict_entry = {
                            "entity": f"{upd.entity_type}:{upd.entity_key}",
                            "field": k,
                            "old": old_val,
                            "new": new_val,
                            "resolution": "overwritten",
                            "changed_at": datetime.now(UTC).isoformat(),
                        }
                        history.append(conflict_entry)
                        local_conflicts.append(conflict_entry)
                    merged[k] = new_val
                    record_field_authority(merged, k, upd.source_tag)
                    changed = True

            if not changed:
                break

            if history:
                merged["_conflict_history"] = history[-10:]

            tags = list(existing.source_tags or [])
            if upd.source_tag not in tags:
                tags.append(upd.source_tag)

            summary_md = render_facts_markdown(existing.title, merged)
            emb = (
                await embedder.embed_text(f"{existing.title}\n{summary_md}")
                if embedder is not None and embedder.enabled
                else None
            )
            upd_vals: dict[str, Any] = {
                "facts_json": merged,
                "summary_md": summary_md,
                "source_tags": tags,
                "version": expected_ver + 1,
                "updated_at": now,
            }
            if emb is not None:
                upd_vals["embedding_json"] = emb

            upd_res = await db.execute(
                update(EntityWiki)
                .where(
                    EntityWiki.id == existing.id,
                    EntityWiki.user_id == user_id,
                    EntityWiki.version == expected_ver,
                )
                .values(**upd_vals)
            )
            if (upd_res.rowcount or 0) == 1:
                await db.refresh(existing)
                await sync_pgvector_embedding(db, existing.id, emb)
                new_rev = await bump_user_wiki_revision(db, user_id)
                patch_wiki_cache_page(db, user_id, existing, new_rev)
                conflicts.extend(local_conflicts)
                touched.append(existing)
                break

            db.expire(existing)

    return touched, conflicts
