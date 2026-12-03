import 'package:flutter/material.dart';

import '../../core/models/agent_models.dart';
import '../utils/formatters.dart';

class AgentCardView extends StatelessWidget {
  const AgentCardView({
    super.key,
    required this.card,
    required this.approvalStates,
    this.evidenceConfirmStates = const {},
    required this.onOpenUrl,
    required this.onPrompt,
    required this.onApprove,
    required this.onReject,
    required this.onFeedback,
    this.onConfirmEvidence,
    this.onHandoff,
  });

  final CardPayload card;
  final Map<String, String> approvalStates;
  final Map<String, String> evidenceConfirmStates;
  final ValueChanged<String> onOpenUrl;
  final ValueChanged<String> onPrompt;
  final ValueChanged<String> onApprove;
  final ValueChanged<String> onReject;
  final void Function(String reminderId, String feedbackType) onFeedback;
  final void Function(String contractId, String messageId, String verdict, String riskCode)?
      onConfirmEvidence;
  final void Function(String targetAgentKey, String forwardMessage)? onHandoff;

  Color _accentColor(BuildContext context) {
    switch (card.severity) {
      case 'CRITICAL':
      case 'HIGH':
        return const Color(0xFFDC2626);
      case 'MEDIUM':
        return const Color(0xFFD97706);
      default:
        return Theme.of(context).colorScheme.primary;
    }
  }

  IconData _cardIcon() {
    switch (card.cardType) {
      case 'train_plan_card':
        return Icons.train_rounded;
      case 'weather_brief_card':
        return Icons.cloud_outlined;
      case 'oauth_connect_card':
        return Icons.link_rounded;
      case 'legal_risk_card':
        return Icons.gavel_rounded;
      case 'approval_action_card':
        return Icons.verified_user_outlined;
      case 'agent_handoff_card':
        return Icons.swap_horiz_rounded;
      case 'reminder_card':
      default:
        return Icons.notifications_active_outlined;
    }
  }

  @override
  Widget build(BuildContext context) {
    final accent = _accentColor(context);
    final cs = Theme.of(context).colorScheme;

    return Container(
      margin: const EdgeInsets.only(top: 8),
      decoration: BoxDecoration(
        color: cs.surface,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: accent.withAlpha(72)),
        boxShadow: [
          BoxShadow(
            color: Colors.black.withAlpha(10),
            blurRadius: 10,
            offset: const Offset(0, 3),
          ),
        ],
      ),
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Container(
                  padding: const EdgeInsets.all(6),
                  decoration: BoxDecoration(
                    color: accent.withAlpha(30),
                    borderRadius: BorderRadius.circular(10),
                  ),
                  child: Icon(_cardIcon(), size: 18, color: accent),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    card.title,
                    style: Theme.of(context).textTheme.titleSmall?.copyWith(
                          fontWeight: FontWeight.w700,
                        ),
                  ),
                ),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                  decoration: BoxDecoration(
                    color: cs.surfaceContainerHighest,
                    borderRadius: BorderRadius.circular(20),
                  ),
                  child: Text(
                    agentDisplayName(card.agentId),
                    style: Theme.of(context).textTheme.labelSmall,
                  ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            _buildBody(context),
            if (card.actions.isNotEmpty) ...[
              const SizedBox(height: 12),
              _buildActions(context),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildBody(BuildContext context) {
    switch (card.cardType) {
      case 'train_plan_card':
        return _buildTrainBody(context);
      case 'weather_brief_card':
        return _buildWeatherBody(context);
      case 'oauth_connect_card':
        return _buildOAuthBody(context);
      case 'legal_risk_card':
        return _buildLegalBody(context);
      case 'approval_action_card':
        return _buildApprovalBody(context);
      case 'agent_handoff_card':
        return _buildHandoffBody(context);
      case 'reminder_card':
      default:
        return _buildReminderBody(context);
    }
  }

  Widget _buildTrainBody(BuildContext context) {
    final trains = (card.data['trains'] as List<dynamic>? ?? const []);
    final notice = card.data['notice']?.toString();
    final source = card.data['source']?.toString() ?? '';

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (trains.isNotEmpty)
          ...trains.take(5).map((raw) {
            final item = raw is Map<String, dynamic> ? raw : {'summary': raw.toString()};
            final title = item['train_no']?.toString() ?? item['summary']?.toString() ?? '';
            final dep = item['depart']?.toString();
            final arr = item['arrive']?.toString();
            final seat = item['second_class']?.toString();
            return Padding(
              padding: const EdgeInsets.symmetric(vertical: 4),
              child: Row(
                children: [
                  Text(title, style: const TextStyle(fontWeight: FontWeight.w700)),
                  if (dep != null && arr != null) ...[
                    const SizedBox(width: 10),
                    Text('$dep → $arr'),
                  ],
                  const Spacer(),
                  if (seat != null)
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                      decoration: BoxDecoration(
                        color: const Color(0xFFDCFCE7),
                        borderRadius: BorderRadius.circular(8),
                      ),
                      child: Text(
                        '二等座: $seat',
                        style: const TextStyle(
                          fontSize: 12,
                          color: Color(0xFF166534),
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                ],
              ),
            );
          }),
        if (notice != null && notice.isNotEmpty)
          Text(
            notice,
            style: Theme.of(context).textTheme.bodySmall?.copyWith(
                  color: Theme.of(context).colorScheme.onSurfaceVariant,
                ),
          ),
        if (source.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(
              '数据源：$source',
              style: Theme.of(context).textTheme.labelSmall?.copyWith(
                    color: Theme.of(context).colorScheme.outline,
                  ),
            ),
          ),
      ],
    );
  }

  Widget _buildWeatherBody(BuildContext context) {
    final condition = card.data['condition']?.toString();
    final tmin = card.data['temp_min_c'];
    final tmax = card.data['temp_max_c'];
    final rain = card.data['rain_probability'];
    final advice = card.data['advice']?.toString();
    final notice = card.data['notice']?.toString();

    if (condition == null) {
      return Text(notice ?? '暂无天气详情', style: Theme.of(context).textTheme.bodySmall);
    }

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Wrap(
          spacing: 8,
          runSpacing: 6,
          children: [
            Chip(label: Text(condition), visualDensity: VisualDensity.compact),
            if (tmin != null && tmax != null)
              Chip(label: Text('$tmin°C ~ $tmax°C'), visualDensity: VisualDensity.compact),
            if (rain != null)
              Chip(label: Text('降水概率 $rain%'), visualDensity: VisualDensity.compact),
          ],
        ),
        if (advice != null && advice.isNotEmpty) ...[
          const SizedBox(height: 6),
          Text('出行建议：$advice', style: Theme.of(context).textTheme.bodyMedium),
        ],
      ],
    );
  }

  Widget _buildOAuthBody(BuildContext context) {
    final scopes = (card.data['scopes'] as List<dynamic>? ?? const []);
    final promise = card.data['privacy_promise']?.toString() ?? '';

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const Text('本次将申请以下只读权限：', style: TextStyle(fontWeight: FontWeight.w600, fontSize: 13)),
        const SizedBox(height: 6),
        ...scopes.whereType<Map<String, dynamic>>().map(
              (s) => Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Icon(Icons.check_circle_outline, size: 15, color: Color(0xFF059669)),
                    const SizedBox(width: 6),
                    Expanded(
                      child: Text(
                        s['description']?.toString() ?? s['scope']?.toString() ?? '',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                    ),
                  ],
                ),
              ),
            ),
        if (promise.isNotEmpty) ...[
          const SizedBox(height: 6),
          Container(
            padding: const EdgeInsets.all(8),
            decoration: BoxDecoration(
              color: const Color(0xFFF0FDF4),
              borderRadius: BorderRadius.circular(10),
            ),
            child: Text(
              promise,
              style: const TextStyle(fontSize: 12, color: Color(0xFF166534)),
            ),
          ),
        ],
      ],
    );
  }

  Widget _buildLegalBody(BuildContext context) {
    final risks = (card.data['risks'] as List<dynamic>? ?? const []);
    final credit = card.data['landlord_credit'] as Map<String, dynamic>?;
    final chatCount = card.data['chat_message_count'];
    final chatAttr = card.data['chat_attribution'] as Map<String, dynamic>?;
    final contractId = card.data['contract_id']?.toString() ?? '';
    final excludedOther = (chatAttr?['excludedOtherHouseCount'] as num?)?.toInt() ?? 0;
    final ambiguousCount = (chatAttr?['ambiguousCount'] as num?)?.toInt() ?? 0;
    final disclaimer = card.data['disclaimer']?.toString() ??
        '结果仅供法律信息参考，不构成正式律师意见。';

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (credit != null && credit.isNotEmpty) ...[
          Wrap(
            spacing: 6,
            runSpacing: 4,
            children: [
              Chip(
                label: Text(
                  credit['isVerifiedLandlord'] == true
                      ? '认证房东 (${credit['maskedName'] ?? ''})'
                      : '未认证房东',
                ),
                visualDensity: VisualDensity.compact,
              ),
              if (credit['suspectedSubLandlord'] == true)
                Chip(
                  backgroundColor: const Color(0xFFFEF3C7),
                  label: Text(
                    '疑似职业二房东 (名下${credit['totalHouseCount'] ?? credit['activeHouseCount'] ?? ''}套)',
                    style: const TextStyle(color: Color(0xFF92400E), fontSize: 12),
                  ),
                  visualDensity: VisualDensity.compact,
                ),
              if ((credit['confirmedReports'] as num? ?? 0) > 0)
                Chip(
                  backgroundColor: const Color(0xFFFEE2E2),
                  label: Text(
                    '核实举报 ${credit['confirmedReports']} 次',
                    style: const TextStyle(color: Color(0xFF991B1B), fontSize: 12),
                  ),
                  visualDensity: VisualDensity.compact,
                ),
              if ((credit['reviewCount'] as num? ?? 0) > 0)
                Chip(
                  label: Text('评分 ${credit['avgRating']} (${credit['reviewCount']}评)'),
                  visualDensity: VisualDensity.compact,
                ),
              if (chatCount != null)
                Chip(
                  label: Text('核验聊天 $chatCount 条'),
                  visualDensity: VisualDensity.compact,
                ),
              if (excludedOther > 0)
                Chip(
                  backgroundColor: const Color(0xFFE0F2FE),
                  label: Text(
                    '已隔离其他房源 $excludedOther 条',
                    style: const TextStyle(color: Color(0xFF075985), fontSize: 12),
                  ),
                  visualDensity: VisualDensity.compact,
                ),
              if (ambiguousCount > 0)
                Chip(
                  backgroundColor: const Color(0xFFFEF3C7),
                  label: Text(
                    '待核实归属 $ambiguousCount 条',
                    style: const TextStyle(color: Color(0xFF92400E), fontSize: 12),
                  ),
                  visualDensity: VisualDensity.compact,
                ),
            ],
          ),
          const SizedBox(height: 8),
        ],
        if (risks.isEmpty)
          Text(
            '未发现明显高危霸王条款或聊天冲突。',
            style: Theme.of(context).textTheme.bodySmall,
          )
        else
          ...risks.whereType<Map<String, dynamic>>().map((r) {
            final needsConfirm = r['needs_confirmation'] == true;
            final attrStatus = r['attribution_status']?.toString() ?? '';
            final msgId = r['evidence_message_id']?.toString() ?? '';
            final riskCode = r['risk_code']?.toString() ?? '';
            final ctxLines = (r['context_messages'] as List<dynamic>? ?? const [])
                .map((e) => e.toString())
                .where((s) => s.isNotEmpty)
                .toList();
            final decidedVerdict = (contractId.isNotEmpty && msgId.isNotEmpty)
                ? evidenceConfirmStates['$contractId:$msgId']
                : null;

            return Container(
              margin: const EdgeInsets.only(bottom: 8),
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: r['level'] == 'HIGH'
                    ? const Color(0xFFFEF2F2)
                    : const Color(0xFFFFFBEB),
                borderRadius: BorderRadius.circular(10),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Expanded(
                        child: Text(
                          '[${r['level']}] ${r['title']}',
                          style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 13),
                        ),
                      ),
                      if (needsConfirm)
                        Container(
                          margin: const EdgeInsets.only(left: 6),
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFFEF3C7),
                            borderRadius: BorderRadius.circular(6),
                          ),
                          child: const Text(
                            '待核实',
                            style: TextStyle(
                              fontSize: 11,
                              color: Color(0xFF92400E),
                              fontWeight: FontWeight.w600,
                            ),
                          ),
                        )
                      else if (attrStatus == 'CROSS_HOUSE_ENTITY_RISK')
                        Container(
                          margin: const EdgeInsets.only(left: 6),
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFFEE2E2),
                            borderRadius: BorderRadius.circular(6),
                          ),
                          child: const Text(
                            '跨房源主体风险',
                            style: TextStyle(
                              fontSize: 11,
                              color: Color(0xFF991B1B),
                              fontWeight: FontWeight.w600,
                            ),
                          ),
                        )
                      else if (attrStatus == 'USER_CONFIRMED')
                        Container(
                          margin: const EdgeInsets.only(left: 6),
                          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                          decoration: BoxDecoration(
                            color: const Color(0xFFDCFCE7),
                            borderRadius: BorderRadius.circular(6),
                          ),
                          child: const Text(
                            '已人工确认',
                            style: TextStyle(
                              fontSize: 11,
                              color: Color(0xFF166534),
                              fontWeight: FontWeight.w600,
                            ),
                          ),
                        ),
                    ],
                  ),
                  if (r['conclusion'] != null && r['conclusion'].toString().isNotEmpty) ...[
                    const SizedBox(height: 3),
                    Text(r['conclusion'].toString(), style: Theme.of(context).textTheme.bodySmall),
                  ],
                  if (r['contract_quote'] != null && r['contract_quote'].toString().isNotEmpty)
                    Padding(
                      padding: const EdgeInsets.only(top: 4),
                      child: Text(
                        '合同原文：${r['contract_quote']}',
                        style: const TextStyle(fontSize: 12, color: Color(0xFF7C2D12)),
                      ),
                    ),
                  if (r['chat_quote'] != null && r['chat_quote'].toString().isNotEmpty)
                    Padding(
                      padding: const EdgeInsets.only(top: 2),
                      child: Text(
                        '聊天证据：${r['chat_quote']}',
                        style: const TextStyle(fontSize: 12, color: Color(0xFF1D4ED8)),
                      ),
                    ),
                  if (needsConfirm && ctxLines.isNotEmpty)
                    Container(
                      width: double.infinity,
                      margin: const EdgeInsets.only(top: 6),
                      padding: const EdgeInsets.all(8),
                      decoration: BoxDecoration(
                        color: Colors.white.withAlpha(200),
                        borderRadius: BorderRadius.circular(8),
                        border: Border.all(color: const Color(0xFFFDE68A)),
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          const Text(
                            '聊天上下文（请核对是否针对本套房）：',
                            style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600),
                          ),
                          const SizedBox(height: 3),
                          ...ctxLines.map(
                            (line) => Text(line, style: const TextStyle(fontSize: 11.5, height: 1.35)),
                          ),
                        ],
                      ),
                    ),
                  if (needsConfirm && contractId.isNotEmpty && msgId.isNotEmpty) ...[
                    const SizedBox(height: 6),
                    if (decidedVerdict != null)
                      Chip(
                        visualDensity: VisualDensity.compact,
                        label: Text(
                          decidedVerdict == 'CONFIRMED_TARGET'
                              ? '已确认为本套房承诺（下次复审升为高风险）'
                              : '已排除为其他房源对话（后续不再误报）',
                          style: const TextStyle(fontSize: 11.5),
                        ),
                      )
                    else if (onConfirmEvidence != null)
                      Wrap(
                        spacing: 8,
                        runSpacing: 6,
                        children: [
                          FilledButton.tonal(
                            style: FilledButton.styleFrom(
                              visualDensity: VisualDensity.compact,
                              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                            ),
                            onPressed: () => onConfirmEvidence!(
                              contractId,
                              msgId,
                              'CONFIRMED_TARGET',
                              riskCode,
                            ),
                            child: const Text('确认是本套房', style: TextStyle(fontSize: 12)),
                          ),
                          OutlinedButton(
                            style: OutlinedButton.styleFrom(
                              visualDensity: VisualDensity.compact,
                              padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                            ),
                            onPressed: () => onConfirmEvidence!(
                              contractId,
                              msgId,
                              'OTHER_HOUSE_DISMISSED',
                              riskCode,
                            ),
                            child: const Text('不是，聊另一套房', style: TextStyle(fontSize: 12)),
                          ),
                        ],
                      ),
                  ],
                  if (r['legal_basis'] != null && r['legal_basis'].toString().isNotEmpty)
                    Padding(
                      padding: const EdgeInsets.only(top: 3),
                      child: Text(
                        '法规依据：${r['legal_basis']}',
                        style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
                      ),
                    ),
                  if (r['suggestion'] != null && r['suggestion'].toString().isNotEmpty)
                    Padding(
                      padding: const EdgeInsets.only(top: 3),
                      child: Text(
                        '建议：${r['suggestion']}',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                    ),
                ],
              ),
            );
          }),
        const SizedBox(height: 4),
        Text(
          disclaimer,
          style: Theme.of(context).textTheme.labelSmall?.copyWith(
                color: Theme.of(context).colorScheme.outline,
              ),
        ),
      ],
    );
  }

  Widget _buildApprovalBody(BuildContext context) {
    final approvalId = card.data['approval_id']?.toString() ?? '';
    final decided = approvalStates[approvalId];
    final summary = card.data['summary']?.toString() ?? '';

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(summary, style: Theme.of(context).textTheme.bodyMedium),
        if (decided != null) ...[
          const SizedBox(height: 6),
          Chip(
            label: Text(decided == 'APPROVED' ? '已确认执行' : '已取消操作'),
            visualDensity: VisualDensity.compact,
          ),
        ],
      ],
    );
  }

  Widget _buildHandoffBody(BuildContext context) {
    final sourceName = card.data['source_agent_name']?.toString() ?? '当前助手';
    final targetName = card.data['target_agent_name']?.toString() ?? '专属助手';
    final reason = card.data['reason']?.toString() ?? '';
    final originalMsg = card.data['original_message']?.toString() ?? '';

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Wrap(
          spacing: 6,
          runSpacing: 4,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            Chip(
              label: Text(sourceName, style: const TextStyle(fontSize: 12)),
              visualDensity: VisualDensity.compact,
            ),
            const Icon(Icons.arrow_forward_rounded, size: 16),
            Chip(
              backgroundColor: const Color(0xFFDBEAFE),
              label: Text(
                targetName,
                style: const TextStyle(
                  fontSize: 12,
                  color: Color(0xFF1D4ED8),
                  fontWeight: FontWeight.w600,
                ),
              ),
              visualDensity: VisualDensity.compact,
            ),
          ],
        ),
        if (reason.isNotEmpty) ...[
          const SizedBox(height: 6),
          Text(reason, style: Theme.of(context).textTheme.bodySmall),
        ],
        if (originalMsg.isNotEmpty) ...[
          const SizedBox(height: 6),
          Container(
            width: double.infinity,
            padding: const EdgeInsets.all(8),
            decoration: BoxDecoration(
              color: Theme.of(context).colorScheme.surfaceContainerHighest.withAlpha(140),
              borderRadius: BorderRadius.circular(8),
            ),
            child: Text(
              '待转交问题：$originalMsg',
              maxLines: 3,
              overflow: TextOverflow.ellipsis,
              style: Theme.of(context).textTheme.labelMedium,
            ),
          ),
        ],
      ],
    );
  }

  Widget _buildReminderBody(BuildContext context) {
    final trainNo = card.data['train_no']?.toString();
    final dep = card.data['depart_station']?.toString();
    final arr = card.data['arrive_station']?.toString();
    final depTime = card.data['depart_time']?.toString();
    final seat = card.data['seat_info']?.toString();
    final gate = card.data['ticket_gate']?.toString();
    final triggerAt = card.data['trigger_at']?.toString();

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (trainNo != null && dep != null && arr != null)
          Text(
            '$trainNo · $dep → $arr',
            style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 15),
          ),
        if (depTime != null) Text('发车时间：$depTime'),
        if (seat != null && seat.isNotEmpty) Text('席位：$seat'),
        if (gate != null && gate.isNotEmpty) Text('检票口：$gate'),
        if (triggerAt != null)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Text(
              '将于 $triggerAt 主动提醒你',
              style: TextStyle(
                color: Theme.of(context).colorScheme.primary,
                fontWeight: FontWeight.w600,
              ),
            ),
          ),
      ],
    );
  }

  Widget _buildActions(BuildContext context) {
    final approvalId = card.data['approval_id']?.toString();
    final isDecided = approvalId != null && approvalStates.containsKey(approvalId);

    return Wrap(
      spacing: 8,
      runSpacing: 8,
      children: card.actions.map((action) {
        if ((action.type == 'approve' || action.type == 'reject') && isDecided) {
          return const SizedBox.shrink();
        }
        if (action.type == 'evidence_confirm') {
          // Inline confirmation buttons are already rendered inside _buildLegalBody;
          // hide footer button once decided or if inline renderer handles it.
          final cid = action.payload['contract_id']?.toString() ?? '';
          final mid = action.payload['message_id']?.toString() ?? '';
          if (card.cardType == 'legal_risk_card' ||
              evidenceConfirmStates.containsKey('$cid:$mid')) {
            return const SizedBox.shrink();
          }
        }
        final isPrimary = action.type == 'oauth' ||
            action.type == 'approve' ||
            action.type == 'deeplink' ||
            (action.type == 'handoff' && action == card.actions.first);
        if (isPrimary) {
          return FilledButton.tonal(
            onPressed: () => _handleAction(action),
            child: Text(action.label),
          );
        }
        return OutlinedButton(
          onPressed: () => _handleAction(action),
          child: Text(action.label),
        );
      }).toList(),
    );
  }

  void _handleAction(CardAction action) {
    switch (action.type) {
      case 'deeplink':
      case 'oauth':
        if (action.url != null && action.url!.isNotEmpty) {
          onOpenUrl(action.url!);
        }
      case 'prompt':
        if (action.text != null && action.text!.isNotEmpty) {
          onPrompt(action.text!);
        }
      case 'approve':
        if (action.approvalId != null) {
          onApprove(action.approvalId!);
        }
      case 'reject':
        if (action.approvalId != null) {
          onReject(action.approvalId!);
        }
      case 'feedback':
        if (action.reminderId != null) {
          final fbType = action.payload['feedback_type']?.toString() ?? 'done';
          onFeedback(action.reminderId!, fbType);
        }
      case 'evidence_confirm':
        if (onConfirmEvidence != null) {
          final cid = action.payload['contract_id']?.toString() ?? '';
          final mid = action.payload['message_id']?.toString() ?? '';
          final verdict = action.payload['verdict']?.toString() ?? 'CONFIRMED_TARGET';
          final riskCode = action.payload['risk_code']?.toString() ?? '';
          if (cid.isNotEmpty && mid.isNotEmpty) {
            onConfirmEvidence!(cid, mid, verdict, riskCode);
          }
        }
      case 'handoff':
        if (onHandoff != null) {
          final targetKey = action.payload['target_agent_key']?.toString() ?? '';
          final forwardMsg = action.payload['message']?.toString() ??
              card.data['original_message']?.toString() ??
              '';
          if (targetKey.isNotEmpty && forwardMsg.isNotEmpty) {
            onHandoff!(targetKey, forwardMsg);
          }
        }
    }
  }
}
