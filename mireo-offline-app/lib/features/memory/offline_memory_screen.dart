import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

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
    final selectedLinks = <String>{...(existing?.linkedIds ?? const <String>[])};
    final otherPages = widget.store.wikiPages
        .where((p) => p.id != existing?.id)
        .toList();

    await showDialog<void>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setDialogState) => AlertDialog(
          title: Text(existing == null ? '新增本机记忆页' : '编辑本机记忆页'),
          content: SingleChildScrollView(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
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
                    labelText: '内容 (Markdown，支持 [[标题]] 自动建双向链接)',
                    border: OutlineInputBorder(),
                  ),
                ),
                if (otherPages.isNotEmpty) ...[
                  const SizedBox(height: 12),
                  Text(
                    '关联已有记忆页（双向链接）：',
                    style: Theme.of(ctx).textTheme.labelMedium,
                  ),
                  const SizedBox(height: 6),
                  Wrap(
                    spacing: 6,
                    runSpacing: 4,
                    children: [
                      for (final other in otherPages.take(8))
                        FilterChip(
                          label: Text(
                            other.title,
                            overflow: TextOverflow.ellipsis,
                          ),
                          selected: selectedLinks.contains(other.id),
                          onSelected: (v) {
                            setDialogState(() {
                              if (v) {
                                selectedLinks.add(other.id);
                              } else {
                                selectedLinks.remove(other.id);
                              }
                            });
                          },
                        ),
                    ],
                  ),
                ],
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
                    linkedIds: selectedLinks.toList(),
                    updatedAt: DateTime.now(),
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
    titleCtrl.dispose();
    catCtrl.dispose();
    contentCtrl.dispose();
    tagsCtrl.dispose();
  }

  Future<void> _runLint(BuildContext context) async {
    final report = await widget.store.runOfflineWikiLint(applyFixes: true);
    if (!context.mounted || report == null) return;
    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text('本机 Wiki 体检 · 健康分 ${report.healthScore}/100'),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                '已扫描 ${report.pagesScanned} 页 · 清理断链 ${report.brokenLinksPruned} 条 · '
                '补齐背链 ${report.backlinksRepaired} 条 · 疑似重复 ${report.duplicatePairsFound} 组 · '
                '孤儿页 ${report.orphanPages} 页',
                style: Theme.of(ctx).textTheme.bodySmall?.copyWith(height: 1.5),
              ),
              if (report.notes.isNotEmpty) ...[
                const SizedBox(height: 10),
                for (final line in report.notes)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 4),
                    child: Text('• $line', style: const TextStyle(fontSize: 12)),
                  ),
              ] else ...[
                const SizedBox(height: 10),
                const Text('本机记忆图谱健康，未发现断链或重复笔记。'),
              ],
            ],
          ),
        ),
        actions: [
          FilledButton(
            onPressed: () => Navigator.pop(ctx),
            child: const Text('知道了'),
          ),
        ],
      ),
    );
  }

  Future<void> _openVaultExportSheet(BuildContext context) async {
    final bundle = widget.store.buildObsidianVaultBundle();
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(20, 18, 20, 20),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(
                '导出 Obsidian / Markdown Vault',
                style: Theme.of(ctx)
                    .textTheme
                    .titleMedium
                    ?.copyWith(fontWeight: FontWeight.w700),
              ),
              const SizedBox(height: 6),
              Text(
                '共 ${bundle.files.length} 个标准 .md 文件（含 index.md 总目录、${bundle.pageCount} 张实体页与 ${bundle.linkCount} 条 [[wikilink]] 双向关联），可直接导入 Obsidian 或用 Git 备份。',
                style: Theme.of(ctx).textTheme.bodySmall?.copyWith(height: 1.45),
              ),
              const SizedBox(height: 12),
              Container(
                constraints: const BoxConstraints(maxHeight: 200),
                padding: const EdgeInsets.all(10),
                decoration: BoxDecoration(
                  color: Theme.of(ctx).colorScheme.surfaceContainerHighest,
                  borderRadius: BorderRadius.circular(10),
                ),
                child: SingleChildScrollView(
                  child: SelectableText(
                    bundle.indexMd,
                    style: const TextStyle(
                      fontFamily: 'monospace',
                      fontSize: 12,
                      height: 1.4,
                    ),
                  ),
                ),
              ),
              const SizedBox(height: 14),
              Row(
                children: [
                  Expanded(
                    child: FilledButton.icon(
                      onPressed: () async {
                        final res = await widget.store.exportObsidianVault();
                        if (!context.mounted) return;
                        Navigator.pop(ctx);
                        ScaffoldMessenger.of(context).showSnackBar(
                          SnackBar(
                            content: Text(
                              res['ok'] == true
                                  ? '已导出 ${res['files_written']} 个 Markdown 文件至 ${res['vault_dir']}'
                                  : (res['message']?.toString() ?? '导出未完成'),
                            ),
                          ),
                        );
                      },
                      icon: const Icon(Icons.folder_zip_outlined, size: 18),
                      label: const Text('导出到本机目录'),
                    ),
                  ),
                  const SizedBox(width: 8),
                  OutlinedButton.icon(
                    onPressed: () async {
                      await Clipboard.setData(
                        ClipboardData(text: bundle.toCombinedMarkdown()),
                      );
                      if (!context.mounted) return;
                      Navigator.pop(ctx);
                      ScaffoldMessenger.of(context).showSnackBar(
                        const SnackBar(content: Text('已复制全部 Markdown Vault 内容')),
                      );
                    },
                    icon: const Icon(Icons.copy_rounded, size: 16),
                    label: const Text('复制 MD'),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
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
          if (_segment == 0) ...[
            IconButton(
              tooltip: '本机 Wiki 体检 (Lint)',
              onPressed: () => _runLint(context),
              icon: const Icon(Icons.fact_check_outlined),
            ),
            IconButton(
              tooltip: '导出 Obsidian Markdown Vault',
              onPressed: () => _openVaultExportSheet(context),
              icon: const Icon(Icons.ios_share_rounded),
            ),
            IconButton(
              tooltip: '新增记忆页',
              onPressed: () => _openWikiEditor(context),
              icon: const Icon(Icons.add_rounded),
            ),
          ],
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
                  hintText: '本机 BM25 + 双向关联检索记忆（零云端）...',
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
                        final resolvedLinks = p.linkedIds
                            .map(widget.store.wikiStore.findById)
                            .whereType<OfflineWikiPage>()
                            .toList();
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
                                if (resolvedLinks.isNotEmpty) ...[
                                  const SizedBox(height: 8),
                                  Wrap(
                                    spacing: 6,
                                    runSpacing: 4,
                                    children: [
                                      for (final linked in resolvedLinks)
                                        ActionChip(
                                          avatar: const Icon(Icons.link_rounded, size: 14),
                                          label: Text('[[${linked.title}]]'),
                                          visualDensity: VisualDensity.compact,
                                          onPressed: () {
                                            _searchCtrl.text = linked.title;
                                            setState(() => _query = linked.title);
                                          },
                                        ),
                                    ],
                                  ),
                                ],
                                if (p.tags.isNotEmpty) ...[
                                  const SizedBox(height: 6),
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
