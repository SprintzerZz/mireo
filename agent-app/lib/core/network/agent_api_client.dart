import 'dart:convert';

import 'package:http/http.dart' as http;

import '../models/agent_models.dart';

class ApiException implements Exception {
  ApiException(this.statusCode, this.message);

  final int statusCode;
  final String message;

  @override
  String toString() => 'ApiException($statusCode): $message';
}

class AgentApiClient {
  AgentApiClient({required String baseUrl, String? accessToken, http.Client? httpClient})
      : _baseUrl = _normalizeBaseUrl(baseUrl),
        _accessToken = accessToken,
        _http = httpClient ?? http.Client();

  String _baseUrl;
  String? _accessToken;
  final http.Client _http;

  String get baseUrl => _baseUrl;
  String? get accessToken => _accessToken;

  void updateConfig({String? baseUrl, String? accessToken}) {
    if (baseUrl != null && baseUrl.trim().isNotEmpty) {
      _baseUrl = _normalizeBaseUrl(baseUrl);
    }
    if (accessToken != null) {
      _accessToken = accessToken.isEmpty ? null : accessToken;
    }
  }

  static String _normalizeBaseUrl(String raw) {
    final trimmed = raw.trim();
    return trimmed.endsWith('/') ? trimmed.substring(0, trimmed.length - 1) : trimmed;
  }

  Map<String, String> _headers({bool jsonBody = true}) {
    final headers = <String, String>{};
    if (jsonBody) {
      headers['Content-Type'] = 'application/json; charset=utf-8';
    }
    if (_accessToken != null && _accessToken!.isNotEmpty) {
      headers['Authorization'] = 'Bearer $_accessToken';
    }
    return headers;
  }

  Uri _uri(String path, [Map<String, String>? query]) {
    final base = Uri.parse('$_baseUrl$path');
    return query == null ? base : base.replace(queryParameters: query);
  }

  dynamic _decodeResponse(http.Response resp) {
    final body = utf8.decode(resp.bodyBytes);
    if (resp.statusCode >= 200 && resp.statusCode < 300) {
      return body.isEmpty ? null : jsonDecode(body);
    }
    String detail = body;
    try {
      final parsed = jsonDecode(body);
      if (parsed is Map && parsed['detail'] != null) {
        detail = parsed['detail'].toString();
      }
    } catch (_) {}
    throw ApiException(resp.statusCode, detail);
  }

  Future<Map<String, dynamic>> health() async {
    final resp = await _http.get(_uri('/health'));
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<Map<String, dynamic>> devLogin({
    required String phone,
    required String nickname,
  }) async {
    final resp = await _http.post(
      _uri('/api/v1/auth/dev-login'),
      headers: _headers(),
      body: jsonEncode({'phone': phone, 'nickname': nickname}),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<Map<String, dynamic>> getMe() async {
    final resp = await _http.get(_uri('/api/v1/auth/me'), headers: _headers(jsonBody: false));
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<void> bindDevice({
    required String pushCid,
    required String platform,
    required String appVersion,
  }) async {
    final resp = await _http.post(
      _uri('/api/v1/devices/bind'),
      headers: _headers(),
      body: jsonEncode({
        'push_cid': pushCid,
        'platform': platform,
        'app_version': appVersion,
      }),
    );
    _decodeResponse(resp);
  }

  /// Streams SSE events (`meta` -> `delta` -> `cards` -> `done`) from `/api/v1/chat/stream`.
  Stream<SseChatEvent> streamChat({
    required String message,
    int? conversationId,
    String? preferredAgent,
  }) async* {
    final request = http.Request('POST', _uri('/api/v1/chat/stream'));
    request.headers.addAll(_headers());
    request.headers['Accept'] = 'text/event-stream';
    request.body = jsonEncode({
      'message': message,
      if (conversationId != null) 'conversation_id': conversationId,
      if (preferredAgent != null) 'preferred_agent': preferredAgent,
    });

    final streamed = await _http.send(request);
    if (streamed.statusCode < 200 || streamed.statusCode >= 300) {
      final errBody = await streamed.stream.bytesToString();
      throw ApiException(streamed.statusCode, errBody);
    }

    String currentEvent = 'message';
    final dataBuffer = StringBuffer();

    await for (final line in streamed.stream.transform(utf8.decoder).transform(const LineSplitter())) {
      if (line.isEmpty) {
        if (dataBuffer.isNotEmpty) {
          final rawData = dataBuffer.toString().trim();
          dataBuffer.clear();
          try {
            final parsed = jsonDecode(rawData);
            if (parsed is Map<String, dynamic>) {
              yield SseChatEvent(event: currentEvent, data: parsed);
            }
          } catch (_) {}
        }
        currentEvent = 'message';
        continue;
      }
      if (line.startsWith('event:')) {
        currentEvent = line.substring(6).trim();
      } else if (line.startsWith('data:')) {
        dataBuffer.writeln(line.substring(5).trim());
      }
    }
  }

  Future<List<ChatMessage>> listMessages(int conversationId) async {
    final resp = await _http.get(
      _uri('/api/v1/conversations/$conversationId/messages'),
      headers: _headers(jsonBody: false),
    );
    final raw = _decodeResponse(resp) as List<dynamic>;
    return raw.whereType<Map<String, dynamic>>().map(ChatMessage.fromJson).toList();
  }

  Future<SmsParseResult> parse12306Sms(String rawText) async {
    final resp = await _http.post(
      _uri('/api/v1/trips/parse-sms'),
      headers: _headers(),
      body: jsonEncode({'raw_text': rawText}),
    );
    return SmsParseResult.fromJson(Map<String, dynamic>.from(_decodeResponse(resp) as Map));
  }

  Future<List<TripItem>> listTrips() async {
    final resp = await _http.get(_uri('/api/v1/trips'), headers: _headers(jsonBody: false));
    final raw = _decodeResponse(resp) as List<dynamic>;
    return raw.whereType<Map<String, dynamic>>().map(TripItem.fromJson).toList();
  }

  Future<List<ReminderItem>> listReminders() async {
    final resp = await _http.get(_uri('/api/v1/reminders'), headers: _headers(jsonBody: false));
    final raw = _decodeResponse(resp) as List<dynamic>;
    return raw.whereType<Map<String, dynamic>>().map(ReminderItem.fromJson).toList();
  }

  Future<Map<String, dynamic>> submitReminderFeedback({
    required String reminderId,
    required String feedbackType,
    String note = '',
  }) async {
    final resp = await _http.post(
      _uri('/api/v1/reminders/$reminderId/feedback'),
      headers: _headers(),
      body: jsonEncode({'feedback_type': feedbackType, 'note': note}),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<UserPolicyModel> getPolicy() async {
    final resp = await _http.get(_uri('/api/v1/policy'), headers: _headers(jsonBody: false));
    return UserPolicyModel.fromJson(Map<String, dynamic>.from(_decodeResponse(resp) as Map));
  }

  Future<UserPolicyModel> patchPolicy(Map<String, dynamic> patch) async {
    final resp = await _http.patch(
      _uri('/api/v1/policy'),
      headers: _headers(),
      body: jsonEncode(patch),
    );
    return UserPolicyModel.fromJson(Map<String, dynamic>.from(_decodeResponse(resp) as Map));
  }

  Future<List<WikiPageModel>> listWiki() async {
    final resp = await _http.get(_uri('/api/v1/wiki'), headers: _headers(jsonBody: false));
    final raw = _decodeResponse(resp) as List<dynamic>;
    return raw.whereType<Map<String, dynamic>>().map(WikiPageModel.fromJson).toList();
  }

  Future<List<WikiPageModel>> searchWiki(String query, {int topK = 6}) async {
    final resp = await _http.get(
      _uri('/api/v1/wiki/search', {'q': query, 'top_k': '$topK'}),
      headers: _headers(jsonBody: false),
    );
    final raw = _decodeResponse(resp) as List<dynamic>;
    return raw.whereType<Map<String, dynamic>>().map(WikiPageModel.fromJson).toList();
  }

  Future<Map<String, dynamic>> consolidateMemory({bool forceRescan = false}) async {
    final resp = await _http.post(
      _uri('/api/v1/wiki/consolidate', {'force_rescan': '$forceRescan'}),
      headers: _headers(jsonBody: false),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<void> upsertWiki({
    required String entityType,
    required String entityKey,
    required String title,
    required String summaryMd,
    Map<String, dynamic> factsJson = const {},
  }) async {
    final resp = await _http.put(
      _uri('/api/v1/wiki/$entityType/$entityKey'),
      headers: _headers(),
      body: jsonEncode({
        'title': title,
        'summary_md': summaryMd,
        'facts_json': factsJson,
      }),
    );
    _decodeResponse(resp);
  }

  Future<void> deleteWiki(String wikiId) async {
    final resp = await _http.delete(
      _uri('/api/v1/wiki/$wikiId'),
      headers: _headers(jsonBody: false),
    );
    _decodeResponse(resp);
  }

  Future<Map<String, dynamic>> decideApproval({
    required String approvalId,
    required String decision, // APPROVED | REJECTED
  }) async {
    final resp = await _http.post(
      _uri('/api/v1/approvals/$approvalId/decide'),
      headers: _headers(),
      body: jsonEncode({'decision': decision}),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<Map<String, dynamic>> getOpeningNote() async {
    final resp = await _http.get(
      _uri('/api/v1/chat/opening-note'),
      headers: _headers(jsonBody: false),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<Map<String, dynamic>> ingestNotification({
    required String packageName,
    required String appName,
    required String title,
    required String text,
    String notificationKey = '',
  }) async {
    final resp = await _http.post(
      _uri('/api/v1/ingest/notification'),
      headers: _headers(),
      body: jsonEncode({
        'package_name': packageName,
        'app_name': appName,
        'title': title,
        'text': text,
        'notification_key': notificationKey,
      }),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<List<Map<String, dynamic>>> listSentinelAudit() async {
    final resp = await _http.get(
      _uri('/api/v1/sentinel/audit'),
      headers: _headers(jsonBody: false),
    );
    final raw = _decodeResponse(resp) as List<dynamic>;
    return raw.whereType<Map<String, dynamic>>().toList();
  }

  Future<Map<String, dynamic>> startBoximOAuth() async {
    final resp = await _http.post(
      _uri('/api/v1/connectors/boxim/start'),
      headers: _headers(jsonBody: false),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<Map<String, dynamic>> completeBoximOAuth({
    required String code,
    required String state,
  }) async {
    final resp = await _http.post(
      _uri('/api/v1/connectors/boxim/callback'),
      headers: _headers(),
      body: jsonEncode({'code': code, 'state': state}),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<void> disconnectBoxim() async {
    final resp = await _http.delete(
      _uri('/api/v1/connectors/boxim'),
      headers: _headers(jsonBody: false),
    );
    _decodeResponse(resp);
  }

  Future<Map<String, dynamic>> confirmLegalEvidence({
    required String contractId,
    required String messageId,
    required String verdict, // CONFIRMED_TARGET | OTHER_HOUSE_DISMISSED
    String riskCode = '',
    String note = '',
  }) async {
    final resp = await _http.post(
      _uri('/api/v1/legal/contracts/$contractId/evidence-confirm'),
      headers: _headers(),
      body: jsonEncode({
        'message_id': messageId,
        'verdict': verdict,
        'risk_code': riskCode,
        'note': note,
      }),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<List<CustomAgentModel>> listAgents() async {
    final resp = await _http.get(_uri('/api/v1/agents'), headers: _headers(jsonBody: false));
    final raw = _decodeResponse(resp) as List<dynamic>;
    return raw.whereType<Map<String, dynamic>>().map(CustomAgentModel.fromJson).toList();
  }

  Future<Map<String, dynamic>> getAgentCatalog() async {
    final resp = await _http.get(
      _uri('/api/v1/agents/catalog'),
      headers: _headers(jsonBody: false),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<CustomAgentModel> createAgent(Map<String, dynamic> body) async {
    final resp = await _http.post(
      _uri('/api/v1/agents'),
      headers: _headers(),
      body: jsonEncode(body),
    );
    return CustomAgentModel.fromJson(Map<String, dynamic>.from(_decodeResponse(resp) as Map));
  }

  Future<CustomAgentModel> updateAgent(String agentKey, Map<String, dynamic> patch) async {
    final resp = await _http.patch(
      _uri('/api/v1/agents/$agentKey'),
      headers: _headers(),
      body: jsonEncode(patch),
    );
    return CustomAgentModel.fromJson(Map<String, dynamic>.from(_decodeResponse(resp) as Map));
  }

  Future<void> deleteAgent(String agentKey) async {
    final resp = await _http.delete(
      _uri('/api/v1/agents/$agentKey'),
      headers: _headers(jsonBody: false),
    );
    _decodeResponse(resp);
  }

  Future<Map<String, dynamic>> runAgentBrief(String agentKey) async {
    final resp = await _http.post(
      _uri('/api/v1/agents/$agentKey/run-brief'),
      headers: _headers(jsonBody: false),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }

  Future<Map<String, dynamic>> getAgentConversation(String agentKey) async {
    final resp = await _http.get(
      _uri('/api/v1/conversations/by-agent/$agentKey'),
      headers: _headers(jsonBody: false),
    );
    return Map<String, dynamic>.from(_decodeResponse(resp) as Map);
  }
}
