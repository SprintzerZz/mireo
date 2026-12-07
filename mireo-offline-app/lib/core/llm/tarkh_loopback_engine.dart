import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import '../models/offline_models.dart';
import 'air_gap_guard.dart';
import 'local_llm_engine.dart';

/// Connects to an on-device OpenAI-compatible local inference server
/// (Tarkh v1.1.0 `quanta_core` on `http://127.0.0.1:18099/v1` or `llama-server`).
/// Enforces [AirGapGuard] so prompts never leave the phone when strict loopback mode is enabled.
class TarkhLoopbackEngine implements LocalLlmEngine {
  TarkhLoopbackEngine({
    required LocalEngineConfig config,
    http.Client Function()? clientFactory,
  })  : _config = config,
        _clientFactory = clientFactory ?? http.Client.new;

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

  Uri _buildRootHealthUri() {
    final v1 = _buildV1Uri('');
    final str = v1.toString();
    final root = str.endsWith('/v1') ? str.substring(0, str.length - 3) : str;
    return Uri.parse('$root/health');
  }

  @override
  Future<LocalLlmHealth> probeHealth() async {
    final sw = Stopwatch()..start();
    final raw = _config.loopbackBaseUrl.trim();
    final isLoopback = AirGapGuard.isLoopbackUrl(raw);
    final client = _clientFactory();
    try {
      final modelsUri = _buildV1Uri('/models');
      final resp = await client.get(
        modelsUri,
        headers: const {'Authorization': 'Bearer tarkh-local'},
      ).timeout(const Duration(seconds: 4));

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
        );
      }

      final healthUri = _buildRootHealthUri();
      final hResp = await client.get(healthUri).timeout(const Duration(seconds: 3));
      sw.stop();
      if (hResp.statusCode >= 200 && hResp.statusCode < 300) {
        return LocalLlmHealth(
          reachable: true,
          endpoint: _buildV1Uri('').toString(),
          airGapLoopback: isLoopback,
          latencyMs: sw.elapsedMilliseconds,
        );
      }

      return LocalLlmHealth(
        reachable: false,
        endpoint: raw,
        airGapLoopback: isLoopback,
        latencyMs: sw.elapsedMilliseconds,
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

  @override
  Stream<LocalLlmChunk> streamChat(LocalLlmRequest request) async* {
    final uri = _buildV1Uri('/chat/completions');
    final client = _clientFactory();
    _activeStreamClient = client;

    final sw = Stopwatch()..start();
    int? ttftMs;
    int estimatedTokens = 0;

    try {
      final httpReq = http.Request('POST', uri);
      httpReq.headers['Content-Type'] = 'application/json; charset=utf-8';
      httpReq.headers['Accept'] = 'text/event-stream';
      httpReq.headers['Authorization'] = 'Bearer tarkh-local';
      httpReq.body = jsonEncode({
        'model': request.model,
        'messages': request.messages.map((m) => m.toJson()).toList(),
        'max_tokens': request.maxTokens,
        'temperature': request.temperature,
        'stream': true,
      });

      final streamed = await client.send(httpReq).timeout(const Duration(seconds: 25));
      if (streamed.statusCode < 200 || streamed.statusCode >= 300) {
        final errBody = await streamed.stream.bytesToString();
        throw StateError('本地推理返回 HTTP ${streamed.statusCode}: $errBody');
      }

      final contentType = streamed.headers['content-type']?.toLowerCase() ?? '';
      // Support both SSE (`text/event-stream`) and plain JSON fallback responses
      if (contentType.contains('application/json') &&
          !contentType.contains('event-stream')) {
        final body = await streamed.stream.bytesToString();
        final parsed = jsonDecode(body);
        String text = '';
        if (parsed is Map) {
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
      await for (final rawLine
          in streamed.stream.transform(utf8.decoder).transform(const LineSplitter())) {
        final line = rawLine.trim();
        if (line.isEmpty || !line.startsWith('data:')) continue;
        final payload = line.substring(5).trim();
        if (payload == '[DONE]') {
          break;
        }
        try {
          final parsed = jsonDecode(payload);
          if (parsed is! Map) continue;
          final choices = parsed['choices'];
          if (choices is! List || choices.isEmpty || choices.first is! Map) continue;
          final first = choices.first as Map;
          if (first['finish_reason'] != null) {
            finishReason = first['finish_reason'].toString();
          }
          final delta = first['delta'];
          if (delta is Map && delta['content'] != null) {
            final piece = delta['content'].toString();
            if (piece.isNotEmpty) {
              ttftMs ??= sw.elapsedMilliseconds;
              estimatedTokens += 1;
              yield LocalLlmChunk(deltaText: piece);
            }
          }
        } catch (_) {
          // Ignore non-JSON heartbeat lines
        }
      }

      sw.stop();
      final decodeMs = (sw.elapsedMilliseconds - (ttftMs ?? 0)).clamp(1, 1 << 30);
      final tps = estimatedTokens > 0 ? (estimatedTokens * 1000.0 / decodeMs) : 0.0;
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
