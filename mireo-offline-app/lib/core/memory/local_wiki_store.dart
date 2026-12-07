import 'dart:convert';
import 'dart:math';

import 'package:shared_preferences/shared_preferences.dart';

import '../models/offline_models.dart';

/// Pure on-device Entity Wiki storage + lightweight BM25-style bilingual retrieval.
/// Zero cloud sync; all records remain exclusively in local app storage.
class LocalWikiStore {
  static const String _storageKey = 'mireo_offline_wiki_pages_v1';

  final List<OfflineWikiPage> _pages = [];

  List<OfflineWikiPage> get pages => List.unmodifiable(_pages);

  Future<void> load(SharedPreferences prefs) async {
    final raw = prefs.getString(_storageKey);
    _pages.clear();
    if (raw != null && raw.isNotEmpty) {
      try {
        final decoded = jsonDecode(raw);
        if (decoded is List) {
          for (final item in decoded) {
            if (item is Map<String, dynamic>) {
              _pages.add(OfflineWikiPage.fromJson(item));
            } else if (item is Map) {
              _pages.add(OfflineWikiPage.fromJson(Map<String, dynamic>.from(item)));
            }
          }
        }
      } catch (_) {}
    }

    if (_pages.isEmpty) {
      _pages.add(
        OfflineWikiPage(
          id: 'wiki_profile_default',
          category: 'user_profile',
          title: '个人离线偏好档案',
          contentMd:
              '- 隐私等级：纯本地离线（所有对话与记忆仅存于本机）\n'
              '- 出行习惯：高铁默认提前 2 小时提醒，偏好靠窗座位\n'
              '- 提示：可随时编辑此页，本地大模型对话会自动检索相关记忆',
          tags: const ['隐私', '偏好', '出行'],
          updatedAt: DateTime.now(),
        ),
      );
      await _persist(prefs);
    }
  }

  Future<void> upsert(SharedPreferences prefs, OfflineWikiPage page) async {
    final idx = _pages.indexWhere((p) => p.id == page.id);
    if (idx >= 0) {
      _pages[idx] = page;
    } else {
      _pages.insert(0, page);
    }
    await _persist(prefs);
  }

  Future<void> delete(SharedPreferences prefs, String id) async {
    _pages.removeWhere((p) => p.id == id);
    await _persist(prefs);
  }

  Future<void> clearAll(SharedPreferences prefs) async {
    _pages.clear();
    await prefs.remove(_storageKey);
  }

  Future<void> _persist(SharedPreferences prefs) async {
    await prefs.setString(
      _storageKey,
      jsonEncode(_pages.map((p) => p.toJson()).toList()),
    );
  }

  /// Lightweight Chinese bigram + English word tokenizer for zero-dependency local RAG.
  static List<String> tokenize(String text) {
    final lower = text.toLowerCase();
    final tokens = <String>[];
    final wordRe = RegExp(r'[a-z0-9_]{2,}');
    for (final m in wordRe.allMatches(lower)) {
      tokens.add(m.group(0)!);
    }
    final zhSeqRe = RegExp(r'[\u4e00-\u9fa5]+');
    for (final m in zhSeqRe.allMatches(lower)) {
      final seq = m.group(0)!;
      if (seq.length == 1) {
        tokens.add(seq);
      } else {
        for (var i = 0; i < seq.length - 1; i++) {
          tokens.add(seq.substring(i, i + 2));
        }
      }
    }
    return tokens;
  }

  List<OfflineWikiPage> search(String query, {int topK = 4}) {
    final q = query.trim();
    if (q.isEmpty || _pages.isEmpty) return const [];
    final qTokens = tokenize(q);
    if (qTokens.isEmpty) return const [];

    final docTokensList = _pages
        .map((p) => tokenize('${p.title} ${p.tags.join(' ')} ${p.contentMd}'))
        .toList();
    final docCount = _pages.length;
    final avgLen = docTokensList.fold<int>(0, (s, d) => s + d.length) / max(1, docCount);

    final df = <String, int>{};
    for (final tokens in docTokensList) {
      for (final uniq in tokens.toSet()) {
        df[uniq] = (df[uniq] ?? 0) + 1;
      }
    }

    const k1 = 1.4;
    const b = 0.75;
    final scored = <MapEntry<OfflineWikiPage, double>>[];

    for (var i = 0; i < _pages.length; i++) {
      final page = _pages[i];
      final dTokens = docTokensList[i];
      if (dTokens.isEmpty) continue;
      final tf = <String, int>{};
      for (final t in dTokens) {
        tf[t] = (tf[t] ?? 0) + 1;
      }
      double score = 0.0;
      for (final qt in qTokens) {
        final f = tf[qt] ?? 0;
        if (f == 0) continue;
        final nq = df[qt] ?? 0;
        final idf = log(1 + (docCount - nq + 0.5) / (nq + 0.5));
        score += idf * ((f * (k1 + 1)) / (f + k1 * (1 - b + b * dTokens.length / max(1.0, avgLen))));
      }
      if (page.title.toLowerCase().contains(q.toLowerCase())) {
        score += 1.5;
      }
      if (score > 0.0) {
        scored.add(MapEntry(page, score));
      }
    }

    scored.sort((a, b) => b.value.compareTo(a.value));
    return scored.take(topK).map((e) => e.key).toList();
  }

  String buildContextBlock(String query, {int topK = 3, int maxChars = 1200}) {
    final hits = search(query, topK: topK);
    if (hits.isEmpty) return '';
    final buf = StringBuffer('【本机离线记忆库检索结果（仅存本机）】\n');
    for (final p in hits) {
      final entry = '### ${p.title} (${p.category})\n${p.contentMd}\n\n';
      if (buf.length + entry.length > maxChars) break;
      buf.write(entry);
    }
    return buf.toString().trim();
  }
}
