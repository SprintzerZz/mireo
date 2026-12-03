import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:personal_agent_app/core/models/agent_models.dart';
import 'package:personal_agent_app/core/state/app_store.dart';
import 'package:personal_agent_app/features/agents/agent_hub_screen.dart';
import 'package:personal_agent_app/shared/cards/agent_card_view.dart';

void main() {
  test('CardPayload parses backend JSON contract accurately', () {
    final json = <String, dynamic>{
      'card_id': 'card_1001',
      'card_type': 'train_plan_card',
      'agent_id': 'secretary_agent',
      'title': '12306 车次 · 北京 → 杭州 (2026-11-26)',
      'severity': 'INFO',
      'data': {
        'source': '12306-mcp',
        'trains': [
          {'train_no': 'G31', 'depart': '08:00', 'arrive': '12:28', 'second_class': '有'},
        ],
      },
      'actions': [
        {
          'type': 'deeplink',
          'label': '跳转 12306 购票/确认',
          'url': 'https://kyfw.12306.cn/otn/leftTicket/init',
        },
      ],
      'feedback_enabled': false,
    };

    final card = CardPayload.fromJson(json);
    expect(card.cardType, 'train_plan_card');
    expect(card.actions.length, 1);
    expect(card.actions.first.type, 'deeplink');
  });

  testWidgets('AgentCardView renders train card and triggers deeplink callback', (tester) async {
    String? openedUrl;
    const card = CardPayload(
      cardId: 'card_1',
      cardType: 'train_plan_card',
      agentId: 'secretary_agent',
      title: '12306 车次 · 北京 → 杭州',
      data: {
        'source': '12306-mcp',
        'trains': [
          {'train_no': 'G31', 'depart': '08:00', 'arrive': '12:28', 'second_class': '有'},
        ],
      },
      actions: [
        CardAction(type: 'deeplink', label: '跳转 12306', url: 'railway12306://'),
      ],
    );

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: AgentCardView(
            card: card,
            approvalStates: const {},
            onOpenUrl: (u) => openedUrl = u,
            onPrompt: (_) {},
            onApprove: (_) {},
            onReject: (_) {},
            onFeedback: (_, __) {},
          ),
        ),
      ),
    );

    expect(find.text('G31'), findsOneWidget);
    await tester.tap(find.text('跳转 12306'));
    expect(openedUrl, 'railway12306://');
  });

  testWidgets('AgentHubScreen renders Supervisor and custom Agents list', (tester) async {
    final store = AppStore();
    store.agents = [
      CustomAgentModel.fromJson({
        'id': '1',
        'agent_key': 'ag_legal01',
        'name': '租房法律顾问',
        'role_title': '专注租房合同条款风险分析',
        'avatar_icon': 'gavel',
        'accent_color': '#D97706',
        'engine_type': 'legal',
        'system_prompt': '审查合同',
        'capabilities': ['contract_text_audit', 'boxim_legal'],
        'quick_prompts': ['帮我审合同'],
        'proactive_schedule': {'enabled': false},
        'is_builtin': false,
        'is_enabled': true,
      }),
      CustomAgentModel.fromJson({
        'id': '2',
        'agent_key': 'secretary_agent',
        'name': '私人助手',
        'role_title': '每天看天气与分析 12306 行程',
        'avatar_icon': 'train',
        'accent_color': '#2563EB',
        'engine_type': 'secretary',
        'system_prompt': '看天气和行程',
        'capabilities': ['weather', 'train_12306'],
        'quick_prompts': ['今天简报'],
        'proactive_schedule': {'enabled': true, 'daily_time': '08:00', 'city': '杭州'},
        'is_builtin': true,
        'is_enabled': true,
      }),
    ];

    await tester.pumpWidget(
      MaterialApp(home: AgentHubScreen(store: store)),
    );

    expect(find.text('私人总管（统一调度中枢）'), findsOneWidget);
    expect(find.text('新建 Agent'), findsOneWidget);
    expect(find.text('租房法律顾问'), findsOneWidget);
    expect(find.text('私人助手'), findsOneWidget);
    expect(find.text('每日 08:00 杭州'), findsOneWidget);
  });

  testWidgets('AgentCardView renders multi-house legal card with sub-landlord badge and confirmation actions',
      (tester) async {
    String? confirmedCid;
    String? confirmedMsgId;
    String? confirmedVerdict;

    const card = CardPayload(
      cardId: 'card_legal_multi',
      cardType: 'legal_risk_card',
      agentId: 'legal_agent',
      title: '四维租房风险报告 · 发现 2 处关注项',
      severity: 'HIGH',
      data: {
        'contract_id': '500',
        'landlord_credit': {
          'isVerifiedLandlord': true,
          'maskedName': '赵**',
          'suspectedSubLandlord': true,
          'totalHouseCount': 4,
          'activeHouseCount': 3,
          'confirmedReports': 0,
          'reviewCount': 0,
        },
        'chat_message_count': 1,
        'chat_attribution': {
          'excludedOtherHouseCount': 2,
          'ambiguousCount': 1,
        },
        'risks': [
          {
            'risk_code': 'CHAT_VS_CONTRACT_DEPOSIT_CONFLICT',
            'level': 'MEDIUM',
            'title': '【待核实·疑似跨房源】房东曾承诺可退押金，与当前合同「没收押金」冲突',
            'conclusion': '此条聊天记录未绑定明确房源卡片，请确认。',
            'chat_quote': '房东(消息#25·未绑定房源/待核实)：放心，提前15天说好就全额退押金。',
            'needs_confirmation': true,
            'attribution_status': 'AMBIGUOUS_MULTI_HOUSE',
            'evidence_message_id': '9105',
            'context_messages': ['[房源卡片: 滨江区江景802一居]', '房东：放心，提前15天说好就全额退押金。'],
          },
        ],
      },
    );

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: AgentCardView(
              card: card,
              approvalStates: const {},
              onOpenUrl: (_) {},
              onPrompt: (_) {},
              onApprove: (_) {},
              onReject: (_) {},
              onFeedback: (_, __) {},
              onConfirmEvidence: (cid, mid, verdict, _) {
                confirmedCid = cid;
                confirmedMsgId = mid;
                confirmedVerdict = verdict;
              },
            ),
          ),
        ),
      ),
    );

    expect(find.text('疑似职业二房东 (名下4套)'), findsOneWidget);
    expect(find.text('已隔离其他房源 2 条'), findsOneWidget);
    expect(find.text('待核实归属 1 条'), findsOneWidget);
    expect(find.text('待核实'), findsOneWidget);
    await tester.tap(find.text('确认是本套房'));
    expect(confirmedCid, '500');
    expect(confirmedMsgId, '9105');
    expect(confirmedVerdict, 'CONFIRMED_TARGET');
  });

  testWidgets('AgentCardView renders agent_handoff_card and triggers onHandoff callback',
      (tester) async {
    String? targetKey;
    String? forwardMsg;

    const card = CardPayload(
      cardId: 'card_handoff_1',
      cardType: 'agent_handoff_card',
      agentId: 'secretary_agent',
      title: '建议转交给【租房法律顾问】处理',
      severity: 'INFO',
      data: {
        'source_agent_key': 'secretary_agent',
        'source_agent_name': '出行助手',
        'target_agent_key': 'legal_agent',
        'target_agent_name': '租房法律顾问',
        'original_message': '帮我审查一下安寓家租房合同的押金有没有坑',
        'reason': '当前专属智能体【出行助手】未获授租房合同与房东私聊审查权限。',
      },
      actions: [
        CardAction(
          type: 'handoff',
          label: '转交给【租房法律顾问】',
          payload: {
            'target_agent_key': 'legal_agent',
            'target_agent_name': '租房法律顾问',
            'message': '帮我审查一下安寓家租房合同的押金有没有坑',
          },
        ),
      ],
    );

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: AgentCardView(
            card: card,
            approvalStates: const {},
            onOpenUrl: (_) {},
            onPrompt: (_) {},
            onApprove: (_) {},
            onReject: (_) {},
            onFeedback: (_, __) {},
            onHandoff: (tk, msg) {
              targetKey = tk;
              forwardMsg = msg;
            },
          ),
        ),
      ),
    );

    expect(find.text('建议转交给【租房法律顾问】处理'), findsOneWidget);
    expect(find.text('出行助手'), findsOneWidget);
    expect(find.text('租房法律顾问'), findsOneWidget);
    await tester.tap(find.text('转交给【租房法律顾问】'));
    expect(targetKey, 'legal_agent');
    expect(forwardMsg, '帮我审查一下安寓家租房合同的押金有没有坑');
  });
}
