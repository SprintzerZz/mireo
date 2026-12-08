# Mireo

> **Mireo**（*Memory + Relay*）— 独立多子智能体（Multi-Agent）个人助手平台，提供 **「端云协同版（`agent-app` + `agent-server`）」** 与 **「手机纯离线本地版（`mireo-offline-app`，默认接入零剪枝 `Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV`）」** 双形态。基于 **FastAPI + LangGraph DAG + 动态热插拔 MCP + 四层实体记忆 + SentinelGate + Flutter / Android 原生桥接** 构建，支持与 **anyujia（安寓家）** 等外部应用通过标准 OAuth 2.0 PKCE、只读 Open API、签名 Webhook 与双向 DeepLink 安全联动。

---

## 一、项目简介

**Mireo** 是一个面向真实个人生活、强隐私与高频移动场景的**独立多智能体个人总管平台**。它采用 **「1 个 Supervisor 总控大脑 + N 个领域 Sub-Agent + 端侧手机长手 + 可选手机纯离线本地推理引擎」** 架构，打破传统单模型聊天框「工具幻觉高、跨场景失忆、写操作不安全、隐私被迫上云、外部生态紧耦合」的瓶颈：

- **统一私人总管（Supervisor）与专属子智能体空间**：
  - **秘书助手（`secretary_agent`）**：接入 `12306-mcp`、天气 MCP（支持免 Key Open-Meteo 自动降级），覆盖高铁查票、12306 短信解析建行程、发车/看房/交租主动提醒；
  - **法律顾问（`legal_agent`）**：经用户 OAuth 2.0 PKCE 授权连接 **anyujia（安寓家）**，交叉核验**房东脱敏信用 + 房源信息 + 电子/粘贴合同 + 房东租客私聊记录**四维证据，识别口头承诺与书面条款冲突、二房东与霸王条款风险；
  - **手机长手（`device_hand_agent`）**：基于 Android 无障碍服务与双向 WebSocket RPC，支持只读看屏（L1 自动放行）与跨 App 点击/输入规划（L3 强制 Sentinel 审批）；
  - **自定义专属 Agent**：用户可按模板或自定义 Prompt/能力组合创建独立智能体，并在独立聊天室内遵循最小权限与记忆命名空间隔离。
- **三端独立 Flutter App 形态（支持同机共存）**：
  - `agent-app`（`com.personalagent.personal_agent_app`）：**Mireo 端云版**，对接 `agent-server` 实现完整多智能体 DAG 编排、MCP 热插拔、主动推送与 `anyujia` 联动；
  - `mireo-offline-app`（`com.mireo.offline`）：**Mireo 本地离线版**，零云端、支持飞行模式运行，默认接入 **`Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV`**（256/256 零剪枝满血专家），数据永不出机；
  - `anyujia-app`：**anyujia（安寓家）联动客户端**，通过统一富交互卡片协议（`CardPayload`）与双向 DeepLink 和 Mireo 无缝跳转。

---

## 二、系统总体架构

```mermaid
flowchart TD
    subgraph OfflineClient["手机纯离线本地形态 (mireo-offline-app · com.mireo.offline)"]
        OfflineApp["Mireo 本地离线版\nSingle-Pass 多智能体 DAG 编排 / Handoff / 本地 SentinelGate / BM25 Wiki"]
        AirGap["AirGapGuard 回环锁 (DIRECT 无代理) + 动态 UUID 令牌 + PII 脱敏\n严格仅放行 127.0.0.1 / localhost"]
        NativeBridge["Android 原生桥接 (LocalLlmBridgePlugin + :inference NpuService)\n/proc/meminfo 动态专家缓存 / GGUF 头解析 / SAF SHA-256 导入"]
        OnDeviceLLM["Tarkh v1.1.0 (18099) / Qwen4-Stream (18766 · CPU/Hexagon NPU/Adreno GPU)\nQwen4-35B-A3B 256E-Q2-PV + DFlash2 / UD-IQ2_M 双分片"]
    end

    subgraph Client["端云协同移动端 App (Flutter / Android)"]
        AgentApp["Mireo 端云版 App\nSSE 流式对话 / 富交互卡片 / 记忆 Wiki / 授权中心"]
        HandSvc["Android 端侧能力\n无障碍长手服务 / 通知栏无感捕获 / DeepLink"]
        AnyujiaApp["anyujia（安寓家）App\nOAuth2 PKCE 授权页 / 房源合同 / 私聊"]
    end

    subgraph Gateway["API 网关与实时通信层 (FastAPI)"]
        Auth["JWT 鉴权 + Redis Lua 用户级令牌桶限流"]
        ChatSSE["REST + SSE 流式对话 (/api/v1/chat/stream)"]
        WSHub["跨节点双向 WebSocket Hub (/ws/notifications)"]
        Webhook["HMAC-SHA256 签名 Webhook + 原子幂等去重"]
        MCPAdmin["MCP 热插拔控制面 (/api/v1/mcp/*)"]
        LocalLLMApi["本地 Tarkh / USB-C 推理接口 (/api/v1/local-llm/*)"]
    end

    subgraph Brain["多智能体编排与安全执行引擎 (LangGraph)"]
        Sup["Supervisor 总控大脑\n意图路由 / 显式 Handoff 守卫 / 汇总"]
        DAG["DAG 拓扑波次调度器\n槽位缺口自动建边 + Kahn 分层 + 上游门禁"]
        Board["共享任务白板 (TaskBlackboard)"]
        Sentinel["SentinelGate 安全网关\nL0~L3 权限分级 / 敏感词升级 / HITL 审批续执行"]
        SubAgents["领域 Sub-Agents\n秘书 / 法律顾问 / 手机长手 / 自定义专属 Agent"]
    end

    subgraph Runtime["记忆、热插拔工具与水平扩展基础设施"]
        Memory["四层个人记忆引擎 (L1~L4)\nEntity Wiki + BM25/pgvector RRF + 艾宾浩斯衰减"]
        MCPPool["MCPClientManager 热插拔连接池\n每 Server 独立生命周期 + Schema 自动注入"]
        RedisBus["Redis 集群协同\nWS/MCP 双通道 Pub/Sub + Lua CAS 分布式锁"]
        DB["PostgreSQL 16 (pgvector) / SQLite\n业务表 / Checkpointer / 动态 MCP 配置与策略表"]
    end

    subgraph External["外部授权生态与 MCP 工具"]
        AnyujiaAPI["anyujia 开放平台\nOAuth2 PKCE / 四维只读 Open API / Outbox Webhook"]
        MCPServers["动态 MCP Servers\n12306-mcp / 天气 / 高德地图 / 第三方 HTTP·SSE·Stdio"]
    end

    OfflineApp --> AirGap --> OnDeviceLLM
    OfflineApp <--> NativeBridge
    NativeBridge -. "托管启动/扫盘绑定" .-> OnDeviceLLM

    AgentApp <--> ChatSSE
    AgentApp <--> WSHub
    HandSvc <--> WSHub
    AgentApp <-->|"DeepLink OAuth2"| AnyujiaApp
    AnyujiaAPI -. "签名 Webhook" .-> Webhook

    ChatSSE --> Auth --> Sup
    LocalLLMApi -. "USB-C / 本机回环免 Key 推理" .-> OnDeviceLLM
    Sup --> DAG --> Board --> SubAgents
    SubAgents --> Sentinel
    SubAgents <--> Memory
    SubAgents --> MCPPool
    SubAgents --> AnyujiaAPI
    MCPAdmin --> MCPPool
    MCPPool <--> RedisBus
    MCPPool --> MCPServers
    WSHub <--> RedisBus
    Sup <--> DB
    Memory <--> DB
    MCPPool <--> DB
```

---

## 三、核心技术方案

### 3.1 多子 Agent 编排与 DAG 依赖感知波次调度
- **双模式协同（并发 + 依赖波次）**：`Supervisor` 在 `plan_route` 阶段根据「显式槽位 / 个人 Wiki 记忆 / 上游实体指代」自动构建任务依赖图（`dag_scheduler.py`）：
  - 独立子任务保持 Wave 0 并发执行（`asyncio.gather` + 信号量限流 + 每分支独立 `AsyncSession` 防 asyncpg 并发冲突）；
  - 存在槽位缺口或上游依赖时（例如「查我待签合同并看那套房所在城市的明天高铁」）自动建立 `legal_agent -> secretary_agent` 依赖边，按 **Kahn 拓扑排序**逐波次执行，并内置 `DAGCycleError` 环路检测与上游门禁（`evaluate_dependency_gate`），上游未授权或超时时下游优雅降级。
- **最小权限跨 Agent 显式 Handoff**：在专属子 Agent 聊天室内收到越权/跨领域请求时，严守能力与记忆命名空间边界，绝不静默越权调用，自动输出 `agent_handoff_card` 一键转交至目标专属 Agent 或总管续发。

### 3.2 MCP 动态热插拔与安全兜底架构
- **动态配置持久化**：将 MCP 配置从静态 `.env` 升级为数据库动态表 `pa_mcp_server_config`（连接 `headers`/`env` 均以 `AES-256-GCM` 密文落库）与工具权限策略表 `pa_mcp_tool_policy`，兼容启动期内置 `12306` / `weather` 种子配置与优雅降级。
- **独立生命周期与多 Worker 热同步**：
  - `MCPClientManager` 为每个 MCP Server 维护独立 `AsyncExitStack` 与 `asyncio.Lock`，支持运行时调用 `register_server` / `unload_server`：卸载单个服务零影响其他连接，HTTP/SSE 重载实现新旧会话原子热切换；
  - 多 Worker 部署时通过 Redis Pub/Sub（`pa:mcp:config`）广播轻量变更通知与单调 `revision` 版本号，各节点收到事件后从共享数据库拉取最新密文配置并在本地解密热加载（避免密钥经 Pub/Sub 明文广播，并自动丢弃乱序陈旧事件）。
- **JSON Schema 自动注入 + 未定级工具强制 L3 兜底**：
  - 连接后自动解析 `list_tools()` 返回的 JSON Schema，转换为 Pydantic v2 `BaseModel`、OpenAI Function Schema 与 LangChain `StructuredTool` 注入目标 Sub-Agent（`SubAgentRegistry` 实时同步）；
  - **安全底线**：任何新发现且尚未人工定级（`is_manually_graded=False`）的动态 MCP 工具，强制以 **L3** 级别进入 `SentinelGate` 触发 HITL 审批卡片；仅经管理员通过 `/api/v1/mcp/servers/{name}/tools/{tool}/policy` 显式定级为 `L0`/`L1` 且未触发高危关键词时才允许自动静默执行。

### 3.3 四层个人记忆引擎（L1 ~ L4）与混合检索
- **L1 工作记忆**：滑动窗口对话上下文、省略追问消解（`infer_followup_context`）与实时隐式偏好规则抽取（含否定词守卫与权威度防覆盖）。
- **L2 情景摘要**：基于水位线步长的滚动会话摘要压缩（`compact_conversation_if_needed`），避免长对话上下文无限膨胀。
- **L3 实体化个人 Wiki（`pa_entity_wiki`）**：按 `user_profile` / `rental_case` / `travel_profile` / `user_note` 维护透明可编辑的结构化 Markdown + JSON 档案；支持 **BM25 + 向量（pgvector HNSW / 二值量化 BQ）+ RRF 融合 + 艾宾浩斯遗忘衰减 + Adaptive TopK + 动态 Token 预算分配**，并通过 `pa_user_wiki_meta` 单调版本实现 O(1) 缓存新鲜度校验与命名空间隔离；同时支持 **`[[type:key]]` / `linked_keys` 双向关联图谱、1-hop 关联扩展召回（严格遵守自定义 Agent 实体命名空间隔离）与 `/api/v1/wiki/index` 全局 `index.md` 导航**。
- **L4 夜间离线归并 & Wiki Lint**：每日低谷期增量整理新消息与用户提醒反馈，并自动执行 **Wiki Lint（`wiki_lint.py` / `POST /api/v1/wiki/lint`）**——清理悬空断链、补齐双向背链、降权归档过期 12306 行程、基于 Jaccard 相似度归并重复笔记、标注跨页结构化事实冲突（及可选轻量 `P2_FAST` LLM 语义矛盾巡检）。

### 3.4 SentinelGate 权限分级、HITL 闭环与隐私零信任
- **L0 ~ L3 四级门禁与全链路审计（`pa_sentinel_audit`）**：
  - `L0` 公共只读 / `L1` 私有只读：校验授权后自动放行并记审计日志；
  - `L2` 本地写入 / `L3` 外部写操作、手机操控、未定级动态 MCP 工具：拦截生成 `pa_approval_request` 与 `approval_action_card`，用户点击「确认」后由 `/api/v1/approvals/{id}/decide` 自动恢复执行（支持手机长手 RPC 与动态 MCP 工具调用）并追加审计记录；
  - 敏感金融/删除词（含混淆字符归一化检测）自动升级为 `L3 CRITICAL`，显式高危禁令直接 `DENY`。
- **多租户防越权与 PII 保护**：所有 `user_id` 严格经 LangGraph `RunnableConfig` 注入，绝不由 LLM 传参；入模前自动掩码手机号、身份证号、银行卡号；`anyujia` OAuth 令牌与 MCP 密钥统一 `AES-256-GCM` 加密托管。

### 3.5 `anyujia` 租房四维法律审查与跨房源证据隔离
- 通过 OAuth 2.0（Authorization Code + PKCE）获取细粒度只读 Scope，单次拉取**房东脱敏信用 + 房源信息 + 电子合同 + 双方私聊记录**四维证据包；
- 针对「1 房东 → N 房源」复杂聊天场景，实现三级证据归因（`ref_house_id` > 房源卡片锚点 24h 静音重置 > 时间窗分段），未锚定疑似跨房源承诺自动降级为 `MEDIUM` 待核实并弹出人工确认卡，用户核实结论回写 `Entity Wiki` 永久消除误报；
- 消费 `anyujia` HMAC-SHA256 签名 Webhook（`CONTRACT_PENDING_SIGN` / `CONTRACT_SIGNED` / `APPOINTMENT_CONFIRMED`），通过原子幂等表防并发重复推送，触发签约前静默初审与主动预警。

### 3.6 无状态多节点水平扩展
- **外部化状态 Checkpointer**：支持 `auto` 自动路由（PostgreSQL → `SQLAlchemyCheckpointSaver`；Redis → `RedisCheckpointSaver` 带 TTL；本地零依赖降级 → `BoundedMemorySaver(512)` LRU 防 OOM）。
- **跨节点实时通道与调度防重**：WebSocket 主动推送与 Android 长手 RPC 通过 Redis Pub/Sub 透明跨节点转发；APScheduler 定时巡检与夜间任务采用 `SET NX PX` + **Lua CAS Fencing Token** 分布式锁防止多实例重复执行；对话接口内置 Redis Lua 原子用户级令牌桶限流（超限返回 HTTP `429` + `Retry-After`）。

### 3.7 手机纯离线本地推理架构（`mireo-offline-app` × `Qwen4-35B-A3B 256E-Q2-PV`）
- **默认接入零剪枝满血旗舰量化权重**：针对极端私密与断网场景，独立提供 `mireo-offline-app`（包名 `com.mireo.offline`），默认绑定 `RTorney/Qwen4-35B-A3B-Tarkh-Mobile-GGUF` 的 **`Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf`**（保留全部 **256/256 专家、0% 剪枝**，文件总大小 `21.63 GiB`，活跃内存 `10.90 GiB` + 闪存流式 `Q4_0` PLE `10.73 GiB / 0 MB RAM`，盲测 PPL `9.71` 仅距 BF16 原版 +1.4%，支持 `qwen4-dflash2-q4.pack` 212 MiB 无损投机加速与 `mmproj-Qwen4-35B-A3B-Q8_0.gguf` 视觉模块，推荐 16GB+ RAM Android ARM64 旗舰机）。
- **双重 Air-Gap 回环隔离与本地隐私保险箱**：
  - 应用层 `AirGapGuard` + Android `network_security_config.xml` 强制仅放行 `127.0.0.1` / `localhost` / `::1` 回环通信，彻底杜绝数据误传公网；
  - 支持入模前本机 PII（手机号/身份证/银行卡）自动脱敏，以及一键彻底擦除本机聊天、Wiki 与行程数据。
- **统一端侧接口与 Android 原生优化（参考 `Qwen4-Android-Stream` 实测方案）**：
  - Flutter 层提供统一 `LocalLlmEngine` 与 `TarkhLoopbackEngine`（强制 `DIRECT` 无代理直连且禁重定向、动态会话 UUID 令牌、240s 移动端长 Prefill 超时、`/api/info` 加载态轮询、UTF-8 字节预算上下文窗口与 `context_full` 自动裁剪最早一轮历史重试、兼容 `bmoe.reset`）；
  - Kotlin/Java 原生桥接（`LocalLlmBridgePlugin` + `MobileMemoryPlanner` + `GgufMetadataInspector` + `SafModelImporter` + 独立 `:inference` 进程 `dev.qwen4.streamchat.NpuService`）支持实时 `/proc/meminfo` `MemAvailable` 动态专家缓存规划（预留 `2304 MiB` 防 LMK、上限 `5120 MiB`、低内存自动降级共享槽位）、`libcdsprpc.so` Hexagon NPU 输出投影与 Adreno Vulkan PLE 混合加速（失败自动回退 CPU）、Android 11+ SAF 多分片流式 SHA-256 导入、推理/导入期 `FLAG_KEEP_SCREEN_ON` 与切后台自动释放大内存进程；并附 `scripts/sync-qwen4-stream-libs.ps1` 按需同步预编译 arm64-v8a 与 HTP DSP 原生库。
- **纯端侧 Single-Pass 多 Agent 编排、最小权限 Handoff 与本地 SentinelGate 闭环**：
  - `mireo-offline-app` 内置纯 Dart 端侧编排引擎（`lib/core/orchestration/`：`OfflineDagScheduler` Kahn 拓扑波次 + 共享任务白板 `OfflineTaskBlackboard` + `OfflineSupervisorOrchestrator` + `OfflineSentinelGate`），多子 Agent 节点在本地波次并发执行后，仅调 **1 次**本地 35B 大模型做综合生成（兼顾手机 Prefill 耗时与功耗），并在气泡顶部展示 DAG 波次轨迹；专属空间越权时弹出 `agent_handoff_card` 一键转交续发，敏感变更触发 `approval_action_card` 本地 HITL 审批与审计日志。
- **零模型离线工具兜底、Obsidian Vault 导出 & 后端免 Key 本地/USB-C 通道**：
  - 手机未启动大模型时自动降级为纯本地规则引擎（本机 BM25 + 1-hop 双向关联 Entity Wiki 检索、本机零模型 Wiki Lint 体检、离线 12306 短信解析建行程、《民法典》租房霸王条款初审）；
  - 支持将本机 Wiki 与离线行程一键导出为标准 **Obsidian Markdown Vault**（含 `index.md` 总目录、YAML Frontmatter、`[[wikilink]]` 双向链接与 `trips/12306_trips.md`，支持 Android 本地目录写入与剪贴板复制）；
  - `agent-server` 同步支持 `LLM_PROVIDER=local_tarkh | local_llama` 免云端 `LLM_API_KEY` 直连手机 Tarkh / Qwen4-Stream USB-C 映射端口（默认 `http://127.0.0.1:18099/v1`，兼容 `18766`），并提供 `/api/v1/local-llm/*` 档位查询、硬件推荐、动态内存规划（`POST /api/v1/local-llm/memory-plan`）、无代理回环探活与运行时热切换接口。

---

## 四、技术选型总览

| 分层 | 核心技术栈 | 职责说明 |
| :--- | :--- | :--- |
| **Agent 后端框架** | Python 3.12+ / FastAPI / Pydantic v2 / Uvicorn | 异步 REST、SSE 流式对话、双向 WebSocket 与强类型卡片契约 |
| **多智能体编排** | LangGraph / LangChain Core & OpenAI 兼容层 | Supervisor 状态图、DAG 波次调度、Checkpointer 与云端/本地模型路由 |
| **动态工具生态** | MCP (Model Context Protocol: HTTP / SSE / Stdio) | 热插拔工具连接池、JSON Schema 自动转换与 L3 HITL 安全兜底 |
| **数据存储与检索** | PostgreSQL 16 (`pgvector`) / SQLite (`aiosqlite`) / SQLAlchemy 2.0 | 业务数据、Entity Wiki 语义检索、Checkpointer 与动态 MCP 配置表 |
| **缓存与集群协同** | Redis 7 / APScheduler | 跨节点 WS & MCP Pub/Sub、Lua 分布式锁、原子令牌桶限流 |
| **手机纯离线推理** | Tarkh v1.1.0 (`quanta_core`) / `Qwen4-Android-Stream` (BigMoeOnEdge + Hexagon HTP + Adreno Vulkan) | 256E-Q2-PV 与 UD-IQ2_M 双引擎、`/proc/meminfo` 动态专家缓存、`:inference` NPU 隔离进程与 SAF 导入 |
| **端侧多 Agent 编排** | 纯 Dart Single-Pass 编排引擎 (`lib/core/orchestration/`) | Kahn 拓扑 DAG 波次、共享白板、最小权限 Handoff 卡片与本地 SentinelGate HITL 审批审计 |
| **移动端客户端** | Flutter (Dart 3) / Android Accessibility & NotificationListener | `agent-app`（端云版）、`mireo-offline-app`（本地离线版）、`anyujia-app`（联动端） |
| **外部联动生态** | `anyujia`（安寓家）开放平台 | OAuth 2.0 PKCE、四维只读 Open API、Outbox 签名 Webhook、DeepLink |

---

## 五、技术路线图（Roadmap）

| 阶段 | 里程碑主题 | 核心交付内容 | 状态 |
| :--- | :--- | :--- | :---: |
| **Phase 1** | **独立底座与秘书 MVP** | FastAPI + LangGraph 总控底座、秘书 Sub-Agent（12306 / 天气 / 短信解析建行程）、主动提醒防打扰引擎、`agent-app` Flutter 端 SSE 对话与富卡片 | 已完成 |
| **Phase 2** | **`anyujia` 联动与法律风控** | `anyujia` OAuth 2.0 PKCE 授权与自动刷新、四维只读证据包与《民法典》规则冲突比对、1 房东 N 房源证据隔离与人工核实闭环、HMAC 签名 Webhook 预警 | 已完成 |
| **Phase 3** | **四层记忆、长手与安全护栏** | L1~L4 实体 Wiki 记忆 + Hybrid 混合检索 + 动态 Token 预算、自定义专属 Agent 中心、跨 Agent 显式 Handoff 卡、`SentinelGate` L0~L3 门禁与 Android 双向长手 RPC | 已完成 |
| **Phase 4** | **集群扩展、DAG 与 MCP 热插拔** | PG/Redis 外部化 Checkpointer、Redis Pub/Sub 跨节点总线与 Lua 分布式锁/令牌桶、DAG 依赖感知波次调度、DB 动态 MCP 热插拔 + 集群同步 + 未定级 L3 兜底 | 已完成 |
| **Phase 4.5** | **手机纯离线本地版、端侧编排与异构优化** | 独立 `mireo-offline-app`（Air-Gap 无代理回环锁 + 纯 Dart Single-Pass DAG 编排/Handoff/本地 SentinelGate + `/proc/meminfo` 动态专家缓存 + `:inference` Hexagon NPU / Adreno GPU 混合服务 + SAF SHA-256 导入 + 240s 长 Prefill 与 `context_full` 自恢复 + 本机 Wiki Lint/Obsidian Vault 导出）、`agent-server` 免 Key 本地 Tarkh/Stream 接口与动态内存规划 | 已完成 |
| **Phase 5** | **多模态与生态开放演进** | 拍照合同 OCR / 微信聊天截图多模态取证、Langfuse / OpenTelemetry 生产级全链路可观测、自动化回归评测看板与更多生活/效率 MCP 插件市场 | 规划中 |

---

## 六、仓库目录结构

```text
mireo/
├── docs/
│   └── ARCHITECTURE.md          # 完整系统架构设计文档
├── deploy/
│   ├── docker-compose.yml       # PostgreSQL(pgvector) + Redis 编排
│   └── init/001_schema.sql      # PostgreSQL 初始化 DDL（含动态 MCP 配置表）
├── agent-server/                # Python 多智能体后端服务
│   ├── app/
│   │   ├── api/                 # auth / chat / agents / approvals / connectors / mcp / local_llm / wiki / health
│   │   ├── connectors/          # boxim_client(anyujia) / mcp_manager(热插拔) / mcp_tools(Schema+门禁) / sms_parser
│   │   ├── graph/               # supervisor / dag_scheduler / llm(云端+本地Tarkh路由) / registry / checkpointer / sub-agents
│   │   ├── infra/               # redis_cluster (双通道 Pub/Sub + Lua CAS 分布式锁)
│   │   ├── memory/              # 四层记忆引擎、Hybrid 检索、Token 预算、夜间归并
│   │   ├── proactive/           # 主动提醒调度、Android 通知捕获、双向 DeviceHandHub
│   │   └── security/            # SentinelGate、JWT、AES-256-GCM 加密、PII 脱敏、令牌桶限流
│   ├── evals/                   # 离线评测与性能基准脚本
│   └── tests/                   # 端到端与模块自动化测试套件（含 test_local_llm.py）
├── agent-app/                   # Mireo 端云版 Flutter 客户端（含 Android 长手原生桥接）
├── mireo-offline-app/           # Mireo 本地离线版 Flutter 客户端（com.mireo.offline，默认接入 256E-Q2-PV，兼容 Qwen4-Stream）
│   ├── android/.../java/dev/qwen4/streamchat/NpuService.java  # 独立 :inference 进程（ABI 兼容 libqwen4-service.so / libcdsprpc.so）
│   ├── android/.../kotlin/com/mireo/offline/                  # LocalLlmBridgePlugin / MobileMemoryPlanner / GgufMetadataInspector / SafModelImporter / NpuServiceConnection
│   ├── scripts/sync-qwen4-stream-libs.ps1                     # 按需同步 Qwen4-Android-Stream arm64-v8a 与 Hexagon DSP 原生库
│   ├── lib/core/llm/            # AirGapGuard / DirectHttpClient / LocalLlmEngine / TarkhLoopbackEngine / AndroidLocalLlmBridge
│   ├── lib/core/orchestration/  # OfflineDagScheduler / OfflineTaskBlackboard / OfflineSupervisorOrchestrator / OfflineSentinelGate
│   ├── lib/core/memory/         # 本机 BM25 + 1-hop Entity Wiki、零模型 Lint 与 Obsidian Vault 导出
│   ├── lib/core/tools/          # 离线 12306 短信解析 & 《民法典》租房合同初审规则引擎
│   └── lib/features/            # 本地总管 / 离线 DAG 流式对话 / 离线记忆与行程 / 端侧模型、动态内存预算与隐私保险箱
└── anyujia-app/                 # anyujia（安寓家）Flutter 联动客户端
```

---

## 七、快速启动与安装

### 1. 安装 Android 客户端（APK）
前往本仓库右侧 **[Releases](../../releases)** 下载预编译安装包，或本地构建离线版 APK：
- `personal-agent-v0.4.0-android.apk`：Mireo 端云版 App（`com.personalagent.personal_agent_app`）
- `anyujia-v0.4.0-android.apk`：anyujia（安寓家）租房联动 App
- `mireo-offline-app`（`com.mireo.offline`，源码构建）：**Mireo 本地离线版 App**，可与端云版同机共存

> 端云版客户端均支持在登录页 / 连接页运行时修改后端服务端地址；本地离线版无需后端、支持飞行模式直接打开。

### 2. 启动后端 `agent-server`

#### 方式 A：本地零依赖开发模式（默认 SQLite + 内存 Checkpointer）
```powershell
cd agent-server
copy .env.example .env
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

#### 方式 B：完整生产依赖（PostgreSQL + pgvector + Redis 集群协同）
```powershell
cd deploy
docker compose up -d postgres redis
```
编辑 `agent-server/.env` 配置 `DATABASE_URL`、`REDIS_ENABLED=true`、`LLM_API_KEY`（兼容 DashScope / OpenAI / DeepSeek），或设置 `LLM_PROVIDER=local_tarkh` 免 Key 直连手机 Tarkh USB-C 服务（`http://127.0.0.1:18099/v1`，默认模型 `Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV`），然后启动：
```powershell
cd agent-server
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```
- 交互式 API 文档：`http://localhost:8000/docs`
- 运行健康与集群状态观测：`http://localhost:8000/health`

### 3. 动态热接入 MCP 工具（无需重启）
登录获取 JWT 后，直接调用 MCP 热插拔接口注册远程 HTTP/SSE MCP Server（所有新发现工具自动按 L3 强制审批兜底，人工定级后即时生效并广播至所有 Worker）：
```bash
# 动态注册 MCP Server
POST /api/v1/mcp/servers

# 查看已发现工具、JSON Schema 与有效风险等级
GET  /api/v1/mcp/tools?include_openai_schema=true

# 人工定级单个工具为 L0/L1/L2/L3（实时全集群同步）
PATCH /api/v1/mcp/servers/{server_name}/tools/{tool_name}/policy

# 热卸载 MCP Server（隔离清理，不影响其他连接）
DELETE /api/v1/mcp/servers/{server_name}
```

### 4. 本地 Tarkh / USB-C 推理控制面接口
`agent-server` 内置本地离线推理管理接口（默认严格仅放行本机回环地址防隐私外泄）：
```bash
# 查看 Qwen4-35B-A3B Tarkh 移动端量化档位矩阵（默认 256E-Q2-PV）
GET  /api/v1/local-llm/profiles

# 按手机 RAM / 存储 / ABI / i8mm / NPU / Vulkan 评估推荐档位与加速后端
POST /api/v1/local-llm/recommend

# 按实时 MemAvailable 计算动态 MoE 专家缓存、ubatch 与 two-wave I/O 预算
POST /api/v1/local-llm/memory-plan

# 查看当前推理路由状态 / 探测 127.0.0.1:18099(或 18766) / 运行时热切换 cloud <-> local_tarkh
GET  /api/v1/local-llm/status?check_live=true
POST /api/v1/local-llm/probe
PUT  /api/v1/local-llm/runtime
```

### 5. 运行与构建 Flutter 客户端

#### Mireo 端云版（`agent-app`）
详见 [agent-app/README.md](agent-app/README.md)：
```powershell
cd agent-app
flutter pub get
flutter run --dart-define=API_BASE_URL=http://10.0.2.2:8000
```

#### Mireo 本地离线版（`mireo-offline-app`，默认接入 `256E-Q2-PV`，支持 `Qwen4-Stream` 异构加速）
详见 [mireo-offline-app/README.md](mireo-offline-app/README.md)：
```powershell
cd mireo-offline-app
flutter pub get
flutter build apk --debug

# 可选：按需同步 Qwen4-Android-Stream 预编译 arm64-v8a 与 Hexagon HTP DSP 原生库，构建内置引擎 APK
.\scripts\sync-qwen4-stream-libs.ps1
flutter build apk --release --target-platform android-arm64
```
配合手机端 **Tarkh (`v1.1.0`)** 或 Termux 启动 `Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf`（放入手机 `内部存储/Tarkh/models/`）：
```bash
./quanta_core --host 127.0.0.1 --port 18099 \
  --model Qwen4-35B-A3B-Tarkh-Mobile-256E-Q2-PV.gguf \
  --dflash2 qwen4-dflash2-q4.pack --draft-tap block-input \
  --spec-k 4 --draft-conf 0.45 --df2-vocab 32768 --lookup-max-t 24 \
  --hot-head-tau 2.5 --kv-k8v4 --no-prefault --no-pack-dense --threads 6
```
打开 **Mireo 本地离线版 → 端侧模型 → 一键绑定 256E-Q2-PV** 即可开始全离线流式推理；未启动模型时也可直接使用本机记忆、12306 短信解析与租房合同初审。

### 6. 运行自动化测试与代码检查
```powershell
# 后端检查与测试
cd agent-server
uv run ruff check app tests
uv run pytest -v

# 本地离线版客户端检查与测试
cd ..\mireo-offline-app
flutter analyze --no-fatal-infos
flutter test -r expanded
```
