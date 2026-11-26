import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../core/models/agent_models.dart';
import '../../core/state/app_store.dart';

class ConnectorsScreen extends StatelessWidget {
  const ConnectorsScreen({super.key, required this.store});

  final AppStore store;

  Future<void> _editServerUrl(BuildContext context) async {
    final ctrl = TextEditingController(text: store.baseUrl);
    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('配置 agent-server 地址'),
        content: TextField(
          controller: ctrl,
          decoration: const InputDecoration(
            hintText: 'http://192.168.1.10:8000',
            border: OutlineInputBorder(),
          ),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('取消')),
          FilledButton(
            onPressed: () async {
              await store.updateServerUrl(ctrl.text);
              if (ctx.mounted) Navigator.pop(ctx);
            },
            child: const Text('保存'),
          ),
        ],
      ),
    );
    ctrl.dispose();
  }

  @override
  Widget build(BuildContext context) {
    ExternalConnectionModel? boximConn;
    for (final c in store.connections) {
      if (c.provider == 'boxim') {
        boximConn = c;
        break;
      }
    }
    final policy = store.policy;

    return Scaffold(
      appBar: AppBar(title: const Text('连接与设置')),
      body: RefreshIndicator(
        onRefresh: store.refreshAll,
        child: ListView(
          padding: const EdgeInsets.all(14),
          children: [
            Card(
              child: ListTile(
                leading: const CircleAvatar(child: Icon(Icons.person_outline)),
                title: Text(store.nickname ?? '当前用户'),
                subtitle: Text('UID: ${store.userId ?? '-'} · ${store.baseUrl}'),
                trailing: IconButton(
                  tooltip: '修改后端地址',
                  onPressed: () => _editServerUrl(context),
                  icon: const Icon(Icons.settings_outlined),
                ),
              ),
            ),
            const SizedBox(height: 16),
            Text(
              '已授权外部 App（OAuth 2.0 隔离）',
              style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 8),
            Card(
              child: Padding(
                padding: const EdgeInsets.symmetric(vertical: 6),
                child: Column(
                  children: [
                    ListTile(
                      leading: const Icon(Icons.home_work_outlined),
                      title: const Text('anyujia 租房 App'),
                      subtitle: Text(
                        boximConn != null && boximConn.status == 'ACTIVE'
                            ? '已授权只读权限：${boximConn.scopes.join(', ')}'
                            : '尚未连接 · 一键跳至 anyujia 完成只读授权即可四维审合同',
                      ),
                      trailing: boximConn != null && boximConn.status == 'ACTIVE'
                          ? TextButton(
                              onPressed: store.revokeBoximConnection,
                              child: const Text('撤销授权'),
                            )
                          : FilledButton.tonal(
                              onPressed: () async {
                                try {
                                  final start = await store.api.startBoximOAuth();
                                  final rawUrl = start['authorize_url']?.toString() ?? '';
                                  final webUrl = start['web_authorize_url']?.toString() ?? '';
                                  var launched = false;
                                  if (rawUrl.isNotEmpty) {
                                    launched = await launchUrl(
                                      Uri.parse(rawUrl),
                                      mode: LaunchMode.externalApplication,
                                    );
                                  }
                                  if (!launched && webUrl.isNotEmpty) {
                                    launched = await launchUrl(
                                      Uri.parse(webUrl),
                                      mode: LaunchMode.externalApplication,
                                    );
                                  }
                                  if (!launched && context.mounted) {
                                    ScaffoldMessenger.of(context).showSnackBar(
                                      const SnackBar(content: Text('请先在模拟器中安装 anyujia App')),
                                    );
                                  }
                                } catch (e) {
                                  if (context.mounted) {
                                    ScaffoldMessenger.of(context).showSnackBar(
                                      SnackBar(content: Text('发起授权失败：$e')),
                                    );
                                  }
                                }
                              },
                              child: const Text('去授权'),
                            ),
                    ),
                    Padding(
                      padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
                      child: Row(
                        children: [
                          OutlinedButton.icon(
                            onPressed: () async {
                              final ok = await launchUrl(
                                Uri.parse('anyujia://open'),
                                mode: LaunchMode.externalApplication,
                              );
                              if (!ok && context.mounted) {
                                ScaffoldMessenger.of(context).showSnackBar(
                                  const SnackBar(content: Text('未检测到已安装的 anyujia App')),
                                );
                              }
                            },
                            icon: const Icon(Icons.open_in_new_rounded, size: 16),
                            label: const Text('打开 anyujia App'),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
            ),
            const Card(
              child: ListTile(
                leading: Icon(Icons.train_outlined),
                title: Text('12306 MCP & 天气服务'),
                subtitle: Text('通过服务端 MCP 网关与合规 DeepLink 联动，无需托管 12306 密码'),
                trailing: Chip(label: Text('服务端托管'), visualDensity: VisualDensity.compact),
              ),
            ),
            const SizedBox(height: 16),
            Text(
              'Android 端侧感知与「手机长手」原型',
              style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 8),
            Card(
              child: Column(
                children: [
                  ListTile(
                    leading: const Icon(Icons.notifications_paused_outlined),
                    title: const Text('通知栏无感捕获 (NotificationListener)'),
                    subtitle: Text(
                      store.handBridge.notificationListenerEnabled
                          ? '已开启 · 自动捕获 12306 出票/检票口变更与租房通知'
                          : '未开启 · 开启后无需手动粘贴 12306 短信',
                    ),
                    trailing: TextButton(
                      onPressed: () async {
                        await store.handBridge.openNotificationSettings();
                        await store.refreshHandPermissions();
                      },
                      child: const Text('去授权'),
                    ),
                  ),
                  ListTile(
                    leading: const Icon(Icons.touch_app_outlined),
                    title: const Text('手机长手无障碍服务 (AccessibilityHand)'),
                    subtitle: Text(
                      store.handBridge.accessibilityHandEnabled
                          ? '已就绪 · 经 Sentinel 审批后可自动打开 App 与点击控件'
                          : '未开启 · 开启后允许审批操控第三方 App',
                    ),
                    trailing: TextButton(
                      onPressed: () async {
                        await store.handBridge.openAccessibilitySettings();
                        await store.refreshHandPermissions();
                      },
                      child: const Text('去开启'),
                    ),
                  ),
                ],
              ),
            ),
            if (store.sentinelAudits.isNotEmpty) ...[
              const SizedBox(height: 16),
              Text(
                'Sentinel 安全审计记录（最近 ${store.sentinelAudits.length} 条）',
                style:
                    Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
              ),
              const SizedBox(height: 8),
              ...store.sentinelAudits.take(5).map(
                (a) => Card(
                  child: ListTile(
                    leading: Icon(
                      a['decision'] == 'ALLOW'
                          ? Icons.verified_outlined
                          : a['decision'] == 'DENY'
                              ? Icons.block_rounded
                              : Icons.shield_outlined,
                    ),
                    title: Text('${a['action_name']} · ${a['decision']} (${a['risk_level']})'),
                    subtitle: Text('${a['target_summary']}\n${a['reason']}'),
                  ),
                ),
              ),
            ],
            const SizedBox(height: 16),
            if (policy != null) ...[
              Text(
                '主动推送快捷偏好',
                style:
                    Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
              ),
              const SizedBox(height: 8),
              Card(
                child: Column(
                  children: [
                    ListTile(
                      title: const Text('天气提醒模式'),
                      subtitle: Text('当前：${policy.weatherMode}'),
                      trailing: DropdownButton<String>(
                        value: policy.weatherMode,
                        items: const [
                          DropdownMenuItem(value: 'alert_only', child: Text('仅恶劣天气预警')),
                          DropdownMenuItem(value: 'all', child: Text('每日全量播报')),
                          DropdownMenuItem(value: 'off', child: Text('关闭')),
                        ],
                        onChanged: (val) {
                          if (val != null) store.updatePolicy({'weather_mode': val});
                        },
                      ),
                    ),
                    ListTile(
                      title: const Text('高铁提前提醒时间'),
                      subtitle: Text('提前 ${policy.trainLeadMinutes} 分钟'),
                      trailing: DropdownButton<int>(
                        value: [60, 90, 120, 150, 180, 240].contains(policy.trainLeadMinutes)
                            ? policy.trainLeadMinutes
                            : 120,
                        items: const [
                          DropdownMenuItem(value: 60, child: Text('1 小时')),
                          DropdownMenuItem(value: 90, child: Text('1.5 小时')),
                          DropdownMenuItem(value: 120, child: Text('2 小时')),
                          DropdownMenuItem(value: 150, child: Text('2.5 小时')),
                          DropdownMenuItem(value: 180, child: Text('3 小时')),
                          DropdownMenuItem(value: 240, child: Text('4 小时')),
                        ],
                        onChanged: (val) {
                          if (val != null) store.updatePolicy({'train_lead_minutes': val});
                        },
                      ),
                    ),
                  ],
                ),
              ),
            ],
            const SizedBox(height: 20),
            OutlinedButton.icon(
              onPressed: store.logout,
              icon: const Icon(Icons.logout_rounded),
              label: const Text('退出登录'),
            ),
          ],
        ),
      ),
    );
  }
}
