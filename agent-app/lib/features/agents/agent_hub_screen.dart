import 'package:flutter/material.dart';

import '../../core/models/agent_models.dart';
import '../../core/state/app_store.dart';
import '../chat/chat_screen.dart';

IconData agentIconData(String iconName) {
  switch (iconName) {
    case 'gavel':
      return Icons.gavel_rounded;
    case 'train':
      return Icons.train_rounded;
    case 'smartphone':
      return Icons.touch_app_rounded;
    case 'work':
      return Icons.work_outline_rounded;
    case 'school':
      return Icons.school_outlined;
    case 'fitness':
      return Icons.fitness_center_rounded;
    case 'savings':
      return Icons.savings_outlined;
    case 'health':
      return Icons.favorite_outline_rounded;
    default:
      return Icons.auto_awesome_rounded;
  }
}

Color parseAccentColor(String hex, Color fallback) {
  final clean = hex.replaceAll('#', '').trim();
  if (clean.length == 6) {
    final val = int.tryParse('FF$clean', radix: 16);
    if (val != null) return Color(val);
  }
  return fallback;
}

String capabilityShortLabel(String cap) {
  switch (cap) {
    case 'weather':
      return '每日天气';
    case 'train_12306':
      return '12306查票';
    case 'sms_trip':
      return '短信行程';
    case 'contract_text_audit':
      return '合同条款审查';
    case 'boxim_legal':
      return '租房四维取证';
    case 'device_hand':
      return '手机长手';
    case 'memory_wiki':
      return '记忆Wiki';
    default:
      return cap;
  }
}

class AgentHubScreen extends StatelessWidget {
  const AgentHubScreen({super.key, required this.store});

  final AppStore store;

  Future<void> _openChatRoom(BuildContext context, String agentKey) async {
    await store.openAgentRoom(agentKey);
    if (!context.mounted) return;
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => AnimatedBuilder(
          animation: store,
          builder: (ctx, __) => ChatScreen(
            store: store,
            agentKey: agentKey,
            onEditAgent: agentKey == 'supervisor'
                ? null
                : () {
                    final a = store.findAgent(agentKey);
                    if (a != null) {
                      showAgentEditorSheet(ctx, store: store, existing: a);
                    }
                  },
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final greeting = store.openingNote?['greeting']?.toString() ??
        '统一协调你创建的全部独立 Agent，也可点进任意专属 Agent 进行独立任务对话。';
    final enabledCount = store.agents.where((a) => a.isEnabled).length;

    return Scaffold(
      appBar: AppBar(
        title: const Text('私人总管'),
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: 10),
            child: FilledButton.tonalIcon(
              onPressed: () => showAgentEditorSheet(context, store: store),
              icon: const Icon(Icons.add_rounded, size: 18),
              label: const Text('新建 Agent'),
            ),
          ),
        ],
      ),
      body: RefreshIndicator(
        onRefresh: store.refreshAll,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(14, 8, 14, 24),
          children: [
            // Supervisor Hero Card
            Container(
              decoration: BoxDecoration(
                gradient: LinearGradient(
                  colors: [cs.primary, cs.primary.withAlpha(205)],
                  begin: Alignment.topLeft,
                  end: Alignment.bottomRight,
                ),
                borderRadius: BorderRadius.circular(18),
              ),
              padding: const EdgeInsets.all(16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      CircleAvatar(
                        backgroundColor: cs.onPrimary.withAlpha(40),
                        child: Icon(Icons.auto_awesome_rounded, color: cs.onPrimary),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              '私人总管（统一调度中枢）',
                              style: Theme.of(context).textTheme.titleMedium?.copyWith(
                                    color: cs.onPrimary,
                                    fontWeight: FontWeight.w700,
                                  ),
                            ),
                            Text(
                              '已接管 $enabledCount / ${store.agents.length} 个独立专属 Agent',
                              style: Theme.of(context).textTheme.labelMedium?.copyWith(
                                    color: cs.onPrimary.withAlpha(220),
                                  ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  Text(
                    greeting,
                    maxLines: 3,
                    overflow: TextOverflow.ellipsis,
                    style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                          color: cs.onPrimary.withAlpha(235),
                          height: 1.45,
                        ),
                  ),
                  const SizedBox(height: 14),
                  FilledButton.icon(
                    style: FilledButton.styleFrom(
                      backgroundColor: cs.surface,
                      foregroundColor: cs.primary,
                    ),
                    onPressed: () => _openChatRoom(context, 'supervisor'),
                    icon: const Icon(Icons.chat_bubble_outline_rounded, size: 18),
                    label: const Text('进入总管统一对话'),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 18),
            Row(
              children: [
                Text(
                  '我的专属 Agent（${store.agents.length}）',
                  style: Theme.of(context).textTheme.titleMedium?.copyWith(
                        fontWeight: FontWeight.w700,
                      ),
                ),
                const Spacer(),
                Text(
                  '点击卡片进入独立对话',
                  style: Theme.of(context).textTheme.labelSmall?.copyWith(
                        color: cs.outline,
                      ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            if (store.agents.isEmpty)
              Card(
                child: Padding(
                  padding: const EdgeInsets.all(20),
                  child: Column(
                    children: [
                      const Text('尚未加载专属 Agent，下拉刷新或点击右上角新建。'),
                      const SizedBox(height: 10),
                      OutlinedButton.icon(
                        onPressed: store.refreshAgents,
                        icon: const Icon(Icons.refresh_rounded),
                        label: const Text('刷新 Agent 列表'),
                      ),
                    ],
                  ),
                ),
              )
            else
              ...store.agents.map(
                (agent) => _AgentCard(
                  agent: agent,
                  onOpen: () => _openChatRoom(context, agent.agentKey),
                  onToggle: (val) => store.toggleAgentEnabled(agent, val),
                  onEdit: () => showAgentEditorSheet(context, store: store, existing: agent),
                  onRunBrief: () async {
                    final msg = await store.runAgentBriefNow(agent.agentKey);
                    if (!context.mounted) return;
                    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
                    await _openChatRoom(context, agent.agentKey);
                  },
                ),
              ),
          ],
        ),
      ),
    );
  }
}

class _AgentCard extends StatelessWidget {
  const _AgentCard({
    required this.agent,
    required this.onOpen,
    required this.onToggle,
    required this.onEdit,
    required this.onRunBrief,
  });

  final CustomAgentModel agent;
  final VoidCallback onOpen;
  final ValueChanged<bool> onToggle;
  final VoidCallback onEdit;
  final VoidCallback onRunBrief;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final accent = parseAccentColor(agent.accentColor, cs.primary);
    final hasDailyBrief = agent.capabilities.contains('weather') ||
        agent.capabilities.contains('train_12306') ||
        agent.scheduleEnabled;

    return Card(
      margin: const EdgeInsets.only(bottom: 12),
      elevation: 0,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: BorderSide(
          color: agent.isEnabled ? accent.withAlpha(90) : cs.outlineVariant,
        ),
      ),
      child: InkWell(
        borderRadius: BorderRadius.circular(16),
        onTap: onOpen,
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  CircleAvatar(
                    radius: 22,
                    backgroundColor: accent.withAlpha(32),
                    child: Icon(agentIconData(agent.avatarIcon), color: accent),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Flexible(
                              child: Text(
                                agent.name,
                                style: Theme.of(context).textTheme.titleMedium?.copyWith(
                                      fontWeight: FontWeight.w700,
                                    ),
                              ),
                            ),
                            if (!agent.isBuiltin) ...[
                              const SizedBox(width: 6),
                              Container(
                                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                decoration: BoxDecoration(
                                  color: accent.withAlpha(28),
                                  borderRadius: BorderRadius.circular(6),
                                ),
                                child: Text(
                                  '自建',
                                  style: Theme.of(context)
                                      .textTheme
                                      .labelSmall
                                      ?.copyWith(color: accent, fontWeight: FontWeight.w600),
                                ),
                              ),
                            ],
                          ],
                        ),
                        const SizedBox(height: 2),
                        Text(
                          agent.roleTitle,
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: Theme.of(context).textTheme.bodySmall?.copyWith(
                                color: cs.onSurfaceVariant,
                              ),
                        ),
                      ],
                    ),
                  ),
                  Switch(
                    value: agent.isEnabled,
                    onChanged: onToggle,
                  ),
                ],
              ),
              const SizedBox(height: 10),
              Wrap(
                spacing: 6,
                runSpacing: 6,
                children: [
                  ...agent.capabilities.map(
                    (c) => Container(
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                      decoration: BoxDecoration(
                        color: cs.surfaceContainerHighest,
                        borderRadius: BorderRadius.circular(8),
                      ),
                      child: Text(
                        capabilityShortLabel(c),
                        style: Theme.of(context).textTheme.labelSmall,
                      ),
                    ),
                  ),
                  if (agent.scheduleEnabled)
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                      decoration: BoxDecoration(
                        color: accent.withAlpha(24),
                        borderRadius: BorderRadius.circular(8),
                      ),
                      child: Text(
                        '每日 ${agent.scheduleTime} ${agent.scheduleCity.isNotEmpty ? agent.scheduleCity : '自动巡检'}',
                        style: Theme.of(context).textTheme.labelSmall?.copyWith(color: accent),
                      ),
                    ),
                ],
              ),
              const SizedBox(height: 10),
              Row(
                children: [
                  FilledButton.tonalIcon(
                    onPressed: onOpen,
                    icon: const Icon(Icons.forum_outlined, size: 16),
                    label: const Text('独立对话'),
                  ),
                  if (hasDailyBrief) ...[
                    const SizedBox(width: 8),
                    OutlinedButton.icon(
                      onPressed: onRunBrief,
                      icon: const Icon(Icons.bolt_rounded, size: 16),
                      label: const Text('今日分析'),
                    ),
                  ],
                  const Spacer(),
                  IconButton(
                    tooltip: '编辑 Agent',
                    onPressed: onEdit,
                    icon: const Icon(Icons.tune_rounded),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}

Future<void> showAgentEditorSheet(
  BuildContext context, {
  required AppStore store,
  CustomAgentModel? existing,
}) async {
  await showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    builder: (ctx) => _AgentEditorSheet(store: store, existing: existing),
  );
}

class _AgentEditorSheet extends StatefulWidget {
  const _AgentEditorSheet({required this.store, this.existing});

  final AppStore store;
  final CustomAgentModel? existing;

  @override
  State<_AgentEditorSheet> createState() => _AgentEditorSheetState();
}

class _AgentEditorSheetState extends State<_AgentEditorSheet> {
  late final TextEditingController _nameCtrl;
  late final TextEditingController _roleCtrl;
  late final TextEditingController _promptCtrl;
  late final TextEditingController _timeCtrl;
  late final TextEditingController _cityCtrl;

  String _icon = 'auto_awesome';
  String _color = '#2563EB';
  String _engineType = 'general';
  final Set<String> _selectedCaps = {'memory_wiki'};
  bool _scheduleEnabled = false;
  bool _saving = false;

  static const _icons = [
    ('gavel', '法律'),
    ('train', '出行'),
    ('smartphone', '手机'),
    ('auto_awesome', '通用'),
    ('work', '职场'),
    ('school', '学习'),
    ('savings', '理财'),
    ('fitness', '健康'),
  ];

  static const _colors = ['#2563EB', '#D97706', '#059669', '#7C3AED', '#DC2626', '#0891B2'];

  static const _fallbackCaps = [
    AgentCapabilityOption(id: 'weather', label: '实时天气与穿衣建议', description: '', category: 'life'),
    AgentCapabilityOption(id: 'train_12306', label: '12306 高铁车次与行程', description: '', category: 'life'),
    AgentCapabilityOption(id: 'sms_trip', label: '12306 短信解析提醒', description: '', category: 'life'),
    AgentCapabilityOption(id: 'contract_text_audit', label: '合同文本条款法律审查', description: '', category: 'legal'),
    AgentCapabilityOption(id: 'boxim_legal', label: '租房 App 四维取证', description: '', category: 'legal'),
    AgentCapabilityOption(id: 'device_hand', label: 'Android 手机长手', description: '', category: 'device'),
    AgentCapabilityOption(id: 'memory_wiki', label: '共享个人记忆 Wiki', description: '', category: 'memory'),
  ];

  @override
  void initState() {
    super.initState();
    final ex = widget.existing;
    _nameCtrl = TextEditingController(text: ex?.name ?? '');
    _roleCtrl = TextEditingController(text: ex?.roleTitle ?? '');
    _promptCtrl = TextEditingController(text: ex?.systemPrompt ?? '');
    _timeCtrl = TextEditingController(text: ex?.scheduleTime ?? '08:00');
    _cityCtrl = TextEditingController(text: ex?.scheduleCity ?? '杭州');
    if (ex != null) {
      _icon = ex.avatarIcon;
      _color = ex.accentColor;
      _engineType = ex.engineType;
      _selectedCaps
        ..clear()
        ..addAll(ex.capabilities);
      _scheduleEnabled = ex.scheduleEnabled;
    }
  }

  @override
  void dispose() {
    _nameCtrl.dispose();
    _roleCtrl.dispose();
    _promptCtrl.dispose();
    _timeCtrl.dispose();
    _cityCtrl.dispose();
    super.dispose();
  }

  void _applyTemplate(AgentTemplateModel tpl) {
    setState(() {
      _nameCtrl.text = tpl.name;
      _roleCtrl.text = tpl.roleTitle;
      _promptCtrl.text = tpl.systemPrompt;
      _icon = tpl.avatarIcon;
      _color = tpl.accentColor;
      _engineType = tpl.engineType;
      _selectedCaps
        ..clear()
        ..addAll(tpl.capabilities);
      _scheduleEnabled = tpl.proactiveSchedule['enabled'] == true;
      _timeCtrl.text = tpl.proactiveSchedule['daily_time']?.toString() ?? '08:00';
      _cityCtrl.text = tpl.proactiveSchedule['city']?.toString() ?? '杭州';
    });
  }

  Future<void> _save() async {
    final name = _nameCtrl.text.trim();
    if (name.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('请先填写 Agent 名称')),
      );
      return;
    }
    setState(() => _saving = true);
    final payload = <String, dynamic>{
      'name': name,
      'role_title': _roleCtrl.text.trim(),
      'avatar_icon': _icon,
      'accent_color': _color,
      'engine_type': _engineType,
      'system_prompt': _promptCtrl.text.trim(),
      'capabilities': _selectedCaps.toList(),
      'proactive_schedule': {
        'enabled': _scheduleEnabled,
        'daily_time': _timeCtrl.text.trim().isEmpty ? '08:00' : _timeCtrl.text.trim(),
        'city': _cityCtrl.text.trim(),
        'task_type': _selectedCaps.contains('weather') || _selectedCaps.contains('train_12306')
            ? 'daily_weather_and_trip'
            : 'daily_custom_brief',
      },
    };
    final result = widget.existing == null
        ? await widget.store.createNewAgent(payload)
        : await widget.store.editAgent(widget.existing!.agentKey, payload);
    if (!mounted) return;
    setState(() => _saving = false);
    if (result != null) {
      Navigator.of(context).pop();
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(widget.existing == null ? '已创建「${result.name}」' : '已保存「${result.name}」')),
      );
    } else if (widget.store.errorMessage != null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(widget.store.errorMessage!)),
      );
    }
  }

  Future<void> _delete() async {
    final ex = widget.existing;
    if (ex == null) return;
    await widget.store.removeAgent(ex.agentKey);
    if (!mounted) return;
    Navigator.of(context).pop();
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text('已删除「${ex.name}」')),
    );
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final caps = widget.store.capabilityCatalog.isNotEmpty
        ? widget.store.capabilityCatalog
        : _fallbackCaps;

    return Padding(
      padding: EdgeInsets.only(
        left: 18,
        right: 18,
        top: 16,
        bottom: MediaQuery.of(context).viewInsets.bottom + 20,
      ),
      child: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Text(
                  widget.existing == null ? '在私人总管下新建独立 Agent' : '编辑 Agent 设定',
                  style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
                ),
                const Spacer(),
                IconButton(
                  onPressed: () => Navigator.of(context).pop(),
                  icon: const Icon(Icons.close_rounded),
                ),
              ],
            ),
            if (widget.existing == null && widget.store.agentTemplates.isNotEmpty) ...[
              const SizedBox(height: 6),
              Text('一键套用场景模板', style: Theme.of(context).textTheme.labelMedium),
              const SizedBox(height: 6),
              Wrap(
                spacing: 8,
                runSpacing: 6,
                children: widget.store.agentTemplates
                    .map(
                      (tpl) => ActionChip(
                        avatar: Icon(agentIconData(tpl.avatarIcon), size: 16),
                        label: Text(tpl.name),
                        onPressed: () => _applyTemplate(tpl),
                      ),
                    )
                    .toList(),
              ),
              const SizedBox(height: 12),
            ],
            TextField(
              controller: _nameCtrl,
              decoration: const InputDecoration(
                labelText: 'Agent 名称',
                hintText: '例如：合同法律顾问、杭州出行助手、英语口语教练',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: _roleCtrl,
              decoration: const InputDecoration(
                labelText: '负责的任务简介',
                hintText: '例如：专门审查租房/劳务合同风险，或每天看天气分析12306行程',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: _promptCtrl,
              maxLines: 3,
              decoration: const InputDecoration(
                labelText: '专属人设与工作指令（System Prompt）',
                hintText: '告诉这个 Agent 它应该用什么身份、按什么步骤分析问题…',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 12),
            Text('挂载技能与工具（可多选）', style: Theme.of(context).textTheme.labelLarge),
            const SizedBox(height: 6),
            Wrap(
              spacing: 8,
              runSpacing: 6,
              children: caps
                  .map(
                    (c) => FilterChip(
                      label: Text(c.label),
                      selected: _selectedCaps.contains(c.id),
                      onSelected: (sel) {
                        setState(() {
                          if (sel) {
                            _selectedCaps.add(c.id);
                          } else {
                            _selectedCaps.remove(c.id);
                          }
                        });
                      },
                    ),
                  )
                  .toList(),
            ),
            const SizedBox(height: 12),
            Text('图标与卡片主题色', style: Theme.of(context).textTheme.labelLarge),
            const SizedBox(height: 6),
            Wrap(
              spacing: 8,
              runSpacing: 6,
              children: _icons
                  .map(
                    (item) => ChoiceChip(
                      avatar: Icon(agentIconData(item.$1), size: 16),
                      label: Text(item.$2),
                      selected: _icon == item.$1,
                      onSelected: (_) => setState(() => _icon = item.$1),
                    ),
                  )
                  .toList(),
            ),
            const SizedBox(height: 8),
            Row(
              children: _colors.map((hex) {
                final c = parseAccentColor(hex, cs.primary);
                final active = _color == hex;
                return Padding(
                  padding: const EdgeInsets.only(right: 10),
                  child: GestureDetector(
                    onTap: () => setState(() => _color = hex),
                    child: CircleAvatar(
                      radius: 14,
                      backgroundColor: c,
                      child: active ? const Icon(Icons.check, size: 16, color: Colors.white) : null,
                    ),
                  ),
                );
              }).toList(),
            ),
            const SizedBox(height: 12),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('开启每日自动巡检 / 主动简报'),
              subtitle: const Text('到点自动看天气、分析 12306 行程并推送提醒'),
              value: _scheduleEnabled,
              onChanged: (v) => setState(() => _scheduleEnabled = v),
            ),
            if (_scheduleEnabled) ...[
              Row(
                children: [
                  Expanded(
                    child: TextField(
                      controller: _timeCtrl,
                      decoration: const InputDecoration(
                        labelText: '每日时间 (HH:MM)',
                        hintText: '08:00',
                        border: OutlineInputBorder(),
                      ),
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: TextField(
                      controller: _cityCtrl,
                      decoration: const InputDecoration(
                        labelText: '关注城市',
                        hintText: '杭州 / 北京',
                        border: OutlineInputBorder(),
                      ),
                    ),
                  ),
                ],
              ),
            ],
            const SizedBox(height: 16),
            FilledButton.icon(
              onPressed: _saving ? null : _save,
              icon: _saving
                  ? const SizedBox(
                      width: 16,
                      height: 16,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.check_rounded),
              label: Text(widget.existing == null ? '创建并加入私人总管团队' : '保存修改'),
            ),
            if (widget.existing != null && !widget.existing!.isBuiltin) ...[
              const SizedBox(height: 8),
              TextButton.icon(
                onPressed: _saving ? null : _delete,
                icon: Icon(Icons.delete_outline_rounded, color: cs.error),
                label: Text('删除这个自定义 Agent', style: TextStyle(color: cs.error)),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
