import '../models/offline_models.dart';

class OfflineContractFinding {
  const OfflineContractFinding({
    required this.code,
    required this.level,
    required this.title,
    required this.legalBasis,
    required this.suggestion,
  });

  final String code;
  final String level; // HIGH | MEDIUM | LOW
  final String title;
  final String legalBasis;
  final String suggestion;
}

class OfflineContractReport {
  const OfflineContractReport({
    required this.severity,
    required this.findings,
  });

  final String severity;
  final List<OfflineContractFinding> findings;

  OfflineCard toCard() {
    if (findings.isEmpty) {
      return const OfflineCard(
        cardType: 'legal_risk_card',
        title: '离线租房合同初审：未命中高危规则项',
        severity: 'LOW',
        summary: '已按《民法典》租赁常见风险规则完成本地扫描，未发现明显霸王条款。重大签约前仍建议结合本地大模型逐条复核。',
      );
    }
    return OfflineCard(
      cardType: 'legal_risk_card',
      title: '离线合同风控发现 ${findings.length} 项风险',
      severity: severity,
      summary: '纯本机规则引擎识别（数据未离开手机）。以下风险仅供法律信息参考，不构成正式律师意见：',
      items: findings
          .map((f) => '[${f.level}] ${f.title}｜${f.legalBasis}｜建议：${f.suggestion}')
          .toList(),
    );
  }
}

/// Pure-offline rental contract clause risk analyzer ported from Mireo legal_analyzer.
class OfflineContractAnalyzer {
  static bool looksLikeContractAudit(String text) {
    const cues = [
      '合同',
      '押金',
      '租客',
      '出租人',
      '承租人',
      '转租',
      '违约金',
      '维修',
      '涨租',
      '定金',
    ];
    final hits = cues.where(text.contains).length;
    return hits >= 2 || (text.contains('审') && text.contains('合同'));
  }

  static OfflineContractReport analyze(String text) {
    final findings = <OfflineContractFinding>[];

    if (_containsAny(text, ['没收全部押金', '押金概不退还', '押金不退', '扣除全部押金'])) {
      findings.add(
        const OfflineContractFinding(
          code: 'DEPOSIT_FORFEITURE',
          level: 'HIGH',
          title: '存在「没收/不退全部押金」霸王条款',
          legalBasis: '《民法典》第585条（违约金过高可请求调减）',
          suggestion: '约定提前通知或协助找到下家后扣除实际欠费与合理违约金，余款7日内退还。',
        ),
      );
    }

    if (_containsAny(text, ['维修全部由租客', '维修均由承租方', '一切维修由租客', '房东不承担维修'])) {
      findings.add(
        const OfflineContractFinding(
          code: 'REPAIR_SHIFT',
          level: 'HIGH',
          title: '法定房屋维修义务被全部转嫁给租客',
          legalBasis: '《民法典》第712条、第713条（出租人维修义务）',
          suggestion: '明确区分：自然老化及主体/管线/家电正常故障由房东维修，人为损坏由租客负责。',
        ),
      );
    }

    if (_containsAny(text, ['随时涨租', '单方调整租金', '随时收回房屋', '随时进房'])) {
      findings.add(
        const OfflineContractFinding(
          code: 'UNILATERAL_RIGHT',
          level: 'HIGH',
          title: '存在单方涨租或随意进房条款',
          legalBasis: '《民法典》第703条、第1032条（住宅安宁与隐私权）',
          suggestion: '删除单方涨租/随时进房表述，明确租期内租金固定且入户须提前24小时征得同意。',
        ),
      );
    }

    if (_containsAny(text, ['先转定金', '微信直接转', '私下转给我', '不用走平台', '绕开平台'])) {
      findings.add(
        const OfflineContractFinding(
          code: 'OFF_PLATFORM_PAY',
          level: 'HIGH',
          title: '疑似诱导脱离监管/私下转定金风险',
          legalBasis: '《民法典》第148条（防范租房欺诈）',
          suggestion: '核验不动产权证及房主身份证原件前切勿私下打款。',
        ),
      );
    }

    if (_containsAny(text, ['二房东', '转租', '托管']) &&
        !text.contains('书面同意转租')) {
      findings.add(
        const OfflineContractFinding(
          code: 'SUBLEASE_PROOF',
          level: 'MEDIUM',
          title: '涉及转租/二房东但未写明原房东书面授权',
          legalBasis: '《民法典》第716条（转租须经原出租人同意）',
          suggestion: '要求出示原房东亲签《同意转租授权书》，核对转租止期不晚于原合同止期。',
        ),
      );
    }

    if (_containsAny(text, ['押二付三', '押三付三', '押金三个月', '押金两个月'])) {
      findings.add(
        const OfflineContractFinding(
          code: 'HIGH_DEPOSIT',
          level: 'MEDIUM',
          title: '押金或预付周期偏高，资金占用风险较大',
          legalBasis: '住房租赁押金监管惯例',
          suggestion: '优先协商押一付一或押一付三，并在合同中写明押金退还时限与违约利息。',
        ),
      );
    }

    final hasHigh = findings.any((f) => f.level == 'HIGH');
    final severity = findings.isEmpty
        ? 'LOW'
        : hasHigh
            ? 'HIGH'
            : 'MEDIUM';
    return OfflineContractReport(severity: severity, findings: findings);
  }

  static bool _containsAny(String source, List<String> keywords) {
    for (final k in keywords) {
      if (source.contains(k)) return true;
    }
    return false;
  }
}
