import 'dart:async';
import 'dart:convert';

import 'package:web_socket_channel/web_socket_channel.dart';

class NotificationWsService {
  WebSocketChannel? _channel;
  StreamSubscription? _sub;
  Timer? _pingTimer;
  Timer? _reconnectTimer;
  bool _disposed = false;

  String? _baseUrl;
  String? _token;
  String _deviceId = 'flutter_mobile';
  String _platform = 'android';
  List<String> _capabilities = const [];
  void Function(Map<String, dynamic> event)? _onEvent;

  void connect({
    required String baseUrl,
    required String token,
    required void Function(Map<String, dynamic> event) onEvent,
    String deviceId = 'flutter_mobile',
    String platform = 'android',
    List<String> capabilities = const [],
  }) {
    _disposed = false;
    _baseUrl = baseUrl;
    _token = token;
    _deviceId = deviceId;
    _platform = platform;
    _capabilities = capabilities;
    _onEvent = onEvent;
    _open();
  }

  void updateCapabilities(List<String> capabilities) {
    _capabilities = capabilities;
    sendJson({
      'type': 'capabilities',
      'platform': _platform,
      'capabilities': capabilities,
    });
  }

  void sendJson(Map<String, dynamic> payload) {
    try {
      _channel?.sink.add(jsonEncode(payload));
    } catch (_) {}
  }

  void _open() {
    if (_disposed || _baseUrl == null || _token == null) return;
    _cleanupSocket();

    final httpUri = Uri.parse(_baseUrl!);
    final wsScheme = httpUri.scheme == 'https' ? 'wss' : 'ws';
    final wsUri = httpUri.replace(
      scheme: wsScheme,
      path: '/ws/notifications',
      queryParameters: {
        'token': _token!,
        'device_id': _deviceId,
        'platform': _platform,
        'capabilities': _capabilities.join(','),
      },
    );

    try {
      _channel = WebSocketChannel.connect(wsUri);
      _sub = _channel!.stream.listen(
        (raw) {
          if (raw is String && raw != 'pong') {
            try {
              final decoded = jsonDecode(raw);
              if (decoded is Map<String, dynamic>) {
                _onEvent?.call(decoded);
              }
            } catch (_) {}
          }
        },
        onError: (_) => _scheduleReconnect(),
        onDone: _scheduleReconnect,
      );
      _pingTimer = Timer.periodic(const Duration(seconds: 25), (_) {
        try {
          _channel?.sink.add('ping');
        } catch (_) {}
      });
    } catch (_) {
      _scheduleReconnect();
    }
  }

  void _scheduleReconnect() {
    _cleanupSocket();
    if (_disposed) return;
    _reconnectTimer?.cancel();
    _reconnectTimer = Timer(const Duration(seconds: 5), _open);
  }

  void _cleanupSocket() {
    _pingTimer?.cancel();
    _pingTimer = null;
    _sub?.cancel();
    _sub = null;
    _channel?.sink.close();
    _channel = null;
  }

  void disconnect() {
    _disposed = true;
    _reconnectTimer?.cancel();
    _cleanupSocket();
  }
}
