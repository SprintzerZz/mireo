class CardAction {
  const CardAction({
    required this.type,
    required this.label,
    this.url,
    this.text,
    this.approvalId,
    this.reminderId,
    this.payload = const {},
  });

  final String type; // deeplink | oauth | approve | reject | prompt | feedback
  final String label;
  final String? url;
  final String? text;
  final String? approvalId;
  final String? reminderId;
  final Map<String, dynamic> payload;

  factory CardAction.fromJson(Map<String, dynamic> json) {
    return CardAction(
      type: json['type']?.toString() ?? 'prompt',
      label: json['label']?.toString() ?? '',
      url: json['url']?.toString(),
      text: json['text']?.toString(),
      approvalId: json['approval_id']?.toString(),
      reminderId: json['reminder_id']?.toString(),
      payload: (json['payload'] is Map<String, dynamic>)
          ? Map<String, dynamic>.from(json['payload'] as Map<String, dynamic>)
          : const {},
    );
  }
}

class CardPayload {
  const CardPayload({
    required this.cardId,
    required this.cardType,
    required this.agentId,
    required this.title,
    this.severity = 'INFO',
    this.data = const {},
    this.actions = const [],
    this.feedbackEnabled = false,
  });

  final String cardId;
  final String cardType;
  final String agentId;
  final String title;
  final String severity;
  final Map<String, dynamic> data;
  final List<CardAction> actions;
  final bool feedbackEnabled;

  factory CardPayload.fromJson(Map<String, dynamic> json) {
    final rawActions = json['actions'] as List<dynamic>? ?? const [];
    return CardPayload(
      cardId: json['card_id']?.toString() ?? '',
      cardType: json['card_type']?.toString() ?? 'reminder_card',
      agentId: json['agent_id']?.toString() ?? 'supervisor',
      title: json['title']?.toString() ?? '',
      severity: json['severity']?.toString() ?? 'INFO',
      data: (json['data'] is Map<String, dynamic>)
          ? Map<String, dynamic>.from(json['data'] as Map<String, dynamic>)
          : const {},
      actions: rawActions
          .whereType<Map<String, dynamic>>()
          .map(CardAction.fromJson)
          .toList(),
      feedbackEnabled: json['feedback_enabled'] == true,
    );
  }
}

class ChatMessage {
  const ChatMessage({
    required this.id,
    required this.role,
    required this.content,
    this.agentId,
    this.cards = const [],
    this.isStreaming = false,
    this.createdAt,
  });

  final String id;
  final String role; // user | assistant | proactive | system
  final String? agentId;
  final String content;
  final List<CardPayload> cards;
  final bool isStreaming;
  final DateTime? createdAt;

  ChatMessage copyWith({
    String? id,
    String? agentId,
    String? content,
    List<CardPayload>? cards,
    bool? isStreaming,
  }) {
    return ChatMessage(
      id: id ?? this.id,
      role: role,
      agentId: agentId ?? this.agentId,
      content: content ?? this.content,
      cards: cards ?? this.cards,
      isStreaming: isStreaming ?? this.isStreaming,
      createdAt: createdAt,
    );
  }

  factory ChatMessage.fromJson(Map<String, dynamic> json) {
    final rawCards = json['cards'] as List<dynamic>? ?? const [];
    return ChatMessage(
      id: json['message_id']?.toString() ?? '',
      role: json['role']?.toString() ?? 'assistant',
      agentId: json['agent_id']?.toString(),
      content: json['content']?.toString() ?? '',
      cards: rawCards
          .whereType<Map<String, dynamic>>()
          .map(CardPayload.fromJson)
          .toList(),
      createdAt: DateTime.tryParse(json['created_at']?.toString() ?? ''),
    );
  }
}

class TripItem {
  const TripItem({
    required this.id,
    required this.trainNo,
    required this.departStation,
    required this.arriveStation,
    required this.departTime,
    this.arriveTime,
    this.seatInfo = '',
    this.ticketGate = '',
    this.status = 'UPCOMING',
  });

  final String id;
  final String trainNo;
  final String departStation;
  final String arriveStation;
  final DateTime departTime;
  final DateTime? arriveTime;
  final String seatInfo;
  final String ticketGate;
  final String status;

  factory TripItem.fromJson(Map<String, dynamic> json) {
    return TripItem(
      id: json['id']?.toString() ?? '',
      trainNo: json['train_no']?.toString() ?? '',
      departStation: json['depart_station']?.toString() ?? '',
      arriveStation: json['arrive_station']?.toString() ?? '',
      departTime: DateTime.tryParse(json['depart_time']?.toString() ?? '') ??
          DateTime.now(),
      arriveTime: DateTime.tryParse(json['arrive_time']?.toString() ?? ''),
      seatInfo: json['seat_info']?.toString() ?? '',
      ticketGate: json['ticket_gate']?.toString() ?? '',
      status: json['status']?.toString() ?? 'UPCOMING',
    );
  }
}

class ReminderItem {
  const ReminderItem({
    required this.reminderId,
    required this.category,
    required this.priority,
    required this.title,
    required this.status,
    required this.triggerAt,
    this.payload = const {},
  });

  final String reminderId;
  final String category;
  final int priority;
  final String title;
  final String status;
  final DateTime triggerAt;
  final Map<String, dynamic> payload;

  factory ReminderItem.fromJson(Map<String, dynamic> json) {
    return ReminderItem(
      reminderId: json['reminder_id']?.toString() ?? '',
      category: json['category']?.toString() ?? '',
      priority: (json['priority'] as num?)?.toInt() ?? 2,
      title: json['title']?.toString() ?? '',
      status: json['status']?.toString() ?? 'PENDING',
      triggerAt: DateTime.tryParse(json['trigger_at']?.toString() ?? '') ??
          DateTime.now(),
      payload: (json['payload'] is Map<String, dynamic>)
          ? Map<String, dynamic>.from(json['payload'] as Map<String, dynamic>)
          : const {},
    );
  }
}

class UserPolicyModel {
  const UserPolicyModel({
    required this.quietStart,
    required this.quietEnd,
    required this.dailyPushCap,
    required this.trainLeadMinutes,
    required this.viewingLeadMinutes,
    required this.rentPayLeadDays,
    required this.weatherMode,
    required this.mutedCategories,
  });

  final String quietStart;
  final String quietEnd;
  final int dailyPushCap;
  final int trainLeadMinutes;
  final int viewingLeadMinutes;
  final int rentPayLeadDays;
  final String weatherMode;
  final List<String> mutedCategories;

  factory UserPolicyModel.fromJson(Map<String, dynamic> json) {
    final policy = (json['policy'] is Map<String, dynamic>)
        ? json['policy'] as Map<String, dynamic>
        : const <String, dynamic>{};
    final muted = (policy['muted_categories'] as List<dynamic>? ?? const [])
        .map((e) => e.toString())
        .toList();
    return UserPolicyModel(
      quietStart: json['quiet_start']?.toString() ?? '22:30',
      quietEnd: json['quiet_end']?.toString() ?? '07:30',
      dailyPushCap: (json['daily_push_cap'] as num?)?.toInt() ?? 3,
      trainLeadMinutes: (policy['train_lead_minutes'] as num?)?.toInt() ?? 120,
      viewingLeadMinutes:
          (policy['viewing_lead_minutes'] as num?)?.toInt() ?? 120,
      rentPayLeadDays: (policy['rent_pay_lead_days'] as num?)?.toInt() ?? 3,
      weatherMode: policy['weather_mode']?.toString() ?? 'alert_only',
      mutedCategories: muted,
    );
  }
}

class WikiPageModel {
  const WikiPageModel({
    required this.id,
    required this.entityType,
    required this.entityKey,
    required this.title,
    required this.summaryMd,
    required this.version,
    this.facts = const {},
    this.sourceTags = const [],
    this.updatedAt,
  });

  final String id;
  final String entityType;
  final String entityKey;
  final String title;
  final String summaryMd;
  final int version;
  final Map<String, dynamic> facts;
  final List<String> sourceTags;
  final DateTime? updatedAt;

  factory WikiPageModel.fromJson(Map<String, dynamic> json) {
    return WikiPageModel(
      id: json['id']?.toString() ?? '',
      entityType: json['entity_type']?.toString() ?? 'user_profile',
      entityKey: json['entity_key']?.toString() ?? '',
      title: json['title']?.toString() ?? '',
      summaryMd: json['summary_md']?.toString() ?? '',
      version: (json['version'] as num?)?.toInt() ?? 1,
      facts: (json['facts'] is Map<String, dynamic>)
          ? Map<String, dynamic>.from(json['facts'] as Map<String, dynamic>)
          : const {},
      sourceTags: (json['source_tags'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      updatedAt: DateTime.tryParse(json['updated_at']?.toString() ?? ''),
    );
  }
}

class ExternalConnectionModel {
  const ExternalConnectionModel({
    required this.provider,
    required this.status,
    required this.scopes,
  });

  final String provider;
  final String status;
  final List<String> scopes;

  factory ExternalConnectionModel.fromJson(Map<String, dynamic> json) {
    return ExternalConnectionModel(
      provider: json['provider']?.toString() ?? '',
      status: json['status']?.toString() ?? 'REVOKED',
      scopes: (json['scopes'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
    );
  }
}

class SmsParseResult {
  const SmsParseResult({
    required this.trip,
    required this.reminderId,
    required this.cards,
  });

  final TripItem trip;
  final String reminderId;
  final List<CardPayload> cards;

  factory SmsParseResult.fromJson(Map<String, dynamic> json) {
    final rawCards = json['cards'] as List<dynamic>? ?? const [];
    return SmsParseResult(
      trip: TripItem.fromJson(json['trip'] as Map<String, dynamic>),
      reminderId: json['reminder_id']?.toString() ?? '',
      cards: rawCards
          .whereType<Map<String, dynamic>>()
          .map(CardPayload.fromJson)
          .toList(),
    );
  }
}

class SseChatEvent {
  const SseChatEvent({required this.event, required this.data});

  final String event; // meta | delta | cards | done
  final Map<String, dynamic> data;
}

class CustomAgentModel {
  const CustomAgentModel({
    required this.id,
    required this.agentKey,
    required this.name,
    required this.roleTitle,
    required this.avatarIcon,
    required this.accentColor,
    required this.engineType,
    required this.systemPrompt,
    required this.capabilities,
    required this.quickPrompts,
    required this.proactiveSchedule,
    required this.isBuiltin,
    required this.isEnabled,
    this.sortOrder = 100,
  });

  final String id;
  final String agentKey;
  final String name;
  final String roleTitle;
  final String avatarIcon;
  final String accentColor;
  final String engineType;
  final String systemPrompt;
  final List<String> capabilities;
  final List<String> quickPrompts;
  final Map<String, dynamic> proactiveSchedule;
  final bool isBuiltin;
  final bool isEnabled;
  final int sortOrder;

  bool get scheduleEnabled => proactiveSchedule['enabled'] == true;
  String get scheduleTime => proactiveSchedule['daily_time']?.toString() ?? '08:00';
  String get scheduleCity => proactiveSchedule['city']?.toString() ?? '';

  factory CustomAgentModel.fromJson(Map<String, dynamic> json) {
    return CustomAgentModel(
      id: json['id']?.toString() ?? '',
      agentKey: json['agent_key']?.toString() ?? '',
      name: json['name']?.toString() ?? '专属 Agent',
      roleTitle: json['role_title']?.toString() ?? '',
      avatarIcon: json['avatar_icon']?.toString() ?? 'auto_awesome',
      accentColor: json['accent_color']?.toString() ?? '#2563EB',
      engineType: json['engine_type']?.toString() ?? 'general',
      systemPrompt: json['system_prompt']?.toString() ?? '',
      capabilities: (json['capabilities'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      quickPrompts: (json['quick_prompts'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      proactiveSchedule: (json['proactive_schedule'] is Map<String, dynamic>)
          ? Map<String, dynamic>.from(json['proactive_schedule'] as Map<String, dynamic>)
          : const {},
      isBuiltin: json['is_builtin'] == true,
      isEnabled: json['is_enabled'] != false,
      sortOrder: (json['sort_order'] as num?)?.toInt() ?? 100,
    );
  }
}

class AgentCapabilityOption {
  const AgentCapabilityOption({
    required this.id,
    required this.label,
    required this.description,
    required this.category,
  });

  final String id;
  final String label;
  final String description;
  final String category;

  factory AgentCapabilityOption.fromJson(Map<String, dynamic> json) {
    return AgentCapabilityOption(
      id: json['id']?.toString() ?? '',
      label: json['label']?.toString() ?? '',
      description: json['description']?.toString() ?? '',
      category: json['category']?.toString() ?? 'general',
    );
  }
}

class AgentTemplateModel {
  const AgentTemplateModel({
    required this.templateId,
    required this.name,
    required this.roleTitle,
    required this.avatarIcon,
    required this.accentColor,
    required this.engineType,
    required this.systemPrompt,
    required this.capabilities,
    required this.quickPrompts,
    required this.proactiveSchedule,
  });

  final String templateId;
  final String name;
  final String roleTitle;
  final String avatarIcon;
  final String accentColor;
  final String engineType;
  final String systemPrompt;
  final List<String> capabilities;
  final List<String> quickPrompts;
  final Map<String, dynamic> proactiveSchedule;

  factory AgentTemplateModel.fromJson(Map<String, dynamic> json) {
    return AgentTemplateModel(
      templateId: json['template_id']?.toString() ?? '',
      name: json['name']?.toString() ?? '',
      roleTitle: json['role_title']?.toString() ?? '',
      avatarIcon: json['avatar_icon']?.toString() ?? 'auto_awesome',
      accentColor: json['accent_color']?.toString() ?? '#2563EB',
      engineType: json['engine_type']?.toString() ?? 'general',
      systemPrompt: json['system_prompt']?.toString() ?? '',
      capabilities: (json['capabilities'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      quickPrompts: (json['quick_prompts'] as List<dynamic>? ?? const [])
          .map((e) => e.toString())
          .toList(),
      proactiveSchedule: (json['proactive_schedule'] is Map<String, dynamic>)
          ? Map<String, dynamic>.from(json['proactive_schedule'] as Map<String, dynamic>)
          : const {},
    );
  }
}
