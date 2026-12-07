import 'package:flutter/material.dart';

import '../../core/models/offline_models.dart';
import '../../core/state/offline_app_store.dart';

class OfflineMemoryScreen extends StatefulWidget {
  const OfflineMemoryScreen({super.key, required this.store});

  final OfflineAppStore store;

  @override
  State<OfflineMemoryScreen> createState() => _OfflineMemoryScreenState();
}

class _OfflineMemoryScreenState extends State<OfflineMemoryScreen> {
  final TextEditingController _searchCtrl = TextEditingController();
  int _segment = 0; // 0 = Wiki, 1 = Offline Trips
  String _query = '';

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  Future<void> _openWikiEditor(BuildContext context, [OfflineWikiPage? existing]) async {
    final titleCtrl = TextEditingController(text: existing?.title ?? '');
    final catCtrl = TextEditingController(text: existing?.category ?? 'private_note');
    final contentCtrl = TextEditingController(text: existing?.contentMd ?? '');
    final tagsCtrl = TextEditingController(text: existing?.tags.join(', ') ?? '');

    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(existing == null ? '新增本机记忆页' : '编辑本机记忆页'),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                controller: titleCtrl,
                decoration: const InputDecoration(
                  labelText: '标题',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: catCtrl,
                decoration: const InputDecoration(
                  labelText: '分类 (user_profile / private_note / rental_case / travel_profile)',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: tagsCtrl,
                decoration: const InputDecoration(
                  labelText: '标签（逗号分隔）',
                  border: OutlineInputBorder(),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: contentCtrl,
                maxLines: 5,
                decoration: const InputDecoration(
                  labelText: '内容 (Markdown · 仅存手机本地)',
                  border: OutlineInputBorder(),
                ),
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
              if (titleCtrl.text.trim().isEmpty || contentCtrl.text.trim().isEmpty) {
                return;
              }
              final tags = tagsCtrl.text
                  .split(RegExp(r'[,，]'))
                  .map((s) => s.trim())
                  .where((s) => s.isNotEmpty)
                  .toList();
              await widget.store.saveWikiPage(
                OfflineWikiPage(
                  id: existing?.id ?? 'wiki_${DateTime.now().millisecondsSinceEpoch}',
                  category: catCtrl.text.trim().isEmpty
                      ? 'private_note'
                      : catCtrl.text.trim(),
                  title: titleCtrl.text.trim(),
                  contentMd: contentCtrl.text.trim(),
                  tags: tags,
                  updatedAt: DateTime.now(),
                ),
              );
              if (ctx.mounted) Navigator.pop(ctx);
            },
            child: const Text('保存'),
          ),
        ],
      ),
    );
    titleCtrl.dispose();
    catCtrl.dispose();
    contentCtrl.dispose();
    tagsCtrl.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final pages = _query.trim().isEmpty
        ? widget.store.wikiPages
        : widget.store.wikiStore.search(_query, topK: 20);

    return Scaffold(
      appBar: AppBar(
        title: const Text('本机离线记忆与行程'),
        actions: [
          if (_segment == 0)
            IconButton(
              tooltip: '新增记忆页',
              onPressed: () => _openWikiEditor(context),
              icon: const Icon(Icons.add_rounded),
            ),
        ],
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 10),
            child: SegmentedButton<int>(
              segments: [
                ButtonSegment(
                  value: 0,
                  icon: const Icon(Icons.menu_book_outlined, size: 18),
                  label: Text('个人 Wiki (${widget.store.wikiPages.length})'),
                ),
                ButtonSegment(
                  value: 1,
                  icon: const Icon(Icons.train_outlined, size: 18),
                  label: Text('离线行程 (${widget.store.trips.length})'),
                ),
              ],
              selected: {_segment},
              onSelectionChanged: (set) => setState(() => _segment = set.first),
            ),
          ),
          if (_segment == 0) ...[
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 10),
              child: TextField(
                controller: _searchCtrl,
                onChanged: (v) => setState(() => _query = v),
                decoration: InputDecoration(
                  hintText: '本机 BM25 检索记忆（零云端）...',
                  prefixIcon: const Icon(Icons.search_rounded),
                  suffixIcon: _query.isNotEmpty
                      ? IconButton(
                          onPressed: () {
                            _searchCtrl.clear();
                            setState(() => _query = '');
                          },
                          icon: const Icon(Icons.close_rounded),
                        )
                      : null,
                  border: const OutlineInputBorder(),
                  isDense: true,
                ),
              ),
            ),
            Expanded(
              child: pages.isEmpty
                  ? Center(
                      child: Text(
                        _query.isEmpty ? '暂无本机记忆页，点击右上角 + 新增。' : '未命中相关记忆条目。',
                        style: TextStyle(color: cs.onSurfaceVariant),
                      ),
                    )
                  : ListView.builder(
                      padding: const EdgeInsets.fromLTRB(16, 0, 16, 20),
                      itemCount: pages.length,
                      itemBuilder: (_, idx) {
                        final p = pages[idx];
                        return Card(
                          margin: const EdgeInsets.only(bottom: 10),
                          child: Padding(
                            padding: const EdgeInsets.all(14),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Row(
                                  children: [
                                    Expanded(
                                      child: Text(
                                        p.title,
                                        style: Theme.of(context)
                                            .textTheme
                                            .titleSmall
                                            ?.copyWith(fontWeight: FontWeight.w700),
                                      ),
                                    ),
                                    IconButton(
                                      tooltip: '编辑',
                                      icon: const Icon(Icons.edit_outlined, size: 18),
                                      onPressed: () => _openWikiEditor(context, p),
                                    ),
                                    IconButton(
                                      tooltip: '删除',
                                      icon: const Icon(Icons.delete_outline_rounded, size: 18),
                                      onPressed: () => widget.store.deleteWikiPage(p.id),
                                    ),
                                  ],
                                ),
                                Text(
                                  p.contentMd,
                                  style: Theme.of(context)
                                      .textTheme
                                      .bodySmall
                                      ?.copyWith(height: 1.45),
                                ),
                                if (p.tags.isNotEmpty) ...[
                                  const SizedBox(height: 8),
                                  Wrap(
                                    spacing: 6,
                                    children: [
                                      for (final t in p.tags)
                                        Chip(
                                          label: Text(t),
                                          visualDensity: VisualDensity.compact,
                                        ),
                                    ],
                                  ),
                                ],
                              ],
                            ),
                          ),
                        );
                      },
                    ),
            ),
          ] else
            Expanded(
              child: widget.store.trips.isEmpty
                  ? Center(
                      child: Padding(
                        padding: const EdgeInsets.all(24),
                        child: Text(
                          '暂无离线行程。\n在「离线行程秘书」或「离线总管」中粘贴 12306 短信即可纯本地解析保存。',
                          textAlign: TextAlign.center,
                          style: TextStyle(color: cs.onSurfaceVariant, height: 1.5),
                        ),
                      ),
                    )
                  : ListView.builder(
                      padding: const EdgeInsets.fromLTRB(16, 0, 16, 20),
                      itemCount: widget.store.trips.length,
                      itemBuilder: (_, idx) {
                        final t = widget.store.trips[idx];
                        final dep = t.departTime
                            .toIso8601String()
                            .substring(0, 16)
                            .replaceFirst('T', ' ');
                        return Card(
                          margin: const EdgeInsets.only(bottom: 10),
                          child: ListTile(
                            leading: CircleAvatar(
                              backgroundColor: cs.primaryContainer,
                              foregroundColor: cs.onPrimaryContainer,
                              child: const Icon(Icons.train_rounded, size: 20),
                            ),
                            title: Text(
                              '${t.trainNo} · ${t.departStation} → ${t.arriveStation}',
                              style: const TextStyle(fontWeight: FontWeight.w700),
                            ),
                            subtitle: Text(
                              '发车：$dep'
                              '${t.seatInfo.isNotEmpty ? ' · ${t.seatInfo}' : ''}'
                              '${t.ticketGate.isNotEmpty ? ' · 检票口 ${t.ticketGate}' : ''}',
                            ),
                            trailing: IconButton(
                              tooltip: '删除行程',
                              icon: const Icon(Icons.delete_outline_rounded, size: 20),
                              onPressed: () => widget.store.removeTrip(t.id),
                            ),
                          ),
                        );
                      },
                    ),
            ),
        ],
      ),
    );
  }
}
