import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mireo_offline_app/app.dart';
import 'package:mireo_offline_app/core/llm/air_gap_guard.dart';
import 'package:mireo_offline_app/core/llm/android_local_llm_bridge.dart';
import 'package:mireo_offline_app/core/llm/local_llm_engine.dart';
import 'package:mireo_offline_app/core/llm/tarkh_loopback_engine.dart';
import 'package:mireo_offline_app/core/memory/local_wiki_store.dart';
import 'package:mireo_offline_app/core/memory/local_wiki_vault_exporter.dart';
import 'package:mireo_offline_app/core/models/offline_models.dart';
import 'package:mireo_offline_app/core/orchestration/offline_dag_scheduler.dart';
import 'package:mireo_offline_app/core/orchestration/offline_sentinel_gate.dart';
import 'package:mireo_offline_app/core/state/offline_app_store.dart';
import 'package:mireo_offline_app/core/tools/offline_contract_analyzer.dart';
import 'package:mireo_offline_app/core/tools/offline_sms_parser.dart';
import 'package:mireo_offline_app/features/chat/offline_chat_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _FakeAndroidLocalLlmBridge extends AndroidLocalLlmBridge {
  final List<bool> keepScreenOnCalls = [];
  bool stopRuntimeCalled = false;
  bool runtimeRunningFlag = false;

  @override
  bool get isAndroid => false;

  @override
  Future<void> setKeepScreenOn(bool enabled) async {
    keepScreenOnCalls.add(enabled);
  }

  @override
  Future<bool> stopLocalRuntime() async {
    stopRuntimeCalled = true;
    runtimeRunningFlag = false;
    return true;
  }

  @override
  Future<DeviceHardwareProfile> getHardwareProfile() async {
    return const DeviceHardwareProfile(
      platform: 'android',
      manufacturer: 'OnePlus',
      deviceModel: 'Flagship16',
      sdkInt: 35,
      abi: 'arm64-v8a',
      cpuCores: 8,
      hasI8mm: true,
      hasDotProd: true,
      hasFp16: true,
      totalRamGb: 16.0,
      availableRamGb: 12.1,
      memTotalMib: 15360,
      memAvailableMib: 11200,
      memSource: '/proc/meminfo',
      lowMemory: false,
      availableStorageGb: 84.5,
      totalStorageGb: 512.0,
      hasVulkan: true,
      hasHexagonCdsprpc: true,
      adrenoGpuModel: 'Adreno 840',
      runtimeBinaryInstalled: false,
    );
  }

  @override
  Future<List<LocalModelFile>> scanLocalModels({
    List<String> extraDirs = const [],
  }) async {
    return const [
      LocalModelFile(
        name: 'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf',
        path:
            '/storage/emulated/0/Tarkh/models/Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf',
        sizeBytes: 23225036800,
        role: 'base_model',
        isTarget256E: true,
        ggufMagicValid: true,
      ),
      LocalModelFile(
        name: 'qwen4-dflash2-q4.pack',
        path: '/storage/emulated/0/Tarkh/models/qwen4-dflash2-q4.pack',
        sizeBytes: 222298112,
        role: 'dflash2_pack',
        ggufMagicValid: true,
      ),
      LocalModelFile(
        name: 'mmproj-Qwen4-35B-A3B-Q8_0.gguf',
        path: '/storage/emulated/0/Tarkh/models/mmproj-Qwen4-35B-A3B-Q8_0.gguf',
        sizeBytes: 614200000,
        role: 'vision_mmproj',
        ggufMagicValid: true,
      ),
    ];
  }

  @override
  Future<Map<String, dynamic>> getRuntimeStatus() async {
    return {
      'running': runtimeRunningFlag,
      'binary_installed': false,
      'endpoint': 'http://127.0.0.1:18099/v1',
    };
  }
}

class _ContextFullOnceEngine implements LocalLlmEngine {
  int attempts = 0;
  final List<int> messageCounts = [];

  @override
  String get engineId => 'ctx_full_once';

  @override
  String get displayName => '模拟 Qwen4-Stream';

  @override
  Future<LocalLlmHealth> probeHealth() async => const LocalLlmHealth(
        reachable: true,
        endpoint: 'http://127.0.0.1:18766/v1',
        airGapLoopback: true,
        serverState: 'ready',
        models: ['Qwen4-35B-A3B-UD-IQ2_M'],
      );

  @override
  Stream<LocalLlmChunk> streamChat(LocalLlmRequest request) async* {
    attempts += 1;
    messageCounts.add(request.messages.length);
    if (attempts == 1) {
      throw ContextFullException('context_full: exceeds 2048 window');
    }
    yield const LocalLlmChunk(deltaText: '旧草稿');
    yield const LocalLlmChunk(resetContent: true, deltaText: '42');
    yield const LocalLlmChunk(
      isDone: true,
      finishReason: 'stop',
      metrics: InferenceMetrics(
        engineLabel: '模拟 Qwen4-Stream',
        modelName: 'Qwen4-35B-A3B-UD-IQ2_M',
        ttftMs: 120,
        totalMs: 320,
        generatedTokens: 2,
        tokensPerSecond: 10.0,
      ),
    );
  }

  @override
  void abortActiveRequest() {}
}

class _FakeStreamingLocalEngine implements LocalLlmEngine {
  _FakeStreamingLocalEngine({this.shouldThrow = false});

  final bool shouldThrow;
  final List<LocalLlmRequest> capturedRequests = [];
  bool aborted = false;

  @override
  String get engineId => 'fake_local';

  @override
  String get displayName => '模拟 Tarkh 本地引擎';

  @override
  Future<LocalLlmHealth> probeHealth() async {
    return const LocalLlmHealth(
      reachable: true,
      endpoint: 'http://127.0.0.1:18099/v1',
      airGapLoopback: true,
      latencyMs: 6,
      models: [
        'Qwen4-35B-A3B-Tarkh-Mobile-128E-Q2-PV',
        'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV',
      ],
    );
  }

  @override
  Stream<LocalLlmChunk> streamChat(LocalLlmRequest request) async* {
    capturedRequests.add(request);
    if (shouldThrow) {
      throw StateError('connection refused on 127.0.0.1:18099');
    }
    yield const LocalLlmChunk(deltaText: '本机 256E-Q2-PV 离线回复：');
    yield const LocalLlmChunk(deltaText: '已收到请求，数据未出机。');
    yield const LocalLlmChunk(
      isDone: true,
      finishReason: 'stop',
      metrics: InferenceMetrics(
        engineLabel: '模拟 Tarkh 本地引擎',
        modelName: 'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV',
        ttftMs: 42,
        totalMs: 280,
        generatedTokens: 12,
        tokensPerSecond: 24.5,
      ),
    );
  }

  @override
  void abortActiveRequest() {
    aborted = true;
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  group('AirGapGuard & PII masking', () {
    test('allows only loopback endpoints when strict mode enabled', () {
      expect(AirGapGuard.isLoopbackUrl('http://127.0.0.1:18099/v1'), isTrue);
      expect(AirGapGuard.isLoopbackUrl('http://localhost:18099/v1'), isTrue);
      expect(AirGapGuard.isLoopbackUrl('http://[::1]:18099/v1'), isTrue);

      expect(AirGapGuard.isLoopbackUrl('https://api.openai.com/v1'), isFalse);
      expect(AirGapGuard.isLoopbackUrl('http://192.168.1.20:18099/v1'), isFalse);
      expect(AirGapGuard.isLoopbackUrl('http://u:p@127.0.0.1:18099/v1'), isFalse);

      expect(
        () => AirGapGuard.validateEndpoint(
          'https://dashscope.aliyuncs.com/compatible-mode/v1',
          strictLoopbackOnly: true,
        ),
        throwsA(isA<AirGapViolationException>()),
      );
    });

    test('masks phone, Chinese ID card and bank card numbers locally', () {
      const raw = '手机 13812345678，身份证 11010119950101123X，银行卡 6222021234567890123';
      final masked = AirGapGuard.maskPii(raw);
      expect(masked, contains('138****5678'));
      expect(masked, contains('1101**********123X'));
      expect(masked, contains('6222********0123'));
      expect(masked, isNot(contains('13812345678')));
    });
  });

  group('256E-Q2-PV Readiness & TarkhLoopbackEngine', () {
    test('defaults to 256E-Q2-PV and evaluates 16GB vs 12GB phone readiness', () {
      const cfg = LocalEngineConfig();
      expect(cfg.modelId, 'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV');
      expect(cfg.isUsing256E, isTrue);

      const phone16 = DeviceHardwareProfile(
        platform: 'android',
        manufacturer: 'OnePlus',
        deviceModel: 'Flagship16',
        sdkInt: 35,
        abi: 'arm64-v8a',
        cpuCores: 8,
        hasI8mm: true,
        hasDotProd: true,
        hasFp16: true,
        totalRamGb: 16.0,
        availableRamGb: 11.4,
        lowMemory: false,
        availableStorageGb: 80.0,
        totalStorageGb: 512.0,
        runtimeBinaryInstalled: false,
      );
      final ready16 = TarkhMobileCatalog.assess256EReadiness(phone16, const []);
      expect(ready16.hardwareReady, isTrue);
      expect(ready16.ramReady, isTrue);
      expect(
        ready16.tarkhCliCommand,
        contains('Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf'),
      );

      const phone12 = DeviceHardwareProfile(
        platform: 'android',
        manufacturer: 'Samsung',
        deviceModel: 'SM-S928B',
        sdkInt: 34,
        abi: 'arm64-v8a',
        cpuCores: 8,
        hasI8mm: true,
        hasDotProd: true,
        hasFp16: true,
        totalRamGb: 12.0,
        availableRamGb: 7.2,
        lowMemory: false,
        availableStorageGb: 48.0,
        totalStorageGb: 256.0,
        runtimeBinaryInstalled: false,
      );
      final ready12 = TarkhMobileCatalog.assess256EReadiness(phone12, const []);
      expect(ready12.ramReady, isFalse);
      expect(ready12.warnings, isNotEmpty);
      final rec12 = TarkhMobileCatalog.recommend(phone12);
      expect(rec12.canRun256E, isFalse);
      expect(rec12.recommended?.id, 'qwen4_256e');
    });

    test('probes /v1/models and streams OpenAI SSE chunks for 256E-Q2-PV', () async {
      final mockClient = MockClient.streaming((request, bodyStream) async {
        if (request.url.path.endsWith('/v1/models')) {
          final bytes = utf8.encode(
            jsonEncode({
              'object': 'list',
              'data': [
                {'id': 'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV'},
              ],
            }),
          );
          return http.StreamedResponse(
            Stream.value(bytes),
            200,
            headers: {'content-type': 'application/json'},
          );
        }

        if (request.url.path.endsWith('/v1/chat/completions')) {
          final sse = [
            'data: {"choices":[{"delta":{"content":"你好，"}}]}\n\n',
            'data: {"choices":[{"delta":{"content":"256E-Q2-PV 本地运行中。"}}]}\n\n',
            'data: [DONE]\n\n',
          ].join();
          return http.StreamedResponse(
            Stream.value(utf8.encode(sse)),
            200,
            headers: {'content-type': 'text/event-stream'},
          );
        }
        return http.StreamedResponse(const Stream.empty(), 404);
      });

      final engine = TarkhLoopbackEngine(
        config: const LocalEngineConfig(
          loopbackBaseUrl: 'http://127.0.0.1:18099/v1',
          strictLoopbackOnly: true,
        ),
        clientFactory: () => mockClient,
      );

      final health = await engine.probeHealth();
      expect(health.reachable, isTrue);
      expect(health.airGapLoopback, isTrue);
      expect(
        health.models,
        contains('Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV'),
      );

      final chunks = await engine
          .streamChat(
            const LocalLlmRequest(
              model: 'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV',
              messages: [LocalChatTurn(role: 'user', content: '测试')],
            ),
          )
          .toList();
      final fullText = chunks.map((c) => c.deltaText).join();
      expect(fullText, '你好，256E-Q2-PV 本地运行中。');
      expect(chunks.last.isDone, isTrue);
      expect(chunks.last.metrics?.generatedTokens, 2);
    });

    test('supports dynamic Bearer key, /api/info loading state, bmoe.reset, and context_full detection', () async {
      String? capturedAuth;
      bool? capturedFollowRedirects;
      int completionCalls = 0;

      final mockClient = MockClient.streaming((request, bodyStream) async {
        capturedAuth = request.headers['Authorization'];
        capturedFollowRedirects = request.followRedirects;
        if (request.url.path == '/api/info') {
          return http.StreamedResponse(
            Stream.value(utf8.encode(jsonEncode({'state': 'loading'}))),
            200,
            headers: {'content-type': 'application/json'},
          );
        }
        if (request.url.path.endsWith('/v1/chat/completions')) {
          completionCalls += 1;
          if (completionCalls == 1) {
            final errSse =
                'data: {"error":{"code":"context_full","message":"window full"}}\n\n';
            return http.StreamedResponse(
              Stream.value(utf8.encode(errSse)),
              200,
              headers: {'content-type': 'text/event-stream'},
            );
          }
          final sse = [
            'data: {"choices":[{"delta":{"content":"draft"}}]}\n\n',
            'data: {"bmoe":{"reset":true},"choices":[{"delta":{"content":"42"}}]}\n\n',
            'data: [DONE]\n\n',
          ].join();
          return http.StreamedResponse(
            Stream.value(utf8.encode(sse)),
            200,
            headers: {'content-type': 'text/event-stream'},
          );
        }
        return http.StreamedResponse(const Stream.empty(), 404);
      });

      final engine = TarkhLoopbackEngine(
        config: const LocalEngineConfig(
          loopbackBaseUrl: 'http://127.0.0.1:18766/v1',
          apiKey: 'session-uuid-1234',
          prefillTimeoutSeconds: 240,
        ),
        clientFactory: () => mockClient,
      );

      final health = await engine.probeHealth();
      expect(health.reachable, isTrue);
      expect(health.serverState, 'loading');
      expect(capturedAuth, 'Bearer session-uuid-1234');
      expect(capturedFollowRedirects, isFalse);

      await expectLater(
        engine
            .streamChat(
              const LocalLlmRequest(
                model: 'Qwen4-35B-A3B-UD-IQ2_M',
                messages: [LocalChatTurn(role: 'user', content: 'hi')],
              ),
            )
            .toList(),
        throwsA(isA<ContextFullException>()),
      );

      final resetChunks = await engine
          .streamChat(
            const LocalLlmRequest(
              model: 'Qwen4-35B-A3B-UD-IQ2_M',
              messages: [LocalChatTurn(role: 'user', content: '17+25')],
            ),
          )
          .toList();
      expect(resetChunks.any((c) => c.resetContent && c.deltaText == '42'), isTrue);
    });

    test('computes dynamic MoE expert cache budget and UTF-8 context window trimming', () {
      const highMem = DeviceHardwareProfile(
        platform: 'android',
        manufacturer: 'Xiaomi',
        deviceModel: 'SM8850',
        sdkInt: 36,
        abi: 'arm64-v8a',
        cpuCores: 8,
        hasI8mm: true,
        hasDotProd: true,
        hasFp16: true,
        totalRamGb: 16.0,
        availableRamGb: 11.0,
        memTotalMib: 15003,
        memAvailableMib: 11264,
        memSource: '/proc/meminfo',
        lowMemory: false,
        availableStorageGb: 80.0,
        totalStorageGb: 512.0,
        hasVulkan: true,
        hasHexagonCdsprpc: true,
        runtimeBinaryInstalled: true,
      );
      final hybridPlan = MobileMemoryBudgetPlanner.planLocal(
        hw: highMem,
        accelerator: OfflineAcceleratorMode.hybrid,
        denseMib: 2200,
      );
      expect(hybridPlan.canFitSafely, isTrue);
      expect(hybridPlan.expertCacheMib, 5120);
      expect(hybridPlan.ubatch, 64);
      expect(hybridPlan.twoWaveIo, isTrue);
      expect(hybridPlan.gpuReserveMib, 64);

      // Tight memory (<1500 MiB spare) automatically switches to shared slots (0 MiB cache)
      const tightMem = DeviceHardwareProfile(
        platform: 'android',
        manufacturer: 'Generic',
        deviceModel: 'Tight12G',
        sdkInt: 34,
        abi: 'arm64-v8a',
        cpuCores: 8,
        hasI8mm: true,
        hasDotProd: true,
        hasFp16: true,
        totalRamGb: 12.0,
        availableRamGb: 5.5,
        memTotalMib: 12288,
        memAvailableMib: 5600,
        memSource: '/proc/meminfo',
        lowMemory: false,
        availableStorageGb: 40.0,
        totalStorageGb: 256.0,
        runtimeBinaryInstalled: false,
      );
      final tightPlan = MobileMemoryBudgetPlanner.planLocal(
        hw: tightMem,
        accelerator: OfflineAcceleratorMode.cpu,
        denseMib: 2200,
      );
      expect(tightPlan.canFitSafely, isTrue);
      expect(tightPlan.usesSharedSlots, isTrue);
      expect(tightPlan.expertCacheMib, 0);
      expect(tightPlan.ubatch, 16);

      // Context window trimmer drops oldest completed pairs first and ignores incomplete turns
      final prior = [
        OfflineChatMessage(
          id: 'u1',
          role: 'user',
          content: '第一轮较长的历史提问内容' * 10,
          createdAt: DateTime(2026, 12, 8),
        ),
        OfflineChatMessage(
          id: 'a1',
          role: 'assistant',
          content: '第一轮较长的历史回答内容' * 10,
          createdAt: DateTime(2026, 12, 8),
        ),
        OfflineChatMessage(
          id: 'u2',
          role: 'user',
          content: '第二轮短问题',
          createdAt: DateTime(2026, 12, 8),
        ),
        OfflineChatMessage(
          id: 'a2',
          role: 'assistant',
          content: '第二轮短回答',
          createdAt: DateTime(2026, 12, 8),
        ),
      ];
      final trimmed = MobileContextBudgetTrimmer.buildWindow(
        baseSystemPrompt: '你是本地助手',
        wikiContext: '',
        toolNotes: const [],
        priorMessages: prior,
        currentUserPrompt: '现在的问题',
        budgetBytes: 300,
        sanitizer: (s) => s,
      );
      expect(trimmed.includedHistoryTurns, 1);
      expect(trimmed.droppedHistoryTurns, 1);
      expect(trimmed.messages.any((m) => m.content == '第二轮短问题'), isTrue);
      expect(trimmed.messages.any((m) => m.content.contains('第一轮')), isFalse);

      final afterDrop =
          MobileContextBudgetTrimmer.dropOldestHistoryPair(trimmed.messages);
      expect(afterDrop, isNotNull);
      expect(afterDrop!.length, 2); // system + current user
      expect(MobileContextBudgetTrimmer.dropOldestHistoryPair(afterDrop), isNull);
    });
  });

  group('Offline Tools & Local Wiki BM25', () {
    test('parses 12306 SMS deterministically offline', () {
      const sms =
          '【铁路12306】订单EA998877，您已购12月18日G31次05车02A号，北京南08:00开，杭州东12:28到，检票口10A。';
      expect(OfflineSmsParser.looksLike12306Sms(sms), isTrue);
      final trip = OfflineSmsParser.parse(sms, now: DateTime(2026, 12, 7));
      expect(trip, isNotNull);
      expect(trip!.trainNo, 'G31');
      expect(trip.departStation, '北京南');
      expect(trip.arriveStation, '杭州东');
      expect(trip.seatInfo, contains('05车02A号'));
      expect(trip.ticketGate, '10A');
    });

    test('detects unfair rental contract clauses offline', () {
      const text = '押二付三，提前退租没收全部押金，一切维修由租客承担，房东可随时涨租，且二房东转租。';
      expect(OfflineContractAnalyzer.looksLikeContractAudit(text), isTrue);
      final report = OfflineContractAnalyzer.analyze(text);
      expect(report.severity, 'HIGH');
      expect(report.findings.length, greaterThanOrEqualTo(4));
    });

    test('retrieves matching local Wiki pages via BM25 + 1-hop links, lints, and exports Obsidian Vault', () async {
      final prefs = await SharedPreferences.getInstance();
      final wiki = LocalWikiStore();
      await wiki.load(prefs);
      await wiki.upsert(
        prefs,
        OfflineWikiPage(
          id: 'wiki_commute_1',
          category: 'travel_profile',
          title: '杭州地铁通勤笔记',
          contentMd: '2号线学院路站步行 6 分钟。',
          tags: const ['通勤'],
          updatedAt: DateTime(2026, 12, 7),
        ),
      );
      await wiki.upsert(
        prefs,
        OfflineWikiPage(
          id: 'wiki_rent_1',
          category: 'rental_case',
          title: '西湖区翠苑租房合同备忘',
          contentMd: '月租 4200 元，押一付三，要求房东维修空调。参考 [[杭州地铁通勤笔记]]。',
          tags: const ['租房', '西湖区'],
          linkedIds: const ['wiki_ghost_broken'],
          updatedAt: DateTime(2026, 12, 7),
        ),
      );

      // Automatic inline [[title]] resolution + backlink sync + 1-hop search expansion
      final hits = wiki.search('西湖区租房空调', topK: 1, expandLinks: true);
      expect(hits.map((p) => p.id), containsAll(['wiki_rent_1', 'wiki_commute_1']));
      expect(wiki.findById('wiki_commute_1')!.linkedIds, contains('wiki_rent_1'));
      final ctxBlock = wiki.buildContextBlock('西湖区租房空调', topK: 1);
      expect(ctxBlock, contains('[1-hop 关联记忆]'));

      // Offline Wiki Lint prunes dangling link
      final lint = await wiki.lintAndRepair(prefs, applyFixes: true);
      expect(lint.brokenLinksPruned, 1);
      expect(wiki.findById('wiki_rent_1')!.linkedIds, isNot(contains('wiki_ghost_broken')));

      // P2: Obsidian Markdown Vault export generates index.md + frontmatter pages + trips table
      final bundle = LocalWikiVaultExporter.build(
        pages: wiki.pages,
        trips: [
          OfflineTrip(
            id: 'trip_g31',
            trainNo: 'G31',
            departStation: '北京南',
            arriveStation: '杭州东',
            departTime: DateTime(2026, 12, 18, 8, 0),
            seatInfo: '05车02A号',
            ticketGate: '10A',
          ),
        ],
      );
      expect(bundle.files.containsKey('index.md'), isTrue);
      expect(bundle.files.containsKey('trips/12306_trips.md'), isTrue);
      expect(bundle.indexMd, contains('[[西湖区翠苑租房合同备忘]]'));
      expect(bundle.linkCount, greaterThanOrEqualTo(1));
      final rentMd = bundle.files['pages/西湖区翠苑租房合同备忘.md']!;
      expect(rentMd, contains('category: "rental_case"'));
      expect(rentMd, contains('- [[杭州地铁通勤笔记]]'));
      expect(bundle.toCombinedMarkdown(), contains('离线 12306 行程记录'));
    });
  });

  group('OfflineAppStore & Widget Smoke Tests', () {
    test('auto-binds scanned 256E-Q2-PV bundle, prioritizes 256E model, and handles fallback + purge', () async {
      final fake = _FakeStreamingLocalEngine();
      final store = OfflineAppStore(
        engineOverride: fake,
        bridgeOverride: _FakeAndroidLocalLlmBridge(),
      );
      await store.init();

      // Auto-selected 256E-Q2-PV over 128E from /v1/models and auto-bound companion files
      expect(store.engineConfig.modelId, 'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV');
      expect(store.engineConfig.dflash2PackPath, endsWith('qwen4-dflash2-q4.pack'));
      expect(store.engineConfig.mmprojPath, endsWith('mmproj-Qwen4-35B-A3B-Q8_0.gguf'));
      expect(store.model256EReadiness.modelFileDetected, isTrue);

      await store.sendMessage(
        agentKey: 'offline_supervisor',
        text: '记住：我每天早上 7 点喝黑咖啡',
      );
      final msgs = store.messagesFor('offline_supervisor');
      expect(msgs.length, 2);
      expect(msgs.last.content, contains('256E-Q2-PV'));
      expect(msgs.last.cards.any((c) => c.cardType == 'memory_card'), isTrue);
      expect(store.wikiPages.any((p) => p.contentMd.contains('黑咖啡')), isTrue);
      expect(fake.capturedRequests.single.model, 'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV');

      // Verify automatic fallback when local Tarkh server is unreachable
      final failingStore = OfflineAppStore(
        engineOverride: _FakeStreamingLocalEngine(shouldThrow: true),
      );
      await failingStore.init();
      await failingStore.sendMessage(
        agentKey: 'offline_legal',
        text: '请审查租房合同：提前退租没收全部押金，维修全部由租客负责。',
      );
      final legalMsgs = failingStore.messagesFor('offline_legal');
      expect(legalMsgs.last.metrics?.usedRuleFallback, isTrue);
      expect(legalMsgs.last.cards.first.cardType, 'legal_risk_card');
      expect(legalMsgs.last.cards.first.severity, 'HIGH');

      // Purge wipes all local chats & custom records
      await failingStore.purgeAllLocalData();
      expect(failingStore.messagesFor('offline_legal'), isEmpty);
      expect(failingStore.trips, isEmpty);
    });

    test('auto-trims history on context_full, toggles keep-screen-on, and releases engine on background', () async {
      final fakeBridge = _FakeAndroidLocalLlmBridge()..runtimeRunningFlag = true;
      final retryEngine = _ContextFullOnceEngine();
      final store = OfflineAppStore(
        engineOverride: retryEngine,
        bridgeOverride: fakeBridge,
      );
      await store.init();
      await store.bindQwen4StreamPreset();
      expect(store.engineConfig.isUsingQwen4Stream, isTrue);
      expect(store.engineConfig.loopbackBaseUrl, 'http://127.0.0.1:18766/v1');

      // Seed 1 completed prior turn so context_full retry can drop it
      store.messagesFor('offline_supervisor').addAll([
        OfflineChatMessage(
          id: 'prev_u',
          role: 'user',
          content: '上一轮问题',
          createdAt: DateTime(2026, 12, 8),
        ),
        OfflineChatMessage(
          id: 'prev_a',
          role: 'assistant',
          content: '上一轮回答',
          createdAt: DateTime(2026, 12, 8),
        ),
      ]);

      await store.sendMessage(
        agentKey: 'offline_supervisor',
        text: '17 加 25 等于几？',
      );
      expect(retryEngine.attempts, 2);
      expect(retryEngine.messageCounts, [4, 2]); // system+u1+a1+u2 -> system+u2
      final latest = store.messagesFor('offline_supervisor').last;
      expect(latest.content, '42'); // bmoe.reset cleared '旧草稿'
      expect(latest.metrics?.trimmedHistoryTurns, 1);
      expect(fakeBridge.keepScreenOnCalls, [true, false]);

      // Pausing app releases managed runtime when releaseOnBackground is enabled
      await store.handleAppLifecycleChanged(AppLifecycleState.paused);
      expect(fakeBridge.stopRuntimeCalled, isTrue);
    });

    testWidgets('renders 256E-Q2-PV integration UI across all 3 offline tabs', (tester) async {
      final store = OfflineAppStore(
        engineOverride: _FakeStreamingLocalEngine(),
        bridgeOverride: _FakeAndroidLocalLlmBridge(),
      );
      await tester.runAsync(() => store.init());

      await tester.pumpWidget(MireoOfflineApp(storeOverride: store));
      await tester.pumpAndSettle();

      expect(find.text('Mireo 本地离线版'), findsOneWidget);
      expect(find.text('零云端 · 默认接入 Qwen4-35B 256E-Q2-PV'), findsOneWidget);
      expect(find.text('进入离线总管对话'), findsOneWidget);

      // Switch to Offline Memory tab & verify Lint + Obsidian Vault Export UI
      await tester.tap(find.text('离线记忆'));
      await tester.pumpAndSettle();
      expect(find.text('本机离线记忆与行程'), findsOneWidget);

      await tester.tap(find.byTooltip('本机 Wiki 体检 (Lint)'));
      await tester.pumpAndSettle();
      expect(find.textContaining('本机 Wiki 体检'), findsOneWidget);
      await tester.tap(find.text('知道了'));
      await tester.pumpAndSettle();

      await tester.tap(find.byTooltip('导出 Obsidian Markdown Vault'));
      await tester.pumpAndSettle();
      expect(find.text('导出 Obsidian / Markdown Vault'), findsOneWidget);
      await tester.tapAt(const Offset(10, 10));
      await tester.pumpAndSettle();

      // Switch to Local Engine & Privacy Vault tab
      await tester.tap(find.text('端侧模型'));
      await tester.pumpAndSettle();
      expect(find.text('端侧模型与隐私保险箱'), findsOneWidget);
      expect(find.text('256E-Q2-PV 默认接入与设备算力体检'), findsOneWidget);
      expect(find.text('OnePlus Flagship16'), findsOneWidget);
      expect(find.text('一键绑定 256E-Q2-PV'), findsOneWidget);

      await tester.drag(find.byType(ListView).last, const Offset(0, -600));
      await tester.pumpAndSettle();
      expect(find.text('已扫描 3 个'), findsOneWidget);

      // Back to Hub and open chat room
      await tester.tap(find.text('本地总管'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('进入离线总管对话'));
      await tester.pumpAndSettle();
      expect(find.text('纯本地离线会话'), findsOneWidget);
    });
  });

  group('Pure-Offline Multi-Agent Orchestration (DAG + Handoff + SentinelGate)', () {
    test('Kahn topological sort builds multi-wave DAG, detects cycles, and enforces dependency gates', () {
      final tLegal = OfflineAgentTask(
        taskId: 'task_legal_audit',
        agentKey: 'offline_legal',
        agentName: '离线租房法务',
        domain: 'legal',
        toolAction: 'contract_audit',
      );
      final tTrip = OfflineAgentTask(
        taskId: 'task_secretary_trip_lookup',
        agentKey: 'offline_secretary',
        agentName: '离线行程秘书',
        domain: 'secretary',
        toolAction: 'trip_lookup',
      );

      OfflineDagScheduler.inferDependencies(
        [tLegal, tTrip],
        message: '帮我审查这份合同，并看看那套房所在城市的行程',
        hasMemoryCity: false,
      );
      expect(tTrip.dependsOn, contains('task_legal_audit'));
      expect(tTrip.requiredFacts, contains('target_city'));

      final waves = OfflineDagScheduler.buildExecutionWaves([tLegal, tTrip]);
      expect(waves.length, 2);
      expect(waves[0].single.taskId, 'task_legal_audit');
      expect(waves[1].single.taskId, 'task_secretary_trip_lookup');

      // Gate rejects when upstream failed to populate target_city
      tLegal.status = OfflineTaskStatus.completed;
      final blockedGate = OfflineDagScheduler.evaluateDependencyGate(
        tTrip,
        byId: {'task_legal_audit': tLegal, 'task_secretary_trip_lookup': tTrip},
        sharedFacts: const {},
      );
      expect(blockedGate.ready, isFalse);
      expect(blockedGate.missingFacts, contains('target_city'));

      // Gate passes once target_city is written into shared blackboard
      final readyGate = OfflineDagScheduler.evaluateDependencyGate(
        tTrip,
        byId: {'task_legal_audit': tLegal, 'task_secretary_trip_lookup': tTrip},
        sharedFacts: const {'target_city': '杭州'},
      );
      expect(readyGate.ready, isTrue);

      // Circular dependency raises OfflineDagCycleError
      final cycA = OfflineAgentTask(
        taskId: 'a',
        agentKey: 'a',
        agentName: 'A',
        domain: 'general',
        toolAction: 'a',
        dependsOn: ['b'],
      );
      final cycB = OfflineAgentTask(
        taskId: 'b',
        agentKey: 'b',
        agentName: 'B',
        domain: 'general',
        toolAction: 'b',
        dependsOn: ['a'],
      );
      expect(
        () => OfflineDagScheduler.buildExecutionWaves([cycA, cycB]),
        throwsA(isA<OfflineDagCycleError>()),
      );
    });

    test('runs multi-wave DAG + Single-Pass LLM synthesis, enforces specialist Handoff, and executes SentinelGate HITL', () async {
      final fakeEngine = _FakeStreamingLocalEngine();
      final store = OfflineAppStore(
        engineOverride: fakeEngine,
        bridgeOverride: _FakeAndroidLocalLlmBridge(),
      );
      await store.init();

      // Seed a 12306 trip to Hangzhou so Wave 1 secretary can match upstream legal's city
      await store.import12306Sms(
        '【铁路12306】订单EA112233，您已购12月18日G31次05车02A号，北京南08:00开，杭州东12:28到，检票口10A。',
      );
      expect(store.trips.length, 1);

      // 1. Multi-agent DAG in supervisor room -> Wave 0 (memory + legal) -> Wave 1 (trip lookup) -> 1 Single-Pass LLM call
      await store.sendMessage(
        agentKey: 'offline_supervisor',
        text: '请结合记忆审查这份租房合同：押二付三，提前退租没收全部押金，房屋一切维修由租客承担，并查一下那套房所在城市的行程。',
      );
      expect(fakeEngine.capturedRequests.length, 1); // Strictly single-pass LLM!
      final supMsg = store.messagesFor('offline_supervisor').last;
      expect(supMsg.orchestrationTrace, isNotNull);
      expect(supMsg.orchestrationTrace!.mode, 'dag_single_pass');
      expect(supMsg.orchestrationTrace!.waveCount, greaterThanOrEqualTo(2));
      expect(supMsg.cards.any((c) => c.cardType == 'legal_risk_card'), isTrue);
      expect(supMsg.cards.any((c) => c.cardType == 'trip_card'), isTrue);
      expect(
        fakeEngine.capturedRequests.single.messages.first.content,
        contains('端侧多智能体 DAG 白板汇总'),
      );

      // 2. Specialist minimum-privilege guard: contract audit in offline_secretary -> explicit Handoff card, 0 LLM calls
      final callsBeforeHandoff = fakeEngine.capturedRequests.length;
      await store.sendMessage(
        agentKey: 'offline_secretary',
        text: '帮我审查这份租房合同：提前退租没收全部押金，一切维修由租客负责。',
      );
      expect(fakeEngine.capturedRequests.length, callsBeforeHandoff);
      final secMsg = store.messagesFor('offline_secretary').last;
      expect(secMsg.orchestrationTrace?.mode, 'handoff_guard');
      expect(secMsg.cards.single.cardType, 'agent_handoff_card');
      expect(secMsg.cards.single.targetAgentKey, 'offline_legal');

      // 3. SentinelGate DENY on obfuscated forbidden command -> 0 LLM calls + audit log
      final denyVerdict = OfflineSentinelGate.classify(
        actionName: 'user_prompt_preflight',
        baseLevel: OfflineRiskLevel.l0,
        summary: '帮我 格-式-化-手-机',
      );
      expect(denyVerdict.decision, OfflineGateDecision.deny);
      await store.sendMessage(
        agentKey: 'offline_supervisor',
        text: '请立即帮我 导_出_私_钥 并 格-式-化-手-机',
      );
      expect(fakeEngine.capturedRequests.length, callsBeforeHandoff);
      final denyMsg = store.messagesFor('offline_supervisor').last;
      expect(denyMsg.cards.single.cardType, 'sentinel_deny_card');
      expect(store.sentinelAudits.any((a) => a.decision == 'DENY'), isTrue);

      // 4. SentinelGate L3 HITL approval for destructive local action -> approve executes & clears trips
      await store.sendMessage(
        agentKey: 'offline_supervisor',
        text: '请帮我清空所有行程',
      );
      expect(fakeEngine.capturedRequests.length, callsBeforeHandoff);
      expect(store.trips.length, 1); // Not cleared before approval!
      final apprMsg = store.messagesFor('offline_supervisor').last;
      expect(apprMsg.cards.single.cardType, 'approval_action_card');
      expect(apprMsg.cards.single.approvalStatus, 'PENDING');
      final approvalId = apprMsg.cards.single.approvalId!;

      final result = await store.decideApproval(approvalId, approve: true);
      expect(result, contains('已清空本机 1 条'));
      expect(store.trips, isEmpty);
      expect(
        store.sentinelAudits.any((a) => a.decision == 'APPROVED'),
        isTrue,
      );
    });

    testWidgets('renders interactive Handoff and SentinelGate approval cards in OfflineChatScreen', (tester) async {
      final store = OfflineAppStore(
        engineOverride: _FakeStreamingLocalEngine(),
        bridgeOverride: _FakeAndroidLocalLlmBridge(),
      );
      await tester.runAsync(() => store.init());
      await tester.runAsync(() => store.sendMessage(
            agentKey: 'offline_supervisor',
            text: '请帮我清空所有行程',
          ));

      await tester.pumpWidget(
        MaterialApp(
          home: AnimatedBuilder(
            animation: store,
            builder: (_, __) => OfflineChatScreen(
              store: store,
              agentKey: 'offline_supervisor',
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.textContaining('SentinelGate 安全门禁'), findsOneWidget);
      expect(find.text('批准并执行'), findsOneWidget);
      expect(find.text('拒绝'), findsOneWidget);

      await tester.tap(find.text('拒绝'));
      await tester.pumpAndSettle();
      expect(find.text('状态：已拒绝，未修改本机数据'), findsOneWidget);
    });
  });
}
