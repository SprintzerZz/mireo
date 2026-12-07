# Mireo（本地离线版）— `mireo-offline-app`

> 纯手机端侧离线多智能体个人助手（Android 包名 `com.mireo.offline`，可与在线端云版 `agent-app` 同机共存安装）。

## 核心特性

1. **零云端 · Air-Gap 回环隔离**
   - 无需登录、不依赖 `agent-server`，支持飞行模式运行。
   - 默认开启严格回环守卫（`AirGapGuard` + Android `network_security_config.xml`），仅放行 `127.0.0.1` / `localhost` / `::1` 本机回环请求，杜绝隐私对话误传公网。
   - 可选入模前本机 PII（手机号、身份证、银行卡）自动脱敏与一键彻底擦除全部本地数据。
2. **手机纯离线本地推理统一接口（`LocalLlmEngine` + Android 原生桥接）**
   - **Tarkh 本机回环 HTTP（`TarkhLoopbackEngine`）**：直连手机本机 `http://127.0.0.1:18099/v1`（适配 `RubenTorney/tarkh` v1.1.0 `quanta_core` 与 `llama-server` 的 OpenAI 兼容 SSE 流式推理，实时显示首字延迟与 `tok/s`，支持中途停止生成）。
   - **Android 原生端侧桥接（`LocalLlmBridgePlugin.kt`）**：
     - `MethodChannel('com.mireo.offline/llm')`：硬件体检（总内存/可用内存、ARM64 ABI、`/proc/cpuinfo` `i8mm`/SDOT/FP16 检测、可用存储）并自动推荐 `Qwen4-35B-A3B-Tarkh-Mobile` 量化档位；扫描与 GGUF 魔数头校验本地 `.gguf` / `.pack` 模型；托管启动/停止本机 `quanta_core` 进程；一键唤起 Tarkh App。
     - `EventChannel('com.mireo.offline/llm_events')`：实时推送本机推理进程生命周期与日志。
   - **纯本地规则模式（零模型兜底）**：即使手机暂未下载 10GB+ GGUF 模型或未启动 Tarkh，也能离线运行本地记忆检索、12306 短信解析建行程与《民法典》租房霸王条款初审。
3. **本机 Entity Wiki 记忆与离线工具**
   - 全部聊天记录、个人 Wiki（本机 BM25 中英混合检索）、12306 行程与自定义 Agent 均仅存于本机存储。

## 快速配合 Tarkh + Qwen4-35B-A3B 使用

1. 在 12GB/16GB Android 旗舰机安装并打开 **Tarkh (`v1.1.0`)**，导入 `Qwen4-35B-A3B-Tarkh-Mobile-128E-Turbo-Q4Core-Q2-PV.gguf`（或 `96E-Turbo` + `qwen4-dflash2-q4.pack`），开启本地 HTTP 服务（默认 `127.0.0.1:18099`）。
2. 打开 **Mireo 本地离线版** → 底部 **「端侧模型」** → 查看本机硬件体检 → 点击 **「保存并探测本机服务」**。
3. 回到 **「本地总管」** 即可纯离线与多智能体流式对话。

## 构建与测试

```powershell
cd mireo-offline-app
flutter pub get
flutter analyze
flutter test
flutter build apk --debug
```
