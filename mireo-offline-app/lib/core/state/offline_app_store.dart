import 'dart:async';
import 'dart:convert';

import 'package:flutter/widgets.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../llm/air_gap_guard.dart';
import '../llm/android_local_llm_bridge.dart';
import '../llm/local_llm_engine.dart';
import '../llm/tarkh_loopback_engine.dart';
import '../memory/local_wiki_store.dart';
import '../memory/local_wiki_vault_exporter.dart';
import '../models/offline_models.dart';
import '../orchestration/offline_orchestrator.dart';
import '../orchestration/offline_sentinel_gate.dart';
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
  static const String _kApprovalsKey = 'mireo_offline_approvals_v1';
  static const String _kAuditsKey = 'mireo_offline_sentinel_audits_v1';

  final LocalLlmEngine? _engineOverride;
  final AndroidLocalLlmBridge bridge;
  final LocalWikiStore wikiStore = LocalWikiStore();
  late final TarkhLoopbackEngine _loopbackEngine;

  SharedPreferences? _prefs;
  bool initialized = false;
  bool isSending = false;
  bool isProbing = false;
  bool isScanningModels = false;
  bool isImportingModels = false;

  LocalEngineConfig engineConfig = const LocalEngineConfig();
  DeviceHardwareProfile hardware = DeviceHardwareProfile.fallbackNonAndroid();
  MobileMemoryBudgetPlan? _nativeMemoryPlan;
  LocalLlmHealth? lastHealth;
  Map<String, dynamic> nativeRuntimeStatus = const {'running': false};
  List<LocalModelFile> scannedModels = const [];
  final List<String> runtimeLogs = [];

  String liveInferenceStatus = '';
  String importStatusText = '';
  int importPercent = -1;
  bool gpuPleConfirmed = false;
  bool npuFallbackActive = false;

  List<OfflineAgent> agents = [];
  final Map<String, List<OfflineChatMessage>> roomMessages = {};
  List<OfflineTrip> trips = [];
  List<OfflineApprovalRequest> pendingApprovals = [];
  List<OfflineSentinelAuditEntry> sentinelAudits = [];

  LocalLlmEngine get activeEngine => _engineOverride ?? _loopbackEngine;

  HardwareRecommendation get hardwareRecommendation =>
      TarkhMobileCatalog.recommend(hardware);

  Model256EReadiness get model256EReadiness =>
      TarkhMobileCatalog.assess256EReadiness(
        hardware,
        scannedModels,
        threads: engineConfig.threads,
      );

  MobileMemoryBudgetPlan get effectiveMemoryPlan {
    if (_nativeMemoryPlan != null) return _nativeMemoryPlan!;
    final matched = _findSelectedScannedModel();
    final denseMib = (matched != null && matched.denseBytes > 0)
        ? ((matched.denseBytes + (1 << 20) - 1) ~/ (1 << 20))
        : (engineConfig.isUsingQwen4Stream ? 2200 : 2400);
    return MobileMemoryBudgetPlanner.planLocal(
      hw: hardware,
      accelerator: engineConfig.acceleratorMode,
      cacheCapMib: engineConfig.expertCacheCapMib,
      denseMib: denseMib,
      routedExpertMib:
          matched != null ? (matched.expertBytes ~/ (1 << 20)) : 0,
      rowTableMib:
          matched != null ? (matched.rowTableBytes ~/ (1 << 20)) : 0,
      weightSource:
          (matched != null && matched.denseBytes > 0) ? 'gguf_header' : 'profile_estimate',
      shardPairReady: matched?.shardPairReady ?? true,
    );
  }

  String get effectiveBackendBadge {
    if (engineConfig.mode == OfflineEngineMode.offlineRuleOnly) {
      return '纯规则';
    }
    if (engineConfig.isUsingQwen4Stream) {
      if (npuFallbackActive) return 'CPU 回退';
      if (engineConfig.acceleratorMode == OfflineAcceleratorMode.hybrid) {
        return gpuPleConfirmed ? 'GPU + NPU' : 'GPU + NPU';
      }
      return engineConfig.acceleratorMode.shortLabel;
    }
    return 'Tarkh 256E';
  }

  List<OfflineWikiPage> get wikiPages => wikiStore.pages;

  List<OfflineChatMessage> messagesFor(String agentKey) =>
      roomMessages.putIfAbsent(agentKey, () => <OfflineChatMessage>[]);

  OfflineAgent? findAgent(String key) {
    for (final a in agents) {
      if (a.agentKey == key) return a;
    }
    return null;
  }

  LocalModelFile? _findSelectedScannedModel() {
    for (final m in scannedModels) {
      if (m.path == engineConfig.localModelPath) return m;
    }
    if (engineConfig.isUsingQwen4Stream) {
      return model256EReadiness.detectedUdIq2MShard1;
    }
    return model256EReadiness.detected256EFile;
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
    await bridge.setBackgroundReleasePolicy(engineConfig.releaseOnBackground);

    await wikiStore.load(prefs);
    _loadAgents(prefs);
    _loadMessages(prefs);
    _loadTrips(prefs);
    _loadApprovals(prefs);
    _loadAudits(prefs);

    bridge.listenRuntimeEvents(_handleNativeBridgeEvent);

    initialized = true;
    notifyListeners();

    await refreshDeviceAndModels();
    if (engineConfig.mode != OfflineEngineMode.offlineRuleOnly) {
      await probeLocalEngine();
    }
  }

  void _handleNativeBridgeEvent(Map<String, dynamic> evt) {
    final type = evt['type']?.toString() ?? 'event';
    final line = evt['line']?.toString() ??
        evt['message']?.toString() ??
        jsonEncode(evt);
    runtimeLogs.add('[$type] $line');
    if (runtimeLogs.length > 80) {
      runtimeLogs.removeRange(0, runtimeLogs.length - 80);
    }

    if (type == 'runtime_listening') {
      final endpoint = evt['endpoint']?.toString() ?? '';
      final apiKey = evt['api_key']?.toString() ?? '';
      if (endpoint.isNotEmpty && AirGapGuard.isLoopbackUrl(endpoint)) {
        engineConfig = engineConfig.copyWith(
          loopbackBaseUrl: endpoint,
          apiKey: apiKey,
        );
        _loopbackEngine.updateConfig(engineConfig);
      }
      refreshNativeRuntimeStatus();
    } else if (type == 'runtime_gpu_confirmed') {
      gpuPleConfirmed = evt['confirmed'] == true;
    } else if (type == 'runtime_fallback_cpu') {
      npuFallbackActive = true;
      liveInferenceStatus = 'NPU 初始化失败，已自动回退 CPU';
    } else if (type == 'runtime_background_released') {
      gpuPleConfirmed = false;
      liveInferenceStatus = '切入后台已释放推理进程';
      refreshNativeRuntimeStatus();
    } else if (type == 'import_progress') {
      importStatusText = evt['message']?.toString() ?? '正在导入模型…';
      importPercent = (evt['percent'] as num?)?.toInt() ?? -1;
    } else if (type == 'import_completed' || type == 'import_failed') {
      importStatusText = evt['message']?.toString() ?? '';
      importPercent = -1;
    } else if (type == 'runtime_started' ||
        type == 'runtime_stopped' ||
        type == 'runtime_exited') {
      if (type != 'runtime_started') {
        gpuPleConfirmed = false;
      }
      refreshNativeRuntimeStatus();
    }
    notifyListeners();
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

  void _loadApprovals(SharedPreferences prefs) {
    final raw = prefs.getString(_kApprovalsKey);
    if (raw == null || raw.isEmpty) return;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is List) {
        pendingApprovals = decoded
            .whereType<Map>()
            .map((m) =>
                OfflineApprovalRequest.fromJson(Map<String, dynamic>.from(m)))
            .toList();
      }
    } catch (_) {}
  }

  void _loadAudits(SharedPreferences prefs) {
    final raw = prefs.getString(_kAuditsKey);
    if (raw == null || raw.isEmpty) return;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is List) {
        sentinelAudits = decoded
            .whereType<Map>()
            .map((m) => OfflineSentinelAuditEntry.fromJson(
                Map<String, dynamic>.from(m)))
            .toList();
      }
    } catch (_) {}
  }

  Future<void> _persistApprovals() async {
    final trimmed = pendingApprovals.length > 30
        ? pendingApprovals.sublist(0, 30)
        : pendingApprovals;
    await _prefs?.setString(
      _kApprovalsKey,
      jsonEncode(trimmed.map((a) => a.toJson()).toList()),
    );
  }

  Future<void> _persistAudits() async {
    final trimmed = sentinelAudits.length > 100
        ? sentinelAudits.sublist(0, 100)
        : sentinelAudits;
    await _prefs?.setString(
      _kAuditsKey,
      jsonEncode(trimmed.map((a) => a.toJson()).toList()),
    );
  }

  Future<void> _recordAudits(List<OfflineSentinelAuditEntry> entries) async {
    if (entries.isEmpty) return;
    sentinelAudits.insertAll(0, entries.reversed);
    if (sentinelAudits.length > 100) {
      sentinelAudits = sentinelAudits.sublist(0, 100);
    }
    await _persistAudits();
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
      await refreshMemoryPlan();
    } finally {
      isScanningModels = false;
      notifyListeners();
    }
  }

  Future<void> refreshMemoryPlan() async {
    final nativePlan = await bridge.planMemoryBudget(
      modelPath: engineConfig.localModelPath,
      acceleratorMode: engineConfig.acceleratorMode,
      cacheCapMib: engineConfig.expertCacheCapMib,
      fallbackDenseMib: engineConfig.isUsingQwen4Stream ? 2200 : 2400,
    );
    _nativeMemoryPlan = nativePlan;
    notifyListeners();
  }

  Future<void> _autoBind256EBundleIfDetected() async {
    final readiness = model256EReadiness;
    var next = engineConfig;
    var changed = false;

    if (readiness.detected256EFile != null &&
        next.backendPreset == OfflineBackendPreset.tarkh256E &&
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
    npuFallbackActive = false;
    engineConfig = engineConfig.copyWith(
      backendPreset: OfflineBackendPreset.tarkh256E,
      loopbackBaseUrl: 'http://127.0.0.1:18099/v1',
      modelId: TarkhMobileCatalog.primaryModelId,
      localModelPath: readiness.detected256EFile?.path ??
          LocalEngineConfig.default256EModelPath,
      dflash2PackPath: readiness.detectedDflash2File?.path ??
          engineConfig.dflash2PackPath,
      mmprojPath: readiness.detectedMmprojFile?.path ?? engineConfig.mmprojPath,
      contextBudgetBytes: 6400,
      maxTokens: 512,
    );
    _loopbackEngine.updateConfig(engineConfig);
    await _persistConfig();
    await refreshMemoryPlan();
    notifyListeners();
  }

  Future<void> bindQwen4StreamPreset({
    OfflineAcceleratorMode? accelerator,
  }) async {
    final readiness = model256EReadiness;
    final preferredAccel = accelerator ??
        (hardware.hasHexagonCdsprpc && hardware.hasVulkan
            ? OfflineAcceleratorMode.hybrid
            : hardware.hasHexagonCdsprpc
                ? OfflineAcceleratorMode.npu
                : OfflineAcceleratorMode.cpu);
    npuFallbackActive = false;
    engineConfig = engineConfig.copyWith(
      backendPreset: OfflineBackendPreset.qwen4StreamUdIq2M,
      acceleratorMode: preferredAccel,
      loopbackBaseUrl: Qwen4StreamCatalog.defaultLoopbackUrl,
      modelId: LocalEngineConfig.defaultUdIq2MModelId,
      localModelPath: readiness.detectedUdIq2MShard1?.path ??
          (hardware.externalModelsDir.isNotEmpty
              ? '${hardware.externalModelsDir}/${Qwen4StreamCatalog.shard1Filename}'
              : Qwen4StreamCatalog.shard1Filename),
      contextBudgetBytes: 3200,
      maxTokens: 256,
      threads: 4,
    );
    _loopbackEngine.updateConfig(engineConfig);
    await _persistConfig();
    await refreshMemoryPlan();
    notifyListeners();
  }

  Future<Map<String, dynamic>> importModelsViaSaf({
    bool verifyKnownSha256 = true,
  }) async {
    if (isImportingModels) {
      return {'ok': false, 'message': '已有模型导入任务正在进行'};
    }
    isImportingModels = true;
    importStatusText = '正在打开系统文件选择器…';
    importPercent = -1;
    notifyListeners();
    try {
      final res = await bridge.importModelFiles(
        verifyKnownSha256: verifyKnownSha256,
      );
      if (res['ok'] == true) {
        await refreshDeviceAndModels();
      }
      return res;
    } finally {
      isImportingModels = false;
      importStatusText = '';
      importPercent = -1;
      notifyListeners();
    }
  }

  Future<void> cancelModelImport() async {
    await bridge.cancelModelImport();
  }

  Future<void> handleAppLifecycleChanged(AppLifecycleState state) async {
    if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.detached) {
      if (isSending) {
        stopGenerating();
      }
      if (engineConfig.releaseOnBackground &&
          nativeRuntimeStatus['running'] == true) {
        await stopManagedRuntime();
      }
    }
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
        final targetKeyword =
            engineConfig.isUsingQwen4Stream ? 'ud-iq2_m' : '256e-q2-pv';
        final preferred = health.models.firstWhere(
          (m) => m.toLowerCase().contains(targetKeyword),
          orElse: () => health.models.first,
        );
        engineConfig = engineConfig.copyWith(modelId: preferred);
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
    final accelChanged = next.acceleratorMode != engineConfig.acceleratorMode;
    final releaseChanged =
        next.releaseOnBackground != engineConfig.releaseOnBackground;
    final memDepsChanged = accelChanged ||
        next.expertCacheCapMib != engineConfig.expertCacheCapMib ||
        next.localModelPath != engineConfig.localModelPath;

    if (accelChanged) {
      npuFallbackActive = false;
      gpuPleConfirmed = false;
    }
    engineConfig = next;
    _loopbackEngine.updateConfig(engineConfig);
    await _persistConfig();
    if (releaseChanged) {
      await bridge.setBackgroundReleasePolicy(engineConfig.releaseOnBackground);
    }
    if (memDepsChanged) {
      await refreshMemoryPlan();
    }
    notifyListeners();
    return null;
  }

  Future<Map<String, dynamic>> startManagedRuntime({
    bool repackInplace = false,
    bool waitForReady = false,
  }) async {
    final effectiveAccel = (npuFallbackActive &&
            engineConfig.autoFallbackNpuToCpu)
        ? OfflineAcceleratorMode.cpu
        : engineConfig.acceleratorMode;

    final res = await bridge.startLocalRuntime(
      modelPath: engineConfig.localModelPath,
      dflash2Path: engineConfig.dflash2PackPath,
      mmprojPath: engineConfig.mmprojPath,
      threads: engineConfig.threads,
      repackInplace: repackInplace,
      engineFamily: engineConfig.backendPreset.engineFamily,
      acceleratorMode: effectiveAccel,
      cacheCapMib: engineConfig.expertCacheCapMib,
      useEphemeralPort: engineConfig.useEphemeralPort,
      autoFallbackCpu: engineConfig.autoFallbackNpuToCpu,
    );
    await refreshNativeRuntimeStatus();
    if (res['ok'] == true) {
      if (res['fallback_to_cpu'] == true) {
        npuFallbackActive = true;
      }
      final dynamicEndpoint = res['endpoint']?.toString() ?? '';
      final dynamicKey = res['api_key']?.toString() ?? '';
      if (dynamicEndpoint.isNotEmpty && AirGapGuard.isLoopbackUrl(dynamicEndpoint)) {
        engineConfig = engineConfig.copyWith(
          loopbackBaseUrl: dynamicEndpoint,
          apiKey: dynamicKey,
        );
        _loopbackEngine.updateConfig(engineConfig);
      }
      if (waitForReady) {
        liveInferenceStatus = '正在加载本地模型权重…';
        notifyListeners();
        final health = await _loopbackEngine.waitUntilReady();
        lastHealth = health;
        if (health.reachable && health.models.isNotEmpty) {
          engineConfig = engineConfig.copyWith(modelId: health.models.first);
          _loopbackEngine.updateConfig(engineConfig);
        }
        notifyListeners();
      } else {
        await Future<void>.delayed(const Duration(milliseconds: 500));
        await probeLocalEngine();
      }
    }
    return res;
  }

  Future<void> stopManagedRuntime() async {
    gpuPleConfirmed = false;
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
    liveInferenceStatus = '正在停止生成…';
    activeEngine.abortActiveRequest();
    notifyListeners();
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
    pendingApprovals.clear();
    sentinelAudits.clear();
    runtimeLogs.clear();
    agents = List<OfflineAgent>.from(defaultBuiltInAgents());
    if (prefs != null) {
      await wikiStore.clearAll(prefs);
      await prefs.remove(_kMessagesKey);
      await prefs.remove(_kTripsKey);
      await prefs.remove(_kAgentsKey);
      await prefs.remove(_kApprovalsKey);
      await prefs.remove(_kAuditsKey);
      await wikiStore.load(prefs);
    }
    notifyListeners();
  }

  /// Resolves a local SentinelGate HITL approval card (`APPROVED` -> executes local action, `REJECTED` -> aborts).
  Future<String> decideApproval(
    String approvalId, {
    required bool approve,
  }) async {
    final idx = pendingApprovals.indexWhere((a) => a.id == approvalId);
    if (idx < 0) return '未找到对应的本地审批记录';
    final current = pendingApprovals[idx];
    if (current.status != 'PENDING') {
      return '该审批已处理（${current.status}）';
    }

    final nextStatus = approve ? 'APPROVED' : 'REJECTED';
    pendingApprovals[idx] = current.copyWith(status: nextStatus);
    await _persistApprovals();

    // Update the card status inside chat history
    final room = messagesFor(current.roomKey);
    for (var i = 0; i < room.length; i++) {
      final m = room[i];
      if (m.cards.any((c) => c.approvalId == approvalId)) {
        room[i] = m.copyWith(
          cards: m.cards
              .map((c) => c.approvalId == approvalId
                  ? c.copyWith(approvalStatus: nextStatus)
                  : c)
              .toList(),
        );
      }
    }

    await _recordAudits([
      OfflineSentinelAuditEntry(
        id: 'audit_${DateTime.now().microsecondsSinceEpoch}',
        agentKey: current.agentKey,
        actionName: current.actionType,
        riskLevel: current.riskLevel,
        decision: nextStatus,
        reason: approve ? '用户在本机审批卡点击「批准并执行」' : '用户在本机审批卡点击「拒绝」',
        targetSummary: current.summary,
        createdAt: DateTime.now(),
      ),
    ]);

    String resultText;
    if (!approve) {
      resultText = '已拒绝该敏感操作（${current.summary}），未对本机数据做任何修改。';
    } else {
      switch (current.actionType) {
        case 'clear_trips':
          final count = trips.length;
          trips.clear();
          await _persistTrips();
          resultText = '审批通过，已清空本机 $count 条离线 12306 行程。';
          break;
        case 'clear_room_messages':
          roomMessages[current.roomKey] = [];
          await _persistMessages();
          notifyListeners();
          return '审批通过，已清空当前离线对话历史。';
        case 'export_vault':
          final res = await exportObsidianVault();
          resultText = res['ok'] == true
              ? '审批通过，已导出 Obsidian Vault（${res['files_written']} 个 Markdown 文件 → ${res['vault_dir']}）。'
              : '审批通过，已生成 Obsidian Vault（${res['page_count']} 页 / ${res['trip_count']} 条行程）；${res['message'] ?? ''}';
          break;
        case 'purge_all_data':
          await purgeAllLocalData();
          return '审批通过，已彻底擦除本机全部聊天、离线记忆与行程数据。';
        default:
          resultText =
              '已记录本人确认，但当前为纯离线 Air-Gap 环境，无法执行外部支付/转账/网络写操作，请手动在对应应用中操作。';
      }
    }

    messagesFor(current.roomKey).add(
      OfflineChatMessage(
        id: 'appr_res_${DateTime.now().microsecondsSinceEpoch}',
        role: 'assistant',
        agentKey: current.agentKey,
        content: resultText,
        createdAt: DateTime.now(),
        metrics: const InferenceMetrics(
          engineLabel: '端侧 SentinelGate',
          modelName: 'offline-sentinel-hitl',
          usedRuleFallback: true,
        ),
      ),
    );
    await _persistMessages();
    notifyListeners();
    return resultText;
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

    list.add(
      OfflineChatMessage(
        id: 'u_${DateTime.now().microsecondsSinceEpoch}',
        role: 'user',
        content: trimmed,
        createdAt: DateTime.now(),
      ),
    );

    // Run zero-LLM-overhead Single-Pass Multi-Agent Supervisor (Sentinel -> Handoff -> Kahn DAG Waves)
    final outcome = await OfflineSupervisorOrchestrator.run(
      currentAgent: agent,
      allAgents: agents,
      userText: trimmed,
      wikiStore: wikiStore,
      wikiMaxChars: engineConfig.isUsingQwen4Stream ? 700 : 1400,
      callbacks: OfflineOrchestratorCallbacks(
        saveRememberedFact: (fact) async {
          if (_prefs == null) return;
          final page = OfflineWikiPage(
            id: 'wiki_note_${DateTime.now().millisecondsSinceEpoch}',
            category: 'private_note',
            title: fact.length > 18 ? '${fact.substring(0, 18)}…' : fact,
            contentMd: fact,
            tags: const ['手动记忆', '纯本地'],
            updatedAt: DateTime.now(),
          );
          await wikiStore.upsert(_prefs!, page);
        },
        import12306Sms: (rawSms) => import12306Sms(rawSms),
        getTrips: () => trips,
        runWikiLint: () => runOfflineWikiLint(applyFixes: true),
        tripToCard: _tripToCard,
      ),
    );

    await _recordAudits(outcome.auditEntries);
    if (outcome.pendingApproval != null) {
      pendingApprovals.insert(0, outcome.pendingApproval!);
      await _persistApprovals();
    }

    // Short-circuit immediately (0 LLM prefill cost!) when gated by Sentinel or Handoff
    if (!outcome.requiresLlmSynthesis) {
      list.add(
        OfflineChatMessage(
          id: 'a_${DateTime.now().microsecondsSinceEpoch}',
          role: 'assistant',
          agentKey: agentKey,
          content: outcome.directReply ?? '',
          cards: outcome.cards,
          isStreaming: false,
          orchestrationTrace: outcome.trace,
          createdAt: DateTime.now(),
          metrics: InferenceMetrics(
            engineLabel: outcome.trace?.mode == 'handoff_guard'
                ? '端侧权限守卫'
                : '端侧 SentinelGate',
            modelName: 'offline-orchestrator',
            usedRuleFallback: true,
          ),
        ),
      );
      await _persistMessages();
      notifyListeners();
      return;
    }

    final preCards = outcome.cards;
    final toolNotes = outcome.toolNotes;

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
        orchestrationTrace: outcome.trace,
        createdAt: DateTime.now(),
      ),
    );
    isSending = true;
    liveInferenceStatus = '$effectiveBackendBadge · 正在准备推理…';
    notifyListeners();

    if (engineConfig.keepScreenOnDuringInference) {
      await bridge.setKeepScreenOn(true);
    }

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
          orchestrationTrace: outcome.trace,
          metrics: const InferenceMetrics(
            engineLabel: '纯本地规则引擎',
            modelName: 'zero-llm-rules',
            usedRuleFallback: true,
          ),
        );
        await _persistMessages();
        return;
      }

      // On-demand cold start when using Android managed native runtime
      if (_engineOverride == null &&
          engineConfig.mode == OfflineEngineMode.androidNativeRuntime &&
          nativeRuntimeStatus['running'] != true &&
          hardware.runtimeBinaryInstalled) {
        liveInferenceStatus = '正在按需冷启动本地引擎…';
        notifyListeners();
        final started = await startManagedRuntime(waitForReady: true);
        if (started['ok'] != true) {
          throw StateError(started['message']?.toString() ?? '托管推理进程启动失败');
        }
      }

      // Single-Pass LLM Synthesis: inject compressed DAG blackboard + Wiki RAG within UTF-8 budget
      final blackboardBlock = outcome.blackboard.buildSynthesisContext(
        maxChars: engineConfig.isUsingQwen4Stream ? 600 : 1200,
      );
      final combinedNotes = blackboardBlock.isNotEmpty
          ? <String>[blackboardBlock]
          : toolNotes;
      String sanitize(String input) =>
          engineConfig.maskPiiBeforePrompt ? AirGapGuard.maskPii(input) : input;

      final prior = list.sublist(0, assistantIndex - 1);
      final budgeted = MobileContextBudgetTrimmer.buildWindow(
        baseSystemPrompt: agent.systemPrompt,
        wikiContext: outcome.wikiContext,
        toolNotes: combinedNotes,
        priorMessages: prior,
        currentUserPrompt: trimmed,
        budgetBytes: engineConfig.effectiveContextBudgetBytes,
        sanitizer: sanitize,
      );

      var currentMessages = budgeted.messages;
      var retryDroppedPairs = 0;
      final buffer = StringBuffer();
      InferenceMetrics? finalMetrics;

      liveInferenceStatus = '$effectiveBackendBadge · 正在生成';
      notifyListeners();

      while (true) {
        final req = LocalLlmRequest(
          model: engineConfig.modelId,
          messages: currentMessages,
          maxTokens: engineConfig.effectiveMaxTokens,
          temperature: engineConfig.temperature,
        );
        buffer.clear();
        try {
          await for (final chunk in activeEngine.streamChat(req)) {
            if (chunk.resetContent) {
              buffer.clear();
            }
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
          break;
        } on ContextFullException {
          final shortened =
              MobileContextBudgetTrimmer.dropOldestHistoryPair(currentMessages);
          if (shortened == null) rethrow;
          currentMessages = shortened;
          retryDroppedPairs += 1;
          liveInferenceStatus = '已缩短本轮上下文（-$retryDroppedPairs 轮）· 正在生成';
          notifyListeners();
        }
      }

      final totalTrimmed = budgeted.droppedHistoryTurns + retryDroppedPairs;
      final enrichedMetrics = finalMetrics?.copyWith(
        backendTag: effectiveBackendBadge,
        trimmedHistoryTurns: totalTrimmed,
      );

      final finalText = buffer.toString().trim();
      list[assistantIndex] = list[assistantIndex].copyWith(
        content: finalText.isEmpty ? '（本地模型返回空内容）' : finalText,
        isStreaming: false,
        metrics: enrichedMetrics,
      );
      await _persistMessages();
    } catch (e) {
      if (engineConfig.autoFallbackToRules) {
        final fallback = _buildRuleFallbackReply(
          userText: trimmed,
          agent: agent,
          toolNotes: toolNotes,
          reason:
              '未连接到本机推理服务（${engineConfig.loopbackBaseUrl}），已自动切换本机规则兜底。',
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
          content:
              '本机推理调用失败：$e\n\n请前往「端侧模型」页确认本地服务已启动在 ${engineConfig.loopbackBaseUrl}。',
          isStreaming: false,
          error: e.toString(),
        );
      }
      await _persistMessages();
    } finally {
      if (engineConfig.keepScreenOnDuringInference) {
        await bridge.setKeepScreenOn(false);
      }
      isSending = false;
      liveInferenceStatus = '';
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

    buf.write('提示：$reason 如需启用 Qwen4-35B 本地自由对话，请在底部「端侧模型」页连接本机 Tarkh 或 Qwen4-Stream 服务。');
    return buf.toString();
  }

  @override
  void dispose() {
    bridge.dispose();
    super.dispose();
  }
}
