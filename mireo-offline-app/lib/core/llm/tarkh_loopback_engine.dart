import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import '../models/offline_models.dart';
import 'air_gap_guard.dart';
import 'direct_http_client.dart';
import 'local_llm_engine.dart';

/// Connects to an on-device OpenAI-compatible local inference server:
/// - Tarkh v1.1.0 `quanta_core` (`http://127.0.0.1:18099/v1`)
/// - Qwen4-Android-Stream `bmoe-server` / `:inference` NPU service (`http://127.0.0.1:<port>/v1`)
/// - Local `llama-server`
///
/// Mobile offline hardening applied from `Qwen4-Android-Stream`:
/// 1. Bypasses OS/VPN HTTP proxies (`DIRECT`) and disables HTTP redirects.
/// 2. Supports per-session random UUID Bearer tokens via [LocalEngineConfig.effectiveApiKey].
/// 3. Uses configurable long mobile prefill timeouts (default 240s, avoiding premature aborts).
/// 4. Polls `/api/info` (`loading` / `ready` / `error`) alongside `/v1/models` and `/health`.
/// 5. Detects `context_full` (HTTP & SSE) and `bmoe.reset` frames for lossless auto-recovery.
class TarkhLoopbackEngine implements LocalLlmEngine {
  TarkhLoopbackEngine({
    required LocalEngineConfig config,
    http.Client Function()? clientFactory,
  })  : _config = config,
        _clientFactory = clientFactory ?? createDirectLoopbackHttpClient;

  LocalEngineConfig _config;
  final http.Client Function() _clientFactory;
  http.Client? _activeStreamClient;

  LocalEngineConfig get config => _config;

  void updateConfig(LocalEngineConfig next) {
    _config = next;
  }

  @override
  String get engineId => _config.mode.id;

  @override
  String get displayName => _config.mode.label;

  Map<String, String> _authHeaders() => {
        'Authorization': 'Bearer ${_config.effectiveApiKey}',
      };

  Uri _buildV1Uri(String suffix) {
    final validated = AirGapGuard.validateEndpoint(
      _config.loopbackBaseUrl,
      strictLoopbackOnly: _config.strictLoopbackOnly,
    );
    var base = validated.toString();
    while (base.endsWith('/')) {
      base = base.substring(0, base.length - 1);
    }
    if (!base.endsWith('/v1')) {
      base = '$base/v1';
    }
    return Uri.parse('$base$suffix');
  }

  Uri _buildRootUri(String path) {
    final v1 = _buildV1Uri('');
    final str = v1.toString();
    final root = str.endsWith('/v1') ? str.substring(0, str.length - 3) : str;
    return Uri.parse('$root$path');
  }

  Future<http.Response> _sendNoRedirectGet(
    http.Client client,
    Uri uri, {
    required Duration timeout,
  }) async {
    final req = http.Request('GET', uri)
      ..followRedirects = false
      ..headers.addAll(_authHeaders());
    final streamed = await client.send(req).timeout(timeout);
    return http.Response.fromStream(streamed).timeout(timeout);
  }

  @override
  Future<LocalLlmHealth> probeHealth() async {
    final sw = Stopwatch()..start();
    final raw = _config.loopbackBaseUrl.trim();
    final isLoopback = AirGapGuard.isLoopbackUrl(raw);
    final client = _clientFactory();
    try {
      // 1. Check bmoe-server `/api/info` if available (reports loading -> ready -> error)
      String serverState = 'unknown';
      try {
        final infoResp = await _sendNoRedirectGet(
          client,
          _buildRootUri('/api/info'),
          timeout: const Duration(seconds: 2),
        );
        if (infoResp.statusCode >= 200 && infoResp.statusCode < 300) {
          final parsed = jsonDecode(utf8.decode(infoResp.bodyBytes));
          if (parsed is Map && parsed['state'] != null) {
            serverState = parsed['state'].toString();
            if (serverState == 'error') {
              sw.stop();
              return LocalLlmHealth(
                reachable: false,
                endpoint: _buildV1Uri('').toString(),
                airGapLoopback: isLoopback,
                latencyMs: sw.elapsedMilliseconds,
                serverState: 'error',
                error: '模型加载失败：${parsed['error'] ?? '未知错误'}',
              );
            }
            if (serverState == 'loading') {
              sw.stop();
              return LocalLlmHealth(
                reachable: true,
                endpoint: _buildV1Uri('').toString(),
                airGapLoopback: isLoopback,
                latencyMs: sw.elapsedMilliseconds,
                serverState: 'loading',
              );
            }
          }
        }
      } catch (_) {
        // Tarkh / llama-server may not expose `/api/info`; fall through to `/v1/models`.
      }

      // 2. Standard OpenAI-compatible `/v1/models`
      final modelsUri = _buildV1Uri('/models');
      final resp = await _sendNoRedirectGet(
        client,
        modelsUri,
        timeout: const Duration(seconds: 4),
      );

      if (resp.statusCode >= 200 && resp.statusCode < 300) {
        final decoded = jsonDecode(utf8.decode(resp.bodyBytes));
        final models = <String>[];
        if (decoded is Map && decoded['data'] is List) {
          for (final item in decoded['data'] as List) {
            if (item is Map && item['id'] != null) {
              models.add(item['id'].toString());
            }
          }
        }
        sw.stop();
        return LocalLlmHealth(
          reachable: true,
          endpoint: modelsUri.toString().replaceFirst('/models', ''),
          airGapLoopback: isLoopback,
          latencyMs: sw.elapsedMilliseconds,
          models: models,
          serverState: serverState == 'unknown' ? 'ready' : serverState,
        );
      }

      // 3. Fallback `/health`
      final hResp = await _sendNoRedirectGet(
        client,
        _buildRootUri('/health'),
        timeout: const Duration(seconds: 3),
      );
      sw.stop();
      if (hResp.statusCode >= 200 && hResp.statusCode < 300) {
        return LocalLlmHealth(
          reachable: true,
          endpoint: _buildV1Uri('').toString(),
          airGapLoopback: isLoopback,
          latencyMs: sw.elapsedMilliseconds,
          serverState: 'ready',
        );
      }

      return LocalLlmHealth(
        reachable: false,
        endpoint: raw,
        airGapLoopback: isLoopback,
        latencyMs: sw.elapsedMilliseconds,
        serverState: serverState,
        error: '本地服务返回 HTTP ${resp.statusCode}',
      );
    } on AirGapViolationException catch (e) {
      sw.stop();
      return LocalLlmHealth(
        reachable: false,
        endpoint: raw,
        airGapLoopback: false,
        latencyMs: sw.elapsedMilliseconds,
        error: e.message,
      );
    } catch (e) {
      sw.stop();
      return LocalLlmHealth(
        reachable: false,
        endpoint: raw,
        airGapLoopback: isLoopback,
        latencyMs: sw.elapsedMilliseconds,
        error: '未检测到本地推理服务（$raw）：$e',
      );
    } finally {
      client.close();
    }
  }

  /// Polls [probeHealth] until the managed engine finishes loading weights (`ready`)
  /// or returns an error / times out.
  Future<LocalLlmHealth> waitUntilReady({
    Duration timeout = const Duration(seconds: 90),
    Duration pollInterval = const Duration(milliseconds: 450),
  }) async {
    final deadline = DateTime.now().add(timeout);
    LocalLlmHealth last = LocalLlmHealth(
      reachable: false,
      endpoint: _config.loopbackBaseUrl,
      airGapLoopback: AirGapGuard.isLoopbackUrl(_config.loopbackBaseUrl),
      error: '等待本地引擎就绪超时',
    );
    while (DateTime.now().isBefore(deadline)) {
      last = await probeHealth();
      if (last.serverState == 'error') return last;
      if (last.reachable && last.serverState == 'ready') return last;
      await Future<void>.delayed(pollInterval);
    }
    return last;
  }

  static bool _isContextOverflowError(String code, String message) {
    final c = code.toLowerCase();
    final m = message.toLowerCase();
    return c == 'context_full' ||
        c == 'context_length_exceeded' ||
        m.contains('context_full') ||
        m.contains('exceeds the available context size') ||
        m.contains('context window') ||
        m.contains('maximum context length');
  }

  Never _throwHttpError(int statusCode, String rawBody) {
    try {
      final parsed = jsonDecode(rawBody);
      if (parsed is Map && parsed['error'] is Map) {
        final err = parsed['error'] as Map;
        final code = err['code']?.toString() ?? '';
        final message = err['message']?.toString() ?? 'HTTP $statusCode';
        if (_isContextOverflowError(code, message)) {
          throw ContextFullException(message);
        }
        throw StateError(message);
      }
    } on ContextFullException {
      rethrow;
    } on StateError {
      rethrow;
    } catch (_) {}
    throw StateError('本地推理返回 HTTP $statusCode: $rawBody');
  }

  @override
  Stream<LocalLlmChunk> streamChat(LocalLlmRequest request) async* {
    final uri = _buildV1Uri('/chat/completions');
    final client = _clientFactory();
    _activeStreamClient = client;

    final prefillTimeout = Duration(
      seconds: _config.prefillTimeoutSeconds.clamp(30, 600),
    );
    final sw = Stopwatch()..start();
    int? ttftMs;
    int estimatedTokens = 0;

    try {
      final httpReq = http.Request('POST', uri)
        ..followRedirects = false;
      httpReq.headers['Content-Type'] = 'application/json; charset=utf-8';
      httpReq.headers['Accept'] = 'text/event-stream';
      httpReq.headers.addAll(_authHeaders());
      httpReq.body = jsonEncode({
        'model': request.model,
        'messages': request.messages.map((m) => m.toJson()).toList(),
        'max_tokens': request.maxTokens,
        'temperature': request.temperature,
        'stream': true,
      });

      final streamed = await client.send(httpReq).timeout(prefillTimeout);
      if (streamed.statusCode < 200 || streamed.statusCode >= 300) {
        final errBody = await streamed.stream.bytesToString();
        _throwHttpError(streamed.statusCode, errBody);
      }

      final contentType = streamed.headers['content-type']?.toLowerCase() ?? '';
      // Support both SSE (`text/event-stream`) and plain JSON fallback responses
      if (contentType.contains('application/json') &&
          !contentType.contains('event-stream')) {
        final body = await streamed.stream.bytesToString();
        final parsed = jsonDecode(body);
        String text = '';
        if (parsed is Map) {
          if (parsed['error'] is Map) {
            final err = parsed['error'] as Map;
            final code = err['code']?.toString() ?? '';
            final message = err['message']?.toString() ?? '生成失败';
            if (_isContextOverflowError(code, message)) {
              throw ContextFullException(message);
            }
            throw StateError(message);
          }
          final choices = parsed['choices'];
          if (choices is List && choices.isNotEmpty && choices.first is Map) {
            final msg = (choices.first as Map)['message'];
            if (msg is Map && msg['content'] != null) {
              text = msg['content'].toString();
            }
          }
          final usage = parsed['usage'];
          if (usage is Map && usage['completion_tokens'] is num) {
            estimatedTokens = (usage['completion_tokens'] as num).toInt();
          }
        }
        sw.stop();
        if (estimatedTokens == 0 && text.isNotEmpty) {
          estimatedTokens = (text.length / 2).ceil();
        }
        final secs = sw.elapsedMilliseconds / 1000.0;
        final tps = secs > 0 ? estimatedTokens / secs : 0.0;
        if (text.isNotEmpty) {
          yield LocalLlmChunk(deltaText: text);
        }
        yield LocalLlmChunk(
          isDone: true,
          finishReason: 'stop',
          metrics: InferenceMetrics(
            engineLabel: displayName,
            modelName: request.model,
            ttftMs: sw.elapsedMilliseconds,
            totalMs: sw.elapsedMilliseconds,
            generatedTokens: estimatedTokens,
            tokensPerSecond: double.parse(tps.toStringAsFixed(1)),
          ),
        );
        return;
      }

      String? finishReason;
      bool sawDone = false;
      bool emittedAnyText = false;

      await for (final rawLine in streamed.stream
          .transform(utf8.decoder)
          .transform(const LineSplitter())) {
        final line = rawLine.trim();
        if (line.isEmpty || !line.startsWith('data:')) continue;
        final payload = line.substring(5).trim();
        if (payload == '[DONE]') {
          sawDone = true;
          break;
        }
        Map<dynamic, dynamic>? parsed;
        try {
          final decoded = jsonDecode(payload);
          if (decoded is Map) parsed = decoded;
        } catch (_) {
          // Ignore non-JSON heartbeat lines
          continue;
        }
        if (parsed == null) continue;

        final errObj = parsed['error'];
        if (errObj is Map) {
          final code = errObj['code']?.toString() ?? '';
          final message = errObj['message']?.toString() ?? '生成失败';
          if (!emittedAnyText && _isContextOverflowError(code, message)) {
            throw ContextFullException(message);
          }
          throw StateError(message);
        }

        final bmoe = parsed['bmoe'];
        final shouldReset = bmoe is Map && bmoe['reset'] == true;

        final choices = parsed['choices'];
        if (choices is! List || choices.isEmpty || choices.first is! Map) {
          if (shouldReset) {
            yield const LocalLlmChunk(resetContent: true);
          }
          continue;
        }
        final first = choices.first as Map;
        if (first['finish_reason'] != null) {
          finishReason = first['finish_reason'].toString();
        }
        final delta = first['delta'];
        if (delta is Map && delta['content'] != null) {
          final piece = delta['content'].toString();
          if (piece.isNotEmpty || shouldReset) {
            if (piece.isNotEmpty) {
              ttftMs ??= sw.elapsedMilliseconds;
              estimatedTokens += 1;
              emittedAnyText = true;
            }
            yield LocalLlmChunk(
              deltaText: piece,
              resetContent: shouldReset,
            );
          }
        } else if (shouldReset) {
          yield const LocalLlmChunk(resetContent: true);
        }
      }

      if (!sawDone && !emittedAnyText) {
        throw StateError('回复连接意外中断，未收到模型输出');
      }

      sw.stop();
      final decodeMs = (sw.elapsedMilliseconds - (ttftMs ?? 0)).clamp(1, 1 << 30);
      final tps =
          estimatedTokens > 0 ? (estimatedTokens * 1000.0 / decodeMs) : 0.0;
      yield LocalLlmChunk(
        isDone: true,
        finishReason: finishReason ?? 'stop',
        metrics: InferenceMetrics(
          engineLabel: displayName,
          modelName: request.model,
          ttftMs: ttftMs ?? sw.elapsedMilliseconds,
          totalMs: sw.elapsedMilliseconds,
          generatedTokens: estimatedTokens,
          tokensPerSecond: double.parse(tps.toStringAsFixed(1)),
        ),
      );
    } finally {
      if (identical(_activeStreamClient, client)) {
        _activeStreamClient = null;
      }
      client.close();
    }
  }

  @override
  void abortActiveRequest() {
    final c = _activeStreamClient;
    _activeStreamClient = null;
    c?.close();
  }
}
