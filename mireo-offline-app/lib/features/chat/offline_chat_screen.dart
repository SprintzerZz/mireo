import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../core/models/offline_models.dart';
import '../../core/state/offline_app_store.dart';

class OfflineChatScreen extends StatefulWidget {
  const OfflineChatScreen({
    super.key,
    required this.store,
    required this.agentKey,
    this.initialPrompt,
  });

  final OfflineAppStore store;
  final String agentKey;
  final String? initialPrompt;

  @override
  State<OfflineChatScreen> createState() => _OfflineChatScreenState();
}

class _OfflineChatScreenState extends State<OfflineChatScreen> {
  final TextEditingController _inputCtrl = TextEditingController();
  final ScrollController _scrollCtrl = ScrollController();

  @override
  void initState() {
    super.initState();
    final autoPrompt = widget.initialPrompt?.trim();
    if (autoPrompt != null && autoPrompt.isNotEmpty) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _send(autoPrompt);
      });
    }
  }

  @override
  void dispose() {
    _inputCtrl.dispose();
    _scrollCtrl.dispose();
    super.dispose();
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollCtrl.hasClients) {
        _scrollCtrl.animateTo(
          _scrollCtrl.position.maxScrollExtent,
          duration: const Duration(milliseconds: 200),
          curve: Curves.easeOut,
        );
      }
    });
  }

  Future<void> _send([String? overrideText]) async {
    final text = (overrideText ?? _inputCtrl.text).trim();
    if (text.isEmpty) return;
    if (overrideText == null) _inputCtrl.clear();
    _scrollToBottom();
    await widget.store.sendMessage(agentKey: widget.agentKey, text: text);
    _scrollToBottom();
  }

  Future<void> _handleHandoff(String targetAgentKey, String originalPrompt) async {
    if (!mounted) return;
    await Navigator.of(context).pushReplacement(
      MaterialPageRoute<void>(
        builder: (_) => AnimatedBuilder(
          animation: widget.store,
          builder: (_, __) => OfflineChatScreen(
            store: widget.store,
            agentKey: targetAgentKey,
            initialPrompt: originalPrompt,
          ),
        ),
      ),
    );
  }

  Future<void> _handleApproval(String approvalId, bool approve) async {
    final msg = await widget.store.decideApproval(approvalId, approve: approve);
    if (!mounted) return;
    _scrollToBottom();
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
  }

  Future<void> _showAuditSheet() async {
    final audits = widget.store.sentinelAudits;
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(16, 16, 16, 20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Row(
                children: [
                  const Icon(Icons.shield_outlined, size: 20),
                  const SizedBox(width: 8),
                  Text(
                    '端侧 SentinelGate 安全审计（最近 ${audits.length} 条）',
                    style: Theme.of(ctx)
                        .textTheme
                        .titleSmall
                        ?.copyWith(fontWeight: FontWeight.w700),
                  ),
                ],
              ),
              const SizedBox(height: 10),
              if (audits.isEmpty)
                const Padding(
                  padding: EdgeInsets.symmetric(vertical: 16),
                  child: Text('暂无审计记录（全部记录仅保存在本机）。'),
                )
              else
                ConstrainedBox(
                  constraints: const BoxConstraints(maxHeight: 340),
                  child: ListView.separated(
                    shrinkWrap: true,
                    itemCount: audits.length,
                    separatorBuilder: (_, __) => const Divider(height: 1),
                    itemBuilder: (_, i) {
                      final a = audits[i];
                      return ListTile(
                        dense: true,
                        contentPadding: EdgeInsets.zero,
                        title: Text(
                          '${a.riskLevel} · ${a.decision} · ${a.actionName}',
                          style: const TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                        subtitle: Text(
                          '${a.reason}\n${a.targetSummary}',
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(fontSize: 12),
                        ),
                      );
                    },
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> _showSmsSheet() async {
    final ctrl = TextEditingController();
    final clip = await Clipboard.getData(Clipboard.kTextPlain);
    if (clip?.text != null && clip!.text!.contains('12306')) {
      ctrl.text = clip.text!;
    }
    if (!mounted) return;
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => Padding(
        padding: EdgeInsets.only(
          left: 20,
          right: 20,
          top: 20,
          bottom: MediaQuery.of(ctx).viewInsets.bottom + 20,
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              '离线解析 12306 购票短信',
              style: Theme.of(ctx)
                  .textTheme
                  .titleMedium
                  ?.copyWith(fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 8),
            TextField(
              controller: ctrl,
              maxLines: 4,
              decoration: const InputDecoration(
                hintText:
                    '【铁路12306】您已购12月15日G31次05车02A号，北京南08:00开，杭州东12:28到，检票口10A。',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 12),
            FilledButton.icon(
              onPressed: () async {
                final raw = ctrl.text.trim();
                if (raw.isEmpty) return;
                Navigator.pop(ctx);
                final trip = await widget.store.import12306Sms(
                  raw,
                  roomKey: widget.agentKey,
                );
                _scrollToBottom();
                if (mounted && trip == null) {
                  ScaffoldMessenger.of(context).showSnackBar(
                    const SnackBar(content: Text('未能识别标准 12306 车次/车站格式')),
                  );
                }
              },
              icon: const Icon(Icons.train_rounded),
              label: const Text('本地解析并写入行程与记忆'),
            ),
          ],
        ),
      ),
    );
    ctrl.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final agent = widget.store.findAgent(widget.agentKey) ??
        OfflineAppStore.defaultBuiltInAgents().first;
    final messages = widget.store.messagesFor(widget.agentKey);
    final isSending = widget.store.isSending;

    return Scaffold(
      appBar: AppBar(
        title: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(agent.name),
            Text(
              '${widget.store.engineConfig.mode.label} · 端侧 DAG 编排',
              style: Theme.of(context).textTheme.labelSmall?.copyWith(
                    color: cs.onSurfaceVariant,
                  ),
            ),
          ],
        ),
        actions: [
          IconButton(
            tooltip: '端侧 SentinelGate 安全审计日志',
            onPressed: _showAuditSheet,
            icon: const Icon(Icons.shield_outlined),
          ),
          if (agent.capabilities.contains('sms_trip'))
            IconButton(
              tooltip: '离线解析 12306 短信',
              onPressed: _showSmsSheet,
              icon: const Icon(Icons.sms_outlined),
            ),
          IconButton(
            tooltip: '清空当前对话',
            onPressed: messages.isEmpty
                ? null
                : () => widget.store.clearRoomMessages(widget.agentKey),
            icon: const Icon(Icons.delete_sweep_outlined),
          ),
        ],
      ),
      body: Column(
        children: [
          // Quick offline prompts bar
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            padding: const EdgeInsets.fromLTRB(12, 6, 12, 6),
            child: Row(
              children: [
                ActionChip(
                  avatar: const Icon(Icons.bookmark_add_outlined, size: 16),
                  label: const Text('记住一条私密偏好'),
                  onPressed: () {
                    _inputCtrl.text = '记住：下周出差需要安静房间，高铁偏好靠窗';
                  },
                ),
                const SizedBox(width: 8),
                if (agent.capabilities.contains('contract_audit'))
                  Padding(
                    padding: const EdgeInsets.only(right: 8),
                    child: ActionChip(
                      avatar: const Icon(Icons.gavel_rounded, size: 16),
                      label: const Text('离线测霸王条款'),
                      onPressed: () => _send(
                        '帮我离线审查这段租房合同：押二付三，提前退租没收全部押金，房屋一切维修全部由租客承担，房东可随时涨租。',
                      ),
                    ),
                  ),
                if (agent.capabilities.contains('sms_trip'))
                  ActionChip(
                    avatar: const Icon(Icons.train_rounded, size: 16),
                    label: const Text('导入 12306 短信'),
                    onPressed: _showSmsSheet,
                  ),
              ],
            ),
          ),
          Expanded(
            child: messages.isEmpty
                ? Center(
                    child: Padding(
                      padding: const EdgeInsets.all(28),
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Icon(
                            Icons.lock_outline_rounded,
                            size: 40,
                            color: cs.primary,
                          ),
                          const SizedBox(height: 12),
                          Text(
                            '纯本地离线会话',
                            style: Theme.of(context)
                                .textTheme
                                .titleMedium
                                ?.copyWith(fontWeight: FontWeight.w700),
                          ),
                          const SizedBox(height: 6),
                          Text(
                            '内置端侧 Single-Pass 多 Agent DAG 波次编排、共享白板、最小权限 Handoff 守卫与 SentinelGate 本地审批闭环；默认接入 127.0.0.1:18099 的 Qwen4-35B 256E-Q2-PV（无模型时同样完整运行离线编排）。',
                            textAlign: TextAlign.center,
                            style: Theme.of(context)
                                .textTheme
                                .bodySmall
                                ?.copyWith(color: cs.onSurfaceVariant, height: 1.5),
                          ),
                        ],
                      ),
                    ),
                  )
                : ListView.builder(
                    controller: _scrollCtrl,
                    padding: const EdgeInsets.fromLTRB(14, 8, 14, 14),
                    itemCount: messages.length,
                    itemBuilder: (_, idx) => _OfflineBubble(
                      msg: messages[idx],
                      liveStatus: widget.store.liveInferenceStatus,
                      onHandoff: _handleHandoff,
                      onDecideApproval: _handleApproval,
                    ),
                  ),
          ),
          Container(
            decoration: BoxDecoration(
              color: cs.surface,
              border: Border(top: BorderSide(color: cs.outlineVariant)),
            ),
            padding: const EdgeInsets.fromLTRB(12, 8, 12, 10),
            child: SafeArea(
              top: false,
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.end,
                children: [
                  Expanded(
                    child: TextField(
                      controller: _inputCtrl,
                      minLines: 1,
                      maxLines: 4,
                      textInputAction: TextInputAction.send,
                      onSubmitted: (_) => _send(),
                      decoration: const InputDecoration(
                        hintText: '输入消息（数据绝不离机）...',
                        border: OutlineInputBorder(),
                        isDense: true,
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  if (isSending)
                    FilledButton.tonalIcon(
                      onPressed: widget.store.stopGenerating,
                      icon: const Icon(Icons.stop_rounded, size: 18),
                      label: const Text('停止'),
                    )
                  else
                    IconButton.filled(
                      onPressed: () => _send(),
                      icon: const Icon(Icons.arrow_upward_rounded),
                    ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _OfflineBubble extends StatelessWidget {
  const _OfflineBubble({
    required this.msg,
    this.liveStatus = '',
    required this.onHandoff,
    required this.onDecideApproval,
  });

  final OfflineChatMessage msg;
  final String liveStatus;
  final Future<void> Function(String targetAgentKey, String originalPrompt)
      onHandoff;
  final Future<void> Function(String approvalId, bool approve) onDecideApproval;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final isUser = msg.role == 'user';
    final metrics = msg.metrics;
    final trace = msg.orchestrationTrace;

    return Align(
      alignment: isUser ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        constraints: const BoxConstraints(maxWidth: 520),
        margin: const EdgeInsets.only(bottom: 12),
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: isUser ? cs.primary : cs.surface,
          borderRadius: BorderRadius.circular(14),
          border: isUser ? null : Border.all(color: cs.outlineVariant),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (!isUser && trace != null && trace.steps.isNotEmpty) ...[
              _OrchestrationTraceStrip(trace: trace),
              const SizedBox(height: 8),
            ],
            if (msg.cards.isNotEmpty) ...[
              for (final card in msg.cards)
                _OfflineCardBox(
                  card: card,
                  onHandoff: onHandoff,
                  onDecideApproval: onDecideApproval,
                ),
              const SizedBox(height: 8),
            ],
            if (msg.content.isNotEmpty)
              SelectableText(
                msg.content,
                style: TextStyle(
                  color: isUser ? cs.onPrimary : cs.onSurface,
                  height: 1.45,
                ),
              )
            else if (msg.isStreaming)
              Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  SizedBox(
                    width: 14,
                    height: 14,
                    child: CircularProgressIndicator(
                      strokeWidth: 2,
                      color: cs.primary,
                    ),
                  ),
                  const SizedBox(width: 8),
                  Flexible(
                    child: Text(
                      liveStatus.isNotEmpty ? liveStatus : '本机推理中...',
                      style: Theme.of(context)
                          .textTheme
                          .bodySmall
                          ?.copyWith(color: cs.onSurfaceVariant),
                    ),
                  ),
                ],
              ),
            if (!isUser && metrics != null) ...[
              const SizedBox(height: 8),
              Wrap(
                spacing: 8,
                runSpacing: 4,
                children: [
                  _MetricChip(
                    label: metrics.backendTag.isNotEmpty
                        ? '${metrics.engineLabel} · ${metrics.backendTag}'
                        : metrics.engineLabel,
                  ),
                  if (!metrics.usedRuleFallback && metrics.tokensPerSecond > 0)
                    _MetricChip(
                      label: '${metrics.tokensPerSecond.toStringAsFixed(1)} tok/s',
                    ),
                  if (!metrics.usedRuleFallback && metrics.ttftMs > 0)
                    _MetricChip(label: '首字 ${metrics.ttftMs}ms'),
                  if (metrics.trimmedHistoryTurns > 0)
                    _MetricChip(label: '已自动裁剪 ${metrics.trimmedHistoryTurns} 轮上下文'),
                ],
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class _OrchestrationTraceStrip extends StatelessWidget {
  const _OrchestrationTraceStrip({required this.trace});

  final OfflineOrchestrationTrace trace;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final headerLabel = switch (trace.mode) {
      'handoff_guard' => '最小权限 Handoff 守卫',
      'sentinel_gate' => 'SentinelGate 安全门禁 (${trace.sentinelDecision})',
      _ => '端侧 DAG 编排 · ${trace.waveCount} 波次 (${trace.totalMs}ms)',
    };

    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
      decoration: BoxDecoration(
        color: cs.surfaceContainerHighest.withAlpha(130),
        borderRadius: BorderRadius.circular(10),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(Icons.account_tree_outlined, size: 14, color: cs.primary),
              const SizedBox(width: 6),
              Expanded(
                child: Text(
                  headerLabel,
                  style: Theme.of(context).textTheme.labelSmall?.copyWith(
                        fontWeight: FontWeight.w700,
                        color: cs.primary,
                      ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 5),
          Wrap(
            spacing: 6,
            runSpacing: 4,
            children: [
              for (final step in trace.steps)
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                  decoration: BoxDecoration(
                    color: cs.surface,
                    borderRadius: BorderRadius.circular(6),
                    border: Border.all(color: cs.outlineVariant),
                  ),
                  child: Text(
                    'W${step.waveIndex} ${step.agentName} ${_statusGlyph(step.status)}',
                    style: Theme.of(context).textTheme.labelSmall?.copyWith(
                          fontSize: 11,
                          color: cs.onSurface,
                        ),
                  ),
                ),
            ],
          ),
        ],
      ),
    );
  }

  static String _statusGlyph(String status) {
    switch (status) {
      case 'completed':
        return '✓';
      case 'waiting_approval':
        return '⏳';
      case 'denied':
        return '⛔';
      case 'degraded':
        return '↪';
      default:
        return '!';
    }
  }
}

class _MetricChip extends StatelessWidget {
  const _MetricChip({required this.label});

  final String label;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
      decoration: BoxDecoration(
        color: cs.surfaceContainerHighest,
        borderRadius: BorderRadius.circular(6),
      ),
      child: Text(
        label,
        style: Theme.of(context).textTheme.labelSmall?.copyWith(
              color: cs.onSurfaceVariant,
              fontFeatures: const [FontFeature.tabularFigures()],
            ),
      ),
    );
  }
}

class _OfflineCardBox extends StatelessWidget {
  const _OfflineCardBox({
    required this.card,
    required this.onHandoff,
    required this.onDecideApproval,
  });

  final OfflineCard card;
  final Future<void> Function(String targetAgentKey, String originalPrompt)
      onHandoff;
  final Future<void> Function(String approvalId, bool approve) onDecideApproval;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final isCritOrHigh =
        card.severity == 'CRITICAL' || card.severity == 'HIGH';
    final isMed = card.severity == 'MEDIUM';
    final accent = isCritOrHigh
        ? const Color(0xFFB91C1C)
        : isMed
            ? const Color(0xFFB45309)
            : cs.primary;

    final icon = switch (card.cardType) {
      'trip_card' => Icons.train_rounded,
      'legal_risk_card' => Icons.gavel_rounded,
      'agent_handoff_card' => Icons.swap_horiz_rounded,
      'approval_action_card' => Icons.verified_user_outlined,
      'sentinel_deny_card' => Icons.gpp_bad_outlined,
      _ => Icons.bookmark_added_outlined,
    };

    return Container(
      width: double.infinity,
      margin: const EdgeInsets.only(bottom: 6),
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(
        color: accent.withAlpha(18),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: accent.withAlpha(90)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(icon, size: 16, color: accent),
              const SizedBox(width: 6),
              Expanded(
                child: Text(
                  card.title,
                  style: Theme.of(context).textTheme.labelLarge?.copyWith(
                        fontWeight: FontWeight.w700,
                        color: accent,
                      ),
                ),
              ),
            ],
          ),
          if (card.summary.isNotEmpty) ...[
            const SizedBox(height: 4),
            Text(
              card.summary,
              style: Theme.of(context).textTheme.bodySmall?.copyWith(height: 1.4),
            ),
          ],
          for (final item in card.items) ...[
            const SizedBox(height: 4),
            Text(
              '• $item',
              style: Theme.of(context).textTheme.bodySmall?.copyWith(height: 1.4),
            ),
          ],
          if (card.actionType == 'handoff' &&
              card.targetAgentKey != null &&
              card.originalPrompt != null) ...[
            const SizedBox(height: 8),
            FilledButton.tonalIcon(
              onPressed: () =>
                  onHandoff(card.targetAgentKey!, card.originalPrompt!),
              icon: const Icon(Icons.arrow_forward_rounded, size: 16),
              label: Text(
                '一键转交「${card.targetAgentName ?? card.targetAgentKey}」并续发',
              ),
            ),
          ],
          if (card.actionType == 'approval' && card.approvalId != null) ...[
            const SizedBox(height: 8),
            if (card.approvalStatus == 'PENDING')
              Row(
                children: [
                  FilledButton.icon(
                    onPressed: () => onDecideApproval(card.approvalId!, true),
                    icon: const Icon(Icons.check_rounded, size: 16),
                    label: const Text('批准并执行'),
                  ),
                  const SizedBox(width: 8),
                  OutlinedButton.icon(
                    onPressed: () => onDecideApproval(card.approvalId!, false),
                    icon: const Icon(Icons.close_rounded, size: 16),
                    label: const Text('拒绝'),
                  ),
                ],
              )
            else
              Text(
                card.approvalStatus == 'APPROVED'
                    ? '状态：已批准并在本机执行完成'
                    : '状态：已拒绝，未修改本机数据',
                style: Theme.of(context).textTheme.labelMedium?.copyWith(
                      fontWeight: FontWeight.w700,
                      color: card.approvalStatus == 'APPROVED'
                          ? cs.primary
                          : cs.onSurfaceVariant,
                    ),
              ),
          ],
        ],
      ),
    );
  }
}
