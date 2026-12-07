from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

from app.connectors.boxim_client import get_valid_boxim_token
from app.graph.agents.legal_analyzer import DISCLAIMER_TEXT, analyze_four_dimensional_rental
from app.graph.state import GraphRuntimeDeps
from app.memory.wiki_store import get_entity_page, upsert_entity_page
from app.schemas.cards import CardAction, CardPayload
from app.security.sentinel import SentinelGate
from app.utils.ids import next_id

REQUIRED_BOXIM_SCOPES = [
    ("rent:profile.read", "读取你在 anyujia 的基础昵称与外部标识"),
    ("rent:contract.read", "读取你作为租客的电子租赁合同与条款"),
    ("rent:house.read", "读取关联房源的价格、配套与位置信息"),
    ("rent:chat.read", "读取你与房东的私聊文字记录（仅本人可见）"),
    ("rent:landlord_credit.read", "读取脱敏后的房东认证状态、有效举报统计与历史评价"),
    ("rent:appointment.read", "读取你的看房预约时间与房源位置"),
    ("rent:events.subscribe", "新合同待签/看房确认时推送主动预警"),
]

_CONTRACT_ID_RE = re.compile(r"合同\s*#?(\d+)")


async def run_legal_subagent(
    *,
    message: str,
    shared_facts: dict[str, Any],
    deps: GraphRuntimeDeps,
) -> dict[str, Any]:
    """Legal Sub-Agent: enforces on-demand OAuth2 card, then runs 4D rental risk cross-audit."""
    boxim = deps.boxim
    if boxim is None:
        return {
            "summary": "服务端尚未初始化租房 App 连接器。",
            "artifacts": {},
            "cards": [],
            "pending_approvals": [],
        }

    conn, access_token = await get_valid_boxim_token(deps.db, deps.user_id, boxim)
    if conn is None or not access_token:
        state, _, challenge = boxim.create_pkce_state(deps.user_id)
        authorize_url = _build_boxim_authorize_url(deps, state=state, code_challenge=challenge)
        web_consent_url = _build_boxim_authorize_url(
            deps,
            state=state,
            code_challenge=challenge,
            base_url=deps.settings.boxim_oauth_web_consent_url,
        )
        card = CardPayload(
            card_id=f"card_{next_id()}",
            card_type="oauth_connect_card",
            agent_id="legal_agent",
            title="连接你的 anyujia 租房 App 以开始四维法律分析",
            severity="INFO",
            data={
                "provider": "boxim",
                "provider_name": "anyujia 租房 App",
                "state": state,
                "scopes": [{"scope": s, "description": d} for s, d in REQUIRED_BOXIM_SCOPES],
                "privacy_promise": "仅只读分析你本人可见的 anyujia 数据，严格脱敏房东身份证与手机号原值，绝不会向房东发送任何消息。",
            },
            actions=[
                CardAction(type="oauth", label="前往 anyujia App 授权连接", url=authorize_url),
                CardAction(type="deeplink", label="浏览器 H5 授权（兜底）", url=web_consent_url),
            ],
        )
        return {
            "summary": (
                "法律助手需要先获得你的只读授权，才能从 anyujia 租房 App 拉取房东信用（脱敏）、房源、合同和你们的私聊记录进行交叉审查。"
                "请点击下方按钮前往 anyujia 一键授权，同意后将自动跳回并继续分析。"
            ),
            "artifacts": {"requires_oauth": True, "provider": "boxim"},
            "cards": [card.model_dump()],
            "pending_approvals": [],
        }

    # Audit every private read via unified SentinelGate
    verdict = await SentinelGate.evaluate(
        deps.db,
        user_id=deps.user_id,
        agent_id="legal_agent",
        thread_id=deps.thread_id,
        trace_id=deps.trace_id,
        action_name="boxim.evidence_bundle",
        base_level="L1",
        summary=f"从授权租房 App 拉取四维证据包（{message[:60]}）",
    )
    if verdict.decision == "DENY":
        return {
            "summary": f"Sentinel 安全网关阻止了本次调用：{verdict.reason}",
            "artifacts": {"sentinel_decision": "DENY"},
            "cards": [],
            "pending_approvals": [],
        }

    try:
        contracts = await boxim.list_contracts(access_token)
        if not contracts:
            return {
                "summary": "已连接你的租房 App，目前未查到你作为租客的电子租赁合同。等房东发起合同后，我将第一时间自动为你初审预警。",
                "artifacts": {"contract_count": 0},
                "cards": [],
                "pending_approvals": [],
            }

        target_id = _pick_target_contract_id(message, shared_facts, contracts)
        bundle = await boxim.get_evidence_bundle(access_token, target_id, chat_limit=200)
    except Exception as exc:
        return {
            "summary": f"拉取租房 App 证据包失败（{exc}），请确认 `anyujia` 已开启 `OPEN_PLATFORM_ENABLED=true` 且网络可达。",
            "artifacts": {"error": str(exc)},
            "cards": [],
            "pending_approvals": [],
        }

    existing_wiki = await get_entity_page(
        deps.db,
        user_id=deps.user_id,
        entity_type="rental_case",
        entity_key=f"boxim:contract:{target_id}",
    )
    confirmations = (
        dict((existing_wiki.facts_json or {}).get("evidence_confirmations") or {})
        if existing_wiki is not None
        else {}
    )
    analysis = analyze_four_dimensional_rental(bundle, confirmations=confirmations)

    # Persist structured rental case summary into shared Entity Wiki for cross-agent reuse!
    c = analysis.contract_summary
    h = analysis.house_summary
    cid = c.get("contractId") or target_id
    wiki_md = (
        f"- 合同编号：{c.get('contractNo', cid)}（状态：{c.get('status')}）\n"
        f"- 房源：{h.get('city', '')}{h.get('district', '')} {h.get('title') or c.get('houseAddress', '')}\n"
        f"- 租金/押金：{c.get('rentPrice', 0)}元/月，押金{c.get('deposit', 0)}元（{c.get('payType', '')}）\n"
        f"- 租期：{c.get('startDate', '')} 至 {c.get('endDate', '')}\n"
        f"- 最近审查：{analysis.summary}"
    )
    await upsert_entity_page(
        deps.db,
        user_id=deps.user_id,
        entity_type="rental_case",
        entity_key=f"boxim:contract:{cid}",
        title=f"租房合同档案 · {h.get('title') or c.get('contractNo') or cid}",
        summary_md=wiki_md,
        facts_json={
            "contract_id": str(cid),
            "contract_no": c.get("contractNo"),
            "target_city": h.get("city"),
            "rent_price": c.get("rentPrice"),
            "deposit": c.get("deposit"),
            "pay_type": c.get("payType"),
            "start_date": c.get("startDate"),
            "end_date": c.get("endDate"),
            "risk_count": len(analysis.risks),
            "overall_severity": analysis.overall_severity,
            "chat_attribution": analysis.chat_attribution,
            "pending_confirmations_count": len(analysis.pending_confirmations),
        },
        source_tag="legal_agent",
        embedder=deps.embedder,
    )

    # Share normalized target city onto TaskBlackboard so downstream DAG Wave 2 Sub-Agent uses it
    raw_city = str(h.get("city") or "").strip()
    if raw_city:
        shared_facts["target_city"] = raw_city.rstrip("市")
        shared_facts["contract_id"] = str(cid)

    card_actions: list[CardAction] = []
    for item in analysis.pending_confirmations[:2]:
        msg_id = str(item.get("message_id") or "")
        risk_code = str(item.get("risk_code") or "")
        if not msg_id:
            continue
        card_actions.append(
            CardAction(
                type="evidence_confirm",
                label="确认是本套房承诺",
                payload={
                    "contract_id": str(cid),
                    "message_id": msg_id,
                    "risk_code": risk_code,
                    "verdict": "CONFIRMED_TARGET",
                },
            )
        )
        card_actions.append(
            CardAction(
                type="evidence_confirm",
                label="不是，聊另一套房",
                payload={
                    "contract_id": str(cid),
                    "message_id": msg_id,
                    "risk_code": risk_code,
                    "verdict": "OTHER_HOUSE_DISMISSED",
                },
            )
        )

    card_actions.extend(
        [
            CardAction(
                type="deeplink",
                label="去 anyujia 查看原合同",
                url=f"anyujia://contract/{cid}",
            ),
            CardAction(
                type="prompt",
                label="起草与房东的协商修改话术",
                text=f"针对合同 #{cid} 检出的风险条款，请帮我起草一段温和但坚定的与房东协商修改的话术。",
            ),
        ]
    )

    card = CardPayload(
        card_id=f"card_{next_id()}",
        card_type="legal_risk_card",
        agent_id="legal_agent",
        title=(
            f"四维租房风险报告 · 发现 {len(analysis.risks)} 处关注项"
            if analysis.risks
            else "四维租房风险报告 · 未见明显高危项"
        ),
        severity=analysis.overall_severity,
        data={
            "contract_id": str(cid),
            "contract_no": c.get("contractNo"),
            "landlord_credit": analysis.landlord_credit,
            "house": {
                "title": h.get("title"),
                "city": h.get("city"),
                "price": h.get("price"),
                "pay_type": h.get("payType"),
            },
            "chat_message_count": analysis.chat_count,
            "chat_attribution": analysis.chat_attribution,
            "pending_confirmations": analysis.pending_confirmations,
            "risks": [r.to_dict() for r in analysis.risks],
            "disclaimer": DISCLAIMER_TEXT,
        },
        actions=card_actions,
        feedback_enabled=True,
    )

    return {
        "summary": f"{analysis.summary}\n{DISCLAIMER_TEXT}",
        "artifacts": {
            "contract_id": str(cid),
            "risk_count": len(analysis.risks),
            "overall_severity": analysis.overall_severity,
            "pending_confirmations": len(analysis.pending_confirmations),
            "audit_id": str(verdict.audit_id),
        },
        "cards": [card.model_dump()],
        "pending_approvals": [],
    }


def _pick_target_contract_id(
    message: str, shared_facts: dict[str, Any], contracts: list[dict[str, Any]]
) -> int:
    if shared_facts.get("contract_id"):
        return int(shared_facts["contract_id"])
    m = _CONTRACT_ID_RE.search(message)
    if m:
        return int(m.group(1))
    # Try semantic hint match against contract address / contractNo before falling back
    msg_clean = message.strip()
    if len(contracts) > 1 and msg_clean:
        for c in contracts:
            addr = str(c.get("houseAddress") or "")
            cno = str(c.get("contractNo") or "")
            if (cno and cno in msg_clean) or (
                addr and any(tok in msg_clean for tok in _extract_location_tokens(addr))
            ):
                if c.get("contractId") is not None:
                    return int(c["contractId"])
    # Prefer pending-sign contracts (status == 0) first, otherwise latest
    for c in contracts:
        if c.get("status") == 0 and c.get("contractId") is not None:
            return int(c["contractId"])
    return int(contracts[0]["contractId"])


def _extract_location_tokens(address: str) -> list[str]:
    tokens = [t.strip() for t in re.split(r"[省市区县路街道小区\s,，]+", address) if len(t.strip()) >= 2]
    return tokens


def _build_boxim_authorize_url(
    deps: GraphRuntimeDeps,
    *,
    state: str,
    code_challenge: str,
    base_url: str | None = None,
) -> str:
    params = urlencode(
        {
            "response_type": "code",
            "client_id": deps.settings.boxim_oauth_client_id,
            "redirect_uri": deps.settings.boxim_oauth_redirect_uri,
            "scope": " ".join(s for s, _ in REQUIRED_BOXIM_SCOPES),
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
    )
    target = base_url or deps.settings.boxim_oauth_authorize_url
    return f"{target}?{params}"
