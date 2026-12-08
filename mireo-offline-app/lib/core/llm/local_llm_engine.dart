import 'dart:convert';
import 'dart:math';

import '../models/offline_models.dart';

/// Raised when the on-device inference engine rejects a request due to context window overflow
/// (e.g., `bmoe-server` `code == "context_full"` or llama.cpp `n_ctx` exceeded).
class ContextFullException implements Exception {
  ContextFullException(this.message);

  final String message;

  @override
  String toString() => 'ContextFullException: $message';
}

class LocalChatTurn {
  const LocalChatTurn({required this.role, required this.content});

  final String role; // system | user | assistant
  final String content;

  Map<String, String> toJson() => {'role': role, 'content': content};
}

class LocalLlmRequest {
  const LocalLlmRequest({
    required this.model,
    required this.messages,
    this.maxTokens = 512,
    this.temperature = 0.25,
  });

  final String model;
  final List<LocalChatTurn> messages;
  final int maxTokens;
  final double temperature;
}

class LocalLlmChunk {
  const LocalLlmChunk({
    this.deltaText = '',
    this.resetContent = false,
    this.isDone = false,
    this.finishReason,
    this.metrics,
  });

  final String deltaText;
  final bool resetContent;
  final bool isDone;
  final String? finishReason;
  final InferenceMetrics? metrics;
}

class LocalLlmHealth {
  const LocalLlmHealth({
    required this.reachable,
    required this.endpoint,
    required this.airGapLoopback,
    this.latencyMs = 0,
    this.models = const [],
    this.serverState = 'unknown',
    this.error,
  });

  final bool reachable;
  final String endpoint;
  final bool airGapLoopback;
  final int latencyMs;
  final List<String> models;
  final String serverState; // ready | loading | error | unknown
  final String? error;
}

/// Unified pure-offline local LLM interface implemented by:
/// - [TarkhLoopbackEngine] (on-device Tarkh / quanta_core / qwen4-stream / llama-server loopback HTTP+SSE)
/// - Future FFI / JNI in-process runtimes
abstract class LocalLlmEngine {
  String get engineId;
  String get displayName;

  Future<LocalLlmHealth> probeHealth();

  Stream<LocalLlmChunk> streamChat(LocalLlmRequest request);

  void abortActiveRequest();
}

class QuantProfileSpec {
  const QuantProfileSpec({
    required this.id,
    required this.modelId,
    required this.filename,
    required this.displayName,
    required this.totalSizeGiB,
    required this.activeRamGiB,
    required this.flashPleGiB,
    required this.expertsLabel,
    required this.minPhoneRamGb,
    required this.blindPpl,
    required this.top1AccPct,
    required this.summary,
  });

  final String id;
  final String modelId;
  final String filename;
  final String displayName;
  final double totalSizeGiB;
  final double activeRamGiB;
  final double flashPleGiB;
  final String expertsLabel;
  final int minPhoneRamGb;
  final double blindPpl;
  final double top1AccPct;
  final String summary;
}

class Model256EReadiness {
  const Model256EReadiness({
    required this.ramReady,
    required this.storageReady,
    required this.abiReady,
    required this.i8mmReady,
    required this.modelFileDetected,
    required this.dflash2Detected,
    required this.mmprojDetected,
    required this.statusLabel,
    required this.warnings,
    required this.tarkhCliCommand,
    required this.llamaServerCommand,
    this.detected256EFile,
    this.detectedDflash2File,
    this.detectedMmprojFile,
    this.detectedUdIq2MShard1,
    this.detectedUdIq2MShard2,
  });

  final bool ramReady;
  final bool storageReady;
  final bool abiReady;
  final bool i8mmReady;
  final bool modelFileDetected;
  final bool dflash2Detected;
  final bool mmprojDetected;
  final String statusLabel;
  final List<String> warnings;
  final String tarkhCliCommand;
  final String llamaServerCommand;
  final LocalModelFile? detected256EFile;
  final LocalModelFile? detectedDflash2File;
  final LocalModelFile? detectedMmprojFile;
  final LocalModelFile? detectedUdIq2MShard1;
  final LocalModelFile? detectedUdIq2MShard2;

  bool get hardwareReady => ramReady && storageReady && abiReady;
  bool get udIq2MPairReady =>
      detectedUdIq2MShard1 != null && detectedUdIq2MShard2 != null;
}

class HardwareRecommendation {
  const HardwareRecommendation({
    required this.tierLabel,
    required this.canRunQwen4,
    required this.canRun256E,
    required this.recommended,
    required this.warnings,
    required this.cliCommand,
  });

  final String tierLabel;
  final bool canRunQwen4;
  final bool canRun256E;
  final QuantProfileSpec? recommended;
  final List<String> warnings;
  final String cliCommand;
}

/// Verified Qwen4-Android-Stream (BigMoeOnEdge + Hexagon HTP + Adreno Vulkan PLE) catalog.
class Qwen4StreamCatalog {
  static const String repoUrl = 'https://github.com/Jimesarrice/Qwen4-Android-Stream';
  static const String defaultLoopbackUrl = 'http://127.0.0.1:18766/v1';
  static const String modelRepo = 'unsloth/Qwen4-35B-A3B-GGUF';
  static const String shard1Filename = 'Qwen4-35B-A3B-UD-IQ2_M-00001-of-00002.gguf';
  static const String shard2Filename = 'Qwen4-35B-A3B-UD-IQ2_M-00002-of-00002.gguf';
  static const int shard1Bytes = 15092736096;
  static const int shard2Bytes = 11520258240;
  static const String shard1Sha256 =
      '01099c649b59bf60a5560403b198c0b95267fa631393d108e8ad2580b130be38';
  static const String shard2Sha256 =
      '419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4';

  static String buildCliCommand({
    String shard1Path = shard1Filename,
    OfflineAcceleratorMode accelerator = OfflineAcceleratorMode.hybrid,
  }) {
    final flag = switch (accelerator) {
      OfflineAcceleratorMode.cpu => '',
      OfflineAcceleratorMode.npu => ' --npu-wide',
      OfflineAcceleratorMode.hybrid => ' --hybrid',
    };
    return './qwen4-stream serve $shard1Path$flag';
  }
}

/// Pure-Dart exact mirror of `Qwen4-Android-Stream/engine.cpp` dynamic MoE memory planner.
class MobileMemoryBudgetPlanner {
  static const int reserveSystemAndKvMib = 2304;
  static const int rowWindowMib = 64;
  static const int gpuPleReserveMib = 64;
  static const int expertCacheMinMib = 1500;
  static const int expertCacheMaxMib = 5120;
  static const int expertCacheStepMib = 128;

  static MobileMemoryBudgetPlan planLocal({
    required DeviceHardwareProfile hw,
    required OfflineAcceleratorMode accelerator,
    int cacheCapMib = expertCacheMaxMib,
    int denseMib = 2200,
    int routedExpertMib = 0,
    int rowTableMib = 0,
    String weightSource = 'profile_estimate',
    bool shardPairReady = true,
  }) {
    final availMib = hw.effectiveAvailableMemMib;
    final totalMib =
        hw.memTotalMib > 0 ? hw.memTotalMib : (hw.totalRamGb * 1024).round();
    final isHybrid = accelerator == OfflineAcceleratorMode.hybrid;
    final isWide = isHybrid || accelerator == OfflineAcceleratorMode.npu;
    final gpuReserve = isHybrid ? gpuPleReserveMib : 0;

    final spareMib =
        availMib - denseMib - reserveSystemAndKvMib - rowWindowMib - gpuReserve;
    final clampedCap = cacheCapMib.clamp(0, expertCacheMaxMib);
    final rawCache = spareMib < expertCacheMinMib
        ? 0
        : min((spareMib ~/ expertCacheStepMib) * expertCacheStepMib, clampedCap);
    final effectiveCache = rawCache < expertCacheMinMib ? 0 : rawCache;
    final ubatch = isWide ? 64 : 16;
    final twoWaveIo = isWide && effectiveCache > 0;
    final canFitSafely = spareMib >= 0;

    final String strategyLabel;
    if (!canFitSafely) {
      strategyLabel = '可用内存不足（建议释放后台应用或切回纯规则模式）';
    } else if (effectiveCache == 0) {
      strategyLabel = '共享专家槽位模式（0 MiB 专家缓存 · 优先防 LMK OOM）';
    } else if (isHybrid) {
      strategyLabel =
          'Adreno GPU PLE + Hexagon NPU 宽批（$effectiveCache MiB 专家缓存 · ubatch=64 · two-wave）';
    } else if (isWide) {
      strategyLabel =
          'Hexagon NPU 输出投影宽批（$effectiveCache MiB 专家缓存 · ubatch=64 · two-wave）';
    } else {
      strategyLabel =
          'CPU 流式 MoE 专家缓存（$effectiveCache MiB 缓存 · 64 MiB 行窗口 · ubatch=16）';
    }

    return MobileMemoryBudgetPlan(
      memSource: hw.memSource,
      memTotalMib: totalMib,
      memAvailableMib: availMib,
      denseMib: denseMib,
      routedExpertMib: routedExpertMib,
      rowTableMib: rowTableMib,
      reserveMib: reserveSystemAndKvMib,
      rowWindowMib: rowWindowMib,
      gpuReserveMib: gpuReserve,
      spareMib: spareMib,
      expertCacheMib: effectiveCache,
      ubatch: ubatch,
      twoWaveIo: twoWaveIo,
      canFitSafely: canFitSafely,
      usesSharedSlots: effectiveCache == 0,
      acceleratorMode: accelerator.id,
      strategyLabel: strategyLabel,
      weightSource: weightSource,
      shardPairReady: shardPairReady,
    );
  }
}

class BudgetedPromptResult {
  const BudgetedPromptResult({
    required this.messages,
    required this.includedHistoryTurns,
    required this.droppedHistoryTurns,
    required this.wikiTrimmed,
    required this.estimatedUtf8Bytes,
  });

  final List<LocalChatTurn> messages;
  final int includedHistoryTurns;
  final int droppedHistoryTurns;
  final bool wikiTrimmed;
  final int estimatedUtf8Bytes;
}

/// Mobile-safe UTF-8 context window trimmer inspired by `Qwen4-Android-Stream/ChatActivity.java`
/// & `Engine.java` (`context_full` pair dropping).
class MobileContextBudgetTrimmer {
  static const int _turnOverheadBytes = 30;

  static int utf8Bytes(String text) => utf8.encode(text).length;

  /// Builds `[system, ...completedHistoryPairs, currentUser]` within [budgetBytes].
  /// Only completed, error-free turns are carried into the prompt window, newest pairs first.
  static BudgetedPromptResult buildWindow({
    required String baseSystemPrompt,
    required String wikiContext,
    required List<String> toolNotes,
    required List<OfflineChatMessage> priorMessages,
    required String currentUserPrompt,
    required int budgetBytes,
    required String Function(String) sanitizer,
  }) {
    final safeUser = sanitizer(currentUserPrompt);
    final toolBlock = toolNotes.isEmpty
        ? ''
        : '\n\n【本机离线工具前置结果】\n${toolNotes.join('\n')}';

    // Reserve bytes for base system prompt + tool notes + current user message first
    final fixedSystem = '$baseSystemPrompt$toolBlock';
    var remaining =
        budgetBytes - utf8Bytes(fixedSystem) - utf8Bytes(safeUser) - _turnOverheadBytes * 2;

    // Fit local Wiki RAG context inside at most 45% of remaining budget (min 0)
    var effectiveWiki = wikiContext.trim();
    var wikiTrimmed = false;
    if (effectiveWiki.isNotEmpty) {
      final wikiAllowance = max(0, (remaining * 0.45).floor());
      if (wikiAllowance < 120) {
        effectiveWiki = '';
        wikiTrimmed = true;
      } else if (utf8Bytes(effectiveWiki) > wikiAllowance) {
        effectiveWiki = _truncateToUtf8Bytes(effectiveWiki, wikiAllowance);
        wikiTrimmed = true;
      }
      if (effectiveWiki.isNotEmpty) {
        remaining -= utf8Bytes(effectiveWiki) + 4;
      }
    }

    final systemContent = effectiveWiki.isEmpty
        ? fixedSystem
        : '$baseSystemPrompt\n\n$effectiveWiki$toolBlock';

    // Extract completed (user, assistant) pairs from prior messages
    final pairs = <(LocalChatTurn, LocalChatTurn)>[];
    int i = 0;
    while (i + 1 < priorMessages.length) {
      final u = priorMessages[i];
      final a = priorMessages[i + 1];
      if (u.role == 'user' &&
          a.role == 'assistant' &&
          !a.isStreaming &&
          a.error == null &&
          u.content.trim().isNotEmpty &&
          a.content.trim().isNotEmpty) {
        pairs.add((
          LocalChatTurn(role: 'user', content: sanitizer(u.content)),
          LocalChatTurn(role: 'assistant', content: sanitizer(a.content)),
        ));
        i += 2;
      } else {
        i += 1;
      }
    }

    final keptReversed = <(LocalChatTurn, LocalChatTurn)>[];
    var budgetLeft = remaining;
    for (int idx = pairs.length - 1; idx >= 0; idx--) {
      final pair = pairs[idx];
      final cost = _turnOverheadBytes * 2 +
          utf8Bytes(pair.$1.content) +
          utf8Bytes(pair.$2.content);
      if (budgetLeft - cost < 0) break;
      budgetLeft -= cost;
      keptReversed.add(pair);
    }

    final messages = <LocalChatTurn>[
      LocalChatTurn(role: 'system', content: systemContent),
    ];
    for (int idx = keptReversed.length - 1; idx >= 0; idx--) {
      messages.add(keptReversed[idx].$1);
      messages.add(keptReversed[idx].$2);
    }
    messages.add(LocalChatTurn(role: 'user', content: safeUser));

    final totalBytes = messages.fold<int>(
      0,
      (sum, m) => sum + _turnOverheadBytes + utf8Bytes(m.content),
    );
    return BudgetedPromptResult(
      messages: messages,
      includedHistoryTurns: keptReversed.length,
      droppedHistoryTurns: pairs.length - keptReversed.length,
      wikiTrimmed: wikiTrimmed,
      estimatedUtf8Bytes: totalBytes,
    );
  }

  /// Drops the oldest `(user, assistant)` history pair after an engine `context_full` error,
  /// preserving index 0 `system` turn and the final current `user` prompt.
  /// Returns `null` if no history pair remains to drop.
  static List<LocalChatTurn>? dropOldestHistoryPair(List<LocalChatTurn> messages) {
    final startIdx =
        (messages.isNotEmpty && messages.first.role == 'system') ? 1 : 0;
    if (messages.length - startIdx < 3) return null;
    if (messages[startIdx].role != 'user' ||
        messages[startIdx + 1].role != 'assistant') {
      return null;
    }
    return [
      ...messages.sublist(0, startIdx),
      ...messages.sublist(startIdx + 2),
    ];
  }

  static String _truncateToUtf8Bytes(String text, int maxBytes) {
    if (maxBytes <= 0) return '';
    final runes = text.runes.toList();
    final sb = StringBuffer();
    int used = 0;
    for (final r in runes) {
      final ch = String.fromCharCode(r);
      final len = utf8.encode(ch).length;
      if (used + len + 3 > maxBytes) {
        sb.write('…');
        break;
      }
      sb.write(ch);
      used += len;
    }
    return sb.toString();
  }
}

/// Verified Qwen4-35B-A3B-Tarkh-Mobile (Wave 9 v1.1.0) + Qwen4-Android-Stream profiles,
/// anchored on 256E-Q2-PV by default.
class TarkhMobileCatalog {
  static const String hfRepoId = 'RTorney/Qwen4-35B-A3B-Tarkh-Mobile-GGUF';
  static const String primaryModelId = 'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV';
  static const String primaryFilename =
      'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf';
  static const String primaryDownloadUrl =
      'https://huggingface.co/RTorney/Qwen4-35B-A3B-Tarkh-Mobile-GGUF/resolve/main/Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf';
  static const String defaultDflash2Pack = 'qwen4-dflash2-q4.pack';
  static const String defaultVisionMmproj = 'mmproj-Qwen4-35B-A3B-Q8_0.gguf';

  static const QuantProfileSpec primary256EProfile = QuantProfileSpec(
    id: 'qwen4_256e',
    modelId: primaryModelId,
    filename: primaryFilename,
    displayName: '256E-Q2-PV 零剪枝满血旗舰版（Mireo 离线版默认接入）',
    totalSizeGiB: 21.63,
    activeRamGiB: 10.90,
    flashPleGiB: 10.73,
    expertsLabel: '256 / 256 专家（0% 剪枝）',
    minPhoneRamGb: 16,
    blindPpl: 9.71,
    top1AccPct: 73.84,
    summary:
        '保留全部 256 个专家，10.73 GiB Q4_0 PLE 闪存流式读取（0 MB RAM），质量距原版 BF16 仅 +1.4%（PPL 9.71 vs 9.58），16GB+ 安卓旗舰首选。',
  );

  static const QuantProfileSpec qwen4StreamUdIq2MProfile = QuantProfileSpec(
    id: 'qwen4_stream_ud_iq2_m',
    modelId: LocalEngineConfig.defaultUdIq2MModelId,
    filename: Qwen4StreamCatalog.shard1Filename,
    displayName: 'UD-IQ2_M 双分片异构流式版（Qwen4-Android-Stream）',
    totalSizeGiB: 24.79,
    activeRamGiB: 8.29,
    flashPleGiB: 10.73,
    expertsLabel: '256 / 256 专家（按需路由流式 + 最高 5 GiB 缓存）',
    minPhoneRamGb: 16,
    blindPpl: 9.85,
    top1AccPct: 73.20,
    summary:
        'Unsloth 双分片（分片2为 IQ4_NL PLE），支持动态专家缓存（降读 91%）、Hexagon NPU 词表投影卸载与 Adreno Vulkan GPU PLE 混合加速（SM8850 峰值 RSS ~8.3 GiB）。',
  );

  static const List<QuantProfileSpec> profiles = [
    primary256EProfile,
    qwen4StreamUdIq2MProfile,
    QuantProfileSpec(
      id: 'qwen4_128e_q2_pv',
      modelId: 'Qwen4-35B-A3B-Tarkh-Mobile-128E-Q2-PV',
      filename: 'Qwen4-35B-A3B-Tarkh-Mobile-128E-Q2-PV.gguf',
      displayName: '128E-Q2-PV 均衡备选版',
      totalSizeGiB: 11.92,
      activeRamGiB: 6.54,
      flashPleGiB: 5.36,
      expertsLabel: '128 / 256 专家',
      minPhoneRamGb: 12,
      blindPpl: 10.91,
      top1AccPct: 69.95,
      summary: '12GB 手机降级备选：活跃内存 6.54 GiB，砍半专家换取更低内存占用。',
    ),
    QuantProfileSpec(
      id: 'qwen4_128e_turbo',
      modelId: 'Qwen4-35B-A3B-Tarkh-Mobile-128E-Turbo-Q4Core-Q2-PV',
      filename: 'Qwen4-35B-A3B-Tarkh-Mobile-128E-Turbo-Q4Core-Q2-PV.gguf',
      displayName: '128E Turbo 轻量备选版',
      totalSizeGiB: 11.16,
      activeRamGiB: 5.80,
      flashPleGiB: 5.36,
      expertsLabel: '128 / 256 专家',
      minPhoneRamGb: 12,
      blindPpl: 11.25,
      top1AccPct: 68.78,
      summary: '12GB 内存吃紧时的备选，内存占用 5.80 GiB。',
    ),
  ];

  static String build256ETarkhCommand({
    String modelPath = primaryFilename,
    String dflash2Path = defaultDflash2Pack,
    int port = 18099,
    int threads = 6,
  }) {
    final base = './quanta_core --host 127.0.0.1 --port $port '
        '--model $modelPath '
        '--kv-k8v4 --no-prefault --no-pack-dense --threads $threads';
    if (dflash2Path.trim().isEmpty) return base;
    return '$base --dflash2 $dflash2Path '
        '--draft-tap block-input --spec-k 4 --draft-conf 0.45 '
        '--df2-vocab 32768 --lookup-max-t 24 --hot-head-tau 2.5';
  }

  static String build256ELlamaServerCommand({
    String modelPath = primaryFilename,
    String mmprojPath = defaultVisionMmproj,
    int port = 18099,
  }) {
    final mmArg = mmprojPath.trim().isEmpty ? '' : ' --mmproj $mmprojPath';
    return 'llama-server -m $modelPath$mmArg '
        '-ngl 999 -fa 1 -c 32768 --host 127.0.0.1 --port $port';
  }

  static Model256EReadiness assess256EReadiness(
    DeviceHardwareProfile hw,
    List<LocalModelFile> scanned, {
    int port = 18099,
    int threads = 6,
  }) {
    final isArm64 = hw.platform != 'android' ||
        hw.abi.toLowerCase().contains('arm64') ||
        hw.abi.toLowerCase().contains('aarch64');
    final ramReady = hw.totalRamGb >= 15.0;

    LocalModelFile? detected256E;
    LocalModelFile? detectedDflash2;
    LocalModelFile? detectedMmproj;
    LocalModelFile? detectedUdShard1;
    LocalModelFile? detectedUdShard2;

    for (final f in scanned) {
      if (detected256E == null && f.isTarget256E && f.ggufMagicValid) {
        detected256E = f;
      } else if (detectedDflash2 == null && f.role == 'dflash2_pack') {
        detectedDflash2 = f;
      } else if (detectedMmproj == null && f.role == 'vision_mmproj') {
        detectedMmproj = f;
      } else if (detectedUdShard1 == null &&
          f.isUdIq2M &&
          f.role == 'base_model' &&
          f.ggufMagicValid) {
        detectedUdShard1 = f;
      } else if (detectedUdShard2 == null &&
          f.isUdIq2M &&
          f.role == 'ple_shard' &&
          f.ggufMagicValid) {
        detectedUdShard2 = f;
      }
    }

    // If the 21.63 GiB 256E file is already on disk, storage requirement is satisfied.
    final storageReady = detected256E != null || hw.availableStorageGb >= 23.0;
    final warnings = <String>[];

    if (!isArm64) {
      warnings.add('当前设备 ABI 为 ${hw.abi}（非 ARM64），无法运行原生 Tarkh / Qwen4-Stream 引擎。');
    }
    if (!ramReady) {
      warnings.add(
        '256E-Q2-PV 活跃内存需约 10.90 GiB，当前设备总内存 ${hw.totalRamGb.toStringAsFixed(1)} GB，'
        '建议使用 16GB+ 旗舰安卓机，否则容易触发 Android LMK 杀后台。',
      );
    }
    if (!storageReady) {
      warnings.add(
        '256E-Q2-PV 文件体积约 21.63 GiB（23.2 GB），当前剩余存储 ${hw.availableStorageGb.toStringAsFixed(1)} GB，请至少预留 24 GB 空间。',
      );
    }
    if (hw.platform == 'android' && !hw.hasI8mm) {
      warnings.add('未检测到 ARMv8.6 i8mm 指令集，256E-Q2-PV 推理速度会低于骁龙 8 Gen 3 / 8 Elite 旗舰。');
    }

    String statusLabel;
    if (ramReady && storageReady && isArm64 && detected256E != null) {
      statusLabel = '256E-Q2-PV 硬件与权重全部就绪';
    } else if (ramReady && storageReady && isArm64) {
      statusLabel = '硬件已满足 256E-Q2-PV，待导入权重文件';
    } else if (detected256E != null) {
      statusLabel = '已检测到 256E-Q2-PV 权重，但硬件低于推荐配置';
    } else {
      statusLabel = '硬件低于 256E-Q2-PV 推荐门槛（16GB RAM / 24GB 存储）';
    }

    return Model256EReadiness(
      ramReady: ramReady,
      storageReady: storageReady,
      abiReady: isArm64,
      i8mmReady: hw.platform != 'android' || hw.hasI8mm,
      modelFileDetected: detected256E != null,
      dflash2Detected: detectedDflash2 != null,
      mmprojDetected: detectedMmproj != null,
      statusLabel: statusLabel,
      warnings: warnings,
      tarkhCliCommand: build256ETarkhCommand(
        modelPath: detected256E?.path ?? primaryFilename,
        dflash2Path: detectedDflash2?.path ?? defaultDflash2Pack,
        port: port,
        threads: threads,
      ),
      llamaServerCommand: build256ELlamaServerCommand(
        modelPath: detected256E?.path ?? primaryFilename,
        mmprojPath: detectedMmproj?.path ?? defaultVisionMmproj,
        port: port,
      ),
      detected256EFile: detected256E,
      detectedDflash2File: detectedDflash2,
      detectedMmprojFile: detectedMmproj,
      detectedUdIq2MShard1: detectedUdShard1,
      detectedUdIq2MShard2: detectedUdShard2,
    );
  }

  static HardwareRecommendation recommend(DeviceHardwareProfile hw) {
    final readiness = assess256EReadiness(hw, const []);
    if (readiness.ramReady && readiness.storageReady && readiness.abiReady) {
      return HardwareRecommendation(
        tierLabel: '16GB+ 旗舰档（完美适配 256E-Q2-PV 零剪枝满血版）',
        canRunQwen4: true,
        canRun256E: true,
        recommended: primary256EProfile,
        warnings: readiness.warnings,
        cliCommand: readiness.tarkhCliCommand,
      );
    }

    if (hw.totalRamGb >= 11.0 && readiness.abiReady) {
      return HardwareRecommendation(
        tierLabel: '12GB 手机（默认目标 256E-Q2-PV 内存吃紧，可选 128E 备选）',
        canRunQwen4: true,
        canRun256E: false,
        recommended: primary256EProfile,
        warnings: readiness.warnings,
        cliCommand: readiness.tarkhCliCommand,
      );
    }

    return HardwareRecommendation(
      tierLabel: '内存不足（低于 256E-Q2-PV 要求，可先用纯本地规则模式）',
      canRunQwen4: false,
      canRun256E: false,
      recommended: primary256EProfile,
      warnings: readiness.warnings,
      cliCommand: readiness.tarkhCliCommand,
    );
  }
}
