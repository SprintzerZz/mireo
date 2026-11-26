from __future__ import annotations

import argparse
import asyncio
import gc
import json
import math
import random
import sqlite3
import statistics
import sys
import tempfile
import time
import tracemalloc
from array import array
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select

from app.config import Settings
from app.db.models import Conversation, EntityWiki, Message, User, UserWikiMeta, utc_now
from app.db.session import dispose_db, get_session_factory
from app.main import create_app
from app.memory.context_budget import ContextBudgetPlanner, count_tokens
from app.memory.conversation_memory import (
    compact_conversation_if_needed,
    load_recent_conversation_messages,
)
from app.memory.retrieval import (
    get_wiki_cache_stats,
    invalidate_wiki_cache,
    search_relevant_wiki,
)
from app.memory.wiki_store import bump_user_wiki_revision, upsert_entity_page

SHANGHAI_TZ = timezone(timedelta(hours=8))


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(math.ceil(p * len(s))) - 1))
    return round(s[idx], 3)


def make_basis_pool(num_basis: int, dim: int, seed: int) -> list[list[float]]:
    rng = random.Random(seed)
    pool: list[list[float]] = []
    for _ in range(num_basis):
        v = [rng.gauss(0.0, 1.0) for _ in range(dim)]
        n = math.sqrt(math.sumprod(v, v)) or 1.0
        pool.append([x / n for x in v])
    return pool


def combine_unit_vec(
    v1: list[float], w1: float, v2: list[float], w2: float, v3: list[float], w3: float
) -> list[float]:
    raw = [w1 * a + w2 * b + w3 * c for a, b, c in zip(v1, v2, v3, strict=True)]
    n = math.sqrt(math.sumprod(raw, raw)) or 1.0
    return [round(x / n, 4) for x in raw]


# =====================================================================
# Experiment 1: 7-Arm Retrieval Ablation Study (N=1,000 & N=10,000 with Hard Negatives)
# =====================================================================
async def run_7arm_ablation(tmp_dir: Path, corpus_size: int = 1000, dim: int = 1024) -> dict[str, Any]:
    """Rigorous 7-arm ablation across 4 query categories (200 queries):
      1. exact_keyword (50): explicit IDs/codes/terms
      2. zero_overlap_paraphrase (50): zero lexical overlap, tests pure semantic recall
      3. multi_constraint (50): lexical + semantic + hard distractors in same domain
      4. recency_importance_conflict (50): stale/low-importance distractor vs fresh high-importance target
    """
    db_file = tmp_dir / f"ablation_{corpus_size}.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
        memory_max_cache_mb=512,
    )
    app = create_app(settings_override=settings)

    # 25 realistic personal memory domains (each has 1 true target + hard negatives + noise)
    domains = [
        ("rental_budget", "租房预算", "西湖区文三路整租两居预算4500不要隔断近地铁", "找房子价位上限和挑房红线", "杭州租房预算限制与户型要求"),
        ("train_pref", "高铁偏好", "12306优先二等座靠窗避开早八点前红眼班次", "坐动车选座习惯与发车时段忌讳", "铁路买票坐靠窗且不赶早班"),
        ("home_addr", "常驻地址", "长期居住杭州西湖区学院路工作地在滨江物联网街", "平时住址片区以及通勤上班方位", "我在杭州居住地和公司通勤位置"),
        ("quiet_policy", "静音时段", "夜间22点30至早7点30免打扰紧急列车变更除外", "晚上休息别弹消息的屏蔽时间段", "夜间免打扰规则和静音窗口"),
        ("contract_88", "合同ZL20260088", "合同ZL20260088房东王建国押一付三提前15天退押金", "王姓业主书面协议退还押金约定", "ZL20260088合同退押金和王房东"),
        ("medical_2026", "浙一体检", "2026年10月浙一医院体检报告半年后复查甲状腺B超", "上次去医院做健康筛查的随访计划", "浙一医院体检复查甲状腺安排"),
        ("fitness_plan", "运动计划", "每周二四六晚游泳1500米膝盖旧伤禁忌深蹲硬拉", "下班锻炼频率与关节受伤避雷动作", "游泳计划和膝盖受伤避开动作"),
        ("diet_allergy", "饮食忌口", "海鲜甲壳类虾蟹过敏下午四点后拒绝美式咖啡因", "点菜绝对不能碰的致敏食材和饮品", "虾蟹过敏禁忌和下午不喝咖啡"),
        ("job_2028", "秋招方向", "2028届Java高并发Netty与LangGraph多智能体实习", "校招投递赛道与核心技术栈准备", "Java Netty和LangGraph求职目标"),
        ("family_med", "家人关怀", "母亲农历八月十五生日父亲每日早八点服降压药", "妈妈生辰备忘与老人定时吃药提醒", "母亲生日和父亲降压药提醒"),
        ("bills_monthly", "账单日历", "每月5号招行信用卡还款15号付房租20号缴宽带费", "每个月固定扣款与缴费日期清单", "信用卡还款日和每月房租缴费"),
        ("trip_g7501", "行程G7501", "12月15日G7501杭州东09:00开上海虹桥5车12F检票口B12", "下次沪杭出差车次座位与进站口", "G7501高铁杭州东去上海检票口B12"),
        ("car_maint", "车辆保养", "浙A88612车辆每1万公里保养保险到期日2027年3月", "私家车定期维护里程与续保截止日", "浙A88612保养周期和车险到期"),
        ("passport_exp", "证件效期", "护照有效期至2029年8月港澳通行证签注剩一次", "出国旅行证照过期时间与签注余量", "护照有效期与港澳通行证签注"),
        ("pet_care", "宠物档案", "橘猫年糕三岁每年五月接种猫三联定期驱虫", "家里猫咪打疫苗月份与驱虫习惯", "橘猫年糕疫苗猫三联和驱虫"),
        ("book_list", "技术书单", "在读DDIA数据密集型应用系统设计与深入理解JVM", "近期精读的分布式与虚拟机专业书籍", "DDIA和深入理解JVM阅读进度"),
        ("cloud_acct", "云服账单", "腾讯云按量压测实例用完即释放设置每月预算告警", "公有云临时测试主机防扣费策略", "腾讯云压测主机释放与预算告警"),
        ("dentist_appt", "牙科复诊", "口腔医院周六上午十点洗牙检查智齿阻生情况", "周末看牙预约时段与口腔排查项", "周六口腔医院洗牙和智齿检查"),
        ("wifi_home", "宽带网络", "家里电信千兆光纤光猫桥接华硕路由器开启IPv6", "住宅宽带运营商拓扑与路由器配置", "电信光纤光猫桥接和华硕路由器"),
        ("insurance", "商保配置", "百万医疗险保单号BX99201续保日期每年11月1日", "商业健康险凭证编号及年缴续期日", "BX99201百万医疗险续保时间"),
        ("sleep_habit", "作息习惯", "工作日23点半入睡早晨7点起床午休25分钟最佳", "日常睡眠节律与中午小憩时长偏好", "工作日作息起床与午休时间"),
        ("coffee_beans", "手冲咖啡", "偏爱浅烘耶加雪菲花香风味研磨度中细水温92度", "手冲豆子产区口味与萃取冲煮参数", "耶加雪菲浅烘手冲水温参数"),
        ("tax_deduct", "个税专项", "专项附加扣除填报住房租金1500与继续教育400", "年度汇算清缴抵扣项目与额度明细", "个税专项扣除住房租金与继续教育"),
        ("backup_rule", "备份策略", "NAS照片每周日凌晨三点rsync同步至异地加密盘", "家庭相册自动灾备周期与加密方式", "NAS照片周日rsync异地备份"),
        ("gym_card", "健身会籍", "滨江乐刻月卡次月10日自动扣费泳池需自备泳帽", "健身房会员扣款周期与游泳装备要求", "乐刻健身月卡扣费和泳池要求"),
    ]
    assert len(domains) == 25

    topic_basis = make_basis_pool(40, dim, seed=101)
    attr_basis = make_basis_pool(40, dim, seed=202)
    noise_basis = make_basis_pool(64, dim, seed=303)

    # Pre-construct query specifications (200 queries = 25 domains * 8 queries: 2 per category)
    query_specs: list[dict[str, Any]] = []
    now = utc_now()

    async with app.router.lifespan_context(app):
        factory = get_session_factory()
        async with factory() as db:
            db.add(User(id=1, nickname="ablation_user"))
            await db.flush()

        # Bulk-insert corpus_size pages directly via sqlite3 for fast setup
        await dispose_db()
        conn = sqlite3.connect(str(db_file))
        cur = conn.cursor()
        rows_to_insert = []
        pid_counter = 10000

        # 1. Insert 25 primary target pages + 75 hard negatives (3 per domain:
        #    HN1 = stale superseded record with NEAR-IDENTICAL dense vector -> tests importance/recency!
        #    HN2 = sibling entity with near-identical domain semantics but different exact code -> tests BM25/RRF!
        #    HN3 = high-similarity lexical trap with low semantic fit -> tests Hybrid!)
        for d_idx, (d_key, title, body, _, _) in enumerate(domains):
            t_vec = combine_unit_vec(
                topic_basis[d_idx], 0.72, attr_basis[d_idx], 0.52, noise_basis[d_idx % 64], 0.45
            )
            # True fresh high-importance target
            pid_counter += 1
            rows_to_insert.append(
                (
                    pid_counter,
                    1,
                    d_key,
                    f"target:{d_key}",
                    title,
                    body,
                    json.dumps({"domain": d_key, "status": "active"}, ensure_ascii=False),
                    json.dumps(t_vec),
                    2,
                    json.dumps(["user_edit"]),
                    0.96,
                    8,
                    (now - timedelta(days=1)).isoformat(),
                    (now - timedelta(days=1)).isoformat(),
                )
            )
            # Hard negative 1: Stale old record with HIGHER raw semantic similarity on topic_basis,
            # testing whether importance + recency beats stale dense distractors!
            hn1_vec = combine_unit_vec(
                topic_basis[d_idx], 0.76, attr_basis[d_idx], 0.50, noise_basis[(d_idx + 1) % 64], 0.40
            )
            pid_counter += 1
            rows_to_insert.append(
                (
                    pid_counter,
                    1,
                    "archive_note",
                    f"stale:{d_key}",
                    f"旧版作废 {title}",
                    f"历史过期方案：{body[:12]} 已作废不再使用",
                    json.dumps({"domain": d_key, "status": "archived"}, ensure_ascii=False),
                    json.dumps(hn1_vec),
                    1,
                    json.dumps(["noise"]),
                    0.20,
                    0,
                    None,
                    (now - timedelta(days=120)).isoformat(),
                )
            )
            # Hard negative 2: Same-domain sibling with nearly identical dense vector (confuses dense-only on exact IDs)
            hn2_vec = combine_unit_vec(
                topic_basis[d_idx], 0.74, attr_basis[d_idx], 0.48, noise_basis[(d_idx + 2) % 64], 0.46
            )
            pid_counter += 1
            rows_to_insert.append(
                (
                    pid_counter,
                    1,
                    "archive_note",
                    f"sibling:{d_key}",
                    f"备选草稿 {title} 副本B",
                    f"同领域参考案例编号REF_{d_idx:03d}，并非当前生效条目",
                    json.dumps({"domain": d_key, "status": "draft"}, ensure_ascii=False),
                    json.dumps(hn2_vec),
                    1,
                    json.dumps(["noise"]),
                    0.28,
                    0,
                    None,
                    (now - timedelta(days=60)).isoformat(),
                )
            )
            # Hard negative 3: Near-duplicate vector clutter to stress 1-bit BQ quantization resolution
            hn3_vec = combine_unit_vec(
                topic_basis[d_idx], 0.68, attr_basis[(d_idx + 3) % 40], 0.52, noise_basis[(d_idx + 5) % 64], 0.50
            )
            pid_counter += 1
            rows_to_insert.append(
                (
                    pid_counter,
                    1,
                    "archive_note",
                    f"clutter:{d_key}",
                    f"相关资料摘录 {d_idx}",
                    f"网络摘抄文章关于常见生活技巧与案例汇总编号{d_idx}",
                    json.dumps({"domain": d_key, "status": "clutter"}, ensure_ascii=False),
                    json.dumps(hn3_vec),
                    1,
                    json.dumps(["noise"]),
                    0.25,
                    0,
                    None,
                    (now - timedelta(days=80)).isoformat(),
                )
            )

        # 2. Fill remaining pages up to corpus_size with realistic noisy vectors
        remaining = corpus_size - len(rows_to_insert)
        for i in range(remaining):
            pid_counter += 1
            b1 = topic_basis[i % 40]
            b2 = attr_basis[(i * 3 + 7) % 40]
            b3 = noise_basis[(i * 5 + 11) % 64]
            vec = combine_unit_vec(b1, 0.58, b2, 0.46, b3, 0.67)
            rows_to_insert.append(
                (
                    pid_counter,
                    1,
                    "archive_note",
                    f"bg:{i}",
                    f"历史归档笔记 #{i}",
                    f"碎片备忘记录序号{i} 涵盖普通日常琐事与归档备份",
                    json.dumps({"bg": i}),
                    json.dumps(vec),
                    1,
                    json.dumps(["noise"]),
                    0.30,
                    0,
                    None,
                    (now - timedelta(days=15 + (i % 90))).isoformat(),
                )
            )

        cur.executemany(
            """
            INSERT INTO pa_entity_wiki
            (id, user_id, entity_type, entity_key, title, summary_md, facts_json, embedding_json,
             version, source_tags, importance, access_count, last_accessed_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows_to_insert,
        )
        cur.execute(
            "INSERT OR REPLACE INTO pa_user_wiki_meta (user_id, revision, updated_at) VALUES (?, ?, ?)",
            (1, 1, now.isoformat()),
        )
        conn.commit()
        conn.close()

        # Build 200 queries across 4 categories (8 queries per domain)
        for d_idx, (d_key, title, body, para_q, multi_q) in enumerate(domains):
            target_key = f"target:{d_key}"
            # Cat 1: exact_keyword (2 queries)
            for j in range(2):
                qv = combine_unit_vec(
                    topic_basis[d_idx], 0.72, attr_basis[d_idx], 0.42, noise_basis[(d_idx * 3 + j) % 64], 0.45
                )
                qtext = f"{title} {body[:10]}" if j == 0 else f"查一下我的{title}核心信息"
                query_specs.append({"cat": "exact_keyword", "query": qtext, "q_vec": qv, "target": target_key})
            # Cat 2: zero_overlap_paraphrase (2 queries — lexical overlap intentionally minimal!)
            for j in range(2):
                qv = combine_unit_vec(
                    topic_basis[d_idx], 0.80, attr_basis[d_idx], 0.48, noise_basis[(d_idx * 5 + j + 1) % 64], 0.35
                )
                qtext = para_q if j == 0 else f"帮我确认下{para_q[:10]}"
                query_specs.append({"cat": "zero_overlap_paraphrase", "query": qtext, "q_vec": qv, "target": target_key})
            # Cat 3: multi_constraint (2 queries)
            for j in range(2):
                qv = combine_unit_vec(
                    topic_basis[d_idx], 0.76, attr_basis[d_idx], 0.45, noise_basis[(d_idx * 7 + j + 2) % 64], 0.40
                )
                qtext = multi_q if j == 0 else f"核对一下{multi_q}"
                query_specs.append({"cat": "multi_constraint", "query": qtext, "q_vec": qv, "target": target_key})
            # Cat 4: recency_importance_conflict (2 queries — matches BOTH stale distractor and fresh target lexically!)
            for j in range(2):
                qv = combine_unit_vec(
                    topic_basis[d_idx], 0.75, attr_basis[d_idx], 0.38, noise_basis[(d_idx * 11 + j + 3) % 64], 0.45
                )
                qtext = f"{title} 最新有效记录是什么" if j == 0 else f"关于{title}我当前采用什么方案"
                query_specs.append({"cat": "recency_conflict", "query": qtext, "q_vec": qv, "target": target_key})

    assert len(query_specs) == 200

    # Re-open app on the populated DB and execute all 7 ablation arms
    app2 = create_app(settings_override=settings)
    arms: list[tuple[str, str, int | None, bool]] = [
        ("A1_lexical_legacy", "lexical_legacy", None, False),
        ("A2_bm25_only", "bm25_only", None, False),
        ("A3_dense_exact_oracle", "dense_exact", None, True),
        ("A4_bq_only", "bq_only", 16, True),
        ("A5a_bq_rerank_k64", "bq_rerank", 64, True),
        ("A5b_bq_rerank_k192", "bq_rerank", 192, True),
        ("A5c_bq_rerank_k512", "bq_rerank", 512, True),
        ("A6_hybrid_linear", "linear", None, True),
        ("A7_hybrid_rrf_importance", "rrf", None, True),
    ]
    arm_results: dict[str, Any] = {}

    async with app2.router.lifespan_context(app2):
        factory = get_session_factory()
        async with factory() as db:
            # Warmup index build once
            await search_relevant_wiki(
                db, user_id=1, query=query_specs[0]["query"], top_k=6, query_embedding=query_specs[0]["q_vec"]
            )

            for arm_name, mode, bq_k, use_vec in arms:
                r3 = r6 = 0
                mrr6 = ndcg6 = 0.0
                lat_ms: list[float] = []
                by_cat: dict[str, list[int]] = {}

                for q in query_specs:
                    t0 = time.perf_counter()
                    hits = await search_relevant_wiki(
                        db,
                        user_id=1,
                        query=q["query"],
                        top_k=6,
                        query_embedding=q["q_vec"] if use_vec else None,
                        scoring_mode=mode,  # type: ignore[arg-type]
                        bq_oversample=bq_k,
                    )
                    lat_ms.append((time.perf_counter() - t0) * 1000.0)
                    keys = [h.page.entity_key for h in hits]
                    hit6 = 1 if q["target"] in keys[:6] else 0
                    by_cat.setdefault(q["cat"], []).append(hit6)
                    if q["target"] in keys[:3]:
                        r3 += 1
                    if hit6:
                        r6 += 1
                        rank = keys.index(q["target"]) + 1
                        mrr6 += 1.0 / rank
                        ndcg6 += 1.0 / math.log2(rank + 1)

                arm_results[arm_name] = {
                    "recall_at_3_pct": round(r3 / len(query_specs) * 100.0, 2),
                    "recall_at_6_pct": round(r6 / len(query_specs) * 100.0, 2),
                    "mrr_at_6": round(mrr6 / len(query_specs), 4),
                    "ndcg_at_6": round(ndcg6 / len(query_specs), 4),
                    "p50_ms": pct(lat_ms, 0.50),
                    "p95_ms": pct(lat_ms, 0.95),
                    "p99_ms": pct(lat_ms, 0.99),
                    "by_category_r6_pct": {
                        c: round(sum(vals) / len(vals) * 100.0, 1) for c, vals in by_cat.items()
                    },
                }
                print(
                    f"    [{corpus_size}] {arm_name:26s} R@3={arm_results[arm_name]['recall_at_3_pct']:6.2f}% "
                    f"R@6={arm_results[arm_name]['recall_at_6_pct']:6.2f}% "
                    f"MRR={arm_results[arm_name]['mrr_at_6']:.4f} "
                    f"nDCG={arm_results[arm_name]['ndcg_at_6']:.4f} "
                    f"p99={arm_results[arm_name]['p99_ms']}ms",
                    flush=True,
                )

    await dispose_db()
    invalidate_wiki_cache()
    try:
        db_file.unlink(missing_ok=True)
    except Exception:
        pass
    return {"corpus_size": corpus_size, "dim": dim, "queries": len(query_specs), "arms": arm_results}


# =====================================================================
# Experiment 2: Scaling Benchmark (1K / 5K / 10K / 50K / 100K)
# =====================================================================
async def run_scaling_benchmark(
    tmp_dir: Path, scales: list[int], dim: int = 1024
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    basis = make_basis_pool(32, dim, seed=777)
    noise = make_basis_pool(32, dim, seed=888)
    topics = [
        ("rental_case", "西湖区租房合同预算4500整租不要隔断押一付一"),
        ("travel_profile", "12306高铁杭州东到上海虹桥二等座靠窗不坐早班车"),
        ("user_profile", "常驻杭州滨江区软件工程师偏好安静办公与健身"),
        ("finance_note", "每月房租水电账单提醒与公积金提取记录"),
        ("work_project", "后端高并发Netty与LangGraph多智能体架构复盘"),
        ("health_note", "体检报告复查安排与日常作息静音时段22点半"),
        ("contact_card", "房东王先生联系方式及看房预约记录文三路小区"),
        ("session_summary", "历史对话压缩总结近期出差行程与合同条款核查"),
    ]
    queries = [
        ("西湖区租房预算和押金要求", combine_unit_vec(basis[0], 0.8, noise[0], 0.4, basis[8], 0.3)),
        ("杭州东去上海的高铁座位偏好", combine_unit_vec(basis[1], 0.8, noise[1], 0.4, basis[9], 0.3)),
        ("我的常驻城市和工作偏好", combine_unit_vec(basis[2], 0.8, noise[2], 0.4, basis[10], 0.3)),
        ("每月房租账单提醒", combine_unit_vec(basis[3], 0.8, noise[3], 0.4, basis[11], 0.3)),
        ("多智能体架构复盘", combine_unit_vec(basis[4], 0.8, noise[4], 0.4, basis[12], 0.3)),
        ("夜间静音免打扰时段", combine_unit_vec(basis[5], 0.8, noise[5], 0.4, basis[13], 0.3)),
        ("文三路小区房东看房记录", combine_unit_vec(basis[6], 0.8, noise[6], 0.4, basis[14], 0.3)),
        ("最近合同条款核查记录", combine_unit_vec(basis[7], 0.8, noise[7], 0.4, basis[15], 0.3)),
    ]

    # Pre-serialize 256 distinct realistic JSON vectors for fast SQLite seeding up to 100K
    vec_json_pool = [
        json.dumps(
            combine_unit_vec(basis[i % 32], 0.72, noise[(i * 3) % 32], 0.48, basis[(i * 7 + 5) % 32], 0.35)
        )
        for i in range(256)
    ]

    for n_pages in scales:
        invalidate_wiki_cache()
        gc.collect()
        db_file = tmp_dir / f"scale_{n_pages}.db"
        settings = Settings(
            database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
            scheduler_enabled=False,
            mcp_12306_enabled=False,
            mcp_weather_enabled=False,
            llm_api_key="",
            memory_max_cache_mb=1024,
        )
        # Initialize schema via create_app then fast-seed via sqlite3
        app = create_app(settings_override=settings)
        async with app.router.lifespan_context(app):
            factory = get_session_factory()
            async with factory() as db:
                db.add(User(id=1, nickname="scale_user"))
                await db.commit()
        await dispose_db()

        now = utc_now()
        conn = sqlite3.connect(str(db_file))
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute("PRAGMA journal_mode=WAL")
        cur = conn.cursor()
        batch: list[tuple[Any, ...]] = []
        for i in range(n_pages):
            if i == 0:
                etype, body = "user_profile", topics[2][1]
            elif i < 8:
                etype, body = topics[i % len(topics)]
            else:
                # Realistic sparse corpus: mostly diverse archive/entity notes rather than duplicating 12,500 user_profiles
                etype = "archive_note" if (i % 4 != 0) else topics[i % len(topics)][0]
                if etype == "user_profile":
                    etype = "work_project"
                body = f"归档领域{(i % 200):03d} 专题条目{i} 备忘细节记录"
            ts_str = (now - timedelta(days=i % 45)).isoformat()
            batch.append(
                (
                    100000 + i,
                    1,
                    etype,
                    f"item:{i}",
                    f"{etype} 档案记录 #{i}",
                    f"{body} 编号{i} 用于大规模检索性能压测",
                    f'{{"index":{i}}}',
                    vec_json_pool[i % len(vec_json_pool)],
                    1,
                    '["bench"]',
                    0.85 if t_idx < 3 else 0.55,
                    i % 5,
                    ts_str,
                    ts_str,
                )
            )
            if len(batch) >= 2000:
                cur.executemany(
                    """
                    INSERT INTO pa_entity_wiki
                    (id, user_id, entity_type, entity_key, title, summary_md, facts_json, embedding_json,
                     version, source_tags, importance, access_count, last_accessed_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    batch,
                )
                batch.clear()
        if batch:
            cur.executemany(
                """
                INSERT INTO pa_entity_wiki
                (id, user_id, entity_type, entity_key, title, summary_md, facts_json, embedding_json,
                 version, source_tags, importance, access_count, last_accessed_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                batch,
            )
        cur.execute(
            "INSERT OR REPLACE INTO pa_user_wiki_meta (user_id, revision, updated_at) VALUES (?, ?, ?)",
            (1, 1, now.isoformat()),
        )
        conn.commit()
        conn.close()

        app2 = create_app(settings_override=settings)
        async with app2.router.lifespan_context(app2):
            factory = get_session_factory()
            async with factory() as db:
                # S1: Cold index build + memory measurement
                tracemalloc.start()
                t_cold0 = time.perf_counter()
                first_hits = await search_relevant_wiki(
                    db, user_id=1, query=queries[0][0], top_k=6, query_embedding=queries[0][1]
                )
                cold_build_ms = round((time.perf_counter() - t_cold0) * 1000.0, 2)
                cur_mem, peak_mem = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                assert len(first_hits) == 6
                cache_stats = get_wiki_cache_stats()

                # S2: Warm read (single-coroutine, with stage breakdown)
                warm_iters = 100 if n_pages <= 10000 else (50 if n_pages <= 50000 else 30)
                warm_lats: list[float] = []
                stage_sums: dict[str, list[float]] = {
                    "fingerprint_ms": [],
                    "lex_ms": [],
                    "bq_ms": [],
                    "rerank_ms": [],
                    "hydrate_ms": [],
                }
                t_w0 = time.perf_counter()
                for i in range(warm_iters):
                    qt, qv = queries[i % len(queries)]
                    t_map: dict[str, float] = {}
                    t0 = time.perf_counter()
                    hits = await search_relevant_wiki(
                        db,
                        user_id=1,
                        query=qt,
                        top_k=6,
                        query_embedding=qv,
                        timing_out=t_map,
                    )
                    warm_lats.append((time.perf_counter() - t0) * 1000.0)
                    assert len(hits) == 6
                    for k in stage_sums:
                        if k in t_map:
                            stage_sums[k].append(t_map[k])
                warm_s = time.perf_counter() - t_w0

                # S3: Concurrent reads (c=10) + Event-Loop Responsiveness Probe (5ms heartbeat task)
                loop_jitters_ms: list[float] = []
                stop_probe = False

                async def _event_loop_probe():
                    while not stop_probe:
                        t_p0 = time.perf_counter()
                        await asyncio.sleep(0.005)
                        jitter = max(0.0, (time.perf_counter() - t_p0 - 0.005) * 1000.0)
                        loop_jitters_ms.append(jitter)

                probe_task = asyncio.create_task(_event_loop_probe())
                conc_iters = 60 if n_pages <= 10000 else 20
                sem = asyncio.Semaphore(10)
                conc_lats: list[float] = []

                async def _conc_read(idx: int):
                    async with sem:
                        async with factory() as s_db:
                            qt, qv = queries[idx % len(queries)]
                            t0 = time.perf_counter()
                            await search_relevant_wiki(
                                s_db, user_id=1, query=qt, top_k=6, query_embedding=qv
                            )
                            conc_lats.append((time.perf_counter() - t0) * 1000.0)

                t_c0 = time.perf_counter()
                await asyncio.gather(*(_conc_read(i) for i in range(conc_iters)))
                conc_s = time.perf_counter() - t_c0
                stop_probe = True
                await probe_task

                # S4: Mixed 90% Read + 10% Write (proves incremental patch avoids full rebuild spikes!)
                mix_ops = 50 if n_pages <= 10000 else 20
                mix_read_lats: list[float] = []
                mix_write_lats: list[float] = []
                for i in range(mix_ops):
                    if i % 10 == 0:
                        t0 = time.perf_counter()
                        await upsert_entity_page(
                            db,
                            user_id=1,
                            entity_type="user_note",
                            entity_key=f"mix_note:{i}",
                            title=f"读写混合新记忆 #{i}",
                            summary_md=f"- 混合压测写入西湖区租房备注 {i}",
                            facts_json={"mix": i},
                            source_tag="explicit_remember",
                        )
                        await db.commit()
                        mix_write_lats.append((time.perf_counter() - t0) * 1000.0)
                    else:
                        qt, qv = queries[i % len(queries)]
                        t0 = time.perf_counter()
                        await search_relevant_wiki(
                            db, user_id=1, query=qt, top_k=6, query_embedding=qv
                        )
                        mix_read_lats.append((time.perf_counter() - t0) * 1000.0)

        results[str(n_pages)] = {
            "pages": n_pages,
            "dim": dim,
            "cold_build_ms": cold_build_ms,
            "cache_approx_mb": round(cache_stats["approx_bytes"] / (1024 * 1024), 2),
            "tracemalloc_cur_mb": round(cur_mem / (1024 * 1024), 2),
            "tracemalloc_peak_mb": round(peak_mem / (1024 * 1024), 2),
            "warm_read": {
                "iters": warm_iters,
                "qps": round(warm_iters / max(warm_s, 1e-6), 1),
                "p50_ms": pct(warm_lats, 0.50),
                "p95_ms": pct(warm_lats, 0.95),
                "p99_ms": pct(warm_lats, 0.99),
                "stage_avg_ms": {
                    k: round(statistics.mean(v), 3) if v else 0.0 for k, v in stage_sums.items()
                },
            },
            "concurrent_c10": {
                "iters": conc_iters,
                "qps": round(conc_iters / max(conc_s, 1e-6), 1),
                "p50_ms": pct(conc_lats, 0.50),
                "p99_ms": pct(conc_lats, 0.99),
                "event_loop_max_jitter_ms": round(max(loop_jitters_ms, default=0.0), 2),
                "event_loop_p95_jitter_ms": pct(loop_jitters_ms, 0.95),
            },
            "mixed_90r_10w_incremental": {
                "read_p50_ms": pct(mix_read_lats, 0.50),
                "read_p99_ms": pct(mix_read_lats, 0.99),
                "write_p50_ms": pct(mix_write_lats, 0.50),
                "write_p99_ms": pct(mix_write_lats, 0.99),
            },
        }
        r = results[str(n_pages)]
        print(
            f"    [scale N={n_pages:6d}] cold={r['cold_build_ms']:7.1f}ms "
            f"cache={r['cache_approx_mb']:6.1f}MB "
            f"warm p50={r['warm_read']['p50_ms']:6.2f}ms p99={r['warm_read']['p99_ms']:6.2f}ms "
            f"qps={r['warm_read']['qps']:6.1f} "
            f"mix90R10W_p99={r['mixed_90r_10w_incremental']['read_p99_ms']:6.2f}ms "
            f"evloop_p95={r['concurrent_c10']['event_loop_p95_jitter_ms']:5.2f}ms",
            flush=True,
        )

        await dispose_db()
        invalidate_wiki_cache()
        try:
            db_file.unlink(missing_ok=True)
            Path(f"{db_file}-wal").unlink(missing_ok=True)
            Path(f"{db_file}-shm").unlink(missing_ok=True)
        except Exception:
            pass

    return results


# =====================================================================
# Experiment 3: Dynamic Token Budget (tiktoken) + Rolling Needle Fidelity + Adaptive TopK Noise Drop
# =====================================================================
async def run_context_engineering_eval(tmp_dir: Path) -> dict[str, Any]:
    db_file = tmp_dir / "ctx_eval.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        scheduler_enabled=False,
        mcp_12306_enabled=False,
        mcp_weather_enabled=False,
        llm_api_key="",
    )
    app = create_app(settings_override=settings)

    async with app.router.lifespan_context(app):
        factory = get_session_factory()
        async with factory() as db:
            db.add(User(id=1, nickname="ctx_user"))
            conv = Conversation(user_id=1, agent_key="supervisor", title="50轮异构测试", thread_id="thr_ctx50")
            db.add(conv)
            await db.flush()

            # Turn 1 plants an early Needle fact; turns 2..50 are heterogeneous realistic turns
            needle = "不动产权证原件与原房东书面转租授权书"
            raw_messages: list[dict[str, str]] = []
            turn1_u = f"第一轮重要前提：签约前房东必须现场出示{needle}，预算死线4500元。"
            turn1_a = f"已牢记您的核心签约底线：{needle}，预算上限4500元。"
            db.add(Message(conversation_id=conv.id, user_id=1, role="user", content=turn1_u))
            db.add(Message(conversation_id=conv.id, user_id=1, role="assistant", agent_id="legal_agent", content=turn1_a))
            raw_messages.extend([{"role": "user", "content": turn1_u}, {"role": "assistant", "content": turn1_a}])

            subtopics = [
                ("帮我查明天杭州东去上海虹桥的高铁二等座余票", "已查到G7501次09:00发车二等座有票，建议提前120分钟到站。"),
                ("后天上海会不会下雨需要带伞吗", "上海后天小雨概率70%，建议随身带伞并多加一件外套。"),
                ("帮我核对合同里家电维修由租客承担是否合法", "依据民法典第712条，自然老化与标配家电故障原则上由出租人维修。"),
                ("文三路那套房东说提前15天说好可以退押金", "建议把聊天承诺逐字写入书面合同补充条款，避免签约后产生争议。"),
            ]
            compaction_triggers = 0
            for turn in range(2, 51):
                u_t, a_t = subtopics[turn % len(subtopics)]
                u_full = f"第{turn}轮：{u_t}（附注编号{turn}）"
                a_full = f"第{turn}轮回复：{a_t}"
                db.add(Message(conversation_id=conv.id, user_id=1, role="user", content=u_full))
                db.add(Message(conversation_id=conv.id, user_id=1, role="assistant", agent_id="supervisor", content=a_full))
                raw_messages.extend([{"role": "user", "content": u_full}, {"role": "assistant", "content": a_full}])
                await db.flush()
                # Simulate per-turn synthesis compaction call with watermark step=8
                res = await compact_conversation_if_needed(
                    db, user_id=1, conversation_id=conv.id, threshold=20, keep_recent=12, compact_step=8
                )
                if res is not None:
                    compaction_triggers += 1

            # Seed 20 Wiki pages for Adaptive TopK evaluation
            for i in range(20):
                await upsert_entity_page(
                    db,
                    user_id=1,
                    entity_type="rental_case" if i == 0 else ("travel_profile" if i == 1 else "archive_note"),
                    entity_key=f"p:{i}",
                    title="西湖区租房合同偏好" if i == 0 else ("12306高铁乘车偏好" if i == 1 else f"普通杂记{i}"),
                    summary_md="预算4500整租不要隔断押一付一" if i == 0 else ("二等座靠窗不坐早班车" if i == 1 else f"历史杂记内容编号{i}"),
                    facts_json={"i": i},
                    source_tag="user_edit" if i < 2 else "noise",
                )
            await db.commit()

            summary_page = await db.scalar(
                select(EntityWiki).where(
                    EntityWiki.user_id == 1,
                    EntityWiki.entity_type == "session_summary",
                    EntityWiki.entity_key == f"conv:{conv.id}",
                )
            )
            recent_12 = await load_recent_conversation_messages(db, user_id=1, conversation_id=conv.id, limit=12)
            hits = await search_relevant_wiki(db, user_id=1, query="租房合同押金和高铁出差", top_k=6, adaptive=True, min_k=0)

            raw_tokens = sum(count_tokens(m["content"]) for m in raw_messages)
            planner = ContextBudgetPlanner(total_budget=1536)
            packed = planner.pack(
                user_query="请结合前面说的签约底线核对这份合同",
                recent_messages=recent_12,
                wiki_items=[{"entity_type": h.page.entity_type, "title": h.page.title, "summary": h.page.summary_md} for h in hits],
                session_summary_md=summary_page.summary_md if summary_page else "",
            )
            needle_preserved = needle in packed.session_summary

            # Adaptive TopK vs Fixed TopK=6 on 20 greetings + 20 domain queries
            greetings = ["你好", "早上好", "谢谢你", "辛苦了", "哈哈好的", "在吗", "嗯嗯收到", "晚安", "好的没问题", "明白了"] * 2
            domain_qs = ["西湖区租房预算和押一付一", "高铁二等座靠窗偏好"] * 10
            fixed_greet_pages = 0
            adapt_greet_pages = 0
            adapt_domain_hits = 0
            for g in greetings:
                fh = await search_relevant_wiki(db, user_id=1, query=g, top_k=6, adaptive=False)
                ah = await search_relevant_wiki(db, user_id=1, query=g, top_k=6, adaptive=True, min_k=0)
                fixed_greet_pages += len(fh)
                adapt_greet_pages += len(ah)
            for dq in domain_qs:
                ah = await search_relevant_wiki(db, user_id=1, query=dq, top_k=6, adaptive=True, min_k=0)
                if ah and ah[0].page.entity_type in ("rental_case", "travel_profile"):
                    adapt_domain_hits += 1

    await dispose_db()
    invalidate_wiki_cache()
    try:
        db_file.unlink(missing_ok=True)
    except Exception:
        pass

    return {
        "conversation_50_turns_tiktoken": {
            "raw_100_messages_tokens": raw_tokens,
            "packed_context_tokens": packed.total_tokens,
            "token_reduction_pct": round((1.0 - packed.total_tokens / max(raw_tokens, 1)) * 100.0, 2),
            "l1_tokens": packed.l1_tokens,
            "l2_tokens": packed.l2_tokens,
            "l3_tokens": packed.l3_tokens,
            "early_turn_needle_preserved": needle_preserved,
            "compaction_triggers_across_49_turns": compaction_triggers,
            "redundant_compactions_avoided": (50 - 10) - compaction_triggers,
        },
        "adaptive_topk_noise_reduction": {
            "greetings_tested": len(greetings),
            "fixed_k6_avg_injected_pages_on_greetings": round(fixed_greet_pages / len(greetings), 2),
            "adaptive_avg_injected_pages_on_greetings": round(adapt_greet_pages / len(greetings), 2),
            "greeting_noise_reduction_pct": round(
                (1.0 - adapt_greet_pages / max(fixed_greet_pages, 1)) * 100.0, 2
            ),
            "domain_query_top1_accuracy_pct": round(adapt_domain_hits / len(domain_qs) * 100.0, 2),
        },
    }


async def main(scales: list[int], dim: int) -> None:
    with tempfile.TemporaryDirectory(prefix="pa_audit_v2_") as tmp:
        tmp_dir = Path(tmp)
        print("=== 1/3 Running 7-Arm Ablation Study (N=1,000 & N=10,000) ===", flush=True)
        ab_1k = await run_7arm_ablation(tmp_dir, corpus_size=1000, dim=dim)
        ab_10k = await run_7arm_ablation(tmp_dir, corpus_size=10000, dim=dim)

        print("=== 2/3 Running Context Engineering Eval (tiktoken Budget + Needle + Adaptive TopK) ===", flush=True)
        ctx_eval = await run_context_engineering_eval(tmp_dir)
        print(json.dumps(ctx_eval, ensure_ascii=False, indent=2), flush=True)

        print(f"=== 3/3 Running Scaling Benchmark ({scales}, dim={dim}) ===", flush=True)
        scaling = await run_scaling_benchmark(tmp_dir, scales=scales, dim=dim)

    report = {
        "timestamp": datetime.now(SHANGHAI_TZ).isoformat(),
        "dim": dim,
        "ablation_1k": ab_1k,
        "ablation_10k": ab_10k,
        "context_engineering_eval": ctx_eval,
        "scaling_benchmark": scaling,
    }
    out_path = ROOT / "evals" / "results_memory_v2_audit.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SAVED -> {out_path}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scales", default="1000,5000,10000,50000,100000")
    parser.add_argument("--dim", type=int, default=1024)
    args = parser.parse_args()
    scale_list = [int(x.strip()) for x in args.scales.split(",") if x.strip()]
    asyncio.run(main(scale_list, args.dim))
