import 'package:flutter/material.dart';

import '../../core/state/app_store.dart';
import '../../shared/utils/formatters.dart';

class RemindersScreen extends StatelessWidget {
  const RemindersScreen({super.key, required this.store});

  final AppStore store;

  Future<void> _sendFeedback(
    BuildContext context,
    String reminderId,
    String feedbackType,
  ) async {
    final msg = await store.submitFeedback(
      reminderId: reminderId,
      feedbackType: feedbackType,
    );
    if (msg != null && context.mounted) {
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
    }
  }

  @override
  Widget build(BuildContext context) {
    final policy = store.policy;
    final cs = Theme.of(context).colorScheme;

    return Scaffold(
      appBar: AppBar(title: const Text('主动提醒与行程')),
      body: RefreshIndicator(
        onRefresh: store.refreshRemindersAndTrips,
        child: ListView(
          padding: const EdgeInsets.all(14),
          children: [
            if (policy != null)
              Card(
                elevation: 0,
                color: cs.primaryContainer.withAlpha(110),
                child: Padding(
                  padding: const EdgeInsets.all(14),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '我的自进化提醒策略',
                        style: Theme.of(context)
                            .textTheme
                            .titleSmall
                            ?.copyWith(fontWeight: FontWeight.w700),
                      ),
                      const SizedBox(height: 6),
                      Text(
                        '安静时段 ${policy.quietStart}~${policy.quietEnd} · 每日强推上限 ${policy.dailyPushCap} 条\n'
                        '高铁提前 ${policy.trainLeadMinutes} 分钟 · 看房提前 ${policy.viewingLeadMinutes} 分钟 · 交租提前 ${policy.rentPayLeadDays} 天',
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                    ],
                  ),
                ),
              ),
            const SizedBox(height: 12),
            Text(
              '12306 行程 (${store.trips.length})',
              style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 8),
            if (store.trips.isEmpty)
              const Card(
                child: Padding(
                  padding: EdgeInsets.all(16),
                  child: Text('暂无已解析行程，可在「总管」页面粘贴 12306 短信一键导入。'),
                ),
              )
            else
              ...store.trips.map(
                (t) => Card(
                  child: ListTile(
                    leading: const Icon(Icons.train_rounded),
                    title: Text('${t.trainNo} · ${t.departStation} → ${t.arriveStation}'),
                    subtitle: Text(
                      '发车：${formatDateTimeShort(t.departTime)}'
                      '${t.seatInfo.isNotEmpty ? ' · ${t.seatInfo}' : ''}'
                      '${t.ticketGate.isNotEmpty ? ' · 检票口 ${t.ticketGate}' : ''}',
                    ),
                    trailing: Chip(label: Text(t.status), visualDensity: VisualDensity.compact),
                  ),
                ),
              ),
            const SizedBox(height: 16),
            Text(
              '提醒队列 (${store.reminders.length})',
              style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 8),
            if (store.reminders.isEmpty)
              const Card(
                child: Padding(
                  padding: EdgeInsets.all(16),
                  child: Text('暂无待触发提醒。'),
                ),
              )
            else
              ...store.reminders.map(
                (r) => Card(
                  child: Padding(
                    padding: const EdgeInsets.all(14),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Expanded(
                              child: Text(
                                r.title,
                                style: const TextStyle(fontWeight: FontWeight.w700),
                              ),
                            ),
                            Chip(
                              label: Text(categoryDisplayName(r.category)),
                              visualDensity: VisualDensity.compact,
                            ),
                          ],
                        ),
                        const SizedBox(height: 4),
                        Text(
                          '计划触发：${formatDateTimeShort(r.triggerAt)} · 状态：${r.status}',
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                        const SizedBox(height: 10),
                        Wrap(
                          spacing: 6,
                          runSpacing: 6,
                          children: [
                            OutlinedButton(
                              onPressed: () => _sendFeedback(context, r.reminderId, 'done'),
                              child: const Text('已处理'),
                            ),
                            OutlinedButton(
                              onPressed: () => _sendFeedback(context, r.reminderId, 'snooze'),
                              child: const Text('稍后30分'),
                            ),
                            OutlinedButton(
                              onPressed: () =>
                                  _sendFeedback(context, r.reminderId, 'remind_earlier'),
                              child: const Text('下次早点说'),
                            ),
                            TextButton(
                              onPressed: () =>
                                  _sendFeedback(context, r.reminderId, 'mute_category'),
                              child: const Text('减少此类'),
                            ),
                          ],
                        ),
                      ],
                    ),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }
}
