import 'dart:convert';
import 'dart:math';

import 'package:shared_preferences/shared_preferences.dart';

import '../models/offline_models.dart';

class OfflineWikiLintReport {
  const OfflineWikiLintReport({
    required this.pagesScanned,
    required this.brokenLinksPruned,
    required this.backlinksRepaired,
    required this.duplicatePairsFound,
    required this.orphanPages,
    required this.staleTripsCount,
    required this.healthScore,
    required this.notes,
  });

  final int pagesScanned;
  final int brokenLinksPruned;
  final int backlinksRepaired;
  final int duplicatePairsFound;
  final int orphanPages;
  final int staleTripsCount;
  final int healthScore;
  final List<String> notes;
}

/// Pure on-device Entity Wiki storage + bilingual BM25 retrieval + bidirectional [[wikilink]] graph + Lint.
/// Zero cloud sync; all records remain exclusively in local app storage.
class LocalWikiStore {
  static const String _storageKey = 'mireo_offline_wiki_pages_v1';
  static final RegExp _wikilinkRe = RegExp(r'\[\[([^\[\]]{1,120})\]\]');

  final List<OfflineWikiPage> _pages = [];

  List<OfflineWikiPage> get pages => List.unmodifiable(_pages);

  OfflineWikiPage? findById(String id) {
    for (final p in _pages) {
      if (p.id == id) return p;
    }
    return null;
  }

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
              '- 提示：支持在正文中写 [[页面标题]] 建立双向关联，并可一键导出为 Obsidian Markdown Vault',
          tags: const ['隐私', '偏好', '出行'],
          updatedAt: DateTime.now(),
        ),
      );
      await _persist(prefs);
    }
  }

  /// Resolves `[[title]]` or `[[id]]` references in Markdown into target page IDs.
  List<String> resolveInlineWikilinks(String contentMd, {String? selfId}) {
    final resolved = <String>[];
    final seen = <String>{};
    for (final m in _wikilinkRe.allMatches(contentMd)) {
      final token = m.group(1)?.trim() ?? '';
      if (token.isEmpty) continue;
      for (final candidate in _pages) {
        if (candidate.id == selfId) continue;
        if (candidate.id == token ||
            candidate.title.toLowerCase() == token.toLowerCase()) {
          if (seen.add(candidate.id)) {
            resolved.add(candidate.id);
          }
          break;
        }
      }
    }
    return resolved;
  }

  Future<void> upsert(
    SharedPreferences prefs,
    OfflineWikiPage page, {
    bool syncBacklinks = true,
  }) async {
    final inlineIds = resolveInlineWikilinks(page.contentMd, selfId: page.id);
    final mergedLinks = <String>{
      ...page.linkedIds.where((id) => id.isNotEmpty && id != page.id),
      ...inlineIds,
    }.toList();

    final normalized = page.copyWith(linkedIds: mergedLinks);
    final idx = _pages.indexWhere((p) => p.id == normalized.id);
    if (idx >= 0) {
      _pages[idx] = normalized;
    } else {
      _pages.insert(0, normalized);
    }

    if (syncBacklinks) {
      for (final targetId in normalized.linkedIds) {
        final tIdx = _pages.indexWhere((p) => p.id == targetId);
        if (tIdx >= 0 && !_pages[tIdx].linkedIds.contains(normalized.id)) {
          _pages[tIdx] = _pages[tIdx].copyWith(
            linkedIds: [..._pages[tIdx].linkedIds, normalized.id],
          );
        }
      }
    }
    await _persist(prefs);
  }

  Future<void> delete(SharedPreferences prefs, String id) async {
    _pages.removeWhere((p) => p.id == id);
    // Prune references to deleted page from remaining pages
    for (var i = 0; i < _pages.length; i++) {
      if (_pages[i].linkedIds.contains(id)) {
        _pages[i] = _pages[i].copyWith(
          linkedIds: _pages[i].linkedIds.where((x) => x != id).toList(),
        );
      }
    }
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

  /// Pure on-device zero-LLM Wiki Lint:
  /// prunes broken links, repairs missing backlinks, detects duplicate notes & stale trips.
  Future<OfflineWikiLintReport> lintAndRepair(
    SharedPreferences prefs, {
    List<OfflineTrip> trips = const [],
    bool applyFixes = true,
    DateTime? now,
  }) async {
    final validIds = _pages.map((p) => p.id).toSet();
    final notes = <String>[];
    int brokenPruned = 0;
    int backlinksRepaired = 0;
    bool mutated = false;

    // 1. Prune broken links
    for (var i = 0; i < _pages.length; i++) {
      final p = _pages[i];
      final broken = p.linkedIds.where((id) => !validIds.contains(id) || id == p.id).toList();
      if (broken.isNotEmpty) {
        brokenPruned += broken.length;
        notes.add('清理「${p.title}」的 ${broken.length} 条悬空链接');
        if (applyFixes) {
          _pages[i] = p.copyWith(
            linkedIds: p.linkedIds.where((id) => validIds.contains(id) && id != p.id).toList(),
          );
          mutated = true;
        }
      }
    }

    // 2. Repair asymmetric backlinks
    for (var i = 0; i < _pages.length; i++) {
      final src = _pages[i];
      for (final tgtId in src.linkedIds) {
        final tIdx = _pages.indexWhere((p) => p.id == tgtId);
        if (tIdx >= 0 && !_pages[tIdx].linkedIds.contains(src.id)) {
          backlinksRepaired += 1;
          notes.add('补齐双向背链：「${_pages[tIdx].title}」←「${src.title}」');
          if (applyFixes) {
            _pages[tIdx] = _pages[tIdx].copyWith(
              linkedIds: [..._pages[tIdx].linkedIds, src.id],
            );
            mutated = true;
          }
        }
      }
    }

    // 3. Detect near-duplicate private notes (Jaccard >= 0.80)
    int dupPairs = 0;
    final privNotes = _pages.where((p) => p.category == 'private_note').toList();
    final tokCache = {
      for (final p in privNotes) p.id: tokenize('${p.title} ${p.contentMd}').toSet(),
    };
    for (var i = 0; i < privNotes.length; i++) {
      final a = privNotes[i];
      final ta = tokCache[a.id] ?? const <String>{};
      if (ta.length < 3) continue;
      for (var j = i + 1; j < privNotes.length; j++) {
        final b = privNotes[j];
        final tb = tokCache[b.id] ?? const <String>{};
        if (tb.length < 3) continue;
        final inter = ta.intersection(tb).length;
        final union = ta.union(tb).length;
        if (union > 0 && (inter / union) >= 0.80) {
          dupPairs += 1;
          notes.add('疑似重复笔记：「${a.title}」与「${b.title}」');
        }
      }
    }

    // 4. Count orphan pages (no links at all when >= 2 pages exist) & stale trips
    final orphans = _pages.length <= 1
        ? 0
        : _pages.where((p) => p.linkedIds.isEmpty).length;
    final refNow = now ?? DateTime.now();
    final staleCutoff = refNow.subtract(const Duration(days: 7));
    final staleTrips = trips.where((t) => t.departTime.isBefore(staleCutoff)).length;
    if (staleTrips > 0) {
      notes.add('有 $staleTrips 条超过 7 天的历史 12306 行程可归档或清理');
    }

    if (mutated) {
      await _persist(prefs);
    }

    final unresolvedPenalty =
        (applyFixes ? 0 : (brokenPruned * 4 + backlinksRepaired * 4)) +
            dupPairs * 12 +
            staleTrips * 5;
    final health = max(0, 100 - unresolvedPenalty);

    return OfflineWikiLintReport(
      pagesScanned: _pages.length,
      brokenLinksPruned: brokenPruned,
      backlinksRepaired: backlinksRepaired,
      duplicatePairsFound: dupPairs,
      orphanPages: orphans,
      staleTripsCount: staleTrips,
      healthScore: health,
      notes: notes,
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

  List<OfflineWikiPage> search(
    String query, {
    int topK = 4,
    bool expandLinks = true,
  }) {
    final q = query.trim();
    if (q.isEmpty || _pages.isEmpty) return const [];
    final qTokens = tokenize(q);
    if (qTokens.isEmpty) return const [];

    final docTokensList = _pages
        .map((p) => tokenize('${p.title} ${p.tags.join(' ')} ${p.contentMd}'))
        .toList();
    final docCount = _pages.length;
    final avgLen =
        docTokensList.fold<int>(0, (s, d) => s + d.length) / max(1, docCount);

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
        score += idf *
            ((f * (k1 + 1)) /
                (f + k1 * (1 - b + b * dTokens.length / max(1.0, avgLen))));
      }
      if (page.title.toLowerCase().contains(q.toLowerCase())) {
        score += 1.5;
      }
      if (score > 0.0) {
        scored.add(MapEntry(page, score));
      }
    }

    scored.sort((a, b) => b.value.compareTo(a.value));
    final direct = scored.take(topK).map((e) => e.key).toList();
    if (!expandLinks || direct.isEmpty) return direct;

    // 1-hop bidirectional link expansion
    final seen = direct.map((p) => p.id).toSet();
    final expanded = List<OfflineWikiPage>.from(direct);
    for (final hit in direct.take(2)) {
      for (final linkedId in hit.linkedIds) {
        if (seen.contains(linkedId)) continue;
        final linked = findById(linkedId);
        if (linked != null) {
          seen.add(linked.id);
          expanded.add(linked);
          if (expanded.length >= topK + 2) return expanded;
        }
      }
    }
    return expanded;
  }

  String buildContextBlock(String query, {int topK = 3, int maxChars = 1400}) {
    final direct = search(query, topK: topK, expandLinks: false);
    final all = search(query, topK: topK, expandLinks: true);
    if (all.isEmpty) return '';
    final directIds = direct.map((p) => p.id).toSet();
    final buf = StringBuffer('【本机离线记忆库检索结果（仅存本机）】\n');
    for (final p in all) {
      final tag = directIds.contains(p.id) ? '' : ' [1-hop 关联记忆]';
      final entry = '### ${p.title} (${p.category})$tag\n${p.contentMd}\n\n';
      if (buf.length + entry.length > maxChars) break;
      buf.write(entry);
    }
    return buf.toString().trim();
  }
}
