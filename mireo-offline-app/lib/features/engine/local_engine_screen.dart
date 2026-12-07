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

  @override
  void initState() {
    super.initState();
    final cfg = widget.store.engineConfig;
    _urlCtrl = TextEditingController(text: cfg.loopbackBaseUrl);
    _modelCtrl = TextEditingController(text: cfg.modelId);
    _ggufPathCtrl = TextEditingController(text: cfg.localModelPath);
    _dflashPathCtrl = TextEditingController(text: cfg.dflash2PackPath);
  }

  @override
  void dispose() {
    _urlCtrl.dispose();
    _modelCtrl.dispose();
    _ggufPathCtrl.dispose();
    _dflashPathCtrl.dispose();
    super.dispose();
  }

  Future<void> _saveEndpoint() async {
    final err = await widget.store.updateEngineConfig(
      widget.store.engineConfig.copyWith(
        loopbackBaseUrl: _urlCtrl.text.trim(),
        modelId: _modelCtrl.text.trim().isEmpty
            ? widget.store.engineConfig.modelId
            : _modelCtrl.text.trim(),
        localModelPath: _ggufPathCtrl.text.trim(),
        dflash2PackPath: _dflashPathCtrl.text.trim(),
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
              ? '已连接本地引擎（${health.latencyMs}ms，模型数 ${health.models.length}）'
              : (health.error ?? '未连接到本地推理服务'),
        ),
      ),
    );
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
    final rec = store.hardwareRecommendation;
    final cfg = store.engineConfig;
    final health = store.lastHealth;
    final runtimeRunning = store.nativeRuntimeStatus['running'] == true;

    return Scaffold(
      appBar: AppBar(
        title: const Text('端侧模型与隐私保险箱'),
        actions: [
          IconButton(
            tooltip: '重新检测硬件与扫描模型',
            onPressed: store.isScanningModels ? null : store.refreshDeviceAndModels,
            icon: const Icon(Icons.refresh_rounded),
          ),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 28),
        children: [
          // 1. Hardware Self-Check & Qwen4-35B Quant Recommender
          _SectionTitle(
            title: '设备端侧算力体检（Qwen4-35B-A3B Tarkh 适配）',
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
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: [
                      _SpecPill(
                        label: '内存',
                        value:
                            '${hw.availableRamGb.toStringAsFixed(1)} / ${hw.totalRamGb.toStringAsFixed(1)} GB',
                      ),
                      _SpecPill(
                        label: '存储剩余',
                        value: '${hw.availableStorageGb.toStringAsFixed(1)} GB',
                      ),
                      _SpecPill(label: 'ABI', value: hw.abi),
                      _SpecPill(
                        label: 'i8mm',
                        value: hw.hasI8mm ? '支持' : '未检出',
                      ),
                    ],
                  ),
                  const SizedBox(height: 12),
                  Text(
                    '适配评估：${rec.tierLabel}',
                    style: Theme.of(context).textTheme.titleSmall?.copyWith(
                          fontWeight: FontWeight.w700,
                          color: rec.canRunQwen4 ? cs.primary : const Color(0xFFB45309),
                        ),
                  ),
                  if (rec.recommended != null) ...[
                    const SizedBox(height: 6),
                    Text(
                      '推荐权重：${rec.recommended!.filename}\n'
                      '活跃内存约 ${rec.recommended!.activeRamGiB} GiB · 闪存 PLE ${rec.recommended!.flashPleGiB} GiB (0 MB RAM) · '
                      '${rec.recommended!.expertsLabel} · 盲测 PPL ${rec.recommended!.blindPpl}',
                      style: Theme.of(context).textTheme.bodySmall?.copyWith(height: 1.45),
                    ),
                    const SizedBox(height: 8),
                    Wrap(
                      spacing: 8,
                      runSpacing: 8,
                      children: [
                        OutlinedButton.icon(
                          onPressed: () {
                            _modelCtrl.text = rec.recommended!.filename
                                .replaceAll('.gguf', '');
                            _saveEndpoint();
                          },
                          icon: const Icon(Icons.check_circle_outline_rounded, size: 16),
                          label: const Text('采用推荐模型 ID'),
                        ),
                        if (rec.cliCommand.isNotEmpty)
                          OutlinedButton.icon(
                            onPressed: () async {
                              await Clipboard.setData(
                                ClipboardData(text: rec.cliCommand),
                              );
                              if (context.mounted) {
                                ScaffoldMessenger.of(context).showSnackBar(
                                  const SnackBar(
                                    content: Text('已复制 Tarkh quanta_core 本地启动命令'),
                                  ),
                                );
                              }
                            },
                            icon: const Icon(Icons.copy_rounded, size: 16),
                            label: const Text('复制 Tarkh 启动命令'),
                          ),
                      ],
                    ),
                  ],
                  for (final warn in rec.warnings) ...[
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
                      labelText: '本机推理地址（Tarkh / llama-server OpenAI 兼容）',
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
                      labelText: '模型名称 / ID',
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
                          ? '状态：在线（${health.endpoint} · ${health.latencyMs}ms · 模型：${health.models.isEmpty ? '默认' : health.models.join(', ')}）'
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
            title: '本机 GGUF / DFlash2 模型文件管理',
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
                    '${hw.externalModelsDir.isNotEmpty ? '\nApp 专属目录：${hw.externalModelsDir}' : ''}',
                    style: Theme.of(context)
                        .textTheme
                        .bodySmall
                        ?.copyWith(color: cs.onSurfaceVariant, height: 1.4),
                  ),
                  const SizedBox(height: 10),
                  if (store.scannedModels.isEmpty)
                    const Text(
                      '未自动发现 .gguf / .pack 文件。你可将 Qwen4-35B-A3B-*.gguf 放入手机内部存储/Tarkh/models/，或下方手动填写路径。',
                      style: TextStyle(fontSize: 12, height: 1.4),
                    )
                  else
                    for (final m in store.scannedModels)
                      ListTile(
                        dense: true,
                        contentPadding: EdgeInsets.zero,
                        leading: Icon(
                          m.role == 'dflash2_pack'
                              ? Icons.flash_on_rounded
                              : Icons.inventory_2_outlined,
                          size: 20,
                        ),
                        title: Text(
                          m.name,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                        subtitle: Text(
                          '${m.roleLabel} · ${m.formattedSize} · ${m.ggufMagicValid ? 'GGUF 校验通过' : '未通过头校验'}',
                        ),
                        trailing: TextButton(
                          onPressed: () {
                            if (m.role == 'dflash2_pack') {
                              _dflashPathCtrl.text = m.path;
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
                      labelText: '主模型 GGUF 路径（原生托管模式用）',
                      hintText:
                          '/storage/emulated/0/Tarkh/models/Qwen4-35B-A3B-Tarkh-Mobile-96E-Turbo-Q4Core-Q2-PV.gguf',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                  ),
                  const SizedBox(height: 10),
                  TextField(
                    controller: _dflashPathCtrl,
                    decoration: const InputDecoration(
                      labelText: 'DFlash2 加速包路径（可选，212 MiB）',
                      hintText: '/storage/emulated/0/Tarkh/models/qwen4-dflash2-q4.pack',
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
                                    ScaffoldMessenger.of(context).showSnackBar(
                                      SnackBar(
                                        content: Text(
                                          res['ok'] == true
                                              ? '已启动本机托管推理进程（${res['endpoint']}）'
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
          const _SectionTitle(title: '零泄露隐私保险箱策略'),
          Card(
            child: Column(
              children: [
                SwitchListTile(
                  title: const Text('强制仅允许本机回环地址（Air-Gap 锁）'),
                  subtitle: const Text('拒绝任何非 127.0.0.1 / localhost 请求，彻底防误连外网'),
                  value: cfg.strictLoopbackOnly,
                  onChanged: (v) =>
                      store.updateEngineConfig(cfg.copyWith(strictLoopbackOnly: v)),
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
                  subtitle: const Text('无 Tarkh 服务时仍可解析 12306 短信、审合同与检索本地记忆'),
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
          const _SectionTitle(title: 'Qwen4-35B-A3B Tarkh 档位速查'),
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
  const _SpecPill({required this.label, required this.value});

  final String label;
  final String value;

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
      decoration: BoxDecoration(
        color: cs.surfaceContainerHighest.withAlpha(150),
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
                  fontFeatures: const [FontFeature.tabularFigures()],
                ),
          ),
        ],
      ),
    );
  }
}
