import '../llm/air_gap_guard.dart';

enum OfflineRiskLevel { l0, l1, l2, l3 }

extension OfflineRiskLevelX on OfflineRiskLevel {
  String get code {
    switch (this) {
      case OfflineRiskLevel.l0:
        return 'L0';
      case OfflineRiskLevel.l1:
        return 'L1';
      case OfflineRiskLevel.l2:
        return 'L2';
      case OfflineRiskLevel.l3:
        return 'L3';
    }
  }

  static OfflineRiskLevel fromCode(String? raw) {
    switch (raw?.toUpperCase()) {
      case 'L0':
        return OfflineRiskLevel.l0;
      case 'L1':
        return OfflineRiskLevel.l1;
      case 'L2':
        return OfflineRiskLevel.l2;
      default:
        return OfflineRiskLevel.l3;
    }
  }
}

enum OfflineGateDecision { allow, requireApproval, deny }

extension OfflineGateDecisionX on OfflineGateDecision {
  String get code {
    switch (this) {
      case OfflineGateDecision.allow:
        return 'ALLOW';
      case OfflineGateDecision.requireApproval:
        return 'REQUIRE_APPROVAL';
      case OfflineGateDecision.deny:
        return 'DENY';
    }
  }
}

class OfflineSentinelVerdict {
  const OfflineSentinelVerdict({
    required this.decision,
    required this.riskLevel,
    required this.severity,
    required this.reason,
    required this.safeSummary,
  });

  final OfflineGateDecision decision;
  final OfflineRiskLevel riskLevel;
  final String severity; // INFO | MEDIUM | HIGH | CRITICAL
  final String reason;
  final String safeSummary;
}

class OfflineApprovalRequest {
  const OfflineApprovalRequest({
    required this.id,
    required this.roomKey,
    required this.agentKey,
    required this.actionType, // clear_trips | clear_room_messages | export_vault | purge_all_data | sensitive_action
    required this.riskLevel,
    required this.severity,
    required this.summary,
    required this.reason,
    required this.createdAt,
    this.status = 'PENDING', // PENDING | APPROVED | REJECTED
    this.payload = const {},
  });

  final String id;
  final String roomKey;
  final String agentKey;
  final String actionType;
  final String riskLevel;
  final String severity;
  final String summary;
  final String reason;
  final DateTime createdAt;
  final String status;
  final Map<String, dynamic> payload;

  OfflineApprovalRequest copyWith({String? status}) => OfflineApprovalRequest(
        id: id,
        roomKey: roomKey,
        agentKey: agentKey,
        actionType: actionType,
        riskLevel: riskLevel,
        severity: severity,
        summary: summary,
        reason: reason,
        createdAt: createdAt,
        status: status ?? this.status,
        payload: payload,
      );

  Map<String, dynamic> toJson() => {
        'id': id,
        'room_key': roomKey,
        'agent_key': agentKey,
        'action_type': actionType,
        'risk_level': riskLevel,
        'severity': severity,
        'summary': summary,
        'reason': reason,
        'created_at': createdAt.toIso8601String(),
        'status': status,
        'payload': payload,
      };

  factory OfflineApprovalRequest.fromJson(Map<String, dynamic> json) {
    return OfflineApprovalRequest(
      id: json['id']?.toString() ?? '',
      roomKey: json['room_key']?.toString() ?? '',
      agentKey: json['agent_key']?.toString() ?? '',
      actionType: json['action_type']?.toString() ?? 'sensitive_action',
      riskLevel: json['risk_level']?.toString() ?? 'L3',
      severity: json['severity']?.toString() ?? 'HIGH',
      summary: json['summary']?.toString() ?? '',
      reason: json['reason']?.toString() ?? '',
      createdAt: DateTime.tryParse(json['created_at']?.toString() ?? '') ??
          DateTime.now(),
      status: json['status']?.toString() ?? 'PENDING',
      payload: json['payload'] is Map
          ? Map<String, dynamic>.from(json['payload'] as Map)
          : const {},
    );
  }
}

class OfflineSentinelAuditEntry {
  const OfflineSentinelAuditEntry({
    required this.id,
    required this.agentKey,
    required this.actionName,
    required this.riskLevel,
    required this.decision,
    required this.reason,
    required this.targetSummary,
    required this.createdAt,
  });

  final String id;
  final String agentKey;
  final String actionName;
  final String riskLevel;
  final String decision; // ALLOW | REQUIRE_APPROVAL | DENY | APPROVED | REJECTED
  final String reason;
  final String targetSummary;
  final DateTime createdAt;

  Map<String, dynamic> toJson() => {
        'id': id,
        'agent_key': agentKey,
        'action_name': actionName,
        'risk_level': riskLevel,
        'decision': decision,
        'reason': reason,
        'target_summary': targetSummary,
        'created_at': createdAt.toIso8601String(),
      };

  factory OfflineSentinelAuditEntry.fromJson(Map<String, dynamic> json) {
    return OfflineSentinelAuditEntry(
      id: json['id']?.toString() ?? '',
      agentKey: json['agent_key']?.toString() ?? '',
      actionName: json['action_name']?.toString() ?? '',
      riskLevel: json['risk_level']?.toString() ?? 'L1',
      decision: json['decision']?.toString() ?? 'ALLOW',
      reason: json['reason']?.toString() ?? '',
      targetSummary: json['target_summary']?.toString() ?? '',
      createdAt: DateTime.tryParse(json['created_at']?.toString() ?? '') ??
          DateTime.now(),
    );
  }
}

/// Pure on-device SentinelGate policy boundary mirroring `agent-server/app/security/sentinel.py`.
///
/// - Normalizes obfuscation separators (`支-付`, `删_除`, zero-width spaces) before checking policies.
/// - L0/L1 read-only actions: ALLOW + local audit log.
/// - L2/L3 local destructive/export/sensitive mutations: REQUIRE_APPROVAL (HITL approval card).
/// - Explicitly forbidden commands (`格式化手机`, `导出私钥`, `读取银行密码`): DENY immediately.
class OfflineSentinelGate {
  static final RegExp _sepNoiseRe =
      RegExp(r'''[\s\-_·•./\\|*`~'"\u200b\u200c\u200d\ufeff]+''');

  static const List<String> _denyWords = [
    '导出私钥', '读取银行密码', '格式化手机', '恢复出厂',
    'exportprivatekey', 'readbankpassword', 'formatphone', 'factoryreset', 'wipephone',
  ];

  static const List<String> _highRiskWords = [
    '支付', '付款', '转账', '买单', '下单', '确认支付', '免密', '发红包',
    '删除全部', '清空全部', '清空所有', '抹除', '注销', '验证码', '密码', '转账给',
    'payment', 'confirmpay', 'transfermoney', 'wirefunds', 'sendmoney',
    'verificationcode', 'smsotp', 'otpcode', 'deleteall', 'drophistory',
    'purgedb', 'password', 'autosign', 'nopwdpay',
  ];

  static OfflineSentinelVerdict classify({
    required String actionName,
    required OfflineRiskLevel baseLevel,
    required String summary,
  }) {
    final safeSummary = AirGapGuard.maskPii(summary);
    final clipped =
        safeSummary.length > 300 ? safeSummary.substring(0, 300) : safeSummary;
    final combined = '$actionName $clipped'.toLowerCase();
    final compact = combined.replaceAll(_sepNoiseRe, '');

    for (final bad in _denyWords) {
      if (combined.contains(bad) || compact.contains(bad)) {
        return OfflineSentinelVerdict(
          decision: OfflineGateDecision.deny,
          riskLevel: OfflineRiskLevel.l3,
          severity: 'CRITICAL',
          reason: '触发端侧高危禁止规则：$bad',
          safeSummary: clipped,
        );
      }
    }

    final hasSensitive =
        _highRiskWords.any((w) => combined.contains(w) || compact.contains(w));

    if ((baseLevel == OfflineRiskLevel.l0 || baseLevel == OfflineRiskLevel.l1) &&
        !hasSensitive) {
      return OfflineSentinelVerdict(
        decision: OfflineGateDecision.allow,
        riskLevel: baseLevel,
        severity: 'INFO',
        reason: '只读或低敏本地操作已通过 Sentinel 策略校验',
        safeSummary: clipped,
      );
    }

    if (hasSensitive) {
      return OfflineSentinelVerdict(
        decision: OfflineGateDecision.requireApproval,
        riskLevel: OfflineRiskLevel.l3,
        severity: 'CRITICAL',
        reason: '检测到支付/清空/敏感凭证关键词，端侧 Sentinel 强制要求本人二次确认',
        safeSummary: clipped,
      );
    }

    if (baseLevel == OfflineRiskLevel.l3) {
      return OfflineSentinelVerdict(
        decision: OfflineGateDecision.requireApproval,
        riskLevel: OfflineRiskLevel.l3,
        severity: 'HIGH',
        reason: '高敏本机数据变更或批量导出属于 L3 动作，需本人确认后执行',
        safeSummary: clipped,
      );
    }

    return OfflineSentinelVerdict(
      decision: OfflineGateDecision.requireApproval,
      riskLevel: OfflineRiskLevel.l2,
      severity: 'MEDIUM',
      reason: '本机数据修改操作（L2）需用户确认后执行',
      safeSummary: clipped,
    );
  }
}
