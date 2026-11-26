import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

class AndroidHandBridge {
  static const MethodChannel _method = MethodChannel('com.personalagent/hand');
  static const EventChannel _notifEvents = EventChannel('com.personalagent/notifications');
  static const EventChannel _deepLinkEvents = EventChannel('com.personalagent/deeplinks');

  StreamSubscription? _notifSub;
  StreamSubscription? _deepLinkSub;
  bool notificationListenerEnabled = false;
  bool accessibilityHandEnabled = false;

  bool get isAndroid => !kIsWeb && defaultTargetPlatform == TargetPlatform.android;

  List<String> get activeCapabilities {
    final caps = <String>[];
    if (notificationListenerEnabled) caps.add('notification_listener');
    if (accessibilityHandEnabled) caps.add('accessibility_hand');
    return caps;
  }

  Future<void> refreshPermissions() async {
    if (!isAndroid) return;
    try {
      notificationListenerEnabled =
          (await _method.invokeMethod<bool>('isNotificationListenerEnabled')) ?? false;
      accessibilityHandEnabled =
          (await _method.invokeMethod<bool>('isAccessibilityHandEnabled')) ?? false;
    } on MissingPluginException {
      notificationListenerEnabled = false;
      accessibilityHandEnabled = false;
    } catch (_) {}
  }

  Future<void> openNotificationSettings() async {
    if (!isAndroid) return;
    try {
      await _method.invokeMethod<void>('openNotificationSettings');
    } catch (_) {}
  }

  Future<void> openAccessibilitySettings() async {
    if (!isAndroid) return;
    try {
      await _method.invokeMethod<void>('openAccessibilitySettings');
    } catch (_) {}
  }

  void startNotificationCapture(
    void Function(Map<String, dynamic> notifPayload) onNotification,
  ) {
    if (!isAndroid) return;
    _notifSub?.cancel();
    try {
      _notifSub = _notifEvents.receiveBroadcastStream().listen(
        (event) {
          if (event is Map) {
            onNotification(Map<String, dynamic>.from(event));
          }
        },
        onError: (_) {},
      );
    } catch (_) {}
  }

  Future<Map<String, dynamic>> executeCommand(
    String command,
    Map<String, dynamic> params,
  ) async {
    if (!isAndroid) {
      return {
        'ok': false,
        'error': 'UNSUPPORTED_PLATFORM',
        'data': {'message': '手机长手执行仅支持 Android 真机/模拟器'},
      };
    }

    try {
      if (command == 'device.run_plan') {
        final steps = (params['steps'] as List<dynamic>? ?? const []);
        final stepResults = <Map<String, dynamic>>[];
        for (final rawStep in steps) {
          if (rawStep is! Map) continue;
          final subCmd = rawStep['command']?.toString() ?? '';
          final subParams = rawStep['params'] is Map
              ? Map<String, dynamic>.from(rawStep['params'] as Map)
              : <String, dynamic>{};
          final r = await _invokeSingle(subCmd, subParams);
          stepResults.add({'command': subCmd, ...r});
          if (r['ok'] != true) {
            return {'ok': false, 'error': r['error'], 'data': {'steps': stepResults}};
          }
          await Future<void>.delayed(const Duration(milliseconds: 450));
        }
        return {'ok': true, 'data': {'steps': stepResults}};
      }

      return await _invokeSingle(command, params);
    } on MissingPluginException {
      return {
        'ok': false,
        'error': 'NATIVE_BRIDGE_NOT_INSTALLED',
        'data': {'message': '尚未将 android_native_template 下的 Kotlin 服务接入 MainActivity'},
      };
    } catch (e) {
      return {'ok': false, 'error': e.toString(), 'data': const {}};
    }
  }

  Future<Map<String, dynamic>> _invokeSingle(
    String command,
    Map<String, dynamic> params,
  ) async {
    final res = await _method.invokeMethod<dynamic>(command, params);
    if (res is Map) {
      return Map<String, dynamic>.from(res);
    }
    return {'ok': true, 'data': {'result': res}};
  }

  Future<String?> getInitialDeepLink() async {
    if (!isAndroid) return null;
    try {
      return await _method.invokeMethod<String>('getInitialDeepLink');
    } catch (_) {
      return null;
    }
  }

  void startDeepLinkListener(void Function(String uri) onDeepLink) {
    if (!isAndroid) return;
    _deepLinkSub?.cancel();
    try {
      _deepLinkSub = _deepLinkEvents.receiveBroadcastStream().listen(
        (event) {
          if (event is String && event.isNotEmpty) {
            onDeepLink(event);
          }
        },
        onError: (_) {},
      );
    } catch (_) {}
  }

  void dispose() {
    _notifSub?.cancel();
    _notifSub = null;
    _deepLinkSub?.cancel();
    _deepLinkSub = null;
  }
}
