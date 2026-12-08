import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../llm/air_gap_guard.dart';
import '../llm/android_local_llm_bridge.dart';
import '../llm/local_llm_engine.dart';
import '../llm/tarkh_loopback_engine.dart';
import '../memory/local_wiki_store.dart';
import '../memory/local_wiki_vault_exporter.dart';
import '../models/offline_models.dart';
import '../tools/offline_contract_analyzer.dart';
import '../tools/offline_sms_parser.dart';

class OfflineAppStore extends ChangeNotifier {
  OfflineAppStore({
    LocalLlmEngine? engineOverride,
    AndroidLocalLlmBridge? bridgeOverride,
  })  : _engineOverride = engineOverride,
        bridge = bridgeOverride ?? AndroidLocalLlmBridge() {
    _loopbackEngine = TarkhLoopbackEngine(config: engineConfig);
  }

  static const String _kConfigKey = 'mireo_offline_engine_config_v1';
  static const String _kAgentsKey = 'mireo_offline_agents_v1';
  static const String _kMessagesKey = 'mireo_offline_messages_v1';
  static const String _kTripsKey = 'mireo_offline_trips_v1';

  final LocalLlmEngine? _engineOverride;
  final AndroidLocalLlmBridge bridge;
  final LocalWikiStore wikiStore = LocalWikiStore();
  late final TarkhLoopbackEngine _loopbackEngine;

  SharedPreferences? _prefs;
  bool initialized = false;
  bool isSending = false;
  bool isProbing = false;
  bool isScanningModels = false;

  LocalEngineConfig engineConfig = const LocalEngineConfig();
  DeviceHardwareProfile hardware = DeviceHardwareProfile.fallbackNonAndroid();
  LocalLlmHealth? lastHealth;
  Map<String, dynamic> nativeRuntimeStatus = const {'running': false};
  List<LocalModelFile> scannedModels = const [];
  final List<String> runtimeLogs = [];

  List<OfflineAgent> agents = [];
  final Map<String, List<OfflineChatMessage>> roomMessages = {};
  List<OfflineTrip> trips = [];

  LocalLlmEngine get activeEngine => _engineOverride ?? _loopbackEngine;

  HardwareRecommendation get hardwareRecommendation =>
      TarkhMobileCatalog.recommend(hardware);

  Model256EReadiness get model256EReadiness =>
      TarkhMobileCatalog.assess256EReadiness(
        hardware,
        scannedModels,
        threads: engineConfig.threads,
      );

  List<OfflineWikiPage> get wikiPages => wikiStore.pages;

  List<OfflineChatMessage> messagesFor(String agentKey) =>
      roomMessages.putIfAbsent(agentKey, () => <OfflineChatMessage>[]);

  OfflineAgent? findAgent(String key) {
    for (final a in agents) {
      if (a.agentKey == key) return a;
    }
    return null;
  }

  static List<OfflineAgent> defaultBuiltInAgents() => const [
        OfflineAgent(
          agentKey: 'offline_supervisor',
          name: 'Mireo 离线总管',
          roleTitle: '纯本机隐私总控 · 记忆检索 + 12306 + 合同初审',
          systemPrompt:
              '你是 Mireo（本地离线版）私人总管，运行在用户手机本地，数据绝不上传云端。请直接、简洁、可靠地回答，并结合本机记忆库与工具结果给出清晰建议。',
          iconName: 'shield',
          capabilities: ['local_wiki', 'sms_trip', 'contract_audit', 'general'],
          isBuiltIn: true,
        ),
        OfflineAgent(
          agentKey: 'offline_secretary',
          name: '离线行程秘书',
          roleTitle: '12306 短信本地解析 · 零外网行程提醒',
          systemPrompt:
              '你是运行在手机本地的离线行程秘书，擅长整理 12306 高铁短信、检票口、出行时间规划和本地备忘。',
          iconName: 'train',
          capabilities: ['sms_trip', 'local_wiki'],
          isBuiltIn: true,
        ),
        OfflineAgent(
          agentKey: 'offline_legal',
          name: '离线租房法务',
          roleTitle: '纯本地合同风控 · 霸王条款与《民法典》审查',
          systemPrompt:
              '你是运行在手机本地的隐私租房法务助手。所有合同原文均不离机。请依据《民法典》租赁相关条款指出押金、维修、涨租、转租风险，并给出可落地的修改措辞。',
          iconName: 'gavel',
          capabilities: ['contract_audit', 'local_wiki'],
          isBuiltIn: true,
        ),
        OfflineAgent(
          agentKey: 'offline_vault_coder',
          name: '私密文档与代码助手',
          roleTitle: '敏感资料整理 · 离线写作与代码分析',
          systemPrompt:
              '你是运行在用户本地手机上的隐私写作与代码助手，处理私密笔记、日记、本地代码片段与技术文档，简洁务实。',
          iconName: 'code',
          capabilities: ['local_wiki', 'general'],
          isBuiltIn: true,
        ),
      ];

  Future<void> init() async {
    _prefs = await SharedPreferences.getInstance();
    final prefs = _prefs!;

    final rawCfg = prefs.getString(_kConfigKey);
    if (rawCfg != null && rawCfg.isNotEmpty) {
      try {
        engineConfig = LocalEngineConfig.fromJson(
          Map<String, dynamic>.from(jsonDecode(rawCfg) as Map),
        );
      } catch (_) {}
    }
    _loopbackEngine.updateConfig(engineConfig);

    await wikiStore.load(prefs);
    _loadAgents(prefs);
    _loadMessages(prefs);
    _loadTrips(prefs);

    bridge.listenRuntimeEvents((evt) {
      final type = evt['type']?.toString() ?? 'event';
      final line = evt['line']?.toString() ?? jsonEncode(evt);
      runtimeLogs.add('[$type] $line');
      if (runtimeLogs.length > 80) {
        runtimeLogs.removeRange(0, runtimeLogs.length - 80);
      }
      if (type == 'runtime_started' ||
          type == 'runtime_stopped' ||
          type == 'runtime_exited') {
        refreshNativeRuntimeStatus();
      }
      notifyListeners();
    });

    initialized = true;
    notifyListeners();

    await refreshDeviceAndModels();
    if (engineConfig.mode != OfflineEngineMode.offlineRuleOnly) {
      await probeLocalEngine();
    }
  }

  void _loadAgents(SharedPreferences prefs) {
    final raw = prefs.getString(_kAgentsKey);
    agents = List<OfflineAgent>.from(defaultBuiltInAgents());
    if (raw != null && raw.isNotEmpty) {
      try {
        final parsed = jsonDecode(raw);
        if (parsed is List) {
          final custom = parsed
              .whereType<Map>()
              .map((m) => OfflineAgent.fromJson(Map<String, dynamic>.from(m)))
              .where((a) => !a.isBuiltIn && a.agentKey.isNotEmpty);
          agents.addAll(custom);
        }
      } catch (_) {}
    }
  }

  void _loadMessages(SharedPreferences prefs) {
    final raw = prefs.getString(_kMessagesKey);
    if (raw == null || raw.isEmpty) return;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is Map) {
        decoded.forEach((k, v) {
          if (v is List) {
            roomMessages[k.toString()] = v
                .whereType<Map>()
                .map((m) => OfflineChatMessage.fromJson(Map<String, dynamic>.from(m)))
                .toList();
          }
        });
      }
    } catch (_) {}
  }

  void _loadTrips(SharedPreferences prefs) {
    final raw = prefs.getString(_kTripsKey);
    if (raw == null || raw.isEmpty) return;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is List) {
        trips = decoded
            .whereType<Map>()
            .map((m) => OfflineTrip.fromJson(Map<String, dynamic>.from(m)))
            .toList();
      }
    } catch (_) {}
  }

  Future<void> _persistConfig() async {
    await _prefs?.setString(_kConfigKey, jsonEncode(engineConfig.toJson()));
  }

  Future<void> _persistCustomAgents() async {
    final custom = agents.where((a) => !a.isBuiltIn).map((a) => a.toJson()).toList();
    await _prefs?.setString(_kAgentsKey, jsonEncode(custom));
  }

  Future<void> _persistMessages() async {
    final map = <String, dynamic>{};
    roomMessages.forEach((k, list) {
      final trimmed = list.length > 40 ? list.sublist(list.length - 40) : list;
      map[k] = trimmed.map((m) => m.toJson()).toList();
    });
    await _prefs?.setString(_kMessagesKey, jsonEncode(map));
  }

  Future<void> _persistTrips() async {
    await _prefs?.setString(
      _kTripsKey,
      jsonEncode(trips.map((t) => t.toJson()).toList()),
    );
  }

  Future<void> refreshDeviceAndModels() async {
    isScanningModels = true;
    notifyListeners();
    try {
      hardware = await bridge.getHardwareProfile();
      nativeRuntimeStatus = await bridge.getRuntimeStatus();
      scannedModels = await bridge.scanLocalModels();
      await _autoBind256EBundleIfDetected();
    } finally {
      isScanningModels = false;
      notifyListeners();
    }
  }

  Future<void> _autoBind256EBundleIfDetected() async {
    final readiness = model256EReadiness;
    var next = engineConfig;
    var changed = false;

    if (readiness.detected256EFile != null &&
        next.localModelPath != readiness.detected256EFile!.path) {
      next = next.copyWith(
        modelId: TarkhMobileCatalog.primaryModelId,
        localModelPath: readiness.detected256EFile!.path,
      );
      changed = true;
    }
    if (readiness.detectedDflash2File != null && next.dflash2PackPath.isEmpty) {
      next = next.copyWith(dflash2PackPath: readiness.detectedDflash2File!.path);
      changed = true;
    }
    if (readiness.detectedMmprojFile != null && next.mmprojPath.isEmpty) {
      next = next.copyWith(mmprojPath: readiness.detectedMmprojFile!.path);
      changed = true;
    }
    if (changed) {
      engineConfig = next;
      _loopbackEngine.updateConfig(engineConfig);
      await _persistConfig();
    }
  }

  Future<void> bind256EPreset() async {
    final readiness = model256EReadiness;
    engineConfig = engineConfig.copyWith(
      modelId: TarkhMobileCatalog.primaryModelId,
      localModelPath: readiness.detected256EFile?.path ??
          LocalEngineConfig.default256EModelPath,
      dflash2PackPath: readiness.detectedDflash2File?.path ??
          engineConfig.dflash2PackPath,
      mmprojPath: readiness.detectedMmprojFile?.path ?? engineConfig.mmprojPath,
    );
    _loopbackEngine.updateConfig(engineConfig);
    await _persistConfig();
    notifyListeners();
  }

  Future<void> refreshNativeRuntimeStatus() async {
    nativeRuntimeStatus = await bridge.getRuntimeStatus();
    notifyListeners();
  }

  Future<LocalLlmHealth> probeLocalEngine() async {
    isProbing = true;
    notifyListeners();
    try {
      final health = await activeEngine.probeHealth();
      lastHealth = health;
      if (health.reachable && health.models.isNotEmpty) {
        final preferred256E = health.models.firstWhere(
          (m) => m.toLowerCase().contains('256e-q2-pv'),
          orElse: () => health.models.first,
        );
        engineConfig = engineConfig.copyWith(modelId: preferred256E);
        _loopbackEngine.updateConfig(engineConfig);
        await _persistConfig();
      }
      return health;
    } finally {
      isProbing = false;
      notifyListeners();
    }
  }

  Future<String?> updateEngineConfig(LocalEngineConfig next) async {
    if (next.mode != OfflineEngineMode.offlineRuleOnly &&
        next.strictLoopbackOnly &&
        !AirGapGuard.isLoopbackUrl(next.loopbackBaseUrl)) {
      return '离线防线已拒绝非回环地址：仅允许 127.0.0.1 / localhost / ::1';
    }
    engineConfig = next;
    _loopbackEngine.updateConfig(engineConfig);
    await _persistConfig();
    notifyListeners();
    return null;
  }

  Future<Map<String, dynamic>> startManagedRuntime({bool repackInplace = false}) async {
    final res = await bridge.startLocalRuntime(
      modelPath: engineConfig.localModelPath,
      dflash2Path: engineConfig.dflash2PackPath,
      mmprojPath: engineConfig.mmprojPath,
      threads: engineConfig.threads,
      repackInplace: repackInplace,
    );
    await refreshNativeRuntimeStatus();
    if (res['ok'] == true) {
      await Future<void>.delayed(const Duration(milliseconds: 500));
      await probeLocalEngine();
    }
    return res;
  }

  Future<void> stopManagedRuntime() async {
    await bridge.stopLocalRuntime();
    await refreshNativeRuntimeStatus();
  }

  Future<void> addOrUpdateCustomAgent(OfflineAgent agent) async {
    final idx = agents.indexWhere((a) => a.agentKey == agent.agentKey);
    if (idx >= 0) {
      agents[idx] = agent;
    } else {
      agents.add(agent);
    }
    await _persistCustomAgents();
    notifyListeners();
  }

  Future<void> deleteCustomAgent(String agentKey) async {
    agents.removeWhere((a) => a.agentKey == agentKey && !a.isBuiltIn);
    roomMessages.remove(agentKey);
    await _persistCustomAgents();
    await _persistMessages();
    notifyListeners();
  }

  Future<void> saveWikiPage(OfflineWikiPage page) async {
    if (_prefs == null) return;
    await wikiStore.upsert(_prefs!, page);
    notifyListeners();
  }

  Future<void> deleteWikiPage(String id) async {
    if (_prefs == null) return;
    await wikiStore.delete(_prefs!, id);
    notifyListeners();
  }

  Future<OfflineWikiLintReport?> runOfflineWikiLint({
    bool applyFixes = true,
  }) async {
    if (_prefs == null) return null;
    final report = await wikiStore.lintAndRepair(
      _prefs!,
      trips: trips,
      applyFixes: applyFixes,
    );
    notifyListeners();
    return report;
  }

  ObsidianVaultBundle buildObsidianVaultBundle() {
    return LocalWikiVaultExporter.build(
      pages: wikiPages,
      trips: trips,
    );
  }

  Future<Map<String, dynamic>> exportObsidianVault() async {
    final bundle = buildObsidianVaultBundle();
    final res = await bridge.exportWikiVault(bundle.files);
    return {
      ...res,
      'page_count': bundle.pageCount,
      'link_count': bundle.linkCount,
      'trip_count': bundle.tripCount,
      'file_count': bundle.files.length,
    };
  }

  Future<OfflineTrip?> import12306Sms(String rawText, {String? roomKey}) async {
    final parsed = OfflineSmsParser.parse(rawText);
    if (parsed == null) return null;
    trips.removeWhere((t) =>
        t.trainNo == parsed.trainNo &&
        t.departTime.year == parsed.departTime.year &&
        t.departTime.month == parsed.departTime.month &&
        t.departTime.day == parsed.departTime.day);
    trips.insert(0, parsed);
    await _persistTrips();

    if (_prefs != null) {
      await wikiStore.upsert(
        _prefs!,
        OfflineWikiPage(
          id: 'wiki_trip_${parsed.trainNo}',
          category: 'travel_profile',
          title: '离线行程 ${parsed.trainNo} (${parsed.departStation}→${parsed.arriveStation})',
          contentMd:
              '- 车次：${parsed.trainNo}\n'
              '- 区间：${parsed.departStation} → ${parsed.arriveStation}\n'
              '- 发车：${parsed.departTime.toIso8601String().substring(0, 16).replaceFirst('T', ' ')}\n'
              '${parsed.seatInfo.isNotEmpty ? '- 座位：${parsed.seatInfo}\n' : ''}'
              '${parsed.ticketGate.isNotEmpty ? '- 检票口：${parsed.ticketGate}\n' : ''}',
          tags: ['12306', parsed.trainNo, parsed.departStation, parsed.arriveStation],
          linkedIds: const ['wiki_profile_default'],
          updatedAt: DateTime.now(),
        ),
      );
    }

    if (roomKey != null) {
      final list = messagesFor(roomKey);
      list.add(
        OfflineChatMessage(
          id: 'trip_msg_${DateTime.now().millisecondsSinceEpoch}',
          role: 'assistant',
          agentKey: roomKey,
          content: '已在手机本地完成 12306 短信解析并写入离线记忆库（零网络请求）。',
          cards: [_tripToCard(parsed)],
          createdAt: DateTime.now(),
          metrics: const InferenceMetrics(
            engineLabel: '本机规则引擎',
            modelName: 'offline-sms-parser',
            usedRuleFallback: true,
          ),
        ),
      );
      await _persistMessages();
    }
    notifyListeners();
    return parsed;
  }

  Future<void> removeTrip(String tripId) async {
    trips.removeWhere((t) => t.id == tripId);
    await _persistTrips();
    notifyListeners();
  }

  void stopGenerating() {
    activeEngine.abortActiveRequest();
  }

  Future<void> clearRoomMessages(String agentKey) async {
    roomMessages[agentKey] = [];
    await _persistMessages();
    notifyListeners();
  }

  Future<void> purgeAllLocalData() async {
    final prefs = _prefs;
    roomMessages.clear();
    trips.clear();
    runtimeLogs.clear();
    agents = List<OfflineAgent>.from(defaultBuiltInAgents());
    if (prefs != null) {
      await wikiStore.clearAll(prefs);
      await prefs.remove(_kMessagesKey);
      await prefs.remove(_kTripsKey);
      await prefs.remove(_kAgentsKey);
      await wikiStore.load(prefs);
    }
    notifyListeners();
  }

  OfflineCard _tripToCard(OfflineTrip trip) {
    final depStr =
        trip.departTime.toIso8601String().substring(0, 16).replaceFirst('T', ' ');
    final remStr = trip.reminderTriggerAt
        .toIso8601String()
        .substring(0, 16)
        .replaceFirst('T', ' ');
    return OfflineCard(
      cardType: 'trip_card',
      title: '${trip.trainNo} · ${trip.departStation} → ${trip.arriveStation}',
      severity: 'INFO',
      summary: '发车时间：$depStr · 已生成本地提醒（$remStr）',
      items: [
        if (trip.seatInfo.isNotEmpty) '座位：${trip.seatInfo}',
        if (trip.ticketGate.isNotEmpty) '检票口：${trip.ticketGate}',
        '数据存储：仅保存在当前手机本地',
      ],
    );
  }

  Future<void> sendMessage({
    required String agentKey,
    required String text,
  }) async {
    final trimmed = text.trim();
    if (trimmed.isEmpty || isSending) return;

    final agent = findAgent(agentKey) ?? defaultBuiltInAgents().first;
    final list = messagesFor(agentKey);

    // Quick local memory command: "记住：..."
    final rememberMatch = RegExp(r'^(?:记住|帮我记住|记录记忆)[:：\s]+(.+)$').firstMatch(trimmed);

    list.add(
      OfflineChatMessage(
        id: 'u_${DateTime.now().microsecondsSinceEpoch}',
        role: 'user',
        content: trimmed,
        createdAt: DateTime.now(),
      ),
    );

    final preCards = <OfflineCard>[];
    final toolNotes = <String>[];

    if (rememberMatch != null && _prefs != null) {
      final fact = rememberMatch.group(1)!.trim();
      final page = OfflineWikiPage(
        id: 'wiki_note_${DateTime.now().millisecondsSinceEpoch}',
        category: 'private_note',
        title: fact.length > 18 ? '${fact.substring(0, 18)}…' : fact,
        contentMd: fact,
        tags: const ['手动记忆', '纯本地'],
        updatedAt: DateTime.now(),
      );
      await wikiStore.upsert(_prefs!, page);
      preCards.add(
        OfflineCard(
          cardType: 'memory_card',
          title: '已写入本机离线记忆库',
          severity: 'INFO',
          summary: fact,
        ),
      );
      toolNotes.add('已将用户的记忆写入本机 Wiki：$fact');
    }

    if (agent.capabilities.contains('sms_trip') &&
        OfflineSmsParser.looksLike12306Sms(trimmed)) {
      final trip = await import12306Sms(trimmed);
      if (trip != null) {
        preCards.add(_tripToCard(trip));
        toolNotes.add(
          '已本地解析 12306 行程：${trip.trainNo} ${trip.departStation}→${trip.arriveStation}，发车 ${trip.departTime}。',
        );
      }
    }

    if (agent.capabilities.contains('contract_audit') &&
        OfflineContractAnalyzer.looksLikeContractAudit(trimmed)) {
      final report = OfflineContractAnalyzer.analyze(trimmed);
      preCards.add(report.toCard());
      toolNotes.add(
        report.findings.isEmpty
            ? '离线合同规则扫描未发现典型霸王条款。'
            : '离线合同规则命中 ${report.findings.length} 项风险：${report.findings.map((f) => f.title).join('；')}',
      );
    }

    final assistantId = 'a_${DateTime.now().microsecondsSinceEpoch}';
    final assistantIndex = list.length;
    list.add(
      OfflineChatMessage(
        id: assistantId,
        role: 'assistant',
        agentKey: agentKey,
        content: '',
        cards: preCards,
        isStreaming: true,
        createdAt: DateTime.now(),
      ),
    );
    isSending = true;
    notifyListeners();

    try {
      // Pure rule-only mode OR explicit zero-LLM mode
      if (engineConfig.mode == OfflineEngineMode.offlineRuleOnly) {
        final reply = _buildRuleFallbackReply(
          userText: trimmed,
          agent: agent,
          toolNotes: toolNotes,
          reason: '当前已设为「纯本地规则模式（零模型）」',
        );
        list[assistantIndex] = list[assistantIndex].copyWith(
          content: reply,
          isStreaming: false,
          metrics: const InferenceMetrics(
            engineLabel: '纯本地规则引擎',
            modelName: 'zero-llm-rules',
            usedRuleFallback: true,
          ),
        );
        await _persistMessages();
        return;
      }

      // Build prompt turns with local Entity Wiki RAG + optional PII masking
      final wikiCtx = agent.capabilities.contains('local_wiki')
          ? wikiStore.buildContextBlock(trimmed)
          : '';
      final systemBuf = StringBuffer(agent.systemPrompt);
      if (wikiCtx.isNotEmpty) {
        systemBuf.write('\n\n$wikiCtx');
      }
      if (toolNotes.isNotEmpty) {
        systemBuf.write('\n\n【本机离线工具前置结果】\n${toolNotes.join('\n')}');
      }

      final promptUserText =
          engineConfig.maskPiiBeforePrompt ? AirGapGuard.maskPii(trimmed) : trimmed;

      final history = <LocalChatTurn>[
        LocalChatTurn(role: 'system', content: systemBuf.toString()),
      ];
      // Include up to last 6 prior turns for local context window efficiency
      final prior = list.sublist(0, assistantIndex - 1);
      final recent = prior.length > 6 ? prior.sublist(prior.length - 6) : prior;
      for (final msg in recent) {
        if (msg.content.trim().isEmpty) continue;
        history.add(
          LocalChatTurn(
            role: msg.role == 'user' ? 'user' : 'assistant',
            content: engineConfig.maskPiiBeforePrompt
                ? AirGapGuard.maskPii(msg.content)
                : msg.content,
          ),
        );
      }
      history.add(LocalChatTurn(role: 'user', content: promptUserText));

      final req = LocalLlmRequest(
        model: engineConfig.modelId,
        messages: history,
        maxTokens: engineConfig.maxTokens,
        temperature: engineConfig.temperature,
      );

      final buffer = StringBuffer();
      InferenceMetrics? finalMetrics;
      await for (final chunk in activeEngine.streamChat(req)) {
        if (chunk.deltaText.isNotEmpty) {
          buffer.write(chunk.deltaText);
          list[assistantIndex] = list[assistantIndex].copyWith(
            content: buffer.toString(),
          );
          notifyListeners();
        }
        if (chunk.metrics != null) {
          finalMetrics = chunk.metrics;
        }
      }

      final finalText = buffer.toString().trim();
      list[assistantIndex] = list[assistantIndex].copyWith(
        content: finalText.isEmpty ? '（本地模型返回空内容）' : finalText,
        isStreaming: false,
        metrics: finalMetrics,
      );
      await _persistMessages();
    } catch (e) {
      if (engineConfig.autoFallbackToRules) {
        final fallback = _buildRuleFallbackReply(
          userText: trimmed,
          agent: agent,
          toolNotes: toolNotes,
          reason: '未连接到本机 Tarkh/llama.cpp 服务（${engineConfig.loopbackBaseUrl}），已自动切换本机规则兜底。',
        );
        list[assistantIndex] = list[assistantIndex].copyWith(
          content: fallback,
          isStreaming: false,
          error: e.toString(),
          metrics: const InferenceMetrics(
            engineLabel: '离线规则兜底',
            modelName: 'offline-rule-fallback',
            usedRuleFallback: true,
          ),
        );
      } else {
        list[assistantIndex] = list[assistantIndex].copyWith(
          content: '本机推理调用失败：$e\n\n请前往「端侧模型」页确认 Tarkh 本地服务已启动在 ${engineConfig.loopbackBaseUrl}。',
          isStreaming: false,
          error: e.toString(),
        );
      }
      await _persistMessages();
    } finally {
      isSending = false;
      notifyListeners();
    }
  }

  String _buildRuleFallbackReply({
    required String userText,
    required OfflineAgent agent,
    required List<String> toolNotes,
    required String reason,
  }) {
    final buf = StringBuffer();
    if (toolNotes.isNotEmpty) {
      buf.writeln('已通过纯本机离线工具处理完成：');
      for (final n in toolNotes) {
        buf.writeln('• $n');
      }
      buf.writeln();
    }

    final hits = wikiStore.search(userText, topK: 2);
    if (hits.isNotEmpty) {
      buf.writeln('本机记忆库命中相关条目：');
      for (final h in hits) {
        buf.writeln('• 【${h.title}】${h.contentMd.replaceAll('\n', ' ')}');
      }
      buf.writeln();
    }

    if (toolNotes.isEmpty && hits.isEmpty) {
      buf.writeln('【${agent.name} · 离线规则模式】已收到你的内容（全程未联网）。');
      buf.writeln('目前可以直接零模型完成：');
      buf.writeln('1. 发送「记住：你的偏好或备忘」写入本机私密记忆库；');
      buf.writeln('2. 粘贴 12306 购票短信自动解析行程与发车提醒；');
      buf.writeln('3. 粘贴租房合同条款进行《民法典》高危霸王条款初审。');
      buf.writeln();
    }

    buf.write('提示：$reason 如需启用 Qwen4-35B 本地自由对话，请在底部「端侧模型」页连接本机 Tarkh 服务（127.0.0.1:18099）。');
    return buf.toString();
  }

  @override
  void dispose() {
    bridge.dispose();
    super.dispose();
  }
}
