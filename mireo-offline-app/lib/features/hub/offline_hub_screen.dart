import 'package:flutter/material.dart';

import '../../core/models/offline_models.dart';
import '../../core/state/offline_app_store.dart';
import '../chat/offline_chat_screen.dart';

IconData offlineAgentIcon(String iconName) {
  switch (iconName) {
    case 'train':
      return Icons.train_rounded;
    case 'gavel':
      return Icons.gavel_rounded;
    case 'code':
      return Icons.terminal_rounded;
    case 'book':
      return Icons.menu_book_rounded;
    case 'health':
      return Icons.favorite_outline_rounded;
    default:
      return Icons.verified_user_outlined;
  }
}

class OfflineHubScreen extends StatelessWidget {
  const OfflineHubScreen({
    super.key,
    required this.store,
    required this.onJumpToEngineTab,
  });

  final OfflineAppStore store;
  final VoidCallback onJumpToEngineTab;

  Future<void> _openRoom(BuildContext context, OfflineAgent agent) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => AnimatedBuilder(
          animation: store,
          builder: (_, __) => OfflineChatScreen(
            store: store,
            agentKey: agent.agentKey,
          ),
        ),
      ),
    );
  }

  Future<void> _showCreateAgentDialog(BuildContext context) async {
    final nameCtrl = TextEditingController();
    final roleCtrl = TextEditingController();
    final promptCtrl = TextEditingController(
      text: '你是运行在手机本地的隐私专属助手，请围绕我的需求给出清晰、直接的回答。',
    );
    var selectedIcon = 'book';
    final selectedCaps = <String>{'local_wiki', 'general'};

    await showDialog<void>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setState) => AlertDialog(
          title: const Text('新建本地专属 Agent'),
          content: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                TextField(
                  controller: nameCtrl,
                  decoration: const InputDecoration(
                    labelText: '名称（如：私密日记教练）',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 10),
                TextField(
                  controller: roleCtrl,
                  decoration: const InputDecoration(
                    labelText: '定位简介',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 10),
                TextField(
                  controller: promptCtrl,
                  maxLines: 3,
                  decoration: const InputDecoration(
                    labelText: '本地系统提示词',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 12),
                Wrap(
                  spacing: 6,
                  runSpacing: 6,
                  children: [
                    for (final entry in const [
                      ('local_wiki', '本地记忆检索'),
                      ('sms_trip', '12306 短信解析'),
                      ('contract_audit', '合同条款审查'),
                    ])
                      FilterChip(
                        label: Text(entry.$2),
                        selected: selectedCaps.contains(entry.$1),
                        onSelected: (v) {
                          setState(() {
                            if (v) {
                              selectedCaps.add(entry.$1);
                            } else {
                              selectedCaps.remove(entry.$1);
                            }
                          });
                        },
                      ),
                  ],
                ),
                const SizedBox(height: 10),
                Wrap(
                  spacing: 8,
                  children: [
                    for (final iconKey in const ['shield', 'book', 'code', 'train', 'gavel', 'health'])
                      ChoiceChip(
                        label: Icon(offlineAgentIcon(iconKey), size: 18),
                        selected: selectedIcon == iconKey,
                        onSelected: (_) => setState(() => selectedIcon = iconKey),
                      ),
                  ],
                ),
              ],
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx),
              child: const Text('取消'),
            ),
            FilledButton(
              onPressed: () async {
                final name = nameCtrl.text.trim();
                if (name.isEmpty) return;
                await store.addOrUpdateCustomAgent(
                  OfflineAgent(
                    agentKey: 'custom_${DateTime.now().millisecondsSinceEpoch}',
                    name: name,
                    roleTitle: roleCtrl.text.trim().isEmpty
                        ? '本地自定义离线 Agent'
                        : roleCtrl.text.trim(),
                    systemPrompt: promptCtrl.text.trim(),
                    iconName: selectedIcon,
                    capabilities: selectedCaps.toList(),
                  ),
                );
                if (ctx.mounted) Navigator.pop(ctx);
              },
              child: const Text('保存'),
            ),
          ],
        ),
      ),
    );
    nameCtrl.dispose();
    roleCtrl.dispose();
    promptCtrl.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final health = store.lastHealth;
    final cfg = store.engineConfig;
    final isRuleOnly = cfg.mode == OfflineEngineMode.offlineRuleOnly;
    final isConnected = !isRuleOnly && (health?.reachable == true);

    final supervisor = store.agents.isNotEmpty
        ? store.agents.first
        : OfflineAppStore.defaultBuiltInAgents().first;
    final specialists = store.agents.length > 1
        ? store.agents.sublist(1)
        : const <OfflineAgent>[];

    return Scaffold(
      appBar: AppBar(
        title: const Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Mireo 本地离线版'),
            Text(
              '零云端 · 默认接入 Qwen4-35B 256E-Q2-PV',
              style: TextStyle(fontSize: 12, fontWeight: FontWeight.w400),
            ),
          ],
        ),
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: 12),
            child: OutlinedButton.icon(
              onPressed: () => _showCreateAgentDialog(context),
              icon: const Icon(Icons.add_rounded, size: 18),
              label: const Text('新建'),
            ),
          ),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
        children: [
          // Live Air-Gap & Local Engine Status Strip
          InkWell(
            onTap: onJumpToEngineTab,
            borderRadius: BorderRadius.circular(14),
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
              decoration: BoxDecoration(
                color: isConnected
                    ? cs.primaryContainer.withAlpha(130)
                    : cs.surfaceContainerHighest.withAlpha(140),
                borderRadius: BorderRadius.circular(14),
                border: Border.all(
                  color: isConnected ? cs.primary.withAlpha(120) : cs.outlineVariant,
                ),
              ),
              child: Row(
                children: [
                  Icon(
                    isConnected
                        ? Icons.bolt_rounded
                        : isRuleOnly
                            ? Icons.lock_outline_rounded
                            : Icons.memory_rounded,
                    size: 20,
                    color: isConnected ? cs.primary : cs.onSurfaceVariant,
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          isConnected
                              ? '本地引擎已就绪 · ${cfg.modelId}'
                              : isRuleOnly
                                  ? '纯本地规则模式（零模型 · 零外网）'
                                  : '未检测到本地 Tarkh 服务（对话将走规则兜底）',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: Theme.of(context).textTheme.labelLarge?.copyWith(
                                fontWeight: FontWeight.w700,
                              ),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          isConnected
                              ? '${health!.endpoint} · 延迟 ${health.latencyMs}ms · 回环隔离'
                              : '点击前往「端侧模型」完成 256E-Q2-PV 权重体检与 127.0.0.1:18099 接入',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: Theme.of(context).textTheme.bodySmall?.copyWith(
                                color: cs.onSurfaceVariant,
                              ),
                        ),
                      ],
                    ),
                  ),
                  Icon(Icons.chevron_right_rounded, color: cs.onSurfaceVariant),
                ],
              ),
            ),
          ),
          const SizedBox(height: 16),

          // Supervisor Vault Card
          Container(
            decoration: BoxDecoration(
              color: const Color(0xFF0F4C45),
              borderRadius: BorderRadius.circular(18),
            ),
            padding: const EdgeInsets.all(18),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Container(
                      padding: const EdgeInsets.all(10),
                      decoration: BoxDecoration(
                        color: Colors.white.withAlpha(32),
                        borderRadius: BorderRadius.circular(12),
                      ),
                      child: const Icon(
                        Icons.verified_user_rounded,
                        color: Colors.white,
                      ),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            supervisor.name,
                            style: Theme.of(context).textTheme.titleMedium?.copyWith(
                                  color: Colors.white,
                                  fontWeight: FontWeight.w700,
                                ),
                          ),
                          const SizedBox(height: 2),
                          Text(
                            '${store.wikiPages.length} 条本地记忆 · ${store.trips.length} 个离线行程',
                            style: Theme.of(context).textTheme.labelMedium?.copyWith(
                                  color: Colors.white.withAlpha(210),
                                ),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                Text(
                  '支持飞行模式运行：本地检索个人 Wiki、解析 12306 短信、初审租房霸王条款，默认接入零剪枝满血 Qwen4-35B-A3B 256E-Q2-PV（256/256 专家）全离线流式推理。',
                  style: Theme.of(context).textTheme.bodySmall?.copyWith(
                        color: Colors.white.withAlpha(230),
                        height: 1.5,
                      ),
                ),
                const SizedBox(height: 14),
                FilledButton.icon(
                  style: FilledButton.styleFrom(
                    backgroundColor: Colors.white,
                    foregroundColor: const Color(0xFF0F4C45),
                  ),
                  onPressed: () => _openRoom(context, supervisor),
                  icon: const Icon(Icons.chat_outlined, size: 18),
                  label: const Text('进入离线总管对话'),
                ),
              ],
            ),
          ),

          const SizedBox(height: 20),
          Row(
            children: [
              Text(
                '本地专属智能体（${specialists.length}）',
                style: Theme.of(context).textTheme.titleSmall?.copyWith(
                      fontWeight: FontWeight.w700,
                    ),
              ),
              const Spacer(),
              Text(
                '纯端侧独立上下文',
                style: Theme.of(context).textTheme.labelSmall?.copyWith(
                      color: cs.onSurfaceVariant,
                    ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          for (final agent in specialists)
            Card(
              margin: const EdgeInsets.only(bottom: 10),
              child: ListTile(
                contentPadding:
                    const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
                leading: CircleAvatar(
                  backgroundColor: cs.primaryContainer,
                  foregroundColor: cs.onPrimaryContainer,
                  child: Icon(offlineAgentIcon(agent.iconName), size: 20),
                ),
                title: Text(
                  agent.name,
                  style: const TextStyle(fontWeight: FontWeight.w700),
                ),
                subtitle: Text(
                  agent.roleTitle,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                ),
                trailing: agent.isBuiltIn
                    ? const Icon(Icons.chevron_right_rounded)
                    : IconButton(
                        tooltip: '删除自定义 Agent',
                        icon: const Icon(Icons.delete_outline_rounded, size: 20),
                        onPressed: () => store.deleteCustomAgent(agent.agentKey),
                      ),
                onTap: () => _openRoom(context, agent),
              ),
            ),
        ],
      ),
    );
  }
}
