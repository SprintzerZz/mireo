import 'package:flutter/material.dart';

import '../../core/models/agent_models.dart';
import '../../core/state/app_store.dart';

class WikiScreen extends StatefulWidget {
  const WikiScreen({super.key, required this.store});

  final AppStore store;

  @override
  State<WikiScreen> createState() => _WikiScreenState();
}

class _WikiScreenState extends State<WikiScreen> {
  final TextEditingController _searchCtrl = TextEditingController();
  List<WikiPageModel>? _searchResults;
  bool _consolidating = false;

  @override
  void dispose() {
    _searchCtrl.dispose();
    super.dispose();
  }

  Future<void> _runSearch(String query) async {
    final q = query.trim();
    if (q.isEmpty) {
      setState(() => _searchResults = null);
      return;
    }
    try {
      final hits = await widget.store.searchWiki(q);
      if (mounted) setState(() => _searchResults = hits);
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('搜索失败：$e')));
      }
    }
  }

  Future<void> _triggerConsolidate() async {
    setState(() => _consolidating = true);
    final msg = await widget.store.consolidateMemoryNow();
    if (mounted) {
      setState(() {
        _consolidating = false;
        _searchResults = null;
        _searchCtrl.clear();
      });
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
    }
  }

  Future<void> _openEditor(BuildContext context, [WikiPageModel? existing]) async {
    final typeCtrl = TextEditingController(text: existing?.entityType ?? 'user_profile');
    final keyCtrl = TextEditingController(
      text: existing?.entityKey ?? 'note_${DateTime.now().millisecondsSinceEpoch}',
    );
    final titleCtrl = TextEditingController(text: existing?.title ?? '');
    final mdCtrl = TextEditingController(text: existing?.summaryMd ?? '');

    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(existing == null ? '新增个人记忆页' : '编辑记忆页'),
        content: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              TextField(
                controller: typeCtrl,
                enabled: existing == null,
                decoration: const InputDecoration(
                  labelText: '实体分类 (user_profile / rental_case / travel_profile)',
                ),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: titleCtrl,
                decoration: const InputDecoration(labelText: '标题'),
              ),
              const SizedBox(height: 8),
              TextField(
                controller: mdCtrl,
                maxLines: 6,
                decoration: const InputDecoration(
                  labelText: '内容 (Markdown，所有子 Agent 共享可读)',
                  border: OutlineInputBorder(),
                ),
              ),
            ],
          ),
        ),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('取消')),
          FilledButton(
            onPressed: () async {
              if (titleCtrl.text.trim().isEmpty || mdCtrl.text.trim().isEmpty) return;
              await widget.store.saveWikiPage(
                entityType: typeCtrl.text.trim(),
                entityKey: keyCtrl.text.trim(),
                title: titleCtrl.text.trim(),
                summaryMd: mdCtrl.text.trim(),
              );
              if (ctx.mounted) Navigator.pop(ctx);
            },
            child: const Text('保存'),
          ),
        ],
      ),
    );
    typeCtrl.dispose();
    keyCtrl.dispose();
    titleCtrl.dispose();
    mdCtrl.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final pages = _searchResults ?? widget.store.wikiPages;

    return Scaffold(
      appBar: AppBar(
        title: const Text('个人记忆 Wiki'),
        actions: [
          IconButton(
            tooltip: '立即整理对话记忆',
            onPressed: _consolidating ? null : _triggerConsolidate,
            icon: _consolidating
                ? const SizedBox(
                    width: 18,
                    height: 18,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  )
                : const Icon(Icons.auto_fix_high_rounded),
          ),
          IconButton(
            tooltip: '新增记忆页',
            onPressed: () => _openEditor(context),
            icon: const Icon(Icons.add_rounded),
          ),
        ],
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 8, 14, 4),
            child: TextField(
              controller: _searchCtrl,
              textInputAction: TextInputAction.search,
              onSubmitted: _runSearch,
              decoration: InputDecoration(
                hintText: '混合检索我的记忆（如：租房预算、杭州、高铁偏好）',
                prefixIcon: const Icon(Icons.search_rounded),
                suffixIcon: _searchCtrl.text.isNotEmpty
                    ? IconButton(
                        onPressed: () {
                          _searchCtrl.clear();
                          setState(() => _searchResults = null);
                        },
                        icon: const Icon(Icons.close_rounded),
                      )
                    : null,
                border: OutlineInputBorder(borderRadius: BorderRadius.circular(14)),
                isDense: true,
              ),
              onChanged: (v) {
                if (v.isEmpty && _searchResults != null) {
                  setState(() => _searchResults = null);
                }
              },
            ),
          ),
          Expanded(
            child: RefreshIndicator(
              onRefresh: widget.store.refreshWiki,
              child: pages.isEmpty
                  ? ListView(
                      padding: const EdgeInsets.all(24),
                      children: const [
                        Center(
                          child: Text(
                            '暂无匹配实体记忆页。\n当你聊天透露偏好、导入 12306 行程或授权租房 App 后，关键事实会自动沉淀到这里。',
                            textAlign: TextAlign.center,
                          ),
                        ),
                      ],
                    )
                  : ListView.builder(
                      padding: const EdgeInsets.all(14),
                      itemCount: pages.length,
                      itemBuilder: (context, index) {
                        final p = pages[index];
                        return Card(
                          margin: const EdgeInsets.only(bottom: 12),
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
                                        style: const TextStyle(
                                          fontWeight: FontWeight.w700,
                                          fontSize: 15,
                                        ),
                                      ),
                                    ),
                                    Chip(
                                      label: Text('${p.entityType} · v${p.version}'),
                                      visualDensity: VisualDensity.compact,
                                    ),
                                  ],
                                ),
                                const SizedBox(height: 8),
                                Text(p.summaryMd, style: const TextStyle(height: 1.45)),
                                const SizedBox(height: 10),
                                Row(
                                  mainAxisAlignment: MainAxisAlignment.end,
                                  children: [
                                    TextButton.icon(
                                      onPressed: () => _openEditor(context, p),
                                      icon: const Icon(Icons.edit_outlined, size: 16),
                                      label: const Text('编辑'),
                                    ),
                                    TextButton.icon(
                                      onPressed: () => widget.store.removeWikiPage(p.id),
                                      icon: const Icon(Icons.delete_outline, size: 16),
                                      label: const Text('删除'),
                                    ),
                                  ],
                                ),
                              ],
                            ),
                          ),
                        );
                      },
                    ),
            ),
          ),
        ],
      ),
    );
  }
}
