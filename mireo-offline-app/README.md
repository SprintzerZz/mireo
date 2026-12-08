# Mireo（本地离线版）— `mireo-offline-app`

> 纯手机端侧离线多智能体个人助手（Android 包名 `com.mireo.offline`，可与在线端云版 `agent-app` 同机共存安装），**默认接入零剪枝满血旗舰权重 `Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf`**。

## 默认接入模型：`Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV`

| 指标 | 规格说明 |
| :--- | :--- |
| **Hugging Face 仓库** | `RTorney/Qwen4-35B-A3B-Tarkh-Mobile-GGUF` |
| **主模型文件** | `Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf`（21.63 GiB / 23.2 GB） |
| **专家数（剪枝率）** | **256 / 256 专家（0% 零剪枝）** |
| **运行内存 / 闪存分配** | 活跃 RAM **10.90 GiB** + 闪存流式 Q4_0 PLE **10.73 GiB（0 MB RAM）** |
| **盲测精度（vs BF16 PPL 9.58）** | PPL **9.71**（仅 +1.4%）、Top-1 **73.84%**、Top-5 **94.46%** |
| **推荐可选加速/视觉包** | `qwen4-dflash2-q4.pack`（212 MiB，无损投机加速）、`mmproj-Qwen4-35B-A3B-Q8_0.gguf`（586 MiB，视觉多模态） |
| **建议手机硬件** | **16GB+ RAM** Android ARM64 旗舰机（支持 `i8mm` + UFS 4.0 + ≥24GB 可用存储） |

## 核心特性

1. **零云端 · Air-Gap 回环隔离（无代理直连防劫持）**
   - 无需登录、不依赖 `agent-server`，支持飞行模式运行。
   - 默认开启严格回环守卫（`AirGapGuard` + Android `network_security_config.xml`），Dart 端强制 `DIRECT` 绕过系统/VPN 代理且禁止重定向，托管引擎启用 `--port 0` 随机回环端口与每次启动动态生成的 UUID Bearer 令牌。
   - 可选入模前本机 PII（手机号、身份证、银行卡）自动脱敏与一键彻底擦除全部本地数据。
2. **双引擎兼容 & `Qwen4-Android-Stream` 手机端专项优化**
   - **默认 `256E-Q2-PV`（Tarkh v1.1.0 `quanta_core`）+ 异构流式 `UD-IQ2_M`（`Qwen4-Android-Stream` / BigMoeOnEdge）双档位**：既支持 `127.0.0.1:18099` Tarkh + DFlash2 投机加速，也支持 `127.0.0.1:18766` 或内嵌 `:inference` 进程的 CPU / Hexagon NPU 输出投影 / Adreno Vulkan GPU PLE 混合加速（NPU 初始化失败自动回退 CPU）。
   - **实时 `/proc/meminfo` 动态专家缓存规划（`MobileMemoryPlanner`）**：启动前解析 GGUF 头区分稠密/专家/PLE 张量，从 `MemAvailable` 扣除 `2304 MiB` 系统与 KV 余量及 `64 MiB` 行窗口（混合模式额外预留 `64 MiB`），按 128 MiB 下取整分配专家缓存（上限 `5120 MiB`，`<1500 MiB` 自动退回共享槽位防 Android LMK 杀后台）。
   - **独立 `:inference` 绑定服务进程 & 厂商 `libcdsprpc.so` 访问**：通过 `dev.qwen4.streamchat.NpuService`（ABI 兼容 `libqwen4-service.so`）绕过 Android 10+ 原生子进程无法加载 `libcdsprpc.so` 的限制；解绑或切入后台时立即终止进程释放 8~11 GiB 内存与 HTP 会话。
   - **Android 11+ SAF 免权限多分片导入与 SHA-256 原子校验**：通过 `ACTION_OPEN_DOCUMENT` 支持单文件或 `UD-IQ2_M` 双分片导入，1 MiB 流式复制至 `.partial` 实时校验 SHA-256 与 GGUF 元数据后原子改名落盘。
   - **移动端长 Prefill 防超时与 `context_full` 无感恢复**：默认 240s 预填充超时（覆盖 2K 上下文真机预填充耗时），按 UTF-8 字节预算只带入已完成轮次，遇引擎返回 `context_full` 时自动裁剪最早一轮历史并重试；推理与大模型导入期间自动开启 `FLAG_KEEP_SCREEN_ON`。
   - **纯本地规则模式（零模型兜底）**：暂未启动模型时仍可离线运行本地记忆检索、12306 短信解析建行程与《民法典》租房霸王条款初审。
3. **纯端侧 Single-Pass 多 Agent 编排引擎（`lib/core/orchestration/`）**
   - **零耗时确定性 DAG 波次调度（`OfflineDagScheduler`）**：按槽位缺口与上游实体指代（如「审合同 + 查那套房所在城市的行程」「记住偏好 + 结合记忆审查」）自动建边，基于 Kahn 拓扑排序分波次并发执行（含环路检测与上游依赖门禁），结果写入共享 `OfflineTaskBlackboard`，最终仅触发 **1 次**本地 35B LLM 综合生成（Single-Pass Synthesis），避免手机端多轮串行 Prefill 延迟与发热；对话气泡顶部可视化展示 DAG 波次轨迹。
   - **最小权限边界与显式 Handoff 交互卡**：在「离线行程秘书」等专属空间收到跨领域请求时绝不静默越权，自动渲染可点击的 `agent_handoff_card` 一键转交至目标专属 Agent 并自动续发。
   - **本地 `OfflineSentinelGate`（L0~L3 分级审批闭环与审计）**：含混淆字符归一化检测，对显式高危禁令直接 `DENY` 拦截，对本机敏感变更（清空行程/对话、批量导出 Obsidian Vault、彻底擦除数据等）生成交互式 `approval_action_card` 审批卡，经本人确认后执行并记录本机审计日志。
4. **本机 Entity Wiki 双向图谱、本机 Lint 与 Obsidian Vault 导出**
   - 全部聊天记录、个人 Wiki（本机 BM25 + `[[标题]]` 双向关联 1-hop 召回）、12306 行程与自定义 Agent 均仅存于本机存储。
   - 内置零模型 **本机 Wiki 体检（Lint）**（清理断链、补齐双向背链、检测重复笔记与过期行程）及 **一键导出标准 Obsidian Markdown Vault**（含 `index.md` 总目录、YAML Frontmatter 与 `[[wikilink]]` 关联块，支持写入 Android 本地 `MireoVault/` 目录或整库复制）。

## 可选：同步 `Qwen4-Android-Stream` 预编译原生库构建内置引擎 APK

仓库默认不提交约 31 MB 的第三方 `.so` 二进制。如需打包内置 CPU / Hexagon NPU / Adreno GPU 混合推理引擎的一体化 APK：

```powershell
cd mireo-offline-app
.\scripts\sync-qwen4-stream-libs.ps1
flutter build apk --release --target-platform android-arm64
```

清理已同步的二进制：

```powershell
.\scripts\sync-qwen4-stream-libs.ps1 -Clean
```

## 快速接入 `256E-Q2-PV` 步骤

1. 将 `Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf`（及可选 `qwen4-dflash2-q4.pack`）放入手机 `内部存储/Tarkh/models/`。
2. 在手机启动 **Tarkh (`v1.1.0`)** 本地 HTTP 服务（`127.0.0.1:18099`），或通过 Termux 运行：
   ```bash
   ./quanta_core --host 127.0.0.1 --port 18099 \
     --model Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf \
     --dflash2 qwen4-dflash2-q4.pack --draft-tap block-input \
     --spec-k 4 --draft-conf 0.45 --df2-vocab 32768 --lookup-max-t 24 \
     --hot-head-tau 2.5 --kv-k8v4 --no-prefault --no-pack-dense --threads 6
   ```
3. 打开 **Mireo 本地离线版** → 底部 **「端侧模型」** → 查看 `256E-Q2-PV` 就绪检查并点击 **「一键绑定 256E-Q2-PV」** 探测连接。
4. 回到 **「本地总管」** 即可纯离线与多智能体流式对话。

## 构建与测试

```powershell
cd mireo-offline-app
flutter pub get
flutter analyze --no-fatal-infos
flutter test -r expanded
flutter build apk --debug
```
