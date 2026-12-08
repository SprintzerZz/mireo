import '../models/offline_models.dart';

class ObsidianVaultBundle {
  const ObsidianVaultBundle({
    required this.indexMd,
    required this.files,
    required this.pageCount,
    required this.linkCount,
    required this.tripCount,
  });

  final String indexMd;
  final Map<String, String> files; // relative path -> UTF-8 Markdown content
  final int pageCount;
  final int linkCount;
  final int tripCount;

  String toCombinedMarkdown() {
    final buf = StringBuffer();
    buf.writeln(indexMd);
    buf.writeln();
    for (final entry in files.entries) {
      if (entry.key == 'index.md') continue;
      buf.writeln('---');
      buf.writeln('<!-- File: ${entry.key} -->');
      buf.writeln(entry.value);
      buf.writeln();
    }
    return buf.toString().trim();
  }
}

/// P2: Compiles Mireo Offline local Wiki & 12306 trips into a standard Obsidian-compatible
/// Markdown Vault (`index.md` + `pages/*.md` with YAML frontmatter & `[[wikilink]]` graph).
class LocalWikiVaultExporter {
  static String sanitizeFilename(String title, String fallbackId) {
    final cleaned = title
        .trim()
        .replaceAll(RegExp(r'[\\/:*?"<>|\r\n]+'), '_')
        .replaceAll(RegExp(r'\s+'), ' ')
        .trim();
    if (cleaned.isEmpty) return fallbackId;
    return cleaned.length > 64 ? cleaned.substring(0, 64) : cleaned;
  }

  static ObsidianVaultBundle build({
    required List<OfflineWikiPage> pages,
    List<OfflineTrip> trips = const [],
    DateTime? exportedAt,
  }) {
    final ts = (exportedAt ?? DateTime.now()).toIso8601String();
    final byId = {for (final p in pages) p.id: p};
    final usedNames = <String>{};
    final filenameById = <String, String>{};
    final displayTitleById = <String, String>{};

    for (final p in pages) {
      var stem = sanitizeFilename(p.title, p.id);
      if (usedNames.contains(stem.toLowerCase())) {
        stem = '${stem}_${p.id}';
      }
      usedNames.add(stem.toLowerCase());
      filenameById[p.id] = 'pages/$stem.md';
      displayTitleById[p.id] = stem;
    }

    final edgePairs = <String>{};
    for (final p in pages) {
      for (final tgtId in p.linkedIds) {
        if (!byId.containsKey(tgtId) || tgtId == p.id) continue;
        final pair = p.id.compareTo(tgtId) < 0 ? '${p.id}::$tgtId' : '$tgtId::${p.id}';
        edgePairs.add(pair);
      }
    }

    final files = <String, String>{};

    // 1. Render individual Markdown pages with YAML frontmatter & Obsidian [[wikilinks]]
    for (final p in pages) {
      final path = filenameById[p.id]!;
      final linkedTitles = p.linkedIds
          .where((id) => byId.containsKey(id) && id != p.id)
          .map((id) => displayTitleById[id]!)
          .toList();

      final buf = StringBuffer()
        ..writeln('---')
        ..writeln('id: "${p.id}"')
        ..writeln('category: "${p.category}"')
        ..writeln('updated_at: "${p.updatedAt.toIso8601String()}"');
      if (p.tags.isNotEmpty) {
        buf.writeln('tags:');
        for (final t in p.tags) {
          buf.writeln('  - "${t.replaceAll('"', r'\"')}"');
        }
      }
      if (linkedTitles.isNotEmpty) {
        buf.writeln('links:');
        for (final lt in linkedTitles) {
          buf.writeln('  - "[[$lt]]"');
        }
      }
      buf
        ..writeln('---')
        ..writeln()
        ..writeln('# ${p.title}')
        ..writeln()
        ..writeln(p.contentMd.trim());

      if (linkedTitles.isNotEmpty) {
        buf
          ..writeln()
          ..writeln('## 关联记忆')
          ..writeln();
        for (final lt in linkedTitles) {
          buf.writeln('- [[$lt]]');
        }
      }
      files[path] = buf.toString().trimRight();
    }

    // 2. Render offline 12306 trips table when present
    if (trips.isNotEmpty) {
      final tBuf = StringBuffer()
        ..writeln('---')
        ..writeln('category: "travel_trips"')
        ..writeln('exported_at: "$ts"')
        ..writeln('---')
        ..writeln()
        ..writeln('# 离线 12306 行程记录')
        ..writeln()
        ..writeln('| 车次 | 区间 | 发车时间 | 座位 | 检票口 |')
        ..writeln('| :--- | :--- | :--- | :--- | :--- |');
      for (final t in trips) {
        final dep =
            t.departTime.toIso8601String().substring(0, 16).replaceFirst('T', ' ');
        tBuf.writeln(
          '| ${t.trainNo} | ${t.departStation} → ${t.arriveStation} | $dep | '
          '${t.seatInfo.isEmpty ? "-" : t.seatInfo} | ${t.ticketGate.isEmpty ? "-" : t.ticketGate} |',
        );
      }
      files['trips/12306_trips.md'] = tBuf.toString().trimRight();
    }

    // 3. Render root index.md (Karpathy LLM-Wiki / Obsidian Map of Content)
    final grouped = <String, List<OfflineWikiPage>>{};
    for (final p in pages) {
      grouped.putIfAbsent(p.category, () => <OfflineWikiPage>[]).add(p);
    }
    final idxBuf = StringBuffer()
      ..writeln('# Mireo Offline Personal Wiki')
      ..writeln()
      ..writeln(
        '> 由 Mireo 本地离线版导出（零云端） · 导出时间：`$ts` · 共 **${pages.length}** 页 · **${edgePairs.length}** 条双向关联',
      )
      ..writeln();

    final sortedCats = grouped.keys.toList()..sort();
    for (final cat in sortedCats) {
      idxBuf.writeln('## $cat');
      for (final p in grouped[cat]!) {
        final stem = displayTitleById[p.id]!;
        final firstLine = p.contentMd
            .trim()
            .split('\n')
            .first
            .replaceAll(RegExp(r'^[\-\*\s]+'), '');
        final snippet =
            firstLine.length > 72 ? '${firstLine.substring(0, 72)}…' : firstLine;
        final links = p.linkedIds
            .where((id) => byId.containsKey(id) && id != p.id)
            .map((id) => '[[${displayTitleById[id]!}]]')
            .take(3)
            .join(', ');
        idxBuf.writeln(
          '- [[$stem]] — $snippet${links.isNotEmpty ? ' · 关联：$links' : ''}',
        );
      }
      idxBuf.writeln();
    }

    if (trips.isNotEmpty) {
      idxBuf
        ..writeln('## 离线行程')
        ..writeln('- [[12306_trips|离线 12306 行程表（${trips.length} 条）]]')
        ..writeln();
    }

    final indexMd = idxBuf.toString().trimRight();
    files['index.md'] = indexMd;

    return ObsidianVaultBundle(
      indexMd: indexMd,
      files: files,
      pageCount: pages.length,
      linkCount: edgePairs.length,
      tripCount: trips.length,
    );
  }
}
