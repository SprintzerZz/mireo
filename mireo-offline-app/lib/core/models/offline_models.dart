import 'dart:convert';

enum OfflineEngineMode {
  tarkhLoopbackHttp,
  androidNativeRuntime,
  offlineRuleOnly,
}

extension OfflineEngineModeX on OfflineEngineMode {
  String get id {
    switch (this) {
      case OfflineEngineMode.tarkhLoopbackHttp:
        return 'tarkh_loopback_http';
      case OfflineEngineMode.androidNativeRuntime:
        return 'android_native_runtime';
      case OfflineEngineMode.offlineRuleOnly:
        return 'offline_rule_only';
    }
  }

  String get label {
    switch (this) {
      case OfflineEngineMode.tarkhLoopbackHttp:
        return 'Tarkh / 本机回环 HTTP';
      case OfflineEngineMode.androidNativeRuntime:
        return 'Android 原生托管引擎';
      case OfflineEngineMode.offlineRuleOnly:
        return '纯本地规则模式（零模型）';
    }
  }

  static OfflineEngineMode fromId(String? raw) {
    switch (raw) {
      case 'android_native_runtime':
        return OfflineEngineMode.androidNativeRuntime;
      case 'offline_rule_only':
        return OfflineEngineMode.offlineRuleOnly;
      default:
        return OfflineEngineMode.tarkhLoopbackHttp;
    }
  }
}

enum OfflineBackendPreset {
  tarkh256E,
  qwen4StreamUdIq2M,
}

extension OfflineBackendPresetX on OfflineBackendPreset {
  String get id {
    switch (this) {
      case OfflineBackendPreset.tarkh256E:
        return 'tarkh_256e';
      case OfflineBackendPreset.qwen4StreamUdIq2M:
        return 'qwen4_stream_ud_iq2_m';
    }
  }

  String get label {
    switch (this) {
      case OfflineBackendPreset.tarkh256E:
        return 'Tarkh 256E-Q2-PV（默认）';
      case OfflineBackendPreset.qwen4StreamUdIq2M:
        return 'Qwen4-Stream UD-IQ2_M（异构流式）';
    }
  }

  String get engineFamily {
    switch (this) {
      case OfflineBackendPreset.tarkh256E:
        return 'tarkh';
      case OfflineBackendPreset.qwen4StreamUdIq2M:
        return 'qwen4_stream';
    }
  }

  static OfflineBackendPreset fromId(String? raw) {
    switch (raw) {
      case 'qwen4_stream_ud_iq2_m':
        return OfflineBackendPreset.qwen4StreamUdIq2M;
      default:
        return OfflineBackendPreset.tarkh256E;
    }
  }
}

enum OfflineAcceleratorMode {
  cpu,
  npu,
  hybrid,
}

extension OfflineAcceleratorModeX on OfflineAcceleratorMode {
  String get id {
    switch (this) {
      case OfflineAcceleratorMode.cpu:
        return 'cpu';
      case OfflineAcceleratorMode.npu:
        return 'npu';
      case OfflineAcceleratorMode.hybrid:
        return 'hybrid';
    }
  }

  String get label {
    switch (this) {
      case OfflineAcceleratorMode.cpu:
        return 'CPU 流式';
      case OfflineAcceleratorMode.npu:
        return 'Hexagon NPU 投影';
      case OfflineAcceleratorMode.hybrid:
        return 'Adreno GPU + NPU 混合';
    }
  }

  String get shortLabel {
    switch (this) {
      case OfflineAcceleratorMode.cpu:
        return 'CPU';
      case OfflineAcceleratorMode.npu:
        return 'NPU';
      case OfflineAcceleratorMode.hybrid:
        return 'GPU + NPU';
    }
  }

  static OfflineAcceleratorMode fromId(String? raw) {
    switch (raw) {
      case 'npu':
        return OfflineAcceleratorMode.npu;
      case 'hybrid':
        return OfflineAcceleratorMode.hybrid;
      default:
        return OfflineAcceleratorMode.cpu;
    }
  }
}

class LocalEngineConfig {
  static const String default256EModelId =
      'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV';
  static const String default256EModelPath =
      '/storage/emulated/0/Tarkh/models/Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf';
  static const String defaultDflash2Path =
      '/storage/emulated/0/Tarkh/models/qwen4-dflash2-q4.pack';
  static const String defaultUdIq2MModelId = 'Qwen4-35B-A3B-UD-IQ2_M';
  static const String defaultUdIq2MShard1Filename =
      'Qwen4-35B-A3B-UD-IQ2_M-00001-of-00002.gguf';
  static const String defaultUdIq2MShard2Filename =
      'Qwen4-35B-A3B-UD-IQ2_M-00002-of-00002.gguf';

  const LocalEngineConfig({
    this.mode = OfflineEngineMode.tarkhLoopbackHttp,
    this.backendPreset = OfflineBackendPreset.tarkh256E,
    this.acceleratorMode = OfflineAcceleratorMode.cpu,
    this.loopbackBaseUrl = 'http://127.0.0.1:18099/v1',
    this.apiKey = '',
    this.modelId = default256EModelId,
    this.localModelPath = default256EModelPath,
    this.dflash2PackPath = '',
    this.mmprojPath = '',
    this.threads = 6,
    this.maxTokens = 512,
    this.temperature = 0.25,
    this.contextBudgetBytes = 6400,
    this.prefillTimeoutSeconds = 240,
    this.expertCacheCapMib = 5120,
    this.strictLoopbackOnly = true,
    this.maskPiiBeforePrompt = false,
    this.autoFallbackToRules = true,
    this.autoFallbackNpuToCpu = true,
    this.releaseOnBackground = true,
    this.keepScreenOnDuringInference = true,
    this.useEphemeralPort = true,
  });

  final OfflineEngineMode mode;
  final OfflineBackendPreset backendPreset;
  final OfflineAcceleratorMode acceleratorMode;
  final String loopbackBaseUrl;
  final String apiKey;
  final String modelId;
  final String localModelPath;
  final String dflash2PackPath;
  final String mmprojPath;
  final int threads;
  final int maxTokens;
  final double temperature;
  final int contextBudgetBytes;
  final int prefillTimeoutSeconds;
  final int expertCacheCapMib;
  final bool strictLoopbackOnly;
  final bool maskPiiBeforePrompt;
  final bool autoFallbackToRules;
  final bool autoFallbackNpuToCpu;
  final bool releaseOnBackground;
  final bool keepScreenOnDuringInference;
  final bool useEphemeralPort;

  String get effectiveApiKey =>
      apiKey.trim().isNotEmpty ? apiKey.trim() : 'tarkh-local';

  bool get isUsing256E =>
      modelId.toLowerCase().contains('256e-q2-pv') ||
      localModelPath.toLowerCase().contains('256e-q2-pv');

  bool get isUsingQwen4Stream =>
      backendPreset == OfflineBackendPreset.qwen4StreamUdIq2M ||
      modelId.toLowerCase().contains('ud-iq2_m') ||
      localModelPath.toLowerCase().endsWith('-00001-of-00002.gguf');

  int get effectiveContextBudgetBytes =>
      isUsingQwen4Stream ? contextBudgetBytes.clamp(1200, 4800) : contextBudgetBytes.clamp(1600, 32768);

  int get effectiveMaxTokens =>
      isUsingQwen4Stream ? maxTokens.clamp(64, 512) : maxTokens.clamp(64, 2048);

  LocalEngineConfig copyWith({
    OfflineEngineMode? mode,
    OfflineBackendPreset? backendPreset,
    OfflineAcceleratorMode? acceleratorMode,
    String? loopbackBaseUrl,
    String? apiKey,
    String? modelId,
    String? localModelPath,
    String? dflash2PackPath,
    String? mmprojPath,
    int? threads,
    int? maxTokens,
    double? temperature,
    int? contextBudgetBytes,
    int? prefillTimeoutSeconds,
    int? expertCacheCapMib,
    bool? strictLoopbackOnly,
    bool? maskPiiBeforePrompt,
    bool? autoFallbackToRules,
    bool? autoFallbackNpuToCpu,
    bool? releaseOnBackground,
    bool? keepScreenOnDuringInference,
    bool? useEphemeralPort,
  }) {
    return LocalEngineConfig(
      mode: mode ?? this.mode,
      backendPreset: backendPreset ?? this.backendPreset,
      acceleratorMode: acceleratorMode ?? this.acceleratorMode,
      loopbackBaseUrl: loopbackBaseUrl ?? this.loopbackBaseUrl,
      apiKey: apiKey ?? this.apiKey,
      modelId: modelId ?? this.modelId,
      localModelPath: localModelPath ?? this.localModelPath,
      dflash2PackPath: dflash2PackPath ?? this.dflash2PackPath,
      mmprojPath: mmprojPath ?? this.mmprojPath,
      threads: threads ?? this.threads,
      maxTokens: maxTokens ?? this.maxTokens,
      temperature: temperature ?? this.temperature,
      contextBudgetBytes: contextBudgetBytes ?? this.contextBudgetBytes,
      prefillTimeoutSeconds:
          prefillTimeoutSeconds ?? this.prefillTimeoutSeconds,
      expertCacheCapMib: expertCacheCapMib ?? this.expertCacheCapMib,
      strictLoopbackOnly: strictLoopbackOnly ?? this.strictLoopbackOnly,
      maskPiiBeforePrompt: maskPiiBeforePrompt ?? this.maskPiiBeforePrompt,
      autoFallbackToRules: autoFallbackToRules ?? this.autoFallbackToRules,
      autoFallbackNpuToCpu: autoFallbackNpuToCpu ?? this.autoFallbackNpuToCpu,
      releaseOnBackground: releaseOnBackground ?? this.releaseOnBackground,
      keepScreenOnDuringInference:
          keepScreenOnDuringInference ?? this.keepScreenOnDuringInference,
      useEphemeralPort: useEphemeralPort ?? this.useEphemeralPort,
    );
  }

  Map<String, dynamic> toJson() => {
        'mode': mode.id,
        'backend_preset': backendPreset.id,
        'accelerator_mode': acceleratorMode.id,
        'loopback_base_url': loopbackBaseUrl,
        'api_key': apiKey,
        'model_id': modelId,
        'local_model_path': localModelPath,
        'dflash2_pack_path': dflash2PackPath,
        'mmproj_path': mmprojPath,
        'threads': threads,
        'max_tokens': maxTokens,
        'temperature': temperature,
        'context_budget_bytes': contextBudgetBytes,
        'prefill_timeout_seconds': prefillTimeoutSeconds,
        'expert_cache_cap_mib': expertCacheCapMib,
        'strict_loopback_only': strictLoopbackOnly,
        'mask_pii_before_prompt': maskPiiBeforePrompt,
        'auto_fallback_to_rules': autoFallbackToRules,
        'auto_fallback_npu_to_cpu': autoFallbackNpuToCpu,
        'release_on_background': releaseOnBackground,
        'keep_screen_on_during_inference': keepScreenOnDuringInference,
        'use_ephemeral_port': useEphemeralPort,
      };

  factory LocalEngineConfig.fromJson(Map<String, dynamic> json) {
    return LocalEngineConfig(
      mode: OfflineEngineModeX.fromId(json['mode']?.toString()),
      backendPreset:
          OfflineBackendPresetX.fromId(json['backend_preset']?.toString()),
      acceleratorMode:
          OfflineAcceleratorModeX.fromId(json['accelerator_mode']?.toString()),
      loopbackBaseUrl:
          json['loopback_base_url']?.toString() ?? 'http://127.0.0.1:18099/v1',
      apiKey: json['api_key']?.toString() ?? '',
      modelId: json['model_id']?.toString() ?? default256EModelId,
      localModelPath:
          json['local_model_path']?.toString() ?? default256EModelPath,
      dflash2PackPath: json['dflash2_pack_path']?.toString() ?? '',
      mmprojPath: json['mmproj_path']?.toString() ?? '',
      threads: (json['threads'] as num?)?.toInt() ?? 6,
      maxTokens: (json['max_tokens'] as num?)?.toInt() ?? 512,
      temperature: (json['temperature'] as num?)?.toDouble() ?? 0.25,
      contextBudgetBytes:
          (json['context_budget_bytes'] as num?)?.toInt() ?? 6400,
      prefillTimeoutSeconds:
          (json['prefill_timeout_seconds'] as num?)?.toInt() ?? 240,
      expertCacheCapMib:
          (json['expert_cache_cap_mib'] as num?)?.toInt() ?? 5120,
      strictLoopbackOnly: json['strict_loopback_only'] != false,
      maskPiiBeforePrompt: json['mask_pii_before_prompt'] == true,
      autoFallbackToRules: json['auto_fallback_to_rules'] != false,
      autoFallbackNpuToCpu: json['auto_fallback_npu_to_cpu'] != false,
      releaseOnBackground: json['release_on_background'] != false,
      keepScreenOnDuringInference:
          json['keep_screen_on_during_inference'] != false,
      useEphemeralPort: json['use_ephemeral_port'] != false,
    );
  }
}

class DeviceHardwareProfile {
  const DeviceHardwareProfile({
    required this.platform,
    required this.manufacturer,
    required this.deviceModel,
    required this.sdkInt,
    required this.abi,
    required this.cpuCores,
    required this.hasI8mm,
    required this.hasDotProd,
    required this.hasFp16,
    required this.totalRamGb,
    required this.availableRamGb,
    required this.lowMemory,
    required this.availableStorageGb,
    required this.totalStorageGb,
    required this.runtimeBinaryInstalled,
    this.runtimeBinaryPath,
    this.memTotalMib = 0,
    this.memAvailableMib = 0,
    this.swapFreeMib = 0,
    this.memSource = 'ActivityManager',
    this.socManufacturer = '',
    this.socModel = '',
    this.hasVulkan = false,
    this.hasHexagonCdsprpc = false,
    this.adrenoGpuModel = '',
    this.tarkhBinaryInstalled = false,
    this.qwen4StreamCpuInstalled = false,
    this.qwen4StreamNpuInstalled = false,
    this.dspAssetsCount = 0,
    this.internalModelsDir = '',
    this.externalModelsDir = '',
    this.tarkhSharedDir = '/storage/emulated/0/Tarkh/models',
  });

  final String platform;
  final String manufacturer;
  final String deviceModel;
  final int sdkInt;
  final String abi;
  final int cpuCores;
  final bool hasI8mm;
  final bool hasDotProd;
  final bool hasFp16;
  final double totalRamGb;
  final double availableRamGb;
  final bool lowMemory;
  final double availableStorageGb;
  final double totalStorageGb;
  final bool runtimeBinaryInstalled;
  final String? runtimeBinaryPath;
  final int memTotalMib;
  final int memAvailableMib;
  final int swapFreeMib;
  final String memSource;
  final String socManufacturer;
  final String socModel;
  final bool hasVulkan;
  final bool hasHexagonCdsprpc;
  final String adrenoGpuModel;
  final bool tarkhBinaryInstalled;
  final bool qwen4StreamCpuInstalled;
  final bool qwen4StreamNpuInstalled;
  final int dspAssetsCount;
  final String internalModelsDir;
  final String externalModelsDir;
  final String tarkhSharedDir;

  int get effectiveAvailableMemMib =>
      memAvailableMib > 0 ? memAvailableMib : (availableRamGb * 1024).round();

  String get displayDeviceName {
    final m = manufacturer.trim();
    final d = deviceModel.trim();
    if (m.isEmpty && d.isEmpty) return '当前设备 ($platform)';
    if (d.toLowerCase().startsWith(m.toLowerCase())) return d;
    return '$m $d'.trim();
  }

  factory DeviceHardwareProfile.fromMap(Map<String, dynamic> map) {
    final dirs = map['models_dirs'] is Map
        ? Map<String, dynamic>.from(map['models_dirs'] as Map)
        : const <String, dynamic>{};
    return DeviceHardwareProfile(
      platform: map['platform']?.toString() ?? 'unknown',
      manufacturer: map['manufacturer']?.toString() ?? '',
      deviceModel: map['device_model']?.toString() ?? '',
      sdkInt: (map['sdk_int'] as num?)?.toInt() ?? 0,
      abi: map['abi']?.toString() ?? 'unknown',
      cpuCores: (map['cpu_cores'] as num?)?.toInt() ?? 0,
      hasI8mm: map['has_i8mm'] == true,
      hasDotProd: map['has_dotprod'] == true,
      hasFp16: map['has_fp16'] == true,
      totalRamGb: (map['total_ram_gb'] as num?)?.toDouble() ?? 0,
      availableRamGb: (map['available_ram_gb'] as num?)?.toDouble() ?? 0,
      lowMemory: map['low_memory'] == true,
      availableStorageGb: (map['available_storage_gb'] as num?)?.toDouble() ?? 0,
      totalStorageGb: (map['total_storage_gb'] as num?)?.toDouble() ?? 0,
      runtimeBinaryInstalled: map['runtime_binary_installed'] == true,
      runtimeBinaryPath: map['runtime_binary_path']?.toString(),
      memTotalMib: (map['mem_total_mib'] as num?)?.toInt() ?? 0,
      memAvailableMib: (map['mem_available_mib'] as num?)?.toInt() ?? 0,
      swapFreeMib: (map['swap_free_mib'] as num?)?.toInt() ?? 0,
      memSource: map['mem_source']?.toString() ?? 'ActivityManager',
      socManufacturer: map['soc_manufacturer']?.toString() ?? '',
      socModel: map['soc_model']?.toString() ?? '',
      hasVulkan: map['has_vulkan'] == true,
      hasHexagonCdsprpc: map['has_hexagon_cdsprpc'] == true,
      adrenoGpuModel: map['adreno_gpu_model']?.toString() ?? '',
      tarkhBinaryInstalled: map['tarkh_binary_installed'] == true,
      qwen4StreamCpuInstalled: map['qwen4_stream_cpu_installed'] == true,
      qwen4StreamNpuInstalled: map['qwen4_stream_npu_installed'] == true,
      dspAssetsCount: (map['dsp_assets_count'] as num?)?.toInt() ?? 0,
      internalModelsDir: dirs['internal_models_dir']?.toString() ?? '',
      externalModelsDir: dirs['external_app_models_dir']?.toString() ?? '',
      tarkhSharedDir:
          dirs['tarkh_shared_dir']?.toString() ?? '/storage/emulated/0/Tarkh/models',
    );
  }

  factory DeviceHardwareProfile.fallbackNonAndroid() {
    return const DeviceHardwareProfile(
      platform: 'non-android',
      manufacturer: 'Host',
      deviceModel: 'Desktop / Test Runner',
      sdkInt: 0,
      abi: 'host',
      cpuCores: 8,
      hasI8mm: false,
      hasDotProd: false,
      hasFp16: false,
      totalRamGb: 16.0,
      availableRamGb: 8.0,
      memTotalMib: 16384,
      memAvailableMib: 8192,
      lowMemory: false,
      availableStorageGb: 64.0,
      totalStorageGb: 256.0,
      runtimeBinaryInstalled: false,
    );
  }
}

class MobileMemoryBudgetPlan {
  const MobileMemoryBudgetPlan({
    required this.memSource,
    required this.memTotalMib,
    required this.memAvailableMib,
    required this.denseMib,
    required this.routedExpertMib,
    required this.rowTableMib,
    required this.reserveMib,
    required this.rowWindowMib,
    required this.gpuReserveMib,
    required this.spareMib,
    required this.expertCacheMib,
    required this.ubatch,
    required this.twoWaveIo,
    required this.canFitSafely,
    required this.usesSharedSlots,
    required this.acceleratorMode,
    required this.strategyLabel,
    this.weightSource = 'profile_estimate',
    this.shardPairReady = true,
  });

  final String memSource;
  final int memTotalMib;
  final int memAvailableMib;
  final int denseMib;
  final int routedExpertMib;
  final int rowTableMib;
  final int reserveMib;
  final int rowWindowMib;
  final int gpuReserveMib;
  final int spareMib;
  final int expertCacheMib;
  final int ubatch;
  final bool twoWaveIo;
  final bool canFitSafely;
  final bool usesSharedSlots;
  final String acceleratorMode;
  final String strategyLabel;
  final String weightSource;
  final bool shardPairReady;

  factory MobileMemoryBudgetPlan.fromMap(Map<String, dynamic> map) {
    return MobileMemoryBudgetPlan(
      memSource: map['mem_source']?.toString() ?? '/proc/meminfo',
      memTotalMib: (map['mem_total_mib'] as num?)?.toInt() ?? 0,
      memAvailableMib: (map['mem_available_mib'] as num?)?.toInt() ?? 0,
      denseMib: (map['dense_mib'] as num?)?.toInt() ?? 0,
      routedExpertMib: (map['routed_expert_mib'] as num?)?.toInt() ?? 0,
      rowTableMib: (map['row_table_mib'] as num?)?.toInt() ?? 0,
      reserveMib: (map['reserve_mib'] as num?)?.toInt() ?? 2304,
      rowWindowMib: (map['row_window_mib'] as num?)?.toInt() ?? 64,
      gpuReserveMib: (map['gpu_reserve_mib'] as num?)?.toInt() ?? 0,
      spareMib: (map['spare_mib'] as num?)?.toInt() ?? 0,
      expertCacheMib: (map['expert_cache_mib'] as num?)?.toInt() ?? 0,
      ubatch: (map['ubatch'] as num?)?.toInt() ?? 16,
      twoWaveIo: map['two_wave_io'] == true,
      canFitSafely: map['can_fit_safely'] != false,
      usesSharedSlots: map['uses_shared_slots'] == true,
      acceleratorMode: map['accelerator_mode']?.toString() ?? 'cpu',
      strategyLabel: map['strategy_label']?.toString() ?? '',
      weightSource: map['weight_source']?.toString() ?? 'profile_estimate',
      shardPairReady: map['shard_pair_ready'] != false,
    );
  }
}

class LocalModelFile {
  const LocalModelFile({
    required this.name,
    required this.path,
    required this.sizeBytes,
    required this.role,
    required this.ggufMagicValid,
    this.isTarget256E = false,
    this.isUdIq2M = false,
    this.architecture = '',
    this.tokenizerPre = '',
    this.splitNo = 0,
    this.splitCount = 1,
    this.shardPairReady = true,
    this.companionShardPath,
    this.blockCount = 0,
    this.expertCount = 0,
    this.denseBytes = 0,
    this.expertBytes = 0,
    this.rowTableBytes = 0,
    this.hasPleTensor = false,
    this.truncated = false,
    this.lastModifiedMs = 0,
  });

  final String name;
  final String path;
  final int sizeBytes;
  final String role; // base_model | ple_shard | dflash2_pack | vision_mmproj | mtp_draft
  final bool ggufMagicValid;
  final bool isTarget256E;
  final bool isUdIq2M;
  final String architecture;
  final String tokenizerPre;
  final int splitNo;
  final int splitCount;
  final bool shardPairReady;
  final String? companionShardPath;
  final int blockCount;
  final int expertCount;
  final int denseBytes;
  final int expertBytes;
  final int rowTableBytes;
  final bool hasPleTensor;
  final bool truncated;
  final int lastModifiedMs;

  double get sizeGiB => sizeBytes / (1024 * 1024 * 1024);
  double get sizeMiB => sizeBytes / (1024 * 1024);

  String get formattedSize {
    if (sizeGiB >= 1.0) return '${sizeGiB.toStringAsFixed(2)} GiB';
    return '${sizeMiB.toStringAsFixed(1)} MiB';
  }

  String get roleLabel {
    switch (role) {
      case 'dflash2_pack':
        return 'DFlash2 投机加速包';
      case 'vision_mmproj':
        return '视觉多模态模块';
      case 'mtp_draft':
        return 'MTP 草稿头';
      case 'ple_shard':
        return 'PLE 闪存流式第二分片（2/2）';
      default:
        if (isTarget256E) return '256E-Q2-PV 主模型（默认接入）';
        if (isUdIq2M) {
          return shardPairReady
              ? 'UD-IQ2_M 流式主分片（1/2 · 已配对）'
              : 'UD-IQ2_M 流式主分片（缺第二分片）';
        }
        return 'GGUF 主模型';
    }
  }

  factory LocalModelFile.fromMap(Map<String, dynamic> map) {
    final name = map['name']?.toString() ?? '';
    return LocalModelFile(
      name: name,
      path: map['path']?.toString() ?? '',
      sizeBytes: (map['size_bytes'] as num?)?.toInt() ?? 0,
      role: map['role']?.toString() ?? 'base_model',
      ggufMagicValid: map['gguf_magic_valid'] == true,
      isTarget256E: map['is_target_256e'] == true ||
          name.toLowerCase().contains('256e-q2-pv'),
      isUdIq2M: map['is_ud_iq2_m'] == true ||
          name.toLowerCase().contains('ud-iq2_m'),
      architecture: map['architecture']?.toString() ?? '',
      tokenizerPre: map['tokenizer_pre']?.toString() ?? '',
      splitNo: (map['split_no'] as num?)?.toInt() ?? 0,
      splitCount: (map['split_count'] as num?)?.toInt() ?? 1,
      shardPairReady: map['shard_pair_ready'] != false,
      companionShardPath: map['companion_shard_path']?.toString(),
      blockCount: (map['block_count'] as num?)?.toInt() ?? 0,
      expertCount: (map['expert_count'] as num?)?.toInt() ?? 0,
      denseBytes: (map['dense_bytes'] as num?)?.toInt() ?? 0,
      expertBytes: (map['expert_bytes'] as num?)?.toInt() ?? 0,
      rowTableBytes: (map['row_table_bytes'] as num?)?.toInt() ?? 0,
      hasPleTensor: map['has_ple_tensor'] == true,
      truncated: map['truncated'] == true,
      lastModifiedMs: (map['last_modified_ms'] as num?)?.toInt() ?? 0,
    );
  }
}

class OfflineAgent {
  const OfflineAgent({
    required this.agentKey,
    required this.name,
    required this.roleTitle,
    required this.systemPrompt,
    required this.iconName,
    required this.capabilities,
    this.isBuiltIn = false,
  });

  final String agentKey;
  final String name;
  final String roleTitle;
  final String systemPrompt;
  final String iconName;
  final List<String> capabilities; // local_wiki | sms_trip | contract_audit | general
  final bool isBuiltIn;

  OfflineAgent copyWith({
    String? name,
    String? roleTitle,
    String? systemPrompt,
    String? iconName,
    List<String>? capabilities,
  }) {
    return OfflineAgent(
      agentKey: agentKey,
      name: name ?? this.name,
      roleTitle: roleTitle ?? this.roleTitle,
      systemPrompt: systemPrompt ?? this.systemPrompt,
      iconName: iconName ?? this.iconName,
      capabilities: capabilities ?? this.capabilities,
      isBuiltIn: isBuiltIn,
    );
  }

  Map<String, dynamic> toJson() => {
        'agent_key': agentKey,
        'name': name,
        'role_title': roleTitle,
        'system_prompt': systemPrompt,
        'icon_name': iconName,
        'capabilities': capabilities,
        'is_built_in': isBuiltIn,
      };

  factory OfflineAgent.fromJson(Map<String, dynamic> json) {
    return OfflineAgent(
      agentKey: json['agent_key']?.toString() ?? '',
      name: json['name']?.toString() ?? '离线助手',
      roleTitle: json['role_title']?.toString() ?? '',
      systemPrompt: json['system_prompt']?.toString() ?? '',
      iconName: json['icon_name']?.toString() ?? 'shield',
      capabilities: (json['capabilities'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      isBuiltIn: json['is_built_in'] == true,
    );
  }
}

class OfflineOrchestrationStep {
  const OfflineOrchestrationStep({
    required this.taskId,
    required this.agentKey,
    required this.agentName,
    required this.toolAction,
    required this.waveIndex,
    required this.status,
    this.dependsOn = const [],
    this.summary = '',
    this.elapsedMs = 0,
  });

  final String taskId;
  final String agentKey;
  final String agentName;
  final String toolAction;
  final int waveIndex;
  final String status; // completed | degraded | waiting_approval | denied | failed
  final List<String> dependsOn;
  final String summary;
  final int elapsedMs;

  Map<String, dynamic> toJson() => {
        'task_id': taskId,
        'agent_key': agentKey,
        'agent_name': agentName,
        'tool_action': toolAction,
        'wave_index': waveIndex,
        'status': status,
        'depends_on': dependsOn,
        'summary': summary,
        'elapsed_ms': elapsedMs,
      };

  factory OfflineOrchestrationStep.fromJson(Map<String, dynamic> json) {
    return OfflineOrchestrationStep(
      taskId: json['task_id']?.toString() ?? '',
      agentKey: json['agent_key']?.toString() ?? '',
      agentName: json['agent_name']?.toString() ?? '',
      toolAction: json['tool_action']?.toString() ?? '',
      waveIndex: (json['wave_index'] as num?)?.toInt() ?? 0,
      status: json['status']?.toString() ?? 'completed',
      dependsOn: (json['depends_on'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      summary: json['summary']?.toString() ?? '',
      elapsedMs: (json['elapsed_ms'] as num?)?.toInt() ?? 0,
    );
  }
}

class OfflineOrchestrationTrace {
  const OfflineOrchestrationTrace({
    required this.mode, // dag_single_pass | handoff_guard | sentinel_gate
    required this.waveCount,
    required this.steps,
    this.sharedFactKeys = const [],
    this.sentinelDecision = 'ALLOW',
    this.totalMs = 0,
  });

  final String mode;
  final int waveCount;
  final List<OfflineOrchestrationStep> steps;
  final List<String> sharedFactKeys;
  final String sentinelDecision;
  final int totalMs;

  Map<String, dynamic> toJson() => {
        'mode': mode,
        'wave_count': waveCount,
        'steps': steps.map((s) => s.toJson()).toList(),
        'shared_fact_keys': sharedFactKeys,
        'sentinel_decision': sentinelDecision,
        'total_ms': totalMs,
      };

  factory OfflineOrchestrationTrace.fromJson(Map<String, dynamic> json) {
    final rawSteps = json['steps'] as List<dynamic>? ?? const [];
    return OfflineOrchestrationTrace(
      mode: json['mode']?.toString() ?? 'dag_single_pass',
      waveCount: (json['wave_count'] as num?)?.toInt() ?? 0,
      steps: rawSteps
          .whereType<Map>()
          .map((m) =>
              OfflineOrchestrationStep.fromJson(Map<String, dynamic>.from(m)))
          .toList(),
      sharedFactKeys: (json['shared_fact_keys'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      sentinelDecision: json['sentinel_decision']?.toString() ?? 'ALLOW',
      totalMs: (json['total_ms'] as num?)?.toInt() ?? 0,
    );
  }
}

class OfflineCard {
  const OfflineCard({
    required this.cardType,
    required this.title,
    required this.severity,
    required this.summary,
    this.items = const [],
    this.actionType = 'none', // none | handoff | approval
    this.targetAgentKey,
    this.targetAgentName,
    this.originalPrompt,
    this.approvalId,
    this.approvalStatus, // PENDING | APPROVED | REJECTED
    this.riskLevel,
  });

  final String cardType; // trip_card | legal_risk_card | memory_card | agent_handoff_card | approval_action_card | sentinel_deny_card | info_card
  final String title;
  final String severity; // INFO | LOW | MEDIUM | HIGH | CRITICAL
  final String summary;
  final List<String> items;
  final String actionType;
  final String? targetAgentKey;
  final String? targetAgentName;
  final String? originalPrompt;
  final String? approvalId;
  final String? approvalStatus;
  final String? riskLevel;

  OfflineCard copyWith({
    String? severity,
    String? summary,
    List<String>? items,
    String? approvalStatus,
  }) {
    return OfflineCard(
      cardType: cardType,
      title: title,
      severity: severity ?? this.severity,
      summary: summary ?? this.summary,
      items: items ?? this.items,
      actionType: actionType,
      targetAgentKey: targetAgentKey,
      targetAgentName: targetAgentName,
      originalPrompt: originalPrompt,
      approvalId: approvalId,
      approvalStatus: approvalStatus ?? this.approvalStatus,
      riskLevel: riskLevel,
    );
  }

  Map<String, dynamic> toJson() => {
        'card_type': cardType,
        'title': title,
        'severity': severity,
        'summary': summary,
        'items': items,
        if (actionType != 'none') 'action_type': actionType,
        if (targetAgentKey != null) 'target_agent_key': targetAgentKey,
        if (targetAgentName != null) 'target_agent_name': targetAgentName,
        if (originalPrompt != null) 'original_prompt': originalPrompt,
        if (approvalId != null) 'approval_id': approvalId,
        if (approvalStatus != null) 'approval_status': approvalStatus,
        if (riskLevel != null) 'risk_level': riskLevel,
      };

  factory OfflineCard.fromJson(Map<String, dynamic> json) {
    return OfflineCard(
      cardType: json['card_type']?.toString() ?? 'info_card',
      title: json['title']?.toString() ?? '',
      severity: json['severity']?.toString() ?? 'INFO',
      summary: json['summary']?.toString() ?? '',
      items: (json['items'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      actionType: json['action_type']?.toString() ?? 'none',
      targetAgentKey: json['target_agent_key']?.toString(),
      targetAgentName: json['target_agent_name']?.toString(),
      originalPrompt: json['original_prompt']?.toString(),
      approvalId: json['approval_id']?.toString(),
      approvalStatus: json['approval_status']?.toString(),
      riskLevel: json['risk_level']?.toString(),
    );
  }
}

class InferenceMetrics {
  const InferenceMetrics({
    required this.engineLabel,
    required this.modelName,
    this.ttftMs = 0,
    this.totalMs = 0,
    this.generatedTokens = 0,
    this.tokensPerSecond = 0,
    this.usedRuleFallback = false,
    this.backendTag = '',
    this.trimmedHistoryTurns = 0,
  });

  final String engineLabel;
  final String modelName;
  final int ttftMs;
  final int totalMs;
  final int generatedTokens;
  final double tokensPerSecond;
  final bool usedRuleFallback;
  final String backendTag;
  final int trimmedHistoryTurns;

  InferenceMetrics copyWith({
    String? engineLabel,
    String? modelName,
    int? ttftMs,
    int? totalMs,
    int? generatedTokens,
    double? tokensPerSecond,
    bool? usedRuleFallback,
    String? backendTag,
    int? trimmedHistoryTurns,
  }) {
    return InferenceMetrics(
      engineLabel: engineLabel ?? this.engineLabel,
      modelName: modelName ?? this.modelName,
      ttftMs: ttftMs ?? this.ttftMs,
      totalMs: totalMs ?? this.totalMs,
      generatedTokens: generatedTokens ?? this.generatedTokens,
      tokensPerSecond: tokensPerSecond ?? this.tokensPerSecond,
      usedRuleFallback: usedRuleFallback ?? this.usedRuleFallback,
      backendTag: backendTag ?? this.backendTag,
      trimmedHistoryTurns: trimmedHistoryTurns ?? this.trimmedHistoryTurns,
    );
  }

  Map<String, dynamic> toJson() => {
        'engine_label': engineLabel,
        'model_name': modelName,
        'ttft_ms': ttftMs,
        'total_ms': totalMs,
        'generated_tokens': generatedTokens,
        'tokens_per_second': tokensPerSecond,
        'used_rule_fallback': usedRuleFallback,
        'backend_tag': backendTag,
        'trimmed_history_turns': trimmedHistoryTurns,
      };

  factory InferenceMetrics.fromJson(Map<String, dynamic> json) {
    return InferenceMetrics(
      engineLabel: json['engine_label']?.toString() ?? '',
      modelName: json['model_name']?.toString() ?? '',
      ttftMs: (json['ttft_ms'] as num?)?.toInt() ?? 0,
      totalMs: (json['total_ms'] as num?)?.toInt() ?? 0,
      generatedTokens: (json['generated_tokens'] as num?)?.toInt() ?? 0,
      tokensPerSecond: (json['tokens_per_second'] as num?)?.toDouble() ?? 0,
      usedRuleFallback: json['used_rule_fallback'] == true,
      backendTag: json['backend_tag']?.toString() ?? '',
      trimmedHistoryTurns: (json['trimmed_history_turns'] as num?)?.toInt() ?? 0,
    );
  }
}

class OfflineChatMessage {
  const OfflineChatMessage({
    required this.id,
    required this.role,
    required this.content,
    required this.createdAt,
    this.agentKey,
    this.cards = const [],
    this.isStreaming = false,
    this.metrics,
    this.orchestrationTrace,
    this.error,
  });

  final String id;
  final String role; // user | assistant | system
  final String content;
  final DateTime createdAt;
  final String? agentKey;
  final List<OfflineCard> cards;
  final bool isStreaming;
  final InferenceMetrics? metrics;
  final OfflineOrchestrationTrace? orchestrationTrace;
  final String? error;

  OfflineChatMessage copyWith({
    String? content,
    List<OfflineCard>? cards,
    bool? isStreaming,
    InferenceMetrics? metrics,
    OfflineOrchestrationTrace? orchestrationTrace,
    String? error,
  }) {
    return OfflineChatMessage(
      id: id,
      role: role,
      content: content ?? this.content,
      createdAt: createdAt,
      agentKey: agentKey,
      cards: cards ?? this.cards,
      isStreaming: isStreaming ?? this.isStreaming,
      metrics: metrics ?? this.metrics,
      orchestrationTrace: orchestrationTrace ?? this.orchestrationTrace,
      error: error,
    );
  }

  Map<String, dynamic> toJson() => {
        'id': id,
        'role': role,
        'content': content,
        'created_at': createdAt.toIso8601String(),
        'agent_key': agentKey,
        'cards': cards.map((c) => c.toJson()).toList(),
        if (metrics != null) 'metrics': metrics!.toJson(),
        if (orchestrationTrace != null)
          'orchestration_trace': orchestrationTrace!.toJson(),
        if (error != null) 'error': error,
      };

  factory OfflineChatMessage.fromJson(Map<String, dynamic> json) {
    final rawCards = json['cards'] as List<dynamic>? ?? const [];
    return OfflineChatMessage(
      id: json['id']?.toString() ?? '',
      role: json['role']?.toString() ?? 'assistant',
      content: json['content']?.toString() ?? '',
      createdAt: DateTime.tryParse(json['created_at']?.toString() ?? '') ??
          DateTime.now(),
      agentKey: json['agent_key']?.toString(),
      cards: rawCards
          .whereType<Map<String, dynamic>>()
          .map(OfflineCard.fromJson)
          .toList(),
      metrics: json['metrics'] is Map<String, dynamic>
          ? InferenceMetrics.fromJson(json['metrics'] as Map<String, dynamic>)
          : null,
      orchestrationTrace: json['orchestration_trace'] is Map
          ? OfflineOrchestrationTrace.fromJson(
              Map<String, dynamic>.from(json['orchestration_trace'] as Map),
            )
          : null,
      error: json['error']?.toString(),
    );
  }
}

class OfflineWikiPage {
  const OfflineWikiPage({
    required this.id,
    required this.category,
    required this.title,
    required this.contentMd,
    required this.updatedAt,
    this.tags = const [],
    this.linkedIds = const [],
  });

  final String id;
  final String category; // user_profile | private_note | rental_case | travel_profile
  final String title;
  final String contentMd;
  final DateTime updatedAt;
  final List<String> tags;
  final List<String> linkedIds;

  OfflineWikiPage copyWith({
    String? category,
    String? title,
    String? contentMd,
    DateTime? updatedAt,
    List<String>? tags,
    List<String>? linkedIds,
  }) {
    return OfflineWikiPage(
      id: id,
      category: category ?? this.category,
      title: title ?? this.title,
      contentMd: contentMd ?? this.contentMd,
      updatedAt: updatedAt ?? this.updatedAt,
      tags: tags ?? this.tags,
      linkedIds: linkedIds ?? this.linkedIds,
    );
  }

  Map<String, dynamic> toJson() => {
        'id': id,
        'category': category,
        'title': title,
        'content_md': contentMd,
        'updated_at': updatedAt.toIso8601String(),
        'tags': tags,
        'linked_ids': linkedIds,
      };

  factory OfflineWikiPage.fromJson(Map<String, dynamic> json) {
    return OfflineWikiPage(
      id: json['id']?.toString() ?? '',
      category: json['category']?.toString() ?? 'private_note',
      title: json['title']?.toString() ?? '',
      contentMd: json['content_md']?.toString() ?? '',
      updatedAt: DateTime.tryParse(json['updated_at']?.toString() ?? '') ??
          DateTime.now(),
      tags: (json['tags'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      linkedIds: (json['linked_ids'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
    );
  }
}

class OfflineTrip {
  const OfflineTrip({
    required this.id,
    required this.trainNo,
    required this.departStation,
    required this.arriveStation,
    required this.departTime,
    this.arriveTime,
    this.seatInfo = '',
    this.ticketGate = '',
    this.remindBeforeMinutes = 120,
  });

  final String id;
  final String trainNo;
  final String departStation;
  final String arriveStation;
  final DateTime departTime;
  final DateTime? arriveTime;
  final String seatInfo;
  final String ticketGate;
  final int remindBeforeMinutes;

  DateTime get reminderTriggerAt =>
      departTime.subtract(Duration(minutes: remindBeforeMinutes));

  Map<String, dynamic> toJson() => {
        'id': id,
        'train_no': trainNo,
        'depart_station': departStation,
        'arrive_station': arriveStation,
        'depart_time': departTime.toIso8601String(),
        if (arriveTime != null) 'arrive_time': arriveTime!.toIso8601String(),
        'seat_info': seatInfo,
        'ticket_gate': ticketGate,
        'remind_before_minutes': remindBeforeMinutes,
      };

  factory OfflineTrip.fromJson(Map<String, dynamic> json) {
    return OfflineTrip(
      id: json['id']?.toString() ?? '',
      trainNo: json['train_no']?.toString() ?? '',
      departStation: json['depart_station']?.toString() ?? '',
      arriveStation: json['arrive_station']?.toString() ?? '',
      departTime: DateTime.tryParse(json['depart_time']?.toString() ?? '') ??
          DateTime.now(),
      arriveTime: DateTime.tryParse(json['arrive_time']?.toString() ?? ''),
      seatInfo: json['seat_info']?.toString() ?? '',
      ticketGate: json['ticket_gate']?.toString() ?? '',
      remindBeforeMinutes:
          (json['remind_before_minutes'] as num?)?.toInt() ?? 120,
    );
  }
}

String encodeJsonList(List<Map<String, dynamic>> items) => jsonEncode(items);
