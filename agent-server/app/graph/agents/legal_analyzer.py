from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DISCLAIMER_TEXT = "结果仅供法律信息参考，可能遗漏风险，不构成正式律师意见；重大签约或维权决定请咨询专业律师。"

_SUB_LANDLORD_THRESHOLD = 3
_WALKBACK_KEYWORDS = (
    "这套不行",
    "这套不退",
    "以合同为准",
    "这套必须押二",
    "这套不包修",
    "这套不算",
    "刚才说的是另一套",
    "之前那套",
)
_OFF_PLATFORM_KEYWORDS = (
    "先转定金",
    "先打定金",
    "微信直接转",
    "私下转给我",
    "不用走平台",
    "绕开平台",
    "支付宝直接转",
)


@dataclass(slots=True)
class LegalRiskFinding:
    risk_code: str
    level: str  # HIGH | MEDIUM | LOW
    dimension: str  # LANDLORD_CREDIT | HOUSE_VS_CONTRACT | CONTRACT_CLAUSE | CHAT_CONFLICT
    title: str
    conclusion: str
    contract_quote: str = ""
    chat_quote: str = ""
    legal_basis: str = ""
    suggestion: str = ""
    confidence: str = "HIGH"  # HIGH | MEDIUM_AMBIGUOUS
    attribution_status: str = "CONFIRMED_TARGET"
    needs_confirmation: bool = False
    evidence_message_id: str | None = None
    context_messages: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "risk_code": self.risk_code,
            "level": self.level,
            "dimension": self.dimension,
            "title": self.title,
            "conclusion": self.conclusion,
            "contract_quote": self.contract_quote,
            "chat_quote": self.chat_quote,
            "legal_basis": self.legal_basis,
            "suggestion": self.suggestion,
            "confidence": self.confidence,
            "attribution_status": self.attribution_status,
            "needs_confirmation": self.needs_confirmation,
            "evidence_message_id": self.evidence_message_id,
            "context_messages": list(self.context_messages),
        }


@dataclass(slots=True)
class FourDimAnalysisResult:
    overall_severity: str  # INFO | LOW | MEDIUM | HIGH | CRITICAL
    summary: str
    risks: list[LegalRiskFinding] = field(default_factory=list)
    landlord_credit: dict[str, Any] = field(default_factory=dict)
    contract_summary: dict[str, Any] = field(default_factory=dict)
    house_summary: dict[str, Any] = field(default_factory=dict)
    chat_count: int = 0
    chat_attribution: dict[str, Any] = field(default_factory=dict)
    pending_confirmations: list[dict[str, Any]] = field(default_factory=list)


def analyze_four_dimensional_rental(
    bundle: dict[str, Any],
    *,
    confirmations: dict[str, str] | None = None,
) -> FourDimAnalysisResult:
    """Deterministic 4-dimensional cross-audit with 1-landlord-N-houses isolation,
    confidence grading, human confirmation overrides, and sub-landlord entity risk aggregation."""
    contract = bundle.get("contract") or {}
    house = bundle.get("house") or {}
    credit = bundle.get("landlordCredit") or {}
    chats = bundle.get("chatMessages") or []
    cross_house_signals = bundle.get("crossHouseSignals") or []
    chat_attribution = dict(bundle.get("chatAttribution") or {})
    confirm_map = {str(k): str(v) for k, v in (confirmations or {}).items()}

    findings: list[LegalRiskFinding] = []
    terms = str(contract.get("terms") or "")
    snapshot = str(contract.get("snapshotText") or terms)
    rent_price = int(contract.get("rentPrice") or 0)
    deposit = int(contract.get("deposit") or 0)
    pay_type = str(contract.get("payType") or "")

    # === Dimension 1: Landlord Credit Profile (Cross-House Entity Risk Aggregated) ===
    if credit.get("isBanned") is True:
        findings.append(
            LegalRiskFinding(
                risk_code="LANDLORD_BANNED",
                level="HIGH",
                dimension="LANDLORD_CREDIT",
                title="房东账号处于异常/封禁状态",
                conclusion="该房东账号已被平台标记封禁，继续签约或打款存在极高欺诈风险。",
                legal_basis="《民法典》第148条（欺诈可撤销合同）",
                suggestion="立即停止线下转账与签约，核实对方产权身份后再考虑。",
                attribution_status="CROSS_HOUSE_ENTITY_RISK",
            )
        )
    elif credit.get("isVerifiedLandlord") is False:
        findings.append(
            LegalRiskFinding(
                risk_code="LANDLORD_UNVERIFIED",
                level="HIGH",
                dimension="LANDLORD_CREDIT",
                title="房东尚未通过平台实名/产权认证",
                conclusion="对方尚未完成房东产权或转租授权审核，存在无权处分或二房东违规转租风险。",
                legal_basis="《民法典》第716条（承租人转租须经出租人同意）",
                suggestion="签约前务必现场核验不动产权证原件及房主本人身份证；若为二房东，必须查看原房东书面同意转租书。",
                attribution_status="CROSS_HOUSE_ENTITY_RISK",
            )
        )

    total_houses = int(credit.get("totalHouseCount") or 0)
    active_houses = int(credit.get("activeHouseCount") or 0)
    suspected_sub = (
        bool(credit.get("suspectedSubLandlord"))
        or total_houses >= _SUB_LANDLORD_THRESHOLD
        or active_houses >= _SUB_LANDLORD_THRESHOLD
    )
    if suspected_sub:
        house_scale = max(total_houses, active_houses)
        has_proof = credit.get("hasProofSubmitted") is True
        findings.append(
            LegalRiskFinding(
                risk_code="SUSPECTED_SUB_LANDLORD",
                level="MEDIUM" if has_proof else "HIGH",
                dimension="LANDLORD_CREDIT",
                title=f"疑似职业二房东/托管机构（名下共管理 {house_scale} 套房源）",
                conclusion=(
                    f"该房东账号下共有 {total_houses} 套房源（在架 {active_houses} 套），明显超出个人自住房规模，"
                    "需重点排查二房东未经原房主书面同意转租、长收短付或租期错配风险。"
                ),
                legal_basis="《民法典》第716条（承租人转租须经原出租人书面同意，否则原出租人有权解除合同）",
                suggestion="签约前务必核验《不动产权证》原件及原房东亲签《同意转租授权书》，确认转租止期不晚于原租赁合同止期。",
                attribution_status="CROSS_HOUSE_ENTITY_RISK",
            )
        )

    confirmed_reports = int(credit.get("confirmedReports") or 0)
    if confirmed_reports > 0:
        reasons = credit.get("reportReasons") or {}
        reason_text = "、".join(f"{k}({v}次)" for k, v in reasons.items()) or "存在违规记录"
        findings.append(
            LegalRiskFinding(
                risk_code="LANDLORD_CONFIRMED_REPORTS",
                level="HIGH",
                dimension="LANDLORD_CREDIT",
                title=f"房东存在 {confirmed_reports} 次平台核实举报记录",
                conclusion=f"该房东历史举报记录涉及：{reason_text}，履约信用需重点警惕。",
                legal_basis="《民法典》第509条（诚实信用原则）",
                suggestion="切勿私下提前付定金，所有房屋现状与交接清单拍照留证后再签。",
                attribution_status="CROSS_HOUSE_ENTITY_RISK",
            )
        )

    avg_rating = float(credit.get("avgRating") or 0.0)
    review_count = int(credit.get("reviewCount") or 0)
    tags = credit.get("frequentTags") or []
    if review_count > 0 and avg_rating <= 3.0:
        findings.append(
            LegalRiskFinding(
                risk_code="LANDLORD_LOW_RATING",
                level="MEDIUM",
                dimension="LANDLORD_CREDIT",
                title=f"房东历史租客评分偏低（{avg_rating} 分 / {review_count} 条评价）",
                conclusion=f"历史租客高频反馈标签：{'、'.join(tags) if tags else '满意度偏低'}。",
                legal_basis="《民法典》第708条（出租人交付及维护租赁物义务）",
                suggestion="重点核对退租验收标准、押金退还时限与家电折旧约定。",
                attribution_status="CROSS_HOUSE_ENTITY_RISK",
            )
        )

    # === Dimension 2: House Listing vs Contract Consistency ===
    house_price = int(house.get("price") or 0)
    if house_price > 0 and rent_price > house_price:
        diff = rent_price - house_price
        findings.append(
            LegalRiskFinding(
                risk_code="PRICE_HIGHER_THAN_LISTING",
                level="HIGH",
                dimension="HOUSE_VS_CONTRACT",
                title=f"合同月租比房源挂牌价高出 {diff} 元",
                conclusion=f"房源挂牌价为 {house_price} 元/月，但合同正文写为 {rent_price} 元/月。",
                contract_quote=f"合同月租金：{rent_price} 元/月（房源挂牌：{house_price} 元/月）",
                legal_basis="《民法典》第472条、第509条（要约与诚信履约）",
                suggestion="签约前确认多出的费用是否包含物业/宽带，若为临时涨价请要求改回挂牌价或明确明细。",
            )
        )

    house_pay = str(house.get("payType") or "")
    if house_pay and pay_type and house_pay != pay_type:
        findings.append(
            LegalRiskFinding(
                risk_code="PAY_TYPE_MISMATCH",
                level="MEDIUM",
                dimension="HOUSE_VS_CONTRACT",
                title=f"付款方式与房源挂牌不一致（{house_pay} → {pay_type}）",
                conclusion=f"房源展示为「{house_pay}」，合同实际约定为「{pay_type}」，前期资金占用增加。",
                contract_quote=f"合同付款方式：{pay_type}（房源挂牌：{house_pay}）",
                legal_basis="《民法典》第496条（格式条款提示说明义务）",
                suggestion="如未事先沟通同意变更付款周期，建议要求按原挂牌方式调整。",
            )
        )

    if rent_price > 0 and deposit > rent_price * 2:
        findings.append(
            LegalRiskFinding(
                risk_code="EXCESSIVE_DEPOSIT",
                level="HIGH",
                dimension="CONTRACT_CLAUSE",
                title=f"押金超过 2 个月租金（押金 {deposit} 元）",
                conclusion="押金比例偏高，一旦发生退租争议租客资金被占用风险大。",
                contract_quote=f"月租金：{rent_price} 元，押金：{deposit} 元",
                legal_basis="《住房租赁条例》及各地租赁押金监管规定",
                suggestion="常规市场惯例为押一，建议协商降至 1 个月租金并明确退租 7 日内无息退还。",
            )
        )

    # === Dimension 3: Unfair Contract Clauses ===
    if any(k in snapshot for k in ("没收全部押金", "押金概不退还", "押金不退", "扣除全部押金")):
        findings.append(
            LegalRiskFinding(
                risk_code="DEPOSIT_FORFEITURE_CLAUSE",
                level="HIGH",
                dimension="CONTRACT_CLAUSE",
                title="合同存在「没收/不退全部押金」霸王条款",
                conclusion="合同约定提前退租或轻微违约即没收全部押金，显失公平且可能过高。",
                contract_quote=_extract_matching_clause(terms or snapshot, ("没收", "不退", "押金")),
                legal_basis="《民法典》第585条（违约金过分高于实际损失可请求调减）",
                suggestion="改为：提前30天书面通知或协助找到新租客后，扣除实际欠费及合理违约金，余款7日内退还。",
            )
        )

    if any(k in snapshot for k in ("维修全部由租客", "维修均由承租方", "一切维修由租客", "房东不承担维修")):
        findings.append(
            LegalRiskFinding(
                risk_code="REPAIR_DUTY_SHIFT",
                level="HIGH",
                dimension="CONTRACT_CLAUSE",
                title="合同将法定房屋维修义务全部转嫁给租客",
                conclusion="自然老化、主体结构及标配家电正常损耗原则上应由出租人负责维修。",
                contract_quote=_extract_matching_clause(terms or snapshot, ("维修", "损坏")),
                legal_basis="《民法典》第712条、第713条（出租人维修义务）",
                suggestion="明确区分：非人为损坏及房屋主体/管线/家电自然故障由房东3日内维修，人为损坏由租客承担。",
            )
        )

    if any(k in snapshot for k in ("随时涨租", "单方调整租金", "随时收回房屋", "随时进房")):
        findings.append(
            LegalRiskFinding(
                risk_code="UNILATERAL_RIGHT_CLAUSE",
                level="HIGH",
                dimension="CONTRACT_CLAUSE",
                title="合同存在房东单方涨租或随意进房条款",
                conclusion="租赁期内房东不得无故单方提高租金或未经租客同意擅自进入租赁房屋。",
                contract_quote=_extract_matching_clause(terms or snapshot, ("涨租", "收回", "进房")),
                legal_basis="《民法典》第703条、第1032条（隐私与住宅安宁权）",
                suggestion="删除单方涨租/随意进房约定，约定租赁期内租金固定且入户需提前24小时征得租客同意。",
            )
        )

    # === Dimension 4: House-Attributed Private Chat Promises vs Written Contract ===
    landlord_msgs = [m for m in chats if m.get("senderRole") == "LANDLORD"]

    if any(k in snapshot for k in ("没收全部押金", "押金概不退还", "押金不退")):
        deposit_ev = _find_best_chat_evidence(
            landlord_msgs,
            ("全额退押金", "退押金", "找到下家就退", "提前15天", "提前说就退"),
            confirm_map,
        )
        if deposit_ev is not None:
            is_ambiguous = deposit_ev["needs_confirmation"]
            conclusion = (
                "该房东名下涉及多套房源，此条聊天记录未绑定明确房源卡片或 ref_house_id，"
                "可能是沟通另一套房时的承诺。请核对下方聊天上下文后点击确认，避免误判。"
                if is_ambiguous
                else "口头/聊天承诺与书面正式合同直接矛盾，签约后容易引发退押金纠纷。"
            )
            if deposit_ev["walked_back_quote"]:
                conclusion += f"（另请注意：房东在后续聊天中疑似改口/限定了条件：{deposit_ev['walked_back_quote']}）"
            findings.append(
                LegalRiskFinding(
                    risk_code="CHAT_VS_CONTRACT_DEPOSIT_CONFLICT",
                    level="MEDIUM" if is_ambiguous else "HIGH",
                    dimension="CHAT_CONFLICT",
                    title=(
                        "【待核实·疑似跨房源】房东曾承诺可退押金，与当前合同「没收押金」冲突"
                        if is_ambiguous
                        else "【跨源冲突】房东私聊承诺可退押金，但合同正文写「没收押金」"
                    ),
                    conclusion=conclusion,
                    contract_quote=_extract_matching_clause(terms or snapshot, ("没收", "押金", "不退")),
                    chat_quote=deposit_ev["quote"],
                    legal_basis="《民法典》第469条、第510条（书面合同与补充约定效力）",
                    suggestion=(
                        "请先确认该句是否为本套房约定；若确认是本套房，务必写入合同补充条款并保留聊天录屏。"
                        if is_ambiguous
                        else "切勿轻信“合同只是模板”，务必把聊天中的退押金承诺逐字写入合同补充条款并保留完整聊天录屏。"
                    ),
                    confidence=deposit_ev["confidence"],
                    attribution_status=deposit_ev["attribution_status"],
                    needs_confirmation=is_ambiguous,
                    evidence_message_id=deposit_ev["message_id"],
                    context_messages=deposit_ev["context_messages"],
                )
            )

    if any(k in snapshot for k in ("维修全部由租客", "维修均由承租方", "一切维修由租客")):
        repair_ev = _find_best_chat_evidence(
            landlord_msgs,
            ("我来修", "房东负责修", "坏了我修", "维修我出", "免费维修"),
            confirm_map,
        )
        if repair_ev is not None:
            is_ambiguous = repair_ev["needs_confirmation"]
            conclusion = (
                "该房东涉及多套房源，此条维修承诺未绑定明确房源上下文，请核对上下文确认是否针对本套房。"
                if is_ambiguous
                else "聊天记录与书面合同责任归属相反，存在事后推诿风险。"
            )
            if repair_ev["walked_back_quote"]:
                conclusion += f"（后续房东疑似改口：{repair_ev['walked_back_quote']}）"
            findings.append(
                LegalRiskFinding(
                    risk_code="CHAT_VS_CONTRACT_REPAIR_CONFLICT",
                    level="MEDIUM" if is_ambiguous else "HIGH",
                    dimension="CHAT_CONFLICT",
                    title=(
                        "【待核实·疑似跨房源】房东曾承诺负责维修，与当前合同约定冲突"
                        if is_ambiguous
                        else "【跨源冲突】房东聊天承诺负责维修，但合同约定维修全由租客承担"
                    ),
                    conclusion=conclusion,
                    contract_quote=_extract_matching_clause(terms or snapshot, ("维修",)),
                    chat_quote=repair_ev["quote"],
                    legal_basis="《民法典》第712条（出租人维修义务）",
                    suggestion=(
                        "请确认该承诺是否属于本套房；若确认，签约前请补录进合同补充条款。"
                        if is_ambiguous
                        else "将聊天记录中房东承诺的维修范围补录进合同补充条款后再签名。"
                    ),
                    confidence=repair_ev["confidence"],
                    attribution_status=repair_ev["attribution_status"],
                    needs_confirmation=is_ambiguous,
                    evidence_message_id=repair_ev["message_id"],
                    context_messages=repair_ev["context_messages"],
                )
            )

    # Off-platform payment solicitation: person-level fraud warning preserved even across houses!
    off_pay_ev = _find_best_chat_evidence(
        landlord_msgs,
        _OFF_PLATFORM_KEYWORDS,
        confirm_map,
        check_walkback=False,
    )
    if off_pay_ev is not None:
        findings.append(
            LegalRiskFinding(
                risk_code="CHAT_OFF_PLATFORM_PAYMENT",
                level="HIGH",
                dimension="CHAT_CONFLICT",
                title="房东在聊天中要求先私下转账/绕开平台",
                conclusion="未签约或未核验产权前私下转账定金，一旦纠纷难以通过平台保障追回。",
                chat_quote=off_pay_ev["quote"],
                legal_basis="《民法典》第586条（定金须书面约定且不超过主合同标的额20%）",
                suggestion="拒绝口头私下转账定金，坚持核验原件并在平台签署正式电子合同后付款。",
                confidence="HIGH",
                attribution_status=(
                    "CROSS_HOUSE_ENTITY_RISK"
                    if off_pay_ev["needs_confirmation"]
                    else off_pay_ev["attribution_status"]
                ),
                evidence_message_id=off_pay_ev["message_id"],
                context_messages=off_pay_ev["context_messages"],
            )
        )
    elif cross_house_signals:
        first_sig = next(
            (s for s in cross_house_signals if s.get("signalType") == "OFF_PLATFORM_PAYMENT"),
            None,
        )
        if first_sig is not None:
            sig_seq = first_sig.get("seqNo")
            sig_house = first_sig.get("attributedHouseTitle") or f"房源#{first_sig.get('attributedHouseId', '')}"
            sig_quote = (
                f"房东(历史聊{sig_house}·消息#{sig_seq})：{str(first_sig.get('content') or '')[:140]}"
            )
            findings.append(
                LegalRiskFinding(
                    risk_code="CROSS_HOUSE_OFF_PLATFORM_PAYMENT",
                    level="HIGH",
                    dimension="LANDLORD_CREDIT",
                    title="【跨房源主体预警】该房东在聊其他房源时曾诱导私下转账",
                    conclusion=(
                        f"虽已将「{sig_house}」的租金/押金承诺隔离出本套房条款比对，但该房东曾明确引导绕开平台私下转定金，"
                        "属于高危主体欺诈习惯，签约本套房时务必严格走平台托管。"
                    ),
                    chat_quote=sig_quote,
                    legal_basis="《民法典》第586条、第148条（定金书面形式与欺诈防范）",
                    suggestion="切勿向该房东任何个人微信/支付宝提前私下打款，坚持在平台内完成合同签署与资金支付。",
                    confidence="HIGH",
                    attribution_status="CROSS_HOUSE_ENTITY_RISK",
                    evidence_message_id=(
                        str(first_sig.get("messageId")) if first_sig.get("messageId") is not None else None
                    ),
                )
            )

    pending_confirmations = [
        {
            "risk_code": f.risk_code,
            "message_id": f.evidence_message_id,
            "title": f.title,
            "chat_quote": f.chat_quote,
            "context_messages": f.context_messages,
        }
        for f in findings
        if f.needs_confirmation and f.evidence_message_id
    ]

    # Compute overall severity & concise executive summary
    high_cnt = sum(1 for f in findings if f.level == "HIGH")
    med_cnt = sum(1 for f in findings if f.level == "MEDIUM")
    if high_cnt >= 1:
        overall = "HIGH"
    elif med_cnt >= 1:
        overall = "MEDIUM"
    else:
        overall = "LOW"

    c_no = contract.get("contractNo") or contract.get("contractId") or ""
    excluded_other = int(chat_attribution.get("excludedOtherHouseCount") or 0)
    ambiguous_cnt = len(pending_confirmations)
    isolation_note = ""
    if excluded_other > 0 or ambiguous_cnt > 0:
        parts = []
        if excluded_other > 0:
            parts.append(f"已隔离该房东其他房源聊天 {excluded_other} 条")
        if ambiguous_cnt > 0:
            parts.append(f"{ambiguous_cnt} 项疑似跨房源承诺待你确认")
        isolation_note = f"（{'，'.join(parts)}）"

    if findings:
        top_titles = "；".join(f.title for f in findings[:3])
        summary = (
            f"已完成合同 {c_no} 的四维交叉法律审查（涵盖房东信用、房源挂牌、合同条款与 {len(chats)} 条私聊记录{isolation_note}）："
            f"共发现 {high_cnt} 项高风险、{med_cnt} 项中风险。核心问题：{top_titles}。"
        )
    else:
        summary = (
            f"已完成合同 {c_no} 的四维交叉法律审查（涵盖房东信用、房源挂牌、合同条款与 {len(chats)} 条私聊记录{isolation_note}）："
            "暂未检出明显高危霸王条款或跨源冲突，签约前仍建议现场核对房屋交接清单与水电表底数。"
        )

    return FourDimAnalysisResult(
        overall_severity=overall,
        summary=summary,
        risks=findings,
        landlord_credit=credit,
        contract_summary=contract,
        house_summary=house,
        chat_count=len(chats),
        chat_attribution=chat_attribution,
        pending_confirmations=pending_confirmations,
    )


def _extract_matching_clause(text: str, keywords: tuple[str, ...]) -> str:
    for seg in text.replace("。", "\n").replace("；", "\n").splitlines():
        clean = seg.strip()
        if clean and any(k in clean for k in keywords):
            return clean[:160]
    return text.strip()[:160]


def _resolve_msg_status(msg: dict[str, Any], confirm_map: dict[str, str]) -> str:
    msg_id = str(msg.get("messageId")) if msg.get("messageId") is not None else ""
    if msg_id and msg_id in confirm_map:
        verdict = confirm_map[msg_id].upper()
        if verdict == "OTHER_HOUSE_DISMISSED":
            return "DISMISSED"
        if verdict == "CONFIRMED_TARGET":
            return "USER_CONFIRMED"
    raw = str(msg.get("attribution") or "MATCHED_TARGET").upper()
    if raw == "OTHER_HOUSE":
        return "OTHER_HOUSE"
    if raw == "AMBIGUOUS":
        return "AMBIGUOUS"
    return "CONFIRMED_TARGET"


def _format_quote(msg: dict[str, Any], status: str) -> str:
    content = str(msg.get("content") or "").strip()
    seq = msg.get("seqNo")
    source = str(msg.get("attributionSource") or "")
    source_tag = ""
    if status == "USER_CONFIRMED":
        source_tag = "·已人工确认本房源"
    elif source == "REF_HOUSE_ID":
        source_tag = "·ref_house_id强绑定"
    elif source == "CARD_ANCHOR":
        source_tag = "·房源卡片分段"
    elif status == "AMBIGUOUS":
        source_tag = "·未绑定房源/待核实"
    prefix = f"房东(消息#{seq}{source_tag})：" if seq is not None else f"房东({source_tag.lstrip('·') or '私聊'})："
    return f"{prefix}{content[:140]}"


def _find_best_chat_evidence(
    messages: list[dict[str, Any]],
    keywords: tuple[str, ...],
    confirm_map: dict[str, str],
    *,
    check_walkback: bool = True,
) -> dict[str, Any] | None:
    high_candidate: tuple[int, dict[str, Any], str] | None = None
    ambiguous_candidate: tuple[int, dict[str, Any], str] | None = None

    for idx in range(len(messages) - 1, -1, -1):
        m = messages[idx]
        status = _resolve_msg_status(m, confirm_map)
        if status in ("OTHER_HOUSE", "DISMISSED"):
            continue
        content = str(m.get("content") or "").strip()
        if not content or not any(k in content for k in keywords):
            continue
        if status in ("CONFIRMED_TARGET", "USER_CONFIRMED") and high_candidate is None:
            high_candidate = (idx, m, status)
            break
        if status == "AMBIGUOUS" and ambiguous_candidate is None:
            ambiguous_candidate = (idx, m, status)

    chosen = high_candidate or ambiguous_candidate
    if chosen is None:
        return None

    chosen_idx, msg, status = chosen
    walked_back_quote = ""
    if check_walkback:
        for later in messages[chosen_idx + 1 :]:
            later_status = _resolve_msg_status(later, confirm_map)
            if later_status in ("OTHER_HOUSE", "DISMISSED"):
                continue
            later_text = str(later.get("content") or "").strip()
            if later_text and any(wk in later_text for wk in _WALKBACK_KEYWORDS):
                walked_back_quote = _format_quote(later, later_status)
                break

    needs_confirm = status == "AMBIGUOUS"
    raw_ctx = msg.get("contextMessages")
    context_messages = [str(line) for line in raw_ctx] if isinstance(raw_ctx, list) else []

    return {
        "quote": _format_quote(msg, status),
        "message_id": str(msg.get("messageId")) if msg.get("messageId") is not None else None,
        "confidence": "MEDIUM_AMBIGUOUS" if needs_confirm else "HIGH",
        "attribution_status": "AMBIGUOUS_MULTI_HOUSE" if needs_confirm else status,
        "needs_confirmation": needs_confirm,
        "context_messages": context_messages,
        "walked_back_quote": walked_back_quote,
    }
