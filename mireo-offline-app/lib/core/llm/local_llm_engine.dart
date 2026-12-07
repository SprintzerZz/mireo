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

class HardwareRecommendation {
  const HardwareRecommendation({
    required this.tierLabel,
    required this.canRunQwen4,
    required this.recommended,
    required this.warnings,
    required this.cliCommand,
  });

  final String tierLabel;
  final bool canRunQwen4;
  final QuantProfileSpec? recommended;
  final List<String> warnings;
  final String cliCommand;
}

/// Verified Qwen4-35B-A3B-Tarkh-Mobile (Wave 9 v1.1.0) profiles & hardware recommender.
class TarkhMobileCatalog {
  static const String defaultDflash2Pack = 'qwen4-dflash2-q4.pack';

  static const List<QuantProfileSpec> profiles = [
    QuantProfileSpec(
      id: 'qwen4_256e',
      filename: 'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf',
      displayName: '256E 零剪枝旗舰版',
      totalSizeGiB: 21.63,
      activeRamGiB: 10.90,
      flashPleGiB: 10.73,
      expertsLabel: '256 / 256 专家',
      minPhoneRamGb: 16,
      blindPpl: 9.71,
      top1AccPct: 73.84,
      summary: '16GB 旗舰机首选，质量最接近原版 BF16 (PPL 9.58)。',
    ),
    QuantProfileSpec(
      id: 'qwen4_128e_turbo',
      filename: 'Qwen4-35B-A3B-Tarkh-Mobile-128E-Turbo-Q4Core-Q2-PV.gguf',
      displayName: '128E Turbo 均衡版',
      totalSizeGiB: 11.16,
      activeRamGiB: 5.80,
      flashPleGiB: 5.36,
      expertsLabel: '128 / 256 专家',
      minPhoneRamGb: 12,
      blindPpl: 11.25,
      top1AccPct: 68.78,
      summary: '12GB 骁龙 8 Gen 2/3 推荐，比 96E 明显更聪明，内存占用 5.8 GiB。',
    ),
    QuantProfileSpec(
      id: 'qwen4_96e_turbo',
      filename: 'Qwen4-35B-A3B-Tarkh-Mobile-96E-Turbo-Q4Core-Q2-PV.gguf',
      displayName: '96E Turbo 极速零 Swap 版',
      totalSizeGiB: 10.10,
      activeRamGiB: 4.74,
      flashPleGiB: 5.36,
      expertsLabel: '96 / 256 专家',
      minPhoneRamGb: 12,
      blindPpl: 12.78,
      top1AccPct: 65.65,
      summary: '内存最省（4.74 GiB），配 DFlash2 212 MiB 包实测 ~20-28 tok/s。',
    ),
  ];

  static HardwareRecommendation recommend(DeviceHardwareProfile hw) {
    final warnings = <String>[];
    final isArm64 = hw.abi.toLowerCase().contains('arm64') ||
        hw.abi.toLowerCase().contains('aarch64');
    if (hw.platform == 'android' && !isArm64) {
      warnings.add('当前设备 ABI 为 ${hw.abi}（非 ARM64），无法运行 Tarkh ARM64 引擎。');
    }
    if (hw.platform == 'android' && !hw.hasI8mm) {
      warnings.add('未检测到 ARMv8.6 i8mm 指令集，生成速度会低于骁龙 8 Gen 2/3 旗舰机型。');
    }

    QuantProfileSpec? rec;
    String tierLabel;
    bool canRun = false;

    if (hw.totalRamGb >= 15.0) {
      tierLabel = '16GB+ 旗舰档（推荐全量或 128E）';
      canRun = true;
      rec = hw.availableStorageGb >= 24.0 ? profiles[0] : profiles[1];
      if (hw.availableStorageGb < 24.0) {
        warnings.add('手机剩余存储不足 24 GB，已自动推荐 128E Turbo（约 11.2 GiB）。');
      }
    } else if (hw.totalRamGb >= 11.0) {
      tierLabel = '12GB 主力档（推荐 128E/96E Turbo）';
      canRun = true;
      rec = hw.hasI8mm ? profiles[1] : profiles[2];
      if (hw.availableStorageGb < 13.0) {
        warnings.add('剩余存储低于 13 GB，导入模型前请先释放空间。');
      }
    } else if (hw.totalRamGb >= 8.0) {
      tierLabel = '8GB 紧凑档（易 OOM，建议小模型或规则模式）';
      canRun = false;
      rec = profiles[2];
      warnings.add('8GB 手机运行 Qwen4-35B 易触发安卓杀后台，建议改用 1.5B~4B 小模型或直接用纯规则离线模式。');
    } else {
      tierLabel = '内存不足（仅推荐纯本地规则模式）';
      canRun = false;
      rec = null;
      warnings.add('设备内存不足 8GB，不建议本机加载 35B 级模型。');
    }

    final cli = rec == null
        ? ''
        : './quanta_core --host 127.0.0.1 --port 18099 '
            '--model ${rec.filename} '
            '--dflash2 $defaultDflash2Pack '
            '--draft-tap block-input --spec-k 4 --draft-conf 0.45 '
            '--kv-k8v4 --no-prefault --no-pack-dense --threads 6';

    return HardwareRecommendation(
      tierLabel: tierLabel,
      canRunQwen4: canRun,
      recommended: rec,
      warnings: warnings,
      cliCommand: cli,
    );
  }
}
