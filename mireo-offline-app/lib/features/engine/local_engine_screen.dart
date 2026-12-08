import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../core/llm/local_llm_engine.dart';
import '../../core/models/offline_models.dart';
import '../../core/state/offline_app_store.dart';

class LocalEngineScreen extends StatefulWidget {
  const LocalEngineScreen({super.key, required this.store});

  final OfflineAppStore store;

  @override
  State<LocalEngineScreen> createState() => _LocalEngineScreenState();
}

class _LocalEngineScreenState extends State<LocalEngineScreen> {
  late final TextEditingController _urlCtrl;
  late final TextEditingController _modelCtrl;
  late final TextEditingController _ggufPathCtrl;
  late final TextEditingController _dflashPathCtrl;
  late final TextEditingController _mmprojPathCtrl;

  @override
  void initState() {
    super.initState();
    final cfg = widget.store.engineConfig;
    _urlCtrl = TextEditingController(text: cfg.loopbackBaseUrl);
    _modelCtrl = TextEditingController(text: cfg.modelId);
    _ggufPathCtrl = TextEditingController(text: cfg.localModelPath);
    _dflashPathCtrl = TextEditingController(text: cfg.dflash2PackPath);
    _mmprojPathCtrl = TextEditingController(text: cfg.mmprojPath);
  }

  @override
  void dispose() {
    _urlCtrl.dispose();
    _modelCtrl.dispose();
    _ggufPathCtrl.dispose();
    _dflashPathCtrl.dispose();
    _mmprojPathCtrl.dispose();
    super.dispose();
  }

  void _syncControllersFromStore() {
    final cfg = widget.store.engineConfig;
    _urlCtrl.text = cfg.loopbackBaseUrl;
    _modelCtrl.text = cfg.modelId;
    _ggufPathCtrl.text = cfg.localModelPath;
    _dflashPathCtrl.text = cfg.dflash2PackPath;
    _mmprojPathCtrl.text = cfg.mmprojPath;
  }

  Future<void> _saveEndpoint() async {
    final err = await widget.store.updateEngineConfig(
      widget.store.engineConfig.copyWith(
        loopbackBaseUrl: _urlCtrl.text.trim(),
        modelId: _modelCtrl.text.trim().isEmpty
            ? TarkhMobileCatalog.primaryModelId
            : _modelCtrl.text.trim(),
        localModelPath: _ggufPathCtrl.text.trim(),
        dflash2PackPath: _dflashPathCtrl.text.trim(),
        mmprojPath: _mmprojPathCtrl.text.trim(),
      ),
    );
    if (!mounted) return;
    if (err != null) {
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(err)));
      return;
    }
    final health = await widget.store.probeLocalEngine();
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          health.reachable
              ? '已连接本地引擎（${health.latencyMs}ms，状态：${health.serverState}，模型：${health.models.isEmpty ? widget.store.engineConfig.modelId : health.models.join(', ')}）'
              : (health.error ?? '未连接到本地推理服务'),
        ),
      ),
    );
  }

  Future<void> _bind256E() async {
    await widget.store.bind256EPreset();
    _syncControllersFromStore();
    await _saveEndpoint();
  }

  Future<void> _bindQwen4Stream() async {
    await widget.store.bindQwen4StreamPreset();
    _syncControllersFromStore();
    await _saveEndpoint();
  }

  Future<void> _importViaSaf() async {
    final res = await widget.store.importModelsViaSaf();
    if (!mounted) return;
    _syncControllersFromStore();
    final msg = res['ok'] == true
        ? '已安全导入 ${res['count']} 个模型文件（SHA-256 校验通过）'
        : (res['message']?.toString() ?? '模型导入未完成');
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
  }

  Future<void> _confirmPurge() async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('一键擦除全部本机数据？'),
        content: const Text(
          '将立即清除手机内全部聊天记录、离线记忆 Wiki、12306 行程与自定义 Agent（不会删除外部 GGUF 模型文件）。此操作不可恢复。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('取消'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(
              backgroundColor: const Color(0xFFB91C1C),
            ),
            onPressed: () => Navigator.pop(ctx, true),
            child: const Text('确认擦除'),
          ),
        ],
      ),
    );
    if (ok == true) {
      await widget.store.purgeAllLocalData();
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('已彻底擦除本机离线数据')),
        );
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final store = widget.store;
    final hw = store.hardware;
    final readiness = store.model256EReadiness;
    final memPlan = store.effectiveMemoryPlan;
    final cfg = store.engineConfig;
    final health = store.lastHealth;
    final runtimeRunning = store.nativeRuntimeStatus['running'] == true;
    const p256 = TarkhMobileCatalog.primary256EProfile;

    return Scaffold(
      appBar: AppBar(
        title: const Text('端侧模型与隐私保险箱'),
        actions: [
          IconButton(
            tooltip: '重新检测硬件、动态内存与模型权重',
            onPressed: store.isScanningModels ? null : store.refreshDeviceAndModels,
            icon: const Icon(Icons.refresh_rounded),
          ),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 28),
        children: [
          // 1. Dedicated 256E-Q2-PV Integration & Hardware Readiness Card
          _SectionTitle(
            title: '256E-Q2-PV 默认接入与设备算力体检',
            trailing: Text(
              hw.displayDeviceName,
              style: Theme.of(context)
                  .textTheme
                  .labelSmall
                  ?.copyWith(color: cs.onSurfaceVariant),
            ),
          ),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Icon(
                        readiness.hardwareReady && readiness.modelFileDetected
                            ? Icons.verified_rounded
                            : Icons.memory_rounded,
                        size: 20,
                        color: readiness.hardwareReady
                            ? cs.primary
                            : const Color(0xFFB45309),
                      ),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          p256.filename,
                          style: Theme.of(context).textTheme.titleSmall?.copyWith(
                                fontWeight: FontWeight.w700,
                              ),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 6),
                  Text(
                    '零剪枝满血专家（256/256）· 总大小 ${p256.totalSizeGiB} GiB · 活跃内存 ${p256.activeRamGiB} GiB · '
                    '闪存 Q4_0 PLE ${p256.flashPleGiB} GiB（0 MB RAM）· 盲测 PPL ${p256.blindPpl}（Top-1 ${p256.top1AccPct}%）',
                    style: Theme.of(context)
                        .textTheme
                        .bodySmall
                        ?.copyWith(color: cs.onSurfaceVariant, height: 1.45),
                  ),
                  const SizedBox(height: 12),
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: [
                      _SpecPill(
                        label: '内存 (需 16GB+)',
                        value:
                            '${hw.availableRamGb.toStringAsFixed(1)} / ${hw.totalRamGb.toStringAsFixed(1)} GB',
                        ok: readiness.ramReady,
                      ),
                      _SpecPill(
                        label: '存储 (需 24GB+)',
                        value: '${hw.availableStorageGb.toStringAsFixed(1)} GB',
                        ok: readiness.storageReady,
                      ),
                      _SpecPill(
                        label: '架构 / i8mm',
                        value: '${hw.abi} · ${hw.hasI8mm ? 'i8mm' : '无i8mm'}',
                        ok: readiness.abiReady && readiness.i8mmReady,
                      ),
                      _SpecPill(
                        label: '256E 权重文件',
                        value: readiness.modelFileDetected ? '已检出' : '待导入',
                        ok: readiness.modelFileDetected,
                      ),
                      _SpecPill(
                        label: 'DFlash2 加速包',
                        value: readiness.dflash2Detected ? '已检出' : '可选',
                        ok: readiness.dflash2Detected,
                      ),
                      if (hw.hasHexagonCdsprpc || hw.hasVulkan)
                        _SpecPill(
                          label: 'NPU / GPU 加速',
                          value:
                              '${hw.hasHexagonCdsprpc ? 'Hexagon' : 'CPU'} · ${hw.hasVulkan ? 'Vulkan' : '无VK'}',
                          ok: hw.hasHexagonCdsprpc && hw.hasVulkan,
                        ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  Text(
                    '就绪状态：${readiness.statusLabel}',
                    style: Theme.of(context).textTheme.labelLarge?.copyWith(
                          fontWeight: FontWeight.w700,
                          color: readiness.hardwareReady
                              ? cs.primary
                              : const Color(0xFFB45309),
                        ),
                  ),
                  const SizedBox(height: 10),
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: [
                      FilledButton.tonalIcon(
                        onPressed: _bind256E,
                        icon: const Icon(Icons.link_rounded, size: 16),
                        label: const Text('一键绑定 256E-Q2-PV'),
                      ),
                      OutlinedButton.icon(
                        onPressed: _bindQwen4Stream,
                        icon: const Icon(Icons.bolt_rounded, size: 16),
                        label: const Text('切换 Qwen4-Stream 异构'),
                      ),
                      OutlinedButton.icon(
                        onPressed: () async {
                          final cmd = cfg.isUsingQwen4Stream
                              ? Qwen4StreamCatalog.buildCliCommand(
                                  accelerator: cfg.acceleratorMode,
                                )
                              : readiness.tarkhCliCommand;
                          await Clipboard.setData(ClipboardData(text: cmd));
                          if (context.mounted) {
                            ScaffoldMessenger.of(context).showSnackBar(
                              SnackBar(
                                content: Text(
                                  cfg.isUsingQwen4Stream
                                      ? '已复制 Qwen4-Stream 启动命令'
                                      : '已复制 256E-Q2-PV Tarkh 启动命令',
                                ),
                              ),
                            );
                          }
                        },
                        icon: const Icon(Icons.copy_rounded, size: 16),
                        label: Text(cfg.isUsingQwen4Stream ? '复制 Stream 命令' : '复制 Tarkh 命令'),
                      ),
                      OutlinedButton.icon(
                        onPressed: () async {
                          await Clipboard.setData(
                            const ClipboardData(
                              text: TarkhMobileCatalog.primaryDownloadUrl,
                            ),
                          );
                          if (context.mounted) {
                            ScaffoldMessenger.of(context).showSnackBar(
                              const SnackBar(
                                content: Text('已复制 Hugging Face 256E-Q2-PV 权重地址'),
                              ),
                            );
                          }
                        },
                        icon: const Icon(Icons.download_outlined, size: 16),
                        label: const Text('复制权重链接'),
                      ),
                    ],
                  ),
                  for (final warn in readiness.warnings) ...[
                    const SizedBox(height: 6),
                    Text(
                      '注意：$warn',
                      style: const TextStyle(
                        fontSize: 12,
                        color: Color(0xFFB45309),
                        height: 1.4,
                      ),
                    ),
                  ],
                ],
              ),
            ),
          ),

          const SizedBox(height: 18),
          const _SectionTitle(title: '手机纯离线推理接口模式'),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  SegmentedButton<OfflineEngineMode>(
                    segments: const [
                      ButtonSegment(
                        value: OfflineEngineMode.tarkhLoopbackHttp,
                        label: Text('回环 HTTP'),
                      ),
                      ButtonSegment(
                        value: OfflineEngineMode.androidNativeRuntime,
                        label: Text('原生托管'),
                      ),
                      ButtonSegment(
                        value: OfflineEngineMode.offlineRuleOnly,
                        label: Text('纯规则'),
                      ),
                    ],
                    selected: {cfg.mode},
                    onSelectionChanged: (set) {
                      store.updateEngineConfig(cfg.copyWith(mode: set.first));
                    },
                  ),
                  const SizedBox(height: 14),
                  TextField(
                    controller: _urlCtrl,
                    enabled: cfg.mode != OfflineEngineMode.offlineRuleOnly,
                    decoration: const InputDecoration(
                      labelText: '本机推理地址（直连 DIRECT · 无代理防劫持）',
                      hintText: 'http://127.0.0.1:18099/v1',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                  ),
                  const SizedBox(height: 10),
                  TextField(
                    controller: _modelCtrl,
                    enabled: cfg.mode != OfflineEngineMode.offlineRuleOnly,
                    decoration: const InputDecoration(
                      labelText: '模型名称 / ID（默认 256E-Q2-PV）',
                      hintText: TarkhMobileCatalog.primaryModelId,
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                  ),
                  const SizedBox(height: 12),
                  Row(
                    children: [
                      Expanded(
                        child: FilledButton.icon(
                          onPressed: store.isProbing ? null : _saveEndpoint,
                          icon: const Icon(Icons.network_check_rounded, size: 18),
                          label: Text(store.isProbing ? '探测中...' : '保存并探测本机服务'),
                        ),
                      ),
                      const SizedBox(width: 8),
                      OutlinedButton.icon(
                        onPressed: () async {
                          final res = await store.bridge.launchTarkhApp();
                          if (context.mounted && res['launched'] != true) {
                            ScaffoldMessenger.of(context).showSnackBar(
                              SnackBar(
                                content: Text(
                                  res['message']?.toString() ?? '未安装 Tarkh App',
                                ),
                              ),
                            );
                          }
                        },
                        icon: const Icon(Icons.open_in_new_rounded, size: 16),
                        label: const Text('打开 Tarkh'),
                      ),
                    ],
                  ),
                  if (health != null) ...[
                    const SizedBox(height: 10),
                    Text(
                      health.reachable
                          ? '状态：在线（${health.endpoint} · ${health.latencyMs}ms · ${health.serverState} · 模型：${health.models.isEmpty ? cfg.modelId : health.models.join(', ')}）'
                          : '状态：离线（${health.error ?? '不可达'}）',
                      style: Theme.of(context).textTheme.bodySmall?.copyWith(
                            color: health.reachable
                                ? cs.primary
                                : cs.onSurfaceVariant,
                          ),
                    ),
                  ],
                ],
              ),
            ),
          ),

          const SizedBox(height: 18),
          _SectionTitle(
            title: '本机 256E-Q2-PV / UD-IQ2_M / DFlash2 权重管理',
            trailing: Text(
              '已扫描 ${store.scannedModels.length} 个',
              style: Theme.of(context)
                  .textTheme
                  .labelSmall
                  ?.copyWith(color: cs.onSurfaceVariant),
            ),
          ),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(
                    '默认扫描目录：${hw.tarkhSharedDir}'
                    '${hw.externalModelsDir.isNotEmpty ? '\nApp 专属目录（SAF 导入落盘）：${hw.externalModelsDir}' : ''}',
                    style: Theme.of(context)
                        .textTheme
                        .bodySmall
                        ?.copyWith(color: cs.onSurfaceVariant, height: 1.4),
                  ),
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      Expanded(
                        child: FilledButton.tonalIcon(
                          onPressed: store.isImportingModels ? null : _importViaSaf,
                          icon: const Icon(Icons.file_open_outlined, size: 18),
                          label: Text(
                            store.isImportingModels
                                ? '正在导入并校验 SHA-256…'
                                : 'SAF 导入 GGUF / 双分片（免全部文件权限）',
                          ),
                        ),
                      ),
                      if (store.isImportingModels) ...[
                        const SizedBox(width: 8),
                        OutlinedButton(
                          onPressed: store.cancelModelImport,
                          child: const Text('取消'),
                        ),
                      ],
                    ],
                  ),
                  if (store.isImportingModels && store.importStatusText.isNotEmpty) ...[
                    const SizedBox(height: 8),
                    LinearProgressIndicator(
                      value: store.importPercent >= 0
                          ? store.importPercent / 100.0
                          : null,
                    ),
                    const SizedBox(height: 4),
                    Text(
                      store.importStatusText,
                      style: Theme.of(context)
                          .textTheme
                          .bodySmall
                          ?.copyWith(color: cs.onSurfaceVariant),
                    ),
                  ],
                  const SizedBox(height: 10),
                  if (store.scannedModels.isEmpty)
                    const Text(
                      '未自动发现权重文件。请点击上方「SAF 导入」选择 GGUF（单文件 256E-Q2-PV 或双分片 UD-IQ2_M），或放入手机内部存储/Tarkh/models/。',
                      style: TextStyle(fontSize: 12, height: 1.4),
                    )
                  else
                    for (final m in store.scannedModels)
                      ListTile(
                        dense: true,
                        contentPadding: EdgeInsets.zero,
                        leading: Icon(
                          m.isTarget256E
                              ? Icons.verified_outlined
                              : m.isUdIq2M
                                  ? Icons.layers_outlined
                                  : m.role == 'dflash2_pack'
                                      ? Icons.flash_on_rounded
                                      : m.role == 'vision_mmproj'
                                          ? Icons.visibility_outlined
                                          : Icons.inventory_2_outlined,
                          size: 20,
                          color: (m.isTarget256E || m.isUdIq2M) ? cs.primary : null,
                        ),
                        title: Text(
                          m.name,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                        subtitle: Text(
                          '${m.roleLabel} · ${m.formattedSize} · '
                          '${m.ggufMagicValid ? (m.truncated ? '文件截断' : 'GGUF 校验通过') : '未通过头校验'}'
                          '${m.architecture.isNotEmpty ? ' · ${m.architecture}' : ''}',
                        ),
                        trailing: m.role == 'ple_shard'
                            ? const Chip(
                                label: Text('分片2'),
                                visualDensity: VisualDensity.compact,
                              )
                            : TextButton(
                                onPressed: () {
                                  if (m.role == 'dflash2_pack') {
                                    _dflashPathCtrl.text = m.path;
                                  } else if (m.role == 'vision_mmproj') {
                                    _mmprojPathCtrl.text = m.path;
                                  } else {
                                    _ggufPathCtrl.text = m.path;
                                    _modelCtrl.text = m.name.replaceAll('.gguf', '');
                                  }
                                  _saveEndpoint();
                                },
                                child: const Text('选用'),
                              ),
                      ),
                  const Divider(height: 20),
                  TextField(
                    controller: _ggufPathCtrl,
                    decoration: const InputDecoration(
                      labelText: '主模型路径（256E-Q2-PV 或 UD-IQ2_M 分片 1）',
                      hintText: LocalEngineConfig.default256EModelPath,
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                  ),
                  const SizedBox(height: 10),
                  TextField(
                    controller: _dflashPathCtrl,
                    decoration: const InputDecoration(
                      labelText: 'DFlash2 加速包路径（可选，212 MiB）',
                      hintText: LocalEngineConfig.defaultDflash2Path,
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                  ),
                  const SizedBox(height: 10),
                  TextField(
                    controller: _mmprojPathCtrl,
                    decoration: const InputDecoration(
                      labelText: '视觉投影 mmproj 路径（可选，586 MiB）',
                      hintText:
                          '/storage/emulated/0/Tarkh/models/mmproj-Qwen4-35B-A3B-Q8_0.gguf',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                  ),
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      Expanded(
                        child: FilledButton.tonalIcon(
                          onPressed: runtimeRunning
                              ? null
                              : () async {
                                  await _saveEndpoint();
                                  final res = await store.startManagedRuntime();
                                  if (context.mounted) {
                                    _syncControllersFromStore();
                                    ScaffoldMessenger.of(context).showSnackBar(
                                      SnackBar(
                                        content: Text(
                                          res['ok'] == true
                                              ? '已启动端侧托管进程（${res['endpoint']} · ${res['accelerator_mode'] ?? 'cpu'}）'
                                              : (res['message']?.toString() ?? '启动失败'),
                                        ),
                                      ),
                                    );
                                  }
                                },
                          icon: const Icon(Icons.play_arrow_rounded, size: 18),
                          label: const Text('启动本机托管进程'),
                        ),
                      ),
                      const SizedBox(width: 8),
                      OutlinedButton.icon(
                        onPressed: runtimeRunning ? store.stopManagedRuntime : null,
                        icon: const Icon(Icons.stop_rounded, size: 18),
                        label: const Text('停止'),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),

          const SizedBox(height: 18),
          _SectionTitle(
            title: '手机端动态内存预算与异构加速（Qwen4-Stream 优化）',
            trailing: Text(
              memPlan.memSource,
              style: Theme.of(context)
                  .textTheme
                  .labelSmall
                  ?.copyWith(color: cs.onSurfaceVariant),
            ),
          ),
          Card(
            child: Padding(
              padding: const EdgeInsets.all(14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  SegmentedButton<OfflineAcceleratorMode>(
                    segments: const [
                      ButtonSegment(
                        value: OfflineAcceleratorMode.cpu,
                        label: Text('CPU 流式'),
                      ),
                      ButtonSegment(
                        value: OfflineAcceleratorMode.npu,
                        label: Text('Hexagon NPU'),
                      ),
                      ButtonSegment(
                        value: OfflineAcceleratorMode.hybrid,
                        label: Text('GPU + NPU'),
                      ),
                    ],
                    selected: {cfg.acceleratorMode},
                    onSelectionChanged: (set) {
                      store.updateEngineConfig(
                        cfg.copyWith(acceleratorMode: set.first),
                      );
                    },
                  ),
                  const SizedBox(height: 12),
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: [
                      _SpecPill(
                        label: '实时可用内存',
                        value: '${memPlan.memAvailableMib} MiB',
                        ok: memPlan.canFitSafely,
                      ),
                      _SpecPill(
                        label: '动态专家缓存',
                        value: memPlan.usesSharedSlots
                            ? '0 MiB（共享槽位）'
                            : '${memPlan.expertCacheMib} MiB',
                        ok: memPlan.canFitSafely,
                      ),
                      _SpecPill(
                        label: '系统与 KV 预留',
                        value:
                            '${memPlan.reserveMib + memPlan.rowWindowMib + memPlan.gpuReserveMib} MiB',
                        ok: true,
                      ),
                      _SpecPill(
                        label: '预填充微批 / 双波 I/O',
                        value:
                            'ubatch=${memPlan.ubatch} · ${memPlan.twoWaveIo ? 'Two-Wave' : '单波'}',
                        ok: true,
                      ),
                      _SpecPill(
                        label: '上下文预算 / 超时',
                        value:
                            '${cfg.effectiveContextBudgetBytes}B · ${cfg.prefillTimeoutSeconds}s',
                        ok: true,
                      ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  Text(
                    memPlan.strategyLabel,
                    style: Theme.of(context).textTheme.bodySmall?.copyWith(
                          color: memPlan.canFitSafely
                              ? cs.primary
                              : const Color(0xFFB91C1C),
                          fontWeight: FontWeight.w600,
                          height: 1.4,
                        ),
                  ),
                  const SizedBox(height: 6),
                  Text(
                    '采用 `:inference` 隔离进程 + 随机端口 + 单次 UUID 令牌 + 240s 长预填充防超时；遇到 `context_full` 自动裁剪最早一轮历史重试。',
                    style: Theme.of(context)
                        .textTheme
                        .bodySmall
                        ?.copyWith(color: cs.onSurfaceVariant, height: 1.4),
                  ),
                ],
              ),
            ),
          ),

          const SizedBox(height: 18),
          const _SectionTitle(title: '零泄露隐私保险箱与手机省电策略'),
          Card(
            child: Column(
              children: [
                SwitchListTile(
                  title: const Text('强制仅允许本机回环地址（Air-Gap 锁）'),
                  subtitle: const Text('直连 DIRECT 绕过代理、禁用重定向，拒绝非 127.0.0.1 请求'),
                  value: cfg.strictLoopbackOnly,
                  onChanged: (v) =>
                      store.updateEngineConfig(cfg.copyWith(strictLoopbackOnly: v)),
                ),
                SwitchListTile(
                  title: const Text('切入后台自动释放端侧推理大内存'),
                  subtitle: const Text('释放 8~11 GiB 托管进程与 HTP 会话，防止系统 LMK 杀后台与发热'),
                  value: cfg.releaseOnBackground,
                  onChanged: (v) => store.updateEngineConfig(
                    cfg.copyWith(releaseOnBackground: v),
                  ),
                ),
                SwitchListTile(
                  title: const Text('推理与导入大模型期间保持屏幕常亮'),
                  subtitle: const Text('开启 FLAG_KEEP_SCREEN_ON，防止长预填充或 25 GB 校验因息屏中断'),
                  value: cfg.keepScreenOnDuringInference,
                  onChanged: (v) => store.updateEngineConfig(
                    cfg.copyWith(keepScreenOnDuringInference: v),
                  ),
                ),
                SwitchListTile(
                  title: const Text('NPU / GPU 初始化失败自动回退 CPU'),
                  subtitle: const Text('未检测到 Hexagon HTP 或驱动异常时无缝降级至 CPU 流式引擎'),
                  value: cfg.autoFallbackNpuToCpu,
                  onChanged: (v) => store.updateEngineConfig(
                    cfg.copyWith(autoFallbackNpuToCpu: v),
                  ),
                ),
                SwitchListTile(
                  title: const Text('入模前本地 PII 自动脱敏'),
                  subtitle: const Text('自动遮盖手机号、身份证号、银行卡号后再送入本地上下文'),
                  value: cfg.maskPiiBeforePrompt,
                  onChanged: (v) =>
                      store.updateEngineConfig(cfg.copyWith(maskPiiBeforePrompt: v)),
                ),
                SwitchListTile(
                  title: const Text('未连模型时自动降级为纯本地规则引擎'),
                  subtitle: const Text('无本地推理服务时仍可解析 12306 短信、审合同与检索本地记忆'),
                  value: cfg.autoFallbackToRules,
                  onChanged: (v) =>
                      store.updateEngineConfig(cfg.copyWith(autoFallbackToRules: v)),
                ),
                const Divider(height: 1),
                ListTile(
                  leading: const Icon(
                    Icons.delete_forever_outlined,
                    color: Color(0xFFB91C1C),
                  ),
                  title: const Text(
                    '一键彻底擦除本机聊天与记忆数据',
                    style: TextStyle(
                      color: Color(0xFFB91C1C),
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  subtitle: const Text('适合极端私密会话后的本地痕迹清理'),
                  onTap: _confirmPurge,
                ),
              ],
            ),
          ),

          const SizedBox(height: 18),
          const _SectionTitle(title: 'Qwen4-35B-A3B 移动端档位对比（256E-Q2-PV / UD-IQ2_M）'),
          for (final p in TarkhMobileCatalog.profiles)
            Card(
              margin: const EdgeInsets.only(bottom: 8),
              child: ListTile(
                title: Text(
                  p.displayName,
                  style: const TextStyle(fontWeight: FontWeight.w700),
                ),
                subtitle: Text(
                  '${p.summary}\n'
                  '体积 ${p.totalSizeGiB} GiB · 活跃内存 ${p.activeRamGiB} GiB · ${p.expertsLabel} · PPL ${p.blindPpl}',
                ),
                trailing: Chip(
                  label: Text('${p.minPhoneRamGb}GB+'),
                  visualDensity: VisualDensity.compact,
                ),
              ),
            ),
        ],
      ),
    );
  }
}

class _SectionTitle extends StatelessWidget {
  const _SectionTitle({required this.title, this.trailing});

  final String title;
  final Widget? trailing;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Row(
        children: [
          Expanded(
            child: Text(
              title,
              style: Theme.of(context)
                  .textTheme
                  .titleSmall
                  ?.copyWith(fontWeight: FontWeight.w700),
            ),
          ),
          if (trailing != null) trailing!,
        ],
      ),
    );
  }
}

class _SpecPill extends StatelessWidget {
  const _SpecPill({
    required this.label,
    required this.value,
    this.ok = true,
  });

  final String label;
  final String value;
  final bool ok;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: ok
            ? cs.primaryContainer.withAlpha(110)
            : cs.surfaceContainerHighest.withAlpha(150),
        borderRadius: BorderRadius.circular(10),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          Text(
            label,
            style: Theme.of(context)
                .textTheme
                .labelSmall
                ?.copyWith(color: cs.onSurfaceVariant),
          ),
          Text(
            value,
            style: Theme.of(context).textTheme.labelMedium?.copyWith(
                  fontWeight: FontWeight.w700,
                  color: ok ? cs.onPrimaryContainer : cs.onSurface,
                  fontFeatures: const [FontFeature.tabularFigures()],
                ),
          ),
        ],
      ),
    );
  }
}
