import '../models/offline_models.dart';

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
    this.maxTokens = 1024,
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
    this.isDone = false,
    this.finishReason,
    this.metrics,
  });

  final String deltaText;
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
    this.error,
  });

  final bool reachable;
  final String endpoint;
  final bool airGapLoopback;
  final int latencyMs;
  final List<String> models;
  final String? error;
}

/// Unified pure-offline local LLM interface implemented by:
/// - [TarkhLoopbackEngine] (on-device Tarkh / quanta_core / llama-server loopback HTTP+SSE)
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

  bool get hardwareReady => ramReady && storageReady && abiReady;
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

/// Verified Qwen4-35B-A3B-Tarkh-Mobile (Wave 9 v1.1.0) profiles, anchored on 256E-Q2-PV.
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

  static const List<QuantProfileSpec> profiles = [
    primary256EProfile,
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

    for (final f in scanned) {
      if (detected256E == null && f.isTarget256E && f.ggufMagicValid) {
        detected256E = f;
      } else if (detectedDflash2 == null && f.role == 'dflash2_pack') {
        detectedDflash2 = f;
      } else if (detectedMmproj == null && f.role == 'vision_mmproj') {
        detectedMmproj = f;
      }
    }

    // If the 21.63 GiB 256E file is already on disk, storage requirement is satisfied.
    final storageReady = detected256E != null || hw.availableStorageGb >= 23.0;
    final warnings = <String>[];

    if (!isArm64) {
      warnings.add('当前设备 ABI 为 ${hw.abi}（非 ARM64），无法运行原生 Tarkh 引擎。');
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
