import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';

import '../agents/agent_hub_screen.dart';
import '../../core/models/agent_models.dart';
import '../../core/state/app_store.dart';
import '../../shared/cards/agent_card_view.dart';

class ChatScreen extends StatefulWidget {
  const ChatScreen({
    super.key,
    required this.store,
    this.agentKey = 'supervisor',
    this.onEditAgent,
  });

  final AppStore store;
  final String agentKey;
  final VoidCallback? onEditAgent;

  @override
  State<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends State<ChatScreen> {
  final TextEditingController _inputCtrl = TextEditingController();
  final ScrollController _scrollCtrl = ScrollController();

  @override
  void dispose() {
    _inputCtrl.dispose();
    _scrollCtrl.dispose();
    super.dispose();
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollCtrl.hasClients) {
        _scrollCtrl.animateTo(
          _scrollCtrl.position.maxScrollExtent,
          duration: const Duration(milliseconds: 220),
          curve: Curves.easeOut,
        );
      }
    });
  }

  Future<void> _send([String? overrideText]) async {
    final text = (overrideText ?? _inputCtrl.text).trim();
    if (text.isEmpty) return;
    if (overrideText == null) _inputCtrl.clear();
    _scrollToBottom();
    await widget.store.sendMessage(text, preferredAgent: widget.agentKey);
    _scrollToBottom();
  }

  Future<void> _openUrl(String rawUrl) async {
    final uri = Uri.tryParse(rawUrl);
    if (uri == null) return;
    final launched = await launchUrl(uri, mode: LaunchMode.externalApplication);
    if (!launched && mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('无法打开链接：$rawUrl')),
      );
    }
  }

  Future<void> _showSmsImportSheet() async {
    final ctrl = TextEditingController();
    final clip = await Clipboard.getData(Clipboard.kTextPlain);
    if (clip?.text != null && clip!.text!.contains('12306')) {
      ctrl.text = clip.text!;
    }
    if (!mounted) return;

    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) {
        return Padding(
          padding: EdgeInsets.only(
            left: 20,
            right: 20,
            top: 20,
            bottom: MediaQuery.of(ctx).viewInsets.bottom + 20,
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                '粘贴 12306 出票短信一键建行程',
                style: Theme.of(ctx).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: ctrl,
                maxLines: 4,
                decoration: const InputDecoration(
                  hintText: '例如：【铁路12306】订单EA123456，您已购12月01日G31次05车02A号，北京南08:00开，杭州东12:28到，检票口10A。',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 12),
              FilledButton.icon(
                onPressed: () async {
                  final raw = ctrl.text.trim();
                  if (raw.isEmpty) return;
                  Navigator.of(ctx).pop();
                  final res = await widget.store.parse12306SmsQuick(raw);
                  _scrollToBottom();
                  if (!mounted) return;
                  if (res == null && widget.store.errorMessage != null) {
                    ScaffoldMessenger.of(context).showSnackBar(
                      SnackBar(content: Text(widget.store.errorMessage!)),
                    );
                  }
                },
                icon: const Icon(Icons.bolt_rounded),
                label: const Text('解析短信并创建发车提醒'),
              ),
            ],
          ),
        );
      },
    );
    ctrl.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final store = widget.store;
    final cs = Theme.of(context).colorScheme;
    final agent = widget.agentKey == 'supervisor' ? null : store.findAgent(widget.agentKey);
    final roomTitle = agent?.name ?? '私人总管';
    final roomMessages = store.agentMessages[widget.agentKey] ?? const <ChatMessage>[];
    final showSmsBtn = agent == null ||
        agent.capabilities.contains('sms_trip') ||
        agent.capabilities.contains('train_12306');
    final showBriefBtn = agent != null &&
        (agent.capabilities.contains('weather') ||
            agent.capabilities.contains('train_12306') ||
            agent.scheduleEnabled);

    return Scaffold(
      appBar: AppBar(
        title: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(roomTitle),
            Text(
              agent == null
                  ? '统一协调全部启用的独立 Agent'
                  : (agent.roleTitle.isNotEmpty ? agent.roleTitle : '独立专属 Agent'),
              style: Theme.of(context).textTheme.labelSmall?.copyWith(color: cs.onSurfaceVariant),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
          ],
        ),
        actions: [
          if (showBriefBtn)
            IconButton(
              tooltip: '立即生成今日分析简报',
              onPressed: () async {
                final msg = await store.runAgentBriefNow(widget.agentKey);
                _scrollToBottom();
                if (!context.mounted) return;
                ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
              },
              icon: const Icon(Icons.bolt_rounded),
            ),
          if (showSmsBtn)
            IconButton(
              tooltip: '粘贴 12306 短信建提醒',
              onPressed: _showSmsImportSheet,
              icon: const Icon(Icons.sms_outlined),
            ),
          if (widget.onEditAgent != null)
            IconButton(
              tooltip: '编辑此 Agent 设定',
              onPressed: widget.onEditAgent,
              icon: const Icon(Icons.tune_rounded),
            ),
        ],
      ),
      body: Column(
        children: [
          _QuickChipsBar(
            agent: agent,
            onTapPrompt: (p) => _send(p),
            onTapSms: _showSmsImportSheet,
          ),
          Expanded(
            child: roomMessages.isEmpty
                ? _EmptyWelcome(
                    agent: agent,
                    openingNote: store.openingNote,
                    onQuickPrompt: (p) => _send(p),
                  )
                : ListView.builder(
                    controller: _scrollCtrl,
                    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                    itemCount: roomMessages.length,
                    itemBuilder: (context, index) {
                      final msg = roomMessages[index];
                      return _MessageBubble(
                        message: msg,
                        store: store,
                        onOpenUrl: _openUrl,
                        onPrompt: (p) => _send(p),
                        onToast: (t) {
                          if (!mounted) return;
                          ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(t)));
                        },
                      );
                    },
                  ),
          ),
          Container(
            decoration: BoxDecoration(
              color: cs.surface,
              border: Border(top: BorderSide(color: cs.outlineVariant)),
            ),
            padding: const EdgeInsets.fromLTRB(12, 8, 12, 12),
            child: SafeArea(
              top: false,
              child: Row(
                children: [
                  Expanded(
                    child: TextField(
                      controller: _inputCtrl,
                      minLines: 1,
                      maxLines: 4,
                      textInputAction: TextInputAction.send,
                      onSubmitted: (_) => _send(),
                      decoration: InputDecoration(
                        hintText: '问高铁/天气、贴 12306 短信、或审查租房合同…',
                        filled: true,
                        fillColor: cs.surfaceContainerHighest,
                        contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                        border: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(22),
                          borderSide: BorderSide.none,
                        ),
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  IconButton.filled(
                    onPressed: store.isSending ? null : () => _send(),
                    icon: store.isSending
                        ? const SizedBox(
                            width: 18,
                            height: 18,
                            child: CircularProgressIndicator(strokeWidth: 2),
                          )
                        : const Icon(Icons.arrow_upward_rounded),
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _QuickChipsBar extends StatelessWidget {
  const _QuickChipsBar({
    required this.agent,
    required this.onTapPrompt,
    required this.onTapSms,
  });

  final CustomAgentModel? agent;
  final ValueChanged<String> onTapPrompt;
  final VoidCallback onTapSms;

  @override
  Widget build(BuildContext context) {
    if (agent != null && agent!.quickPrompts.isNotEmpty) {
      return SizedBox(
        height: 46,
        child: ListView(
          scrollDirection: Axis.horizontal,
          padding: const EdgeInsets.symmetric(horizontal: 12),
          children: [
            if (agent!.capabilities.contains('sms_trip')) ...[
              ActionChip(
                avatar: const Icon(Icons.sms_outlined, size: 16),
                label: const Text('导入 12306 短信'),
                onPressed: onTapSms,
              ),
              const SizedBox(width: 8),
            ],
            ...agent!.quickPrompts.map(
              (p) => Padding(
                padding: const EdgeInsets.only(right: 8),
                child: ActionChip(
                  avatar: Icon(agentIconData(agent!.avatarIcon), size: 16),
                  label: Text(p.length > 18 ? '${p.substring(0, 18)}…' : p),
                  onPressed: () => onTapPrompt(p),
                ),
              ),
            ),
          ],
        ),
      );
    }

    return SizedBox(
      height: 46,
      child: ListView(
        scrollDirection: Axis.horizontal,
        padding: const EdgeInsets.symmetric(horizontal: 12),
        children: [
          ActionChip(
            avatar: const Icon(Icons.sms_outlined, size: 16),
            label: const Text('导入 12306 短信'),
            onPressed: onTapSms,
          ),
          const SizedBox(width: 8),
          ActionChip(
            avatar: const Icon(Icons.train_outlined, size: 16),
            label: const Text('查北京→杭州高铁+天气'),
            onPressed: () => onTapPrompt('明天帮我查北京到杭州的高铁，顺便看下杭州天气'),
          ),
          const SizedBox(width: 8),
          ActionChip(
            avatar: const Icon(Icons.gavel_outlined, size: 16),
            label: const Text('查租房合同风险'),
            onPressed: () => onTapPrompt('帮我检查一下我在租房 App 里的合同押金与聊天记录冲突'),
          ),
          const SizedBox(width: 8),
          ActionChip(
            avatar: const Icon(Icons.hub_outlined, size: 16),
            label: const Text('跨 Agent 看房联查'),
            onPressed: () => onTapPrompt('周六去杭州看房，帮我查租房合同押金风险，再查北京到杭州高铁和天气'),
          ),
          const SizedBox(width: 8),
          ActionChip(
            avatar: const Icon(Icons.touch_app_outlined, size: 16),
            label: const Text('手机长手：看屏幕'),
            onPressed: () => onTapPrompt('帮我看看手机当前屏幕上是什么'),
          ),
        ],
      ),
    );
  }
}

class _EmptyWelcome extends StatelessWidget {
  const _EmptyWelcome({
    required this.agent,
    required this.openingNote,
    required this.onQuickPrompt,
  });

  final CustomAgentModel? agent;
  final Map<String, dynamic>? openingNote;
  final ValueChanged<String> onQuickPrompt;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final accent = agent != null ? parseAccentColor(agent!.accentColor, cs.primary) : cs.primary;
    final title = agent != null
        ? '你好，我是你的「${agent!.name}」'
        : (openingNote?['has_note'] == true ? '私人总管 · 主动近况' : '你好，我是你的私人总管');
    final greeting = agent != null
        ? (agent!.roleTitle.isNotEmpty
            ? '${agent!.roleTitle}\n\n本聊天室仅由我专职负责，上下文独立保存，并按需读取你的长期记忆。'
            : '本聊天室仅由我专职负责，直接向我下达任务即可。')
        : (openingNote?['greeting']?.toString() ??
            '我可以自动协调你创建的全部独立 Agent 为你查 12306、看天气、审查合同风险，并在你确认后替你操作手机应用。');
    final prompts = agent != null
        ? agent!.quickPrompts
        : (openingNote?['suggested_prompts'] as List<dynamic>? ?? const [])
            .map((e) => e.toString())
            .toList();

    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              agent != null ? agentIconData(agent!.avatarIcon) : Icons.auto_awesome_rounded,
              size: 48,
              color: accent,
            ),
            const SizedBox(height: 12),
            Text(
              title,
              textAlign: TextAlign.center,
              style: Theme.of(context).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 10),
            Container(
              padding: const EdgeInsets.all(14),
              decoration: BoxDecoration(
                color: accent.withAlpha(28),
                borderRadius: BorderRadius.circular(14),
              ),
              child: Text(
                greeting,
                style: Theme.of(context).textTheme.bodyMedium?.copyWith(height: 1.5),
              ),
            ),
            if (prompts.isNotEmpty) ...[
              const SizedBox(height: 14),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                alignment: WrapAlignment.center,
                children: prompts
                    .map(
                      (p) => ActionChip(
                        label: Text(p.length > 26 ? '${p.substring(0, 26)}…' : p),
                        onPressed: () => onQuickPrompt(p),
                      ),
                    )
                    .toList(),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class _MessageBubble extends StatelessWidget {
  const _MessageBubble({
    required this.message,
    required this.store,
    required this.onOpenUrl,
    required this.onPrompt,
    required this.onToast,
  });

  final ChatMessage message;
  final AppStore store;
  final ValueChanged<String> onOpenUrl;
  final ValueChanged<String> onPrompt;
  final ValueChanged<String> onToast;

  @override
  Widget build(BuildContext context) {
    final isUser = message.role == 'user';
    final cs = Theme.of(context).colorScheme;

    return Align(
      alignment: isUser ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        constraints: BoxConstraints(maxWidth: MediaQuery.of(context).size.width * 0.88),
        margin: const EdgeInsets.only(bottom: 14),
        child: Column(
          crossAxisAlignment: isUser ? CrossAxisAlignment.end : CrossAxisAlignment.start,
          children: [
            if (!isUser)
              Padding(
                padding: const EdgeInsets.only(left: 4, bottom: 4),
                child: Text(
                  store.resolveAgentName(message.agentId),
                  style: Theme.of(context).textTheme.labelSmall?.copyWith(color: cs.primary),
                ),
              ),
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
              decoration: BoxDecoration(
                color: isUser ? cs.primary : cs.surfaceContainerLow,
                borderRadius: BorderRadius.circular(16),
              ),
              child: message.content.isEmpty && message.isStreaming
                  ? const SizedBox(
                      width: 24,
                      height: 16,
                      child: LinearProgressIndicator(),
                    )
                  : SelectableText(
                      message.content,
                      style: TextStyle(
                        color: isUser ? cs.onPrimary : cs.onSurface,
                        height: 1.45,
                      ),
                    ),
            ),
            ...message.cards.map(
              (card) => AgentCardView(
                card: card,
                approvalStates: store.approvalStates,
                evidenceConfirmStates: store.evidenceConfirmStates,
                onOpenUrl: onOpenUrl,
                onPrompt: onPrompt,
                onApprove: (id) async {
                  final msg = await store.decideApproval(approvalId: id, decision: 'APPROVED');
                  if (msg != null) onToast(msg);
                },
                onReject: (id) async {
                  final msg = await store.decideApproval(approvalId: id, decision: 'REJECTED');
                  if (msg != null) onToast(msg);
                },
                onFeedback: (remId, fbType) async {
                  final msg = await store.submitFeedback(
                    reminderId: remId,
                    feedbackType: fbType,
                  );
                  if (msg != null) onToast(msg);
                },
                onConfirmEvidence: (cid, msgId, verdict, riskCode) async {
                  final msg = await store.confirmLegalEvidence(
                    contractId: cid,
                    messageId: msgId,
                    verdict: verdict,
                    riskCode: riskCode,
                  );
                  onToast(msg);
                },
                onHandoff: (targetKey, forwardMessage) async {
                  await store.openAgentRoom(targetKey);
                  if (!context.mounted) return;
                  Navigator.of(context).pushReplacement(
                    MaterialPageRoute<void>(
                      builder: (_) => AnimatedBuilder(
                        animation: store,
                        builder: (ctx, __) => ChatScreen(
                          store: store,
                          agentKey: targetKey,
                          onEditAgent: targetKey == 'supervisor'
                              ? null
                              : () {
                                  final a = store.findAgent(targetKey);
                                  if (a != null) {
                                    showAgentEditorSheet(ctx, store: store, existing: a);
                                  }
                                },
                        ),
                      ),
                    ),
                  );
                  store.sendMessage(forwardMessage, preferredAgent: targetKey);
                },
              ),
            ),
          ],
        ),
      ),
    );
  }
}
