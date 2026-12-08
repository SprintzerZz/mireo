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
        return 'Tarkh 本机回环 HTTP';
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

class LocalEngineConfig {
  static const String default256EModelId =
      'Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV';
  static const String default256EModelPath =
      '/storage/emulated/0/Tarkh/models/Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf';
  static const String defaultDflash2Path =
      '/storage/emulated/0/Tarkh/models/qwen4-dflash2-q4.pack';

  const LocalEngineConfig({
    this.mode = OfflineEngineMode.tarkhLoopbackHttp,
    this.loopbackBaseUrl = 'http://127.0.0.1:18099/v1',
    this.modelId = default256EModelId,
    this.localModelPath = default256EModelPath,
    this.dflash2PackPath = '',
    this.mmprojPath = '',
    this.threads = 6,
    this.maxTokens = 1024,
    this.temperature = 0.25,
    this.strictLoopbackOnly = true,
    this.maskPiiBeforePrompt = false,
    this.autoFallbackToRules = true,
  });

  final OfflineEngineMode mode;
  final String loopbackBaseUrl;
  final String modelId;
  final String localModelPath;
  final String dflash2PackPath;
  final String mmprojPath;
  final int threads;
  final int maxTokens;
  final double temperature;
  final bool strictLoopbackOnly;
  final bool maskPiiBeforePrompt;
  final bool autoFallbackToRules;

  bool get isUsing256E =>
      modelId.toLowerCase().contains('256e-q2-pv') ||
      localModelPath.toLowerCase().contains('256e-q2-pv');

  LocalEngineConfig copyWith({
    OfflineEngineMode? mode,
    String? loopbackBaseUrl,
    String? modelId,
    String? localModelPath,
    String? dflash2PackPath,
    String? mmprojPath,
    int? threads,
    int? maxTokens,
    double? temperature,
    bool? strictLoopbackOnly,
    bool? maskPiiBeforePrompt,
    bool? autoFallbackToRules,
  }) {
    return LocalEngineConfig(
      mode: mode ?? this.mode,
      loopbackBaseUrl: loopbackBaseUrl ?? this.loopbackBaseUrl,
      modelId: modelId ?? this.modelId,
      localModelPath: localModelPath ?? this.localModelPath,
      dflash2PackPath: dflash2PackPath ?? this.dflash2PackPath,
      mmprojPath: mmprojPath ?? this.mmprojPath,
      threads: threads ?? this.threads,
      maxTokens: maxTokens ?? this.maxTokens,
      temperature: temperature ?? this.temperature,
      strictLoopbackOnly: strictLoopbackOnly ?? this.strictLoopbackOnly,
      maskPiiBeforePrompt: maskPiiBeforePrompt ?? this.maskPiiBeforePrompt,
      autoFallbackToRules: autoFallbackToRules ?? this.autoFallbackToRules,
    );
  }

  Map<String, dynamic> toJson() => {
        'mode': mode.id,
        'loopback_base_url': loopbackBaseUrl,
        'model_id': modelId,
        'local_model_path': localModelPath,
        'dflash2_pack_path': dflash2PackPath,
        'mmproj_path': mmprojPath,
        'threads': threads,
        'max_tokens': maxTokens,
        'temperature': temperature,
        'strict_loopback_only': strictLoopbackOnly,
        'mask_pii_before_prompt': maskPiiBeforePrompt,
        'auto_fallback_to_rules': autoFallbackToRules,
      };

  factory LocalEngineConfig.fromJson(Map<String, dynamic> json) {
    return LocalEngineConfig(
      mode: OfflineEngineModeX.fromId(json['mode']?.toString()),
      loopbackBaseUrl:
          json['loopback_base_url']?.toString() ?? 'http://127.0.0.1:18099/v1',
      modelId: json['model_id']?.toString() ?? default256EModelId,
      localModelPath:
          json['local_model_path']?.toString() ?? default256EModelPath,
      dflash2PackPath: json['dflash2_pack_path']?.toString() ?? '',
      mmprojPath: json['mmproj_path']?.toString() ?? '',
      threads: (json['threads'] as num?)?.toInt() ?? 6,
      maxTokens: (json['max_tokens'] as num?)?.toInt() ?? 1024,
      temperature: (json['temperature'] as num?)?.toDouble() ?? 0.25,
      strictLoopbackOnly: json['strict_loopback_only'] != false,
      maskPiiBeforePrompt: json['mask_pii_before_prompt'] == true,
      autoFallbackToRules: json['auto_fallback_to_rules'] != false,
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
  final String internalModelsDir;
  final String externalModelsDir;
  final String tarkhSharedDir;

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
      lowMemory: false,
      availableStorageGb: 64.0,
      totalStorageGb: 256.0,
      runtimeBinaryInstalled: false,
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
    this.lastModifiedMs = 0,
  });

  final String name;
  final String path;
  final int sizeBytes;
  final String role; // base_model | dflash2_pack | vision_mmproj | mtp_draft
  final bool ggufMagicValid;
  final bool isTarget256E;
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
      default:
        return isTarget256E ? '256E-Q2-PV 主模型（默认接入）' : 'GGUF 主模型';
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

class OfflineCard {
  const OfflineCard({
    required this.cardType,
    required this.title,
    required this.severity,
    required this.summary,
    this.items = const [],
  });

  final String cardType; // trip_card | legal_risk_card | memory_card | info_card
  final String title;
  final String severity; // INFO | LOW | MEDIUM | HIGH
  final String summary;
  final List<String> items;

  Map<String, dynamic> toJson() => {
        'card_type': cardType,
        'title': title,
        'severity': severity,
        'summary': summary,
        'items': items,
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
  });

  final String engineLabel;
  final String modelName;
  final int ttftMs;
  final int totalMs;
  final int generatedTokens;
  final double tokensPerSecond;
  final bool usedRuleFallback;

  Map<String, dynamic> toJson() => {
        'engine_label': engineLabel,
        'model_name': modelName,
        'ttft_ms': ttftMs,
        'total_ms': totalMs,
        'generated_tokens': generatedTokens,
        'tokens_per_second': tokensPerSecond,
        'used_rule_fallback': usedRuleFallback,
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
  final String? error;

  OfflineChatMessage copyWith({
    String? content,
    List<OfflineCard>? cards,
    bool? isStreaming,
    InferenceMetrics? metrics,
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
