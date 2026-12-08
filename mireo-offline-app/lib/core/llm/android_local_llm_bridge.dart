import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import '../models/offline_models.dart';

/// Flutter bridge to Android [LocalLlmBridgePlugin] (`com.mireo.offline/llm`).
/// Gracefully degrades on non-Android platforms (unit tests / desktop preview).
class AndroidLocalLlmBridge {
  static const MethodChannel _method = MethodChannel('com.mireo.offline/llm');
  static const EventChannel _events = EventChannel('com.mireo.offline/llm_events');

  StreamSubscription<dynamic>? _eventSub;

  bool get isAndroid => !kIsWeb && defaultTargetPlatform == TargetPlatform.android;

  Future<DeviceHardwareProfile> getHardwareProfile() async {
    if (!isAndroid) return DeviceHardwareProfile.fallbackNonAndroid();
    try {
      final raw = await _method.invokeMethod<dynamic>('getHardwareProfile');
      if (raw is Map) {
        return DeviceHardwareProfile.fromMap(Map<String, dynamic>.from(raw));
      }
    } on MissingPluginException {
      return DeviceHardwareProfile.fallbackNonAndroid();
    } catch (_) {}
    return DeviceHardwareProfile.fallbackNonAndroid();
  }

  Future<List<LocalModelFile>> scanLocalModels({
    List<String> extraDirs = const [],
  }) async {
    if (!isAndroid) return const [];
    try {
      final raw = await _method.invokeMethod<dynamic>(
        'scanLocalModels',
        {'extra_dirs': extraDirs},
      );
      if (raw is List) {
        return raw
            .whereType<Map>()
            .map((m) => LocalModelFile.fromMap(Map<String, dynamic>.from(m)))
            .toList();
      }
    } catch (_) {}
    return const [];
  }

  Future<Map<String, dynamic>> inspectModelFile(String path) async {
    if (!isAndroid) {
      return {'exists': false, 'error': 'NON_ANDROID_HOST'};
    }
    try {
      final raw = await _method.invokeMethod<dynamic>(
        'inspectModelFile',
        {'path': path},
      );
      if (raw is Map) return Map<String, dynamic>.from(raw);
    } catch (e) {
      return {'exists': false, 'error': e.toString()};
    }
    return {'exists': false, 'error': 'UNKNOWN'};
  }

  Future<MobileMemoryBudgetPlan?> planMemoryBudget({
    String? modelPath,
    required OfflineAcceleratorMode acceleratorMode,
    int cacheCapMib = 5120,
    int fallbackDenseMib = 2200,
  }) async {
    if (!isAndroid) return null;
    try {
      final raw = await _method.invokeMethod<dynamic>('planMemoryBudget', {
        if (modelPath != null && modelPath.isNotEmpty) 'model_path': modelPath,
        'accelerator_mode': acceleratorMode.id,
        'cache_cap_mib': cacheCapMib,
        'fallback_dense_mib': fallbackDenseMib,
      });
      if (raw is Map) {
        return MobileMemoryBudgetPlan.fromMap(Map<String, dynamic>.from(raw));
      }
    } catch (_) {}
    return null;
  }

  Future<Map<String, dynamic>> importModelFiles({
    bool verifyKnownSha256 = true,
  }) async {
    if (!isAndroid) {
      return {
        'ok': false,
        'message': 'SAF 多分片安全导入仅在 Android 真机可用。',
      };
    }
    try {
      final raw = await _method.invokeMethod<dynamic>('importModelFiles', {
        'verify_known_sha256': verifyKnownSha256,
      });
      if (raw is Map) return Map<String, dynamic>.from(raw);
    } catch (e) {
      return {'ok': false, 'message': '导入失败：$e'};
    }
    return {'ok': false, 'message': '导入返回空结果'};
  }

  Future<bool> cancelModelImport() async {
    if (!isAndroid) return true;
    try {
      final raw = await _method.invokeMethod<dynamic>('cancelModelImport');
      return raw is Map && raw['ok'] == true;
    } catch (_) {
      return false;
    }
  }

  Future<void> setKeepScreenOn(bool enabled) async {
    if (!isAndroid) return;
    try {
      await _method.invokeMethod<dynamic>('setKeepScreenOn', {
        'enabled': enabled,
      });
    } catch (_) {}
  }

  Future<void> setBackgroundReleasePolicy(bool releaseOnBackground) async {
    if (!isAndroid) return;
    try {
      await _method.invokeMethod<dynamic>('setBackgroundReleasePolicy', {
        'release_on_background': releaseOnBackground,
      });
    } catch (_) {}
  }

  Future<Map<String, dynamic>> getRuntimeStatus() async {
    if (!isAndroid) {
      return {
        'running': false,
        'binary_installed': false,
        'endpoint': 'http://127.0.0.1:18099/v1',
      };
    }
    try {
      final raw = await _method.invokeMethod<dynamic>('getRuntimeStatus');
      if (raw is Map) return Map<String, dynamic>.from(raw);
    } catch (_) {}
    return {'running': false, 'binary_installed': false};
  }

  Future<Map<String, dynamic>> startLocalRuntime({
    required String modelPath,
    String? dflash2Path,
    String? mmprojPath,
    int port = 18099,
    int threads = 6,
    bool repackInplace = false,
    String engineFamily = 'auto',
    OfflineAcceleratorMode acceleratorMode = OfflineAcceleratorMode.cpu,
    int cacheCapMib = 5120,
    bool useEphemeralPort = true,
    bool autoFallbackCpu = true,
  }) async {
    if (!isAndroid) {
      return {
        'ok': false,
        'code': 'NON_ANDROID_HOST',
        'message': '原生进程托管仅在 Android ARM64 真机生效，桌面端请直接连接本地 127.0.0.1:18099 / 18766 服务。',
      };
    }
    try {
      final raw = await _method.invokeMethod<dynamic>('startLocalRuntime', {
        'model_path': modelPath,
        if (dflash2Path != null && dflash2Path.isNotEmpty)
          'dflash2_path': dflash2Path,
        if (mmprojPath != null && mmprojPath.isNotEmpty)
          'mmproj_path': mmprojPath,
        'port': port,
        'threads': threads,
        'repack_inplace': repackInplace,
        'engine_family': engineFamily,
        'accelerator_mode': acceleratorMode.id,
        'cache_cap_mib': cacheCapMib,
        'use_ephemeral_port': useEphemeralPort,
        'auto_fallback_cpu': autoFallbackCpu,
      });
      if (raw is Map) return Map<String, dynamic>.from(raw);
    } catch (e) {
      return {'ok': false, 'code': 'BRIDGE_ERROR', 'message': e.toString()};
    }
    return {'ok': false, 'code': 'UNKNOWN', 'message': '启动返回空结果'};
  }

  Future<bool> stopLocalRuntime() async {
    if (!isAndroid) return true;
    try {
      final raw = await _method.invokeMethod<dynamic>('stopLocalRuntime');
      return raw is Map && raw['ok'] == true;
    } catch (_) {
      return false;
    }
  }

  Future<Map<String, dynamic>> exportWikiVault(
    Map<String, String> files, {
    String vaultName = 'MireoVault',
  }) async {
    if (!isAndroid) {
      return {
        'ok': false,
        'code': 'NON_ANDROID_HOST',
        'message': '当前非 Android 设备，可直接点击「复制全部 Markdown」保存为本地 .md 文件。',
      };
    }
    try {
      final raw = await _method.invokeMethod<dynamic>('exportWikiVault', {
        'vault_name': vaultName,
        'files': files,
      });
      if (raw is Map) return Map<String, dynamic>.from(raw);
    } catch (e) {
      return {'ok': false, 'message': '导出失败：$e'};
    }
    return {'ok': false, 'message': '导出返回空结果'};
  }

  Future<Map<String, dynamic>> launchTarkhApp() async {
    if (!isAndroid) {
      return {'launched': false, 'message': '仅 Android 设备支持唤起 Tarkh App'};
    }
    try {
      final raw = await _method.invokeMethod<dynamic>('launchTarkhApp');
      if (raw is Map) return Map<String, dynamic>.from(raw);
    } catch (e) {
      return {'launched': false, 'message': e.toString()};
    }
    return {'launched': false, 'message': '无法唤起 Tarkh App'};
  }

  void listenRuntimeEvents(void Function(Map<String, dynamic> event) onEvent) {
    if (!isAndroid) return;
    _eventSub?.cancel();
    try {
      _eventSub = _events.receiveBroadcastStream().listen(
        (evt) {
          if (evt is Map) {
            onEvent(Map<String, dynamic>.from(evt));
          }
        },
        onError: (_) {},
      );
    } catch (_) {}
  }

  void dispose() {
    _eventSub?.cancel();
    _eventSub = null;
  }
}
