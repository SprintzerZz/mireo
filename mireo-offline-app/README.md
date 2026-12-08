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

1. **零云端 · Air-Gap 回环隔离**
   - 无需登录、不依赖 `agent-server`，支持飞行模式运行。
   - 默认开启严格回环守卫（`AirGapGuard` + Android `network_security_config.xml`），仅放行 `127.0.0.1` / `localhost` / `::1` 本机回环请求，杜绝隐私对话误传公网。
   - 可选入模前本机 PII（手机号、身份证、银行卡）自动脱敏与一键彻底擦除全部本地数据。
2. **`256E-Q2-PV` 专属端侧接入能力**
   - **Tarkh 本机回环 HTTP（`TarkhLoopbackEngine`）**：直连手机本机 `http://127.0.0.1:18099/v1`（适配 `RubenTorney/tarkh` v1.1.0 `quanta_core` 与 `llama-server` 的 OpenAI 兼容 SSE 流式推理），`/v1/models` 探测时自动优先匹配 `256E-Q2-PV`。
   - **Android 原生端侧桥接（`LocalLlmBridgePlugin.kt`）**：
     - `MethodChannel('com.mireo.offline/llm')`：针对 `256E-Q2-PV` 的硬件体检（16GB+ RAM / ≥24GB 存储 / ARM64 ABI / `/proc/cpuinfo` `i8mm`）；扫描并优先自动绑定本机 `Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf`、`qwen4-dflash2-q4.pack` 与 `mmproj-Qwen4-35B-A3B-Q8_0.gguf`（含 GGUF 魔数头校验）；托管启动/停止本机 `quanta_core` 或 `llama-server` 进程；一键唤起 Tarkh App。
     - `EventChannel('com.mireo.offline/llm_events')`：实时推送本机推理进程生命周期与日志。
   - **纯本地规则模式（零模型兜底）**：暂未启动模型时仍可离线运行本地记忆检索、12306 短信解析建行程与《民法典》租房霸王条款初审。
3. **本机 Entity Wiki 双向图谱、本机 Lint 与 Obsidian Vault 导出**
   - 全部聊天记录、个人 Wiki（本机 BM25 + `[[标题]]` 双向关联 1-hop 召回）、12306 行程与自定义 Agent 均仅存于本机存储。
   - 内置零模型 **本机 Wiki 体检（Lint）**（清理断链、补齐双向背链、检测重复笔记与过期行程）及 **一键导出标准 Obsidian Markdown Vault**（含 `index.md` 总目录、YAML Frontmatter 与 `[[wikilink]]` 关联块，支持写入 Android 本地 `MireoVault/` 目录或整库复制）。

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
