import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../config/app_config.dart';
import '../device/android_hand_bridge.dart';
import '../models/agent_models.dart';
import '../network/agent_api_client.dart';
import '../network/notification_ws_service.dart';

class AppStore extends ChangeNotifier {
  AppStore()
      : api = AgentApiClient(baseUrl: AppConfig.defaultBaseUrl),
        _ws = NotificationWsService(),
        handBridge = AndroidHandBridge();

  static const _kBaseUrlKey = 'pa_base_url';
  static const _kTokenKey = 'pa_access_token';
  static const _kUserIdKey = 'pa_user_id';
  static const _kNicknameKey = 'pa_nickname';

  final AgentApiClient api;
  final NotificationWsService _ws;
  final AndroidHandBridge handBridge;

  bool initialized = false;
  bool loading = false;
  String? errorMessage;
  String? liveBannerText;
  String? pendingOpenAgentKey;
  String? _queuedDeepLink;

  String baseUrl = AppConfig.defaultBaseUrl;
  String? accessToken;
  String? userId;
  String? nickname;

  String activeAgentKey = 'supervisor';
  final Map<String, int?> agentConversationIds = {};
  final Map<String, List<ChatMessage>> agentMessages = {};
  bool isSending = false;

  int? get activeConversationId => agentConversationIds[activeAgentKey];
  set activeConversationId(int? value) => agentConversationIds[activeAgentKey] = value;

  List<ChatMessage> get messages => agentMessages.putIfAbsent(activeAgentKey, () => <ChatMessage>[]);

  List<CustomAgentModel> agents = [];
  List<AgentCapabilityOption> capabilityCatalog = [];
  List<AgentTemplateModel> agentTemplates = [];

  List<TripItem> trips = [];
  List<ReminderItem> reminders = [];
  UserPolicyModel? policy;
  List<WikiPageModel> wikiPages = [];
  List<ExternalConnectionModel> connections = [];
  List<Map<String, dynamic>> sentinelAudits = [];
  Map<String, dynamic>? openingNote;
  final Map<String, String> approvalStates = {}; // approvalId -> APPROVED|REJECTED
  final Map<String, String> evidenceConfirmStates = {}; // "contractId:messageId" -> verdict

  bool get isLoggedIn => accessToken != null && accessToken!.isNotEmpty;

  Future<void> init() async {
    final prefs = await SharedPreferences.getInstance();
    baseUrl = prefs.getString(_kBaseUrlKey) ?? AppConfig.defaultBaseUrl;
    accessToken = prefs.getString(_kTokenKey);
    userId = prefs.getString(_kUserIdKey);
    nickname = prefs.getString(_kNicknameKey);
    api.updateConfig(baseUrl: baseUrl, accessToken: accessToken);
    initialized = true;
    notifyListeners();

    handBridge.startDeepLinkListener(handleIncomingDeepLink);
    final initialLink = await handBridge.getInitialDeepLink();
    if (initialLink != null && initialLink.isNotEmpty) {
      await handleIncomingDeepLink(initialLink);
    }

    if (isLoggedIn) {
      _connectWs();
      await refreshAll();
      await _flushQueuedDeepLink();
    }
  }

  String? consumePendingOpenAgentKey() {
    final k = pendingOpenAgentKey;
    pendingOpenAgentKey = null;
    return k;
  }

  Future<void> handleIncomingDeepLink(String rawUri) async {
    if (!isLoggedIn) {
      _queuedDeepLink = rawUri;
      return;
    }
    final uri = Uri.tryParse(rawUri);
    if (uri == null || uri.scheme != 'personalagent') return;

    if (uri.host == 'oauth' && uri.path.contains('callback')) {
      final code = uri.queryParameters['code']?.trim() ?? '';
      final state = uri.queryParameters['state']?.trim() ?? '';
      if (code.isNotEmpty) {
        final msg = await bindBoximWithCode(code: code, state: state);
        liveBannerText = msg;
        notifyListeners();
      }
      return;
    }

    if (uri.host == 'review' && uri.path.contains('contract')) {
      final cid = uri.queryParameters['contract_id']?.trim() ?? '';
      final cno = uri.queryParameters['contract_no']?.trim() ?? '';
      final targetAgent = findAgent('legal_agent')?.agentKey ?? 'legal_agent';
      await openAgentRoom(targetAgent);
      pendingOpenAgentKey = targetAgent;
      notifyListeners();
      final label = cid.isNotEmpty ? '合同 #$cid' : (cno.isNotEmpty ? '合同 $cno' : '租房合同');
      await sendMessage(
        '帮我审查我在 anyujia 租房 App 里的 $label，重点检查房东信用、房源与合同差异、霸王条款及聊天口头承诺冲突。',
        preferredAgent: targetAgent,
      );
    }
  }

  Future<void> _flushQueuedDeepLink() async {
    if (_queuedDeepLink != null && isLoggedIn) {
      final raw = _queuedDeepLink!;
      _queuedDeepLink = null;
      await handleIncomingDeepLink(raw);
    }
  }

  Future<void> updateServerUrl(String url) async {
    final clean = url.trim();
    if (clean.isEmpty) return;
    baseUrl = clean;
    api.updateConfig(baseUrl: baseUrl);
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_kBaseUrlKey, baseUrl);
    if (isLoggedIn) _connectWs();
    notifyListeners();
  }

  Future<bool> devLogin({
    required String serverUrl,
    required String phone,
    required String nicknameInput,
  }) async {
    loading = true;
    errorMessage = null;
    notifyListeners();
    try {
      await updateServerUrl(serverUrl);
      final data = await api.devLogin(phone: phone, nickname: nicknameInput);
      accessToken = data['access_token']?.toString();
      userId = data['user_id']?.toString();
      nickname = data['nickname']?.toString();
      api.updateConfig(accessToken: accessToken);

      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_kTokenKey, accessToken!);
      await prefs.setString(_kUserIdKey, userId!);
      await prefs.setString(_kNicknameKey, nickname!);

      _connectWs();
      await refreshAll();
      await _flushQueuedDeepLink();
      return true;
    } catch (e) {
      errorMessage = '登录失败：$e';
      return false;
    } finally {
      loading = false;
      notifyListeners();
    }
  }

  Future<void> logout() async {
    _ws.disconnect();
    accessToken = null;
    userId = null;
    nickname = null;
    activeAgentKey = 'supervisor';
    agentConversationIds.clear();
    agentMessages.clear();
    agents = [];
    trips = [];
    reminders = [];
    wikiPages = [];
    connections = [];
    policy = null;
    api.updateConfig(accessToken: '');

    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_kTokenKey);
    await prefs.remove(_kUserIdKey);
    await prefs.remove(_kNicknameKey);
    notifyListeners();
  }

  void _connectWs() {
    if (!isLoggedIn) return;
    handBridge.refreshPermissions().then((_) {
      _ws.connect(
        baseUrl: baseUrl,
        token: accessToken!,
        deviceId: 'flutter_${userId ?? '0'}',
        platform: handBridge.isAndroid ? 'android' : 'other',
        capabilities: handBridge.activeCapabilities,
        onEvent: (event) async {
          if (event['event'] == 'proactive_reminder') {
            liveBannerText = event['title']?.toString() ?? '收到一条新的秘书主动提醒';
            notifyListeners();
            refreshRemindersAndTrips();
          } else if (event['event'] == 'device_command') {
            final cmdId = event['cmd_id']?.toString() ?? '';
            final command = event['command']?.toString() ?? '';
            final params = event['params'] is Map
                ? Map<String, dynamic>.from(event['params'] as Map)
                : <String, dynamic>{};
            final result = await handBridge.executeCommand(command, params);
            _ws.sendJson({
              'type': 'device_command_result',
              'cmd_id': cmdId,
              'ok': result['ok'] == true,
              'data': result['data'] ?? const {},
              'error': result['error'],
            });
          }
        },
      );
      handBridge.startNotificationCapture((notif) async {
        try {
          await api.ingestNotification(
            packageName: notif['package_name']?.toString() ?? '',
            appName: notif['app_name']?.toString() ?? '',
            title: notif['title']?.toString() ?? '',
            text: notif['text']?.toString() ?? '',
            notificationKey: notif['notification_key']?.toString() ?? '',
          );
        } catch (_) {}
      });
    });
  }

  Future<void> refreshHandPermissions() async {
    await handBridge.refreshPermissions();
    _ws.updateCapabilities(handBridge.activeCapabilities);
    notifyListeners();
  }

  void clearLiveBanner() {
    liveBannerText = null;
    notifyListeners();
  }

  Future<void> refreshAll() async {
    if (!isLoggedIn) return;
    try {
      final me = await api.getMe();
      final rawConns = me['connections'] as List<dynamic>? ?? const [];
      connections = rawConns
          .whereType<Map<String, dynamic>>()
          .map(ExternalConnectionModel.fromJson)
          .toList();
      await Future.wait([
        refreshAgents(),
        refreshRemindersAndTrips(),
        refreshWiki(),
        refreshOpeningNoteAndAudit(),
      ]);
    } catch (e) {
      errorMessage = '同步数据失败：$e';
    }
    notifyListeners();
  }

  Future<void> refreshOpeningNoteAndAudit() async {
    if (!isLoggedIn) return;
    try {
      final results = await Future.wait([
        api.getOpeningNote(),
        api.listSentinelAudit(),
      ]);
      openingNote = results[0] as Map<String, dynamic>;
      sentinelAudits = results[1] as List<Map<String, dynamic>>;
      notifyListeners();
    } catch (_) {}
  }

  Future<void> refreshRemindersAndTrips() async {
    if (!isLoggedIn) return;
    final results = await Future.wait([
      api.listTrips(),
      api.listReminders(),
      api.getPolicy(),
    ]);
    trips = results[0] as List<TripItem>;
    reminders = results[1] as List<ReminderItem>;
    policy = results[2] as UserPolicyModel;
    notifyListeners();
  }

  Future<void> refreshWiki() async {
    if (!isLoggedIn) return;
    wikiPages = await api.listWiki();
    notifyListeners();
  }

  Future<void> refreshAgents() async {
    if (!isLoggedIn) return;
    try {
      final results = await Future.wait([
        api.listAgents(),
        if (capabilityCatalog.isEmpty || agentTemplates.isEmpty) api.getAgentCatalog(),
      ]);
      agents = results[0] as List<CustomAgentModel>;
      if (results.length > 1) {
        final cat = results[1] as Map<String, dynamic>;
        final rawCaps = cat['capabilities'] as List<dynamic>? ?? const [];
        final rawTpls = cat['templates'] as List<dynamic>? ?? const [];
        capabilityCatalog = rawCaps
            .whereType<Map<String, dynamic>>()
            .map(AgentCapabilityOption.fromJson)
            .toList();
        agentTemplates = rawTpls
            .whereType<Map<String, dynamic>>()
            .map(AgentTemplateModel.fromJson)
            .toList();
      }
      notifyListeners();
    } catch (_) {}
  }

  CustomAgentModel? findAgent(String agentKey) {
    for (final a in agents) {
      if (a.agentKey == agentKey) return a;
    }
    return null;
  }

  String resolveAgentName(String? agentKey) {
    if (agentKey == null || agentKey.isEmpty || agentKey == 'supervisor') return '私人总管';
    if (agentKey == 'memory_command') return '记忆管家';
    final found = findAgent(agentKey);
    if (found != null) return found.name;
    switch (agentKey) {
      case 'secretary_agent':
        return '私人助手';
      case 'legal_agent':
        return '法律顾问';
      case 'device_hand_agent':
        return '手机长手';
      default:
        return agentKey;
    }
  }

  Future<void> openAgentRoom(String agentKey) async {
    activeAgentKey = agentKey;
    agentMessages.putIfAbsent(agentKey, () => <ChatMessage>[]);
    notifyListeners();
    if (!isLoggedIn) return;
    try {
      final data = await api.getAgentConversation(agentKey);
      final cid = int.tryParse(data['conversation_id']?.toString() ?? '');
      if (cid != null) {
        agentConversationIds[agentKey] = cid;
      }
      final rawMsgs = data['messages'] as List<dynamic>? ?? const [];
      agentMessages[agentKey] = rawMsgs
          .whereType<Map<String, dynamic>>()
          .map(ChatMessage.fromJson)
          .toList();
      notifyListeners();
    } catch (_) {}
  }

  Future<CustomAgentModel?> createNewAgent(Map<String, dynamic> body) async {
    try {
      final created = await api.createAgent(body);
      await refreshAgents();
      return created;
    } catch (e) {
      errorMessage = '创建 Agent 失败：$e';
      notifyListeners();
      return null;
    }
  }

  Future<CustomAgentModel?> editAgent(String agentKey, Map<String, dynamic> patch) async {
    try {
      final updated = await api.updateAgent(agentKey, patch);
      await refreshAgents();
      return updated;
    } catch (e) {
      errorMessage = '更新 Agent 失败：$e';
      notifyListeners();
      return null;
    }
  }

  Future<void> toggleAgentEnabled(CustomAgentModel agent, bool enabled) async {
    await editAgent(agent.agentKey, {'is_enabled': enabled});
  }

  Future<void> removeAgent(String agentKey) async {
    await api.deleteAgent(agentKey);
    agentMessages.remove(agentKey);
    agentConversationIds.remove(agentKey);
    if (activeAgentKey == agentKey) {
      activeAgentKey = 'supervisor';
    }
    await refreshAgents();
  }

  Future<String> runAgentBriefNow(String agentKey) async {
    try {
      final res = await api.runAgentBrief(agentKey);
      final summary = res['summary']?.toString() ?? '巡检完成';
      final rawCards = res['cards'] as List<dynamic>? ?? const [];
      final parsedCards = rawCards
          .whereType<Map<String, dynamic>>()
          .map(CardPayload.fromJson)
          .toList();
      final list = agentMessages.putIfAbsent(agentKey, () => <ChatMessage>[]);
      list.add(
        ChatMessage(
          id: 'brief_${DateTime.now().millisecondsSinceEpoch}',
          role: 'assistant',
          agentId: agentKey,
          content: summary,
          cards: parsedCards,
          createdAt: DateTime.now(),
        ),
      );
      await refreshRemindersAndTrips();
      notifyListeners();
      return res['title']?.toString() ?? '已生成每日简报';
    } catch (e) {
      return '执行巡检失败：$e';
    }
  }

  Future<List<WikiPageModel>> searchWiki(String query) async {
    if (!isLoggedIn || query.trim().isEmpty) return wikiPages;
    return api.searchWiki(query.trim());
  }

  Future<String> consolidateMemoryNow() async {
    try {
      final rep = await api.consolidateMemory();
      await refreshWiki();
      await refreshRemindersAndTrips();
      return '记忆整理完成：扫描 ${rep['messages_scanned']} 条消息，更新 ${rep['wiki_pages_updated']} 张实体页';
    } catch (e) {
      return '记忆整理失败：$e';
    }
  }

  Future<void> sendMessage(String text, {String? preferredAgent}) async {
    final trimmed = text.trim();
    if (trimmed.isEmpty || isSending) return;

    final targetKey = preferredAgent ?? activeAgentKey;
    final sendPreferred = targetKey == 'supervisor' ? null : targetKey;
    final roomMessages = agentMessages.putIfAbsent(targetKey, () => <ChatMessage>[]);

    isSending = true;
    errorMessage = null;
    roomMessages.add(
      ChatMessage(
        id: 'local_u_${DateTime.now().millisecondsSinceEpoch}',
        role: 'user',
        content: trimmed,
        createdAt: DateTime.now(),
      ),
    );
    final assistantIndex = roomMessages.length;
    roomMessages.add(
      ChatMessage(
        id: 'local_a_${DateTime.now().millisecondsSinceEpoch}',
        role: 'assistant',
        agentId: targetKey,
        content: '',
        isStreaming: true,
        createdAt: DateTime.now(),
      ),
    );
    notifyListeners();

    try {
      final stream = api.streamChat(
        message: trimmed,
        conversationId: agentConversationIds[targetKey],
        preferredAgent: sendPreferred,
      );
      await for (final evt in stream) {
        final cur = roomMessages[assistantIndex];
        if (evt.event == 'meta') {
          final cid = int.tryParse(evt.data['conversation_id']?.toString() ?? '');
          if (cid != null) agentConversationIds[targetKey] = cid;
          roomMessages[assistantIndex] = cur.copyWith(
            id: evt.data['message_id']?.toString() ?? cur.id,
            agentId: evt.data['agent_id']?.toString() ?? cur.agentId,
          );
        } else if (evt.event == 'delta') {
          final delta = evt.data['text']?.toString() ?? '';
          roomMessages[assistantIndex] = cur.copyWith(content: cur.content + delta);
        } else if (evt.event == 'cards') {
          final rawCards = evt.data['cards'] as List<dynamic>? ?? const [];
          final parsed = rawCards
              .whereType<Map<String, dynamic>>()
              .map(CardPayload.fromJson)
              .toList();
          roomMessages[assistantIndex] = cur.copyWith(cards: parsed);
        } else if (evt.event == 'done') {
          roomMessages[assistantIndex] = cur.copyWith(isStreaming: false);
        }
        notifyListeners();
      }
      if (roomMessages[assistantIndex].isStreaming) {
        roomMessages[assistantIndex] = roomMessages[assistantIndex].copyWith(isStreaming: false);
      }
      // Refresh trips/reminders/wiki in background in case secretary parsed SMS
      refreshRemindersAndTrips();
      refreshWiki();
    } catch (e) {
      roomMessages[assistantIndex] = roomMessages[assistantIndex].copyWith(
        content: '请求失败，请检查后端连接：$e',
        isStreaming: false,
      );
    } finally {
      isSending = false;
      notifyListeners();
    }
  }

  Future<SmsParseResult?> parse12306SmsQuick(String rawText) async {
    errorMessage = null;
    try {
      final res = await api.parse12306Sms(rawText);
      messages.add(
        ChatMessage(
          id: 'sms_${DateTime.now().millisecondsSinceEpoch}',
          role: 'assistant',
          agentId: 'secretary_agent',
          content:
              '已快捷解析 12306 行程 ${res.trip.trainNo}（${res.trip.departStation}→${res.trip.arriveStation}），并自动设置发车前提醒与更新个人 Wiki。',
          cards: res.cards,
          createdAt: DateTime.now(),
        ),
      );
      await refreshRemindersAndTrips();
      await refreshWiki();
      return res;
    } catch (e) {
      errorMessage = '短信解析失败：$e';
      notifyListeners();
      return null;
    }
  }

  Future<String?> submitFeedback({
    required String reminderId,
    required String feedbackType,
  }) async {
    try {
      final res = await api.submitReminderFeedback(
        reminderId: reminderId,
        feedbackType: feedbackType,
      );
      await refreshRemindersAndTrips();
      final updated = res['updated_policy'] as Map<String, dynamic>?;
      if (feedbackType == 'remind_earlier' && updated != null) {
        return '已学习你的偏好：发车提醒已调整为提前 ${updated['train_lead_minutes']} 分钟';
      }
      if (feedbackType == 'mute_category') return '已降低此类提醒频率';
      if (feedbackType == 'snooze') return '已延后 30 分钟再次提醒';
      return '已标记处理';
    } catch (e) {
      return '提交反馈失败：$e';
    }
  }

  Future<String?> decideApproval({
    required String approvalId,
    required String decision,
  }) async {
    try {
      final res = await api.decideApproval(approvalId: approvalId, decision: decision);
      approvalStates[approvalId] = decision;
      refreshOpeningNoteAndAudit();
      notifyListeners();
      final exec = res['execution_result'] as Map<String, dynamic>?;
      if (exec != null) {
        return exec['ok'] == true
            ? '已确认并在 Android 手机端执行完成'
            : '已确认，但手机执行返回：${exec['message'] ?? exec['error']}';
      }
      return decision == 'APPROVED' ? '已确认执行' : '已取消该操作';
    } catch (e) {
      return '操作失败：$e';
    }
  }

  Future<void> saveWikiPage({
    required String entityType,
    required String entityKey,
    required String title,
    required String summaryMd,
    Map<String, dynamic> factsJson = const {},
  }) async {
    await api.upsertWiki(
      entityType: entityType,
      entityKey: entityKey,
      title: title,
      summaryMd: summaryMd,
      factsJson: factsJson,
    );
    await refreshWiki();
  }

  Future<void> removeWikiPage(String wikiId) async {
    await api.deleteWiki(wikiId);
    await refreshWiki();
  }

  Future<void> updatePolicy(Map<String, dynamic> patch) async {
    policy = await api.patchPolicy(patch);
    notifyListeners();
  }

  Future<String> bindBoximWithCode({required String code, required String state}) async {
    try {
      await api.completeBoximOAuth(code: code, state: state);
      await refreshAll();
      return 'anyujia 租房 App 授权连接成功';
    } catch (e) {
      return 'anyujia 租房 App 授权失败：$e';
    }
  }

  Future<void> revokeBoximConnection() async {
    await api.disconnectBoxim();
    await refreshAll();
  }

  Future<String> confirmLegalEvidence({
    required String contractId,
    required String messageId,
    required String verdict,
    String riskCode = '',
  }) async {
    try {
      final res = await api.confirmLegalEvidence(
        contractId: contractId,
        messageId: messageId,
        verdict: verdict,
        riskCode: riskCode,
      );
      evidenceConfirmStates['$contractId:$messageId'] = verdict;
      refreshWiki();
      notifyListeners();
      return res['label']?.toString() ??
          (verdict == 'CONFIRMED_TARGET' ? '已确认属于本套房源' : '已排除为其他房源对话');
    } catch (e) {
      return '证据确认失败：$e';
    }
  }

  @override
  void dispose() {
    handBridge.dispose();
    _ws.disconnect();
    super.dispose();
  }
}
