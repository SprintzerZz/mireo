import 'dart:collection';

import '../models/offline_models.dart';

/// Raised when [OfflineAgentTask.dependsOn] contains a circular dependency.
class OfflineDagCycleError implements Exception {
  OfflineDagCycleError(this.cycleNodes);

  final List<String> cycleNodes;

  @override
  String toString() =>
      'OfflineDagCycleError: Circular dependency detected in offline Agent DAG: $cycleNodes';
}

enum OfflineTaskStatus {
  pending,
  completed,
  degraded,
  waitingApproval,
  denied,
  failed,
}

extension OfflineTaskStatusX on OfflineTaskStatus {
  String get id {
    switch (this) {
      case OfflineTaskStatus.pending:
        return 'pending';
      case OfflineTaskStatus.completed:
        return 'completed';
      case OfflineTaskStatus.degraded:
        return 'degraded';
      case OfflineTaskStatus.waitingApproval:
        return 'waiting_approval';
      case OfflineTaskStatus.denied:
        return 'denied';
      case OfflineTaskStatus.failed:
        return 'failed';
    }
  }

  String get badge {
    switch (this) {
      case OfflineTaskStatus.pending:
        return '待执行';
      case OfflineTaskStatus.completed:
        return '已完成';
      case OfflineTaskStatus.degraded:
        return '已降级';
      case OfflineTaskStatus.waitingApproval:
        return '待审批';
      case OfflineTaskStatus.denied:
        return '已拦截';
      case OfflineTaskStatus.failed:
        return '失败';
    }
  }
}

class OfflineAgentTask {
  OfflineAgentTask({
    required this.taskId,
    required this.agentKey,
    required this.agentName,
    required this.domain,
    required this.toolAction,
    List<String>? dependsOn,
    List<String>? requiredFacts,
    this.waveIndex = 0,
    this.status = OfflineTaskStatus.pending,
    this.summary = '',
    Map<String, dynamic>? outputArtifacts,
    List<OfflineCard>? cards,
    this.elapsedMs = 0,
  })  : dependsOn = dependsOn ?? <String>[],
        requiredFacts = requiredFacts ?? <String>[],
        outputArtifacts = outputArtifacts ?? <String, dynamic>{},
        cards = cards ?? <OfflineCard>[];

  final String taskId;
  final String agentKey;
  final String agentName;
  final String domain; // memory | secretary | legal | coder | general
  final String toolAction;
  final List<String> dependsOn;
  final List<String> requiredFacts;
  int waveIndex;
  OfflineTaskStatus status;
  String summary;
  final Map<String, dynamic> outputArtifacts;
  final List<OfflineCard> cards;
  int elapsedMs;

  OfflineOrchestrationStep toTraceStep() => OfflineOrchestrationStep(
        taskId: taskId,
        agentKey: agentKey,
        agentName: agentName,
        toolAction: toolAction,
        waveIndex: waveIndex,
        status: status.id,
        dependsOn: List<String>.from(dependsOn),
        summary: summary,
        elapsedMs: elapsedMs,
      );
}

class OfflineGateCheckResult {
  const OfflineGateCheckResult({
    required this.ready,
    this.reason = '',
    this.missingFacts = const [],
    this.blockedUpstreams = const [],
  });

  final bool ready;
  final String reason;
  final List<String> missingFacts;
  final List<String> blockedUpstreams;
}

/// Shared working blackboard passed across DAG waves during single-pass offline orchestration.
class OfflineTaskBlackboard {
  final List<OfflineAgentTask> tasks = [];
  final List<List<OfflineAgentTask>> waves = [];
  final Map<String, dynamic> sharedFacts = {};
  final List<OfflineCard> cards = [];
  final List<String> toolNotes = [];

  void recordFact(String key, dynamic value) {
    if (value == null) return;
    if (value is String && value.trim().isEmpty) return;
    sharedFacts[key] = value;
  }

  /// Compresses completed wave findings into a compact structured prompt block for Single-Pass LLM synthesis.
  String buildSynthesisContext({int maxChars = 1200}) {
    if (toolNotes.isEmpty && sharedFacts.isEmpty) return '';
    final buf = StringBuffer('【端侧多智能体 DAG 白板汇总（纯本地执行）】\n');
    if (waves.isNotEmpty) {
      buf.writeln('编排波次：共 ${waves.length} 波（${tasks.length} 个子任务节点）');
    }
    if (sharedFacts.isNotEmpty) {
      final compactFacts = <String>[];
      for (final entry in sharedFacts.entries) {
        if (entry.key == 'wiki_context') continue;
        compactFacts.add('${entry.key}=${entry.value}');
      }
      if (compactFacts.isNotEmpty) {
        buf.writeln('共享实体槽位：${compactFacts.join(' | ')}');
      }
    }
    for (final note in toolNotes) {
      final line = '• $note\n';
      if (buf.length + line.length > maxChars) break;
      buf.write(line);
    }
    return buf.toString().trim();
  }
}

/// Zero-LLM-overhead deterministic DAG dependency builder, Kahn topological wave scheduler,
/// and upstream dependency gate — mobile Dart mirror of `agent-server/app/graph/dag_scheduler.py`.
class OfflineDagScheduler {
  static const List<String> knownCities = [
    '北京', '上海', '广州', '深圳', '杭州', '南京', '苏州', '成都', '武汉',
    '西安', '重庆', '天津', '长沙', '郑州', '合肥', '青岛', '厦门', '宁波',
    '无锡', '济南', '沈阳', '大连', '哈尔滨', '福州', '昆明', '南宁', '太原',
  ];

  static const List<String> _upstreamRefCues = [
    '那套房', '合同里', '那儿', '那边', '那里', '当地', '所在城市', '房子所在', '看房城市',
    '结合记忆', '结合偏好', '结合我', '按我', '根据我', '刚才记住',
  ];

  static String? extractCity(String text) {
    for (final city in knownCities) {
      if (text.contains(city)) return city;
    }
    return null;
  }

  /// Infers deterministic cross-agent DAG edges based on slot gaps and upstream entity references.
  static List<OfflineAgentTask> inferDependencies(
    List<OfflineAgentTask> tasks, {
    required String message,
    required bool hasMemoryCity,
  }) {
    if (tasks.length <= 1) return tasks;

    final memoryWriteTasks =
        tasks.where((t) => t.toolAction == 'memory_write').toList();
    final memoryLookupTasks =
        tasks.where((t) => t.toolAction == 'memory_lookup').toList();
    final legalTasks = tasks.where((t) => t.domain == 'legal').toList();
    final tripLookupTasks =
        tasks.where((t) => t.toolAction == 'trip_lookup').toList();
    final smsParseTasks =
        tasks.where((t) => t.toolAction == 'sms_parse').toList();

    final explicitCity = extractCity(message) != null;
    final refsUpstream = _upstreamRefCues.any((cue) => message.contains(cue));

    // 1. memory_write -> memory_lookup so freshly written facts are visible in Wave 1 recall
    for (final writeTask in memoryWriteTasks) {
      for (final lookupTask in memoryLookupTasks) {
        _addEdge(lookupTask, writeTask.taskId);
      }
    }

    // 2. sms_parse -> trip_lookup so newly parsed 12306 trip is reflected in trip queries
    for (final smsTask in smsParseTasks) {
      for (final tripTask in tripLookupTasks) {
        _addEdge(tripTask, smsTask.taskId);
      }
    }

    // 3. legal -> trip_lookup when user omitted city & references contract location (or no city in memory)
    if (legalTasks.isNotEmpty &&
        tripLookupTasks.isNotEmpty &&
        !explicitCity &&
        (!hasMemoryCity || refsUpstream)) {
      for (final tripTask in tripLookupTasks) {
        for (final legalTask in legalTasks) {
          _addEdge(tripTask, legalTask.taskId);
        }
        if (!tripTask.requiredFacts.contains('target_city')) {
          tripTask.requiredFacts.add('target_city');
        }
      }
    }

    // 4. memory_lookup -> legal when user explicitly asks to audit with personal memory/preferences
    if (memoryLookupTasks.isNotEmpty && legalTasks.isNotEmpty && refsUpstream) {
      for (final legalTask in legalTasks) {
        for (final memTask in memoryLookupTasks) {
          _addEdge(legalTask, memTask.taskId);
        }
      }
    }

    return tasks;
  }

  static void _addEdge(OfflineAgentTask downstream, String upstreamId) {
    if (downstream.taskId == upstreamId) return;
    if (!downstream.dependsOn.contains(upstreamId)) {
      downstream.dependsOn.add(upstreamId);
    }
  }

  /// Partitions [tasks] into topological execution waves using Kahn's algorithm.
  /// Throws [OfflineDagCycleError] if any circular dependency exists.
  static List<List<OfflineAgentTask>> buildExecutionWaves(
    List<OfflineAgentTask> tasks,
  ) {
    if (tasks.isEmpty) return const [];

    final byId = <String, OfflineAgentTask>{};
    final orderIndex = <String, int>{};
    for (var i = 0; i < tasks.length; i++) {
      final t = tasks[i];
      byId[t.taskId] = t;
      orderIndex[t.taskId] = i;
    }

    final inDegree = <String, int>{for (final id in byId.keys) id: 0};
    final children = <String, List<String>>{
      for (final id in byId.keys) id: <String>[],
    };

    for (final entry in byId.entries) {
      final tid = entry.key;
      final uniqueDeps = LinkedHashSet<String>.from(entry.value.dependsOn)
          .where(byId.containsKey);
      for (final dep in uniqueDeps) {
        if (dep == tid) {
          throw OfflineDagCycleError([tid]);
        }
        inDegree[tid] = (inDegree[tid] ?? 0) + 1;
        children[dep]!.add(tid);
      }
    }

    final initialReady = inDegree.entries
        .where((e) => e.value == 0)
        .map((e) => e.key)
        .toList()
      ..sort((a, b) => orderIndex[a]!.compareTo(orderIndex[b]!));

    final ready = Queue<String>.from(initialReady);
    final waves = <List<OfflineAgentTask>>[];
    var processed = 0;

    while (ready.isNotEmpty) {
      final waveSize = ready.length;
      final waveIds = <String>[
        for (var i = 0; i < waveSize; i++) ready.removeFirst(),
      ];
      final waveIdx = waves.length;
      final waveNodes = <OfflineAgentTask>[];
      final nextReady = <String>[];

      for (final tid in waveIds) {
        final node = byId[tid]!;
        node.waveIndex = waveIdx;
        waveNodes.add(node);
        processed += 1;
        for (final child in children[tid]!) {
          final nextDeg = (inDegree[child] ?? 1) - 1;
          inDegree[child] = nextDeg;
          if (nextDeg == 0) {
            nextReady.add(child);
          }
        }
      }

      waves.add(waveNodes);
      nextReady.sort((a, b) => orderIndex[a]!.compareTo(orderIndex[b]!));
      for (final tid in nextReady) {
        ready.add(tid);
      }
    }

    if (processed < byId.length) {
      final cycleNodes = inDegree.entries
          .where((e) => e.value > 0)
          .map((e) => e.key)
          .toList();
      throw OfflineDagCycleError(cycleNodes);
    }

    return waves;
  }

  /// Checks whether all upstream tasks succeeded and [task.requiredFacts] exist in [sharedFacts].
  static OfflineGateCheckResult evaluateDependencyGate(
    OfflineAgentTask task, {
    required Map<String, OfflineAgentTask> byId,
    required Map<String, dynamic> sharedFacts,
  }) {
    if (task.dependsOn.isEmpty) {
      return const OfflineGateCheckResult(ready: true);
    }

    final blocked = <String>[];
    for (final depId in task.dependsOn) {
      final upstream = byId[depId];
      if (upstream == null) continue;
      if (upstream.status == OfflineTaskStatus.failed ||
          upstream.status == OfflineTaskStatus.degraded ||
          upstream.status == OfflineTaskStatus.waitingApproval ||
          upstream.status == OfflineTaskStatus.denied) {
        blocked.add(depId);
      }
    }

    final missing = task.requiredFacts.where((fact) {
      final val = sharedFacts[fact];
      if (val == null) return true;
      if (val is String) return val.trim().isEmpty;
      return false;
    }).toList();

    if (missing.isNotEmpty) {
      final reason = blocked.isNotEmpty
          ? '上游任务（${blocked.join(', ')}）未产出必需槽位（${missing.join(', ')}），已优雅降级等待补充。'
          : '上游任务已完成，但未解析出必需字段（${missing.join(', ')}），请补充具体城市后再查询。';
      return OfflineGateCheckResult(
        ready: false,
        reason: reason,
        missingFacts: missing,
        blockedUpstreams: blocked,
      );
    }

    return const OfflineGateCheckResult(ready: true);
  }
}
