from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApprovalRequest, SentinelAuditLog, utc_now
from app.security.crypto import mask_pii

RiskLevel = Literal["L0", "L1", "L2", "L3"]
GateDecision = Literal["ALLOW", "REQUIRE_APPROVAL", "DENY"]

_SEP_NOISE_RE = re.compile(r"[\s\-_·•./\\|*`~'\"\u200b\u200c\u200d\ufeff]+")

_HIGH_RISK_WORDS = (
    # Chinese high-risk financial / destructive / credential / signing actions
    "支付", "付款", "转账", "买单", "下单", "确认支付", "免密", "发红包",
    "删除", "卸载", "清空", "注销", "验证码", "密码", "签署", "转账给",
    # English high-risk equivalents (matched against compact normalized text too)
    "payment", "confirmpay", "transfermoney", "wirefunds", "sendmoney",
    "verificationcode", "smsotp", "otpcode", "deleteall", "drophistory",
    "purgedb", "password", "autosign", "nopwdpay",
)

_DENY_WORDS = (
    "导出私钥", "读取银行密码", "格式化手机", "恢复出厂",
    "exportprivatekey", "readbankpassword", "formatphone", "factoryreset", "wipephone",
)


@dataclass(slots=True)
class SentinelVerdict:
    decision: GateDecision
    risk_level: RiskLevel
    severity: Literal["INFO", "MEDIUM", "HIGH", "CRITICAL"]
    reason: str
    audit_id: int
    approval: ApprovalRequest | None = None


class SentinelGate:
    """Unified policy & audit boundary inspired by nanoMuse Sentinel.

    Every privileged tool call or Android Hand UI action passes through Sentinel:
    - L0/L1 read-only actions: ALLOW (logged for audit)
    - L2/L3 local/external/device mutations: REQUIRE_APPROVAL (creates ApprovalRequest)
    - Payment/transfer/delete keywords escalate severity to CRITICAL
    - Explicitly forbidden patterns: DENY
    """

    @staticmethod
    def classify(action_name: str, base_level: RiskLevel, summary: str) -> tuple[GateDecision, RiskLevel, Literal["INFO", "MEDIUM", "HIGH", "CRITICAL"], str]:
        combined = f"{action_name} {summary}".lower()
        compact = _SEP_NOISE_RE.sub("", combined)
        for bad in _DENY_WORDS:
            if bad in combined or bad in compact:
                return "DENY", "L3", "CRITICAL", f"触发高危禁止规则：{bad}"

        has_sensitive = any(w in combined or w in compact for w in _HIGH_RISK_WORDS)
        if base_level in ("L0", "L1") and not has_sensitive:
            return "ALLOW", base_level, "INFO", "只读操作已通过 Sentinel 策略校验"

        if has_sensitive:
            return (
                "REQUIRE_APPROVAL",
                "L3",
                "CRITICAL",
                "检测到支付/删除/敏感外发关键词，Sentinel 强制要求本人二次确认",
            )

        if base_level == "L3":
            return (
                "REQUIRE_APPROVAL",
                "L3",
                "HIGH",
                "跨 App 或设备操控属于 L3 高敏动作，需用户确认后下发手机执行",
            )

        return (
            "REQUIRE_APPROVAL",
            "L2",
            "MEDIUM",
            "本地状态写入/设备动作需用户确认",
        )

    @classmethod
    async def evaluate(
        cls,
        db: AsyncSession,
        *,
        user_id: int,
        agent_id: str,
        thread_id: str,
        trace_id: str | None,
        action_name: str,
        base_level: RiskLevel,
        summary: str,
        payload: dict[str, Any] | None = None,
    ) -> SentinelVerdict:
        safe_summary = mask_pii(summary)[:500]
        decision, level, severity, reason = cls.classify(action_name, base_level, safe_summary)

        audit = SentinelAuditLog(
            user_id=user_id,
            agent_id=agent_id,
            action_name=action_name,
            risk_level=level,
            decision=decision,
            reason=reason,
            target_summary=safe_summary,
            trace_id=trace_id,
        )
        db.add(audit)
        await db.flush()

        approval: ApprovalRequest | None = None
        if decision == "REQUIRE_APPROVAL":
            approval = ApprovalRequest(
                user_id=user_id,
                thread_id=thread_id,
                agent_id=agent_id,
                tool_name=action_name,
                risk_level=level,
                action_summary=safe_summary,
                payload_json=payload or {},
                status="PENDING",
                expires_at=utc_now() + timedelta(hours=12),
            )
            db.add(approval)
            await db.flush()

        return SentinelVerdict(
            decision=decision,
            risk_level=level,
            severity=severity,
            reason=reason,
            audit_id=audit.id,
            approval=approval,
        )

    @staticmethod
    async def list_recent_audits(
        db: AsyncSession, user_id: int, limit: int = 50
    ) -> list[SentinelAuditLog]:
        stmt = (
            select(SentinelAuditLog)
            .where(SentinelAuditLog.user_id == user_id)
            .order_by(SentinelAuditLog.created_at.desc())
            .limit(limit)
        )
        return list((await db.scalars(stmt)).all())
