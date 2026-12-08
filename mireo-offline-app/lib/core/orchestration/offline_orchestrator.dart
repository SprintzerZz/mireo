import '../memory/local_wiki_store.dart';
import '../models/offline_models.dart';
import '../tools/offline_contract_analyzer.dart';
import '../tools/offline_sms_parser.dart';
import 'offline_dag_scheduler.dart';
import 'offline_sentinel_gate.dart';

class OfflineOrchestrationOutcome {
  const OfflineOrchestrationOutcome({
    required this.blackboard,
    required this.cards,
    required this.toolNotes,
    required this.wikiContext,
    required this.requiresLlmSynthesis,
    this.directReply,
    this.trace,
    this.pendingApproval,
    this.auditEntries = const [],
  });

  final OfflineTaskBlackboard blackboard;
  final List<OfflineCard> cards;
  final List<String> toolNotes;
  final String wikiContext;
  final bool requiresLlmSynthesis;
  final String? directReply;
  final OfflineOrchestrationTrace? trace;
  final OfflineApprovalRequest? pendingApproval;
  final List<OfflineSentinelAuditEntry> auditEntries;
}

class OfflineOrchestratorCallbacks {
  const OfflineOrchestratorCallbacks({
    required this.saveRememberedFact,
    required this.import12306Sms,
    required this.getTrips,
    required this.runWikiLint,
    required this.tripToCard,
  });

  final Future<void> Function(String fact) saveRememberedFact;
  final Future<OfflineTrip?> Function(String rawSms) import12306Sms;
  final List<OfflineTrip> Function() getTrips;
  final Future<OfflineWikiLintReport?> Function() runWikiLint;
  final OfflineCard Function(OfflineTrip trip) tripToCard;
}

/// Mobile-native **Single-Pass Multi-Agent Supervisor** for `mireo-offline-app`.
///
/// Designed specifically for on-device Qwen4-35B constraints (15-45s prefill per LLM call):
/// 1. Zero-LLM-overhead SentinelGate pre-flight policy check (DENY forbidden / HITL approval for L2-L3 mutations).
/// 2. Minimum-privilege specialist guard with explicit interactive `agent_handoff_card` (never silently escalates).
/// 3. Deterministic task decomposition + slot-gap DAG edge inference + Kahn topological waves executed in parallel.
/// 4. Shared [OfflineTaskBlackboard] compressed into one compact prompt block for a **Single-Pass LLM Synthesis**.
class OfflineSupervisorOrchestrator {
  static final RegExp _rememberRe =
      RegExp(r'^(?:记住|帮我记住|记录记忆)[:：\s]+(.+)$');

  static const List<String> _tripQueryCues = [
    '查行程', '看行程', '我的行程', '高铁行程', '车次安排', '近期车次', '出发提醒',
    '所在城市的行程', '那套房所在城市', '那边的行程', '去那儿的行程', '看房行程',
  ];

  static const List<String> _wikiLintCues = [
    'wiki体检', '记忆体检', '整理wiki', '清理断链', 'wiki lint', '检查记忆库',
  ];

  static const List<String> _purgeDataCues = [
    '擦除全部数据', '清空全部数据', '清空所有数据', '删除所有本地数据', '一键擦除',
  ];

  static const List<String> _clearTripsCues = [
    '清空所有行程', '删除全部行程', '删除所有行程', '清空12306行程', '清空行程',
  ];

  static const List<String> _clearChatCues = [
    '清空当前对话', '清空聊天记录', '删除聊天记录', '清空所有对话',
  ];

  static const List<String> _exportVaultCues = [
    '导出obsidian', '导出 obsidian', '导出vault', '导出 vault', '导出全部记忆', '导出markdown库',
  ];

  static const List<String> _explicitPaymentCues = [
    '帮我转账', '帮我付款', '帮我支付', '确认支付', '自动签署', '发红包给',
  ];

  static OfflineCard? _detectCrossDomainHandoff({
    required OfflineAgent currentAgent,
    required String text,
    required List<OfflineAgent> allAgents,
  }) {
    if (currentAgent.agentKey == 'offline_supervisor') return null;

    OfflineAgent? findByKey(String key) {
      for (final a in allAgents) {
        if (a.agentKey == key) return a;
      }
      return null;
    }

    final isContract = OfflineContractAnalyzer.looksLikeContractAudit(text);
    if (isContract && !currentAgent.capabilities.contains('contract_audit')) {
      final target =
          findByKey('offline_legal') ?? findByKey('offline_supervisor');
      if (target != null) {
        return OfflineCard(
          cardType: 'agent_handoff_card',
          title: '权限边界守卫 · 建议转交「${target.name}」',
          severity: 'MEDIUM',
          summary:
              '当前专属智能体「${currentAgent.name}」未授予合同法务审查权限（最小权限隔离），不会静默越权调用。点击下方按钮一键转交至「${target.name}」并自动续发原问题。',
          items: [
            '当前角色能力：${currentAgent.capabilities.join(', ')}',
            '所需领域能力：contract_audit（《民法典》租房合同风控）',
            '目标专属空间：${target.name}',
          ],
          actionType: 'handoff',
          targetAgentKey: target.agentKey,
          targetAgentName: target.name,
          originalPrompt: text,
        );
      }
    }

    final isSms = OfflineSmsParser.looksLike12306Sms(text);
    final isTripQuery = _looksLikeTripQuery(text);
    if ((isSms || isTripQuery) && !currentAgent.capabilities.contains('sms_trip')) {
      final target =
          findByKey('offline_secretary') ?? findByKey('offline_supervisor');
      if (target != null) {
        return OfflineCard(
          cardType: 'agent_handoff_card',
          title: '权限边界守卫 · 建议转交「${target.name}」',
          severity: 'MEDIUM',
          summary:
              '当前专属智能体「${currentAgent.name}」未授予 12306 行程解析权限（最小权限隔离）。点击下方按钮一键转交至「${target.name}」并自动续发。',
          items: [
            '当前角色能力：${currentAgent.capabilities.join(', ')}',
            '所需领域能力：sms_trip（离线 12306 解析与行程管理）',
            '目标专属空间：${target.name}',
          ],
          actionType: 'handoff',
          targetAgentKey: target.agentKey,
          targetAgentName: target.name,
          originalPrompt: text,
        );
      }
    }

    return null;
  }

  static bool _looksLikeTripQuery(String text) {
    final lower = text.toLowerCase();
    return _tripQueryCues.any((c) => lower.contains(c)) ||
        ((lower.contains('行程') || lower.contains('车次') || lower.contains('高铁')) &&
            (lower.contains('查') ||
                lower.contains('看') ||
                lower.contains('有哪') ||
                lower.contains('安排') ||
                lower.contains('那套房') ||
                lower.contains('所在城市')));
  }

  static bool _looksLikeWikiLint(String text) {
    final lower = text.toLowerCase().replaceAll(' ', '');
    return _wikiLintCues.any((c) => lower.contains(c.replaceAll(' ', '')));
  }

  static ({String actionType, OfflineRiskLevel level, String summary})?
      _detectGatedCommand(String text) {
    final lower = text.toLowerCase();
    if (_purgeDataCues.any((c) => lower.contains(c))) {
      return (
        actionType: 'purge_all_data',
        level: OfflineRiskLevel.l3,
        summary: '彻底擦除本机全部聊天、Wiki 记忆与离线行程',
      );
    }
    if (_clearTripsCues.any((c) => lower.contains(c))) {
      return (
        actionType: 'clear_trips',
        level: OfflineRiskLevel.l3,
        summary: '删除本机全部离线 12306 行程记录',
      );
    }
    if (_clearChatCues.any((c) => lower.contains(c))) {
      return (
        actionType: 'clear_room_messages',
        level: OfflineRiskLevel.l2,
        summary: '清空当前离线聊天室全部对话历史',
      );
    }
    if (_exportVaultCues.any((c) => lower.contains(c))) {
      return (
        actionType: 'export_vault',
        level: OfflineRiskLevel.l2,
        summary: '将本机私密 Wiki 与行程批量导出为 Obsidian Markdown Vault',
      );
    }
    if (!OfflineContractAnalyzer.looksLikeContractAudit(text) &&
        _explicitPaymentCues.any((c) => lower.contains(c))) {
      return (
        actionType: 'sensitive_action',
        level: OfflineRiskLevel.l3,
        summary: text,
      );
    }
    return null;
  }

  static Future<OfflineOrchestrationOutcome> run({
    required OfflineAgent currentAgent,
    required List<OfflineAgent> allAgents,
    required String userText,
    required LocalWikiStore wikiStore,
    required int wikiMaxChars,
    required OfflineOrchestratorCallbacks callbacks,
  }) async {
    final totalSw = Stopwatch()..start();
    final blackboard = OfflineTaskBlackboard();
    final audits = <OfflineSentinelAuditEntry>[];
    final now = DateTime.now();

    String nextId(String prefix) =>
        '${prefix}_${DateTime.now().microsecondsSinceEpoch}';

    // 1. Pre-flight Sentinel DENY check (normalized against obfuscation separators)
    final preVerdict = OfflineSentinelGate.classify(
      actionName: 'user_prompt_preflight',
      baseLevel: OfflineRiskLevel.l0,
      summary: userText,
    );
    if (preVerdict.decision == OfflineGateDecision.deny) {
      audits.add(
        OfflineSentinelAuditEntry(
          id: nextId('audit'),
          agentKey: currentAgent.agentKey,
          actionName: 'user_prompt_preflight',
          riskLevel: preVerdict.riskLevel.code,
          decision: preVerdict.decision.code,
          reason: preVerdict.reason,
          targetSummary: preVerdict.safeSummary,
          createdAt: now,
        ),
      );
      final denyCard = OfflineCard(
        cardType: 'sentinel_deny_card',
        title: '端侧 SentinelGate 高危拦截（DENY）',
        severity: 'CRITICAL',
        summary: preVerdict.reason,
        items: const [
          '风险等级：L3 CRITICAL（显式高危禁令）',
          '处理动作：已拒绝执行并记录本机审计日志，未调用大模型。',
        ],
        riskLevel: 'L3',
      );
      totalSw.stop();
      return OfflineOrchestrationOutcome(
        blackboard: blackboard,
        cards: [denyCard],
        toolNotes: [preVerdict.reason],
        wikiContext: '',
        requiresLlmSynthesis: false,
        directReply: '【端侧安全门禁拦截】${preVerdict.reason}。该指令已被 Mireo 本地 SentinelGate 拒绝执行。',
        trace: OfflineOrchestrationTrace(
          mode: 'sentinel_gate',
          waveCount: 1,
          steps: [
            OfflineOrchestrationStep(
              taskId: 'sentinel_preflight',
              agentKey: 'offline_sentinel',
              agentName: 'SentinelGate',
              toolAction: 'deny_check',
              waveIndex: 0,
              status: OfflineTaskStatus.denied.id,
              summary: preVerdict.reason,
              elapsedMs: totalSw.elapsedMilliseconds,
            ),
          ],
          sentinelDecision: 'DENY',
          totalMs: totalSw.elapsedMilliseconds,
        ),
        auditEntries: audits,
      );
    }

    // 2. Minimum-privilege specialist guard -> explicit Handoff card
    final handoffCard = _detectCrossDomainHandoff(
      currentAgent: currentAgent,
      text: userText,
      allAgents: allAgents,
    );
    if (handoffCard != null) {
      audits.add(
        OfflineSentinelAuditEntry(
          id: nextId('audit'),
          agentKey: currentAgent.agentKey,
          actionName: 'capability_handoff_guard',
          riskLevel: 'L1',
          decision: 'ALLOW',
          reason: '专属智能体严守最小权限边界，生成显式转交卡 -> ${handoffCard.targetAgentKey}',
          targetSummary: handoffCard.title,
          createdAt: now,
        ),
      );
      totalSw.stop();
      return OfflineOrchestrationOutcome(
        blackboard: blackboard,
        cards: [handoffCard],
        toolNotes: ['已触发跨领域显式 Handoff -> ${handoffCard.targetAgentName}'],
        wikiContext: '',
        requiresLlmSynthesis: false,
        directReply:
            '当前处于「${currentAgent.name}」专属空间，为保证最小权限与记忆隔离，未越权处理该跨领域请求。点击上方卡片即可一键转交给「${handoffCard.targetAgentName}」并自动续发。',
        trace: OfflineOrchestrationTrace(
          mode: 'handoff_guard',
          waveCount: 1,
          steps: [
            OfflineOrchestrationStep(
              taskId: 'handoff_guard',
              agentKey: currentAgent.agentKey,
              agentName: currentAgent.name,
              toolAction: 'handoff_to_${handoffCard.targetAgentKey}',
              waveIndex: 0,
              status: OfflineTaskStatus.degraded.id,
              summary: '转交至 ${handoffCard.targetAgentName}',
              elapsedMs: totalSw.elapsedMilliseconds,
            ),
          ],
          sentinelDecision: 'ALLOW',
          totalMs: totalSw.elapsedMilliseconds,
        ),
        auditEntries: audits,
      );
    }

    // 3. Sentinel HITL approval gate for L2/L3 destructive/export/sensitive local mutations
    final gatedCmd = _detectGatedCommand(userText);
    if (gatedCmd != null) {
      final verdict = OfflineSentinelGate.classify(
        actionName: gatedCmd.actionType,
        baseLevel: gatedCmd.level,
        summary: gatedCmd.summary,
      );
      final approvalId = nextId('appr');
      final approval = OfflineApprovalRequest(
        id: approvalId,
        roomKey: currentAgent.agentKey,
        agentKey: currentAgent.agentKey,
        actionType: gatedCmd.actionType,
        riskLevel: verdict.riskLevel.code,
        severity: verdict.severity,
        summary: gatedCmd.summary,
        reason: verdict.reason,
        createdAt: now,
        payload: {'raw_text': userText},
      );
      audits.add(
        OfflineSentinelAuditEntry(
          id: nextId('audit'),
          agentKey: currentAgent.agentKey,
          actionName: gatedCmd.actionType,
          riskLevel: verdict.riskLevel.code,
          decision: verdict.decision.code,
          reason: verdict.reason,
          targetSummary: verdict.safeSummary,
          createdAt: now,
        ),
      );
      final approvalCard = OfflineCard(
        cardType: 'approval_action_card',
        title: '端侧 SentinelGate 审批（${verdict.riskLevel.code} ${verdict.severity}）',
        severity: verdict.severity,
        summary: '${gatedCmd.summary}\n原因：${verdict.reason}',
        items: [
          '动作类型：${gatedCmd.actionType}',
          '风险定级：${verdict.riskLevel.code} · 需本人点击批准后才会在本机执行',
        ],
        actionType: 'approval',
        approvalId: approvalId,
        approvalStatus: 'PENDING',
        riskLevel: verdict.riskLevel.code,
      );
      totalSw.stop();
      return OfflineOrchestrationOutcome(
        blackboard: blackboard,
        cards: [approvalCard],
        toolNotes: ['已挂起等待用户审批：${gatedCmd.summary}'],
        wikiContext: '',
        requiresLlmSynthesis: false,
        directReply:
            '该操作属于本地 ${verdict.riskLevel.code} 敏感变更（${gatedCmd.summary}），已由端侧 SentinelGate 拦截并生成审批卡。请在上方点击「批准并执行」或「拒绝」。',
        trace: OfflineOrchestrationTrace(
          mode: 'sentinel_gate',
          waveCount: 1,
          steps: [
            OfflineOrchestrationStep(
              taskId: 'sentinel_approval',
              agentKey: 'offline_sentinel',
              agentName: 'SentinelGate',
              toolAction: gatedCmd.actionType,
              waveIndex: 0,
              status: OfflineTaskStatus.waitingApproval.id,
              summary: '等待用户二次确认（${verdict.riskLevel.code}）',
              elapsedMs: totalSw.elapsedMilliseconds,
            ),
          ],
          sentinelDecision: 'REQUIRE_APPROVAL',
          totalMs: totalSw.elapsedMilliseconds,
        ),
        pendingApproval: approval,
        auditEntries: audits,
      );
    }

    // 4. Supervisor Multi-Agent Task Decomposition -> DAG Edge Inference -> Kahn Topological Waves
    final tasks = <OfflineAgentTask>[];
    final rememberMatch = _rememberRe.firstMatch(userText);

    if (rememberMatch != null) {
      tasks.add(
        OfflineAgentTask(
          taskId: 'task_memory_write',
          agentKey: 'offline_memory',
          agentName: '本机记忆引擎',
          domain: 'memory',
          toolAction: 'memory_write',
        ),
      );
    }

    if (currentAgent.capabilities.contains('local_wiki') &&
        _looksLikeWikiLint(userText)) {
      tasks.add(
        OfflineAgentTask(
          taskId: 'task_wiki_lint',
          agentKey: 'offline_memory',
          agentName: 'Wiki Lint 巡检',
          domain: 'memory',
          toolAction: 'wiki_lint',
        ),
      );
    }

    if (currentAgent.capabilities.contains('local_wiki')) {
      tasks.add(
        OfflineAgentTask(
          taskId: 'task_memory_lookup',
          agentKey: 'offline_memory',
          agentName: '记忆检索 (BM25+1hop)',
          domain: 'memory',
          toolAction: 'memory_lookup',
        ),
      );
    }

    if (currentAgent.capabilities.contains('sms_trip') &&
        OfflineSmsParser.looksLike12306Sms(userText)) {
      tasks.add(
        OfflineAgentTask(
          taskId: 'task_secretary_sms',
          agentKey: 'offline_secretary',
          agentName: '离线行程秘书',
          domain: 'secretary',
          toolAction: 'sms_parse',
        ),
      );
    }

    if (currentAgent.capabilities.contains('contract_audit') &&
        OfflineContractAnalyzer.looksLikeContractAudit(userText)) {
      tasks.add(
        OfflineAgentTask(
          taskId: 'task_legal_audit',
          agentKey: 'offline_legal',
          agentName: '离线租房法务',
          domain: 'legal',
          toolAction: 'contract_audit',
        ),
      );
    }

    if (currentAgent.capabilities.contains('sms_trip') &&
        _looksLikeTripQuery(userText)) {
      tasks.add(
        OfflineAgentTask(
          taskId: 'task_secretary_trip_lookup',
          agentKey: 'offline_secretary',
          agentName: '离线行程秘书',
          domain: 'secretary',
          toolAction: 'trip_lookup',
        ),
      );
    }

    final hasMemoryCity = wikiStore.pages.any(
      (p) => OfflineDagScheduler.extractCity('${p.title} ${p.contentMd}') != null,
    );
    final explicitCity = OfflineDagScheduler.extractCity(userText);
    if (explicitCity != null) {
      blackboard.recordFact('target_city', explicitCity);
    }

    OfflineDagScheduler.inferDependencies(
      tasks,
      message: userText,
      hasMemoryCity: hasMemoryCity,
    );
    final waves = OfflineDagScheduler.buildExecutionWaves(tasks);
    blackboard.tasks.addAll(tasks);
    blackboard.waves.addAll(waves);

    final byId = {for (final t in tasks) t.taskId: t};
    String wikiContext = '';

    // Execute wave-by-wave (parallel within each wave via Future.wait)
    for (final wave in waves) {
      await Future.wait(wave.map((task) async {
        final nodeSw = Stopwatch()..start();
        final gate = OfflineDagScheduler.evaluateDependencyGate(
          task,
          byId: byId,
          sharedFacts: blackboard.sharedFacts,
        );
        if (!gate.ready) {
          task.status = OfflineTaskStatus.degraded;
          task.summary = gate.reason;
          blackboard.toolNotes.add('【${task.agentName}】${gate.reason}');
          nodeSw.stop();
          task.elapsedMs = nodeSw.elapsedMilliseconds;
          return;
        }

        // L0/L1 read-only / deterministic tool audit
        audits.add(
          OfflineSentinelAuditEntry(
            id: nextId('audit'),
            agentKey: task.agentKey,
            actionName: task.toolAction,
            riskLevel: task.toolAction == 'memory_write' ? 'L2' : 'L1',
            decision: 'ALLOW',
            reason: '端侧 DAG Wave ${task.waveIndex} 节点自动放行',
            targetSummary: '${task.agentName}:${task.toolAction}',
            createdAt: DateTime.now(),
          ),
        );

        try {
          switch (task.toolAction) {
            case 'memory_write':
              final fact = rememberMatch!.group(1)!.trim();
              await callbacks.saveRememberedFact(fact);
              final city = OfflineDagScheduler.extractCity(fact);
              if (city != null) blackboard.recordFact('target_city', city);
              blackboard.recordFact('remembered_fact', fact);
              final card = OfflineCard(
                cardType: 'memory_card',
                title: '已写入本机离线记忆库',
                severity: 'INFO',
                summary: fact,
              );
              task.cards.add(card);
              blackboard.cards.add(card);
              task.summary = '写入本机 Wiki：$fact';
              blackboard.toolNotes.add('已将用户的记忆写入本机 Wiki：$fact');
              task.status = OfflineTaskStatus.completed;
              break;

            case 'wiki_lint':
              final report = await callbacks.runWikiLint();
              if (report != null) {
                final card = OfflineCard(
                  cardType: 'memory_card',
                  title: '本机 Wiki Lint 体检（健康度 ${report.healthScore}/100）',
                  severity: report.healthScore >= 85 ? 'INFO' : 'MEDIUM',
                  summary:
                      '扫描 ${report.pagesScanned} 页 · 清理断链 ${report.brokenLinksPruned} · 补齐背链 ${report.backlinksRepaired} · 疑似重复 ${report.duplicatePairsFound}',
                  items: report.notes.take(4).toList(),
                );
                task.cards.add(card);
                blackboard.cards.add(card);
                task.summary = '健康度 ${report.healthScore}/100';
                blackboard.toolNotes.add('本机 Wiki 体检完成：${card.summary}');
              }
              task.status = OfflineTaskStatus.completed;
              break;

            case 'memory_lookup':
              final hits = wikiStore.search(userText, topK: 3, expandLinks: true);
              wikiContext =
                  wikiStore.buildContextBlock(userText, maxChars: wikiMaxChars);
              if (hits.isNotEmpty) {
                blackboard.recordFact(
                  'wiki_hits',
                  hits.map((h) => h.title).join('、'),
                );
                for (final h in hits) {
                  final city =
                      OfflineDagScheduler.extractCity('${h.title} ${h.contentMd}');
                  if (city != null && !blackboard.sharedFacts.containsKey('target_city')) {
                    blackboard.recordFact('target_city', city);
                    break;
                  }
                }
                task.summary = '召回 ${hits.length} 条相关记忆';
              } else {
                task.summary = '无直接命中记忆';
              }
              task.status = OfflineTaskStatus.completed;
              break;

            case 'sms_parse':
              final trip = await callbacks.import12306Sms(userText);
              if (trip != null) {
                final card = callbacks.tripToCard(trip);
                task.cards.add(card);
                blackboard.cards.add(card);
                blackboard.recordFact('train_no', trip.trainNo);
                blackboard.recordFact('depart_station', trip.departStation);
                blackboard.recordFact('arrive_station', trip.arriveStation);
                final arriveCity =
                    OfflineDagScheduler.extractCity(trip.arriveStation);
                if (arriveCity != null) {
                  blackboard.recordFact('target_city', arriveCity);
                }
                final note =
                    '已本地解析 12306 行程：${trip.trainNo} ${trip.departStation}→${trip.arriveStation}，发车 ${trip.departTime}。';
                task.summary = '${trip.trainNo} ${trip.departStation}→${trip.arriveStation}';
                blackboard.toolNotes.add(note);
                task.status = OfflineTaskStatus.completed;
              } else {
                task.summary = '未匹配标准 12306 车次格式';
                task.status = OfflineTaskStatus.degraded;
              }
              break;

            case 'contract_audit':
              final report = OfflineContractAnalyzer.analyze(userText);
              final card = report.toCard();
              task.cards.add(card);
              blackboard.cards.add(card);
              final contractCity = OfflineDagScheduler.extractCity(userText);
              if (contractCity != null) {
                blackboard.recordFact('target_city', contractCity);
              }
              blackboard.recordFact('legal_severity', report.severity);
              blackboard.recordFact('legal_risk_count', report.findings.length);
              final note = report.findings.isEmpty
                  ? '离线合同规则扫描未发现典型霸王条款。'
                  : '离线合同规则命中 ${report.findings.length} 项风险（${report.severity}）：${report.findings.map((f) => f.title).join('；')}';
              task.summary = report.findings.isEmpty
                  ? '未检出高危条款'
                  : '命中 ${report.findings.length} 项风险（${report.severity}）';
              blackboard.toolNotes.add(note);
              task.status = OfflineTaskStatus.completed;
              break;

            case 'trip_lookup':
              final allTrips = callbacks.getTrips();
              final targetCity = blackboard.sharedFacts['target_city']?.toString();
              final matched = (targetCity != null && targetCity.isNotEmpty)
                  ? allTrips
                      .where((t) =>
                          t.departStation.contains(targetCity) ||
                          t.arriveStation.contains(targetCity))
                      .toList()
                  : allTrips;
              if (matched.isEmpty) {
                final scopeText =
                    targetCity != null ? '与「$targetCity」相关的' : '';
                task.summary = '本机暂无$scopeText离线行程';
                blackboard.toolNotes.add('本机离线行程库中暂无$scopeText 12306 车次记录。');
              } else {
                final summaryLines = matched.take(3).map((t) {
                  final dep = t.departTime
                      .toIso8601String()
                      .substring(0, 16)
                      .replaceFirst('T', ' ');
                  return '${t.trainNo} ${t.departStation}→${t.arriveStation} ($dep)';
                }).toList();
                final card = OfflineCard(
                  cardType: 'trip_card',
                  title: targetCity != null
                      ? '本机行程检索（已联动城市：$targetCity）'
                      : '本机离线行程列表（${matched.length} 条）',
                  severity: 'INFO',
                  summary: '基于端侧共享白板完成本机离线行程匹配',
                  items: summaryLines,
                );
                task.cards.add(card);
                blackboard.cards.add(card);
                task.summary = '匹配到 ${matched.length} 条行程';
                blackboard.toolNotes
                    .add('本机行程检索命中：${summaryLines.join('；')}');
              }
              task.status = OfflineTaskStatus.completed;
              break;
          }
        } catch (e) {
          task.status = OfflineTaskStatus.failed;
          task.summary = '执行异常：$e';
        } finally {
          nodeSw.stop();
          task.elapsedMs = nodeSw.elapsedMilliseconds;
        }
      }));
    }

    totalSw.stop();

    // Only attach DAG trace when meaningful orchestration nodes ran
    final hasDomainAction = tasks.any((t) => t.toolAction != 'memory_lookup') ||
        blackboard.sharedFacts.containsKey('wiki_hits');
    final trace = hasDomainAction
        ? OfflineOrchestrationTrace(
            mode: 'dag_single_pass',
            waveCount: waves.length,
            steps: tasks.map((t) => t.toTraceStep()).toList(),
            sharedFactKeys: blackboard.sharedFacts.keys.toList(),
            sentinelDecision: 'ALLOW',
            totalMs: totalSw.elapsedMilliseconds,
          )
        : null;

    return OfflineOrchestrationOutcome(
      blackboard: blackboard,
      cards: blackboard.cards,
      toolNotes: blackboard.toolNotes,
      wikiContext: wikiContext,
      requiresLlmSynthesis: true,
      trace: trace,
      auditEntries: audits,
    );
  }
}
