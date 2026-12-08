import 'dart:io';

import 'package:http/http.dart' as http;
import 'package:http/io_client.dart';

/// Creates an IO-backed HTTP client pinned to `DIRECT` (bypassing system/VPN proxies),
/// equivalent to Java's `Proxy.NO_PROXY` for air-gapped 127.0.0.1 inference IPC.
http.Client createDirectLoopbackHttpClient() {
  final io = HttpClient();
  io.findProxy = (_) => 'DIRECT';
  io.connectionTimeout = const Duration(seconds: 5);
  return IOClient(io);
}
