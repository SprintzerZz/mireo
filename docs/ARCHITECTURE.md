# Personal Agent（独立多子智能体手机 App）系统架构设计文档

> **版本**：v1.0  
> **目标仓库**：`d:\Project\person agent`（独立新 App 与多租户 Agent 后端）  
> **首批授权联动系统**：`D:\Project\box-im`（已有租房 App，Java Spring Boot 3.3 + uni-app）  
> **设计定位**：面向真实 C 端用户、可上架 iOS / Android / 鸿蒙应用市场的独立个人 AI 总管产品

---

## 1. 产品定位与核心设计目标

### 1.1 产品愿景
构建一个**独立的手机端 Personal Agent（个人 AI 总管）App**。它内部采用 **「1 个总控大脑 + N 个领域子 Agent」** 的插件化架构，并作为用户的个人隐私代理，按需连接用户授权的第三方 App 与外部生活服务：

* **法律助手 Sub-Agent（首批核心场景）**：经用户 OAuth 2.0 授权连接租房 App（`box-im`），拉取**房东主体信用（脱敏）+ 房源信息 + 电子/聊天合同 + 房东租客私聊记录**四维证据，进行合同风险审查、口头承诺与书面条款冲突核验，并在签约/聊天出现高危信号时主动预警；未来平滑扩展至外部拍照合同与微信聊天截图分析。
* **秘书 Sub-Agent（首批高频场景）**：接入 **12306 MCP、天气 MCP、地图 MCP** 与日程管理，覆盖高铁查票/换乘规划、出票短信自动建行程、发车/天气/通勤主动提醒，并与租房业务联动（看房预约、交租日、合同到期续租提醒）。
* **可扩展 Sub-Agent 生态**：遵循统一插件协议，后续可低成本接入财务记账、健康管理、求职/办公等子 Agent。

### 1.2 核心架构原则
1. **严格解耦、最小侵入**：Personal Agent 为独立产品与独立账号体系；`box-im` 仅作为被授权的外部资源提供方，通过标准 OAuth 2.0 + 只读 Open API / MCP + 签名 Webhook 开放能力，不耦合彼此数据库。
2. **多租户零信任隔离**：所有会话、记忆、授权 Token、向量检索均强制按 `user_id` 隔离；严禁信任客户端传入用户 ID，严禁 LLM 自由编造跨用户工具参数。
3. **读写分级与人机确认（HITL）**：读操作（查合同、查余票、查天气）丝滑静默执行；写操作与外发动作（写日历、外发消息、跳转支付）必须弹出确认卡片经用户批准。
4. **主动克制、反馈进化**：借鉴 `simplexai-labs/linger` 的主动秘书与实体记忆理念（干净自研实现，避免商用托管协议冲突），用**实体化个人 Wiki 记忆**打通跨子 Agent 上下文，用**用户轻反馈闭环**动态调优提醒策略，防止沦为骚扰推送。
5. **端侧全合规上架**：不依赖 Android ADB / 高危无障碍控屏等不可上架方案，外部封闭 App（如 12306 支付、高德导航）统一采用「MCP 查询 + 合规系统通知/日历/文本解析 + DeepLink 拉起确认」闭环。

---

## 2. 技术选型总览

采用目前业界落地最广的 **「已有 Java 业务主站 + 独立 Python AI Agent 平台」** 双栈解耦架构：

| 层级 | 组件选型 | 选型理由 |
| :--- | :--- | :--- |
| **Agent 后端语言与 Web** | **Python 3.12 + FastAPI + Pydantic v2** | AI 领域事实标准；原生 `async/await`、SSE 流式输出、WebSocket 与强类型结构化卡片 Schema 校验 |
| **多子 Agent 编排引擎** | **LangGraph** | 业界采用最广的生产级状态图引擎；原生支持多子图协作、PostgreSQL Checkpointer 持久化与 `interrupt()` 人工审批断点 |
| **外部工具协议** | **MCP (Model Context Protocol)** | 统一连接 `box-im` 租房能力、开源 `12306-mcp`、高德地图 MCP、天气 MCP，避免工具胶水代码 |
| **核心数据库 & 向量** | **PostgreSQL 16 + `pgvector`** | 单库统一承接业务表、LangGraph Checkpoint、实体 Wiki 记忆与语义向量检索，极简运维 |
| **缓存与异步调度** | **Redis 7 + ARQ / Celery + APScheduler** | 限流配额、推送冷却窗口、高/中/低优先级任务队列、定时主动提醒与夜间记忆整理 |
| **模型网关与多级路由** | **LiteLLM / OpenAI 兼容层（DashScope Qwen 为主力）** | 统一多模型接入与降级容灾；按任务优先级路由旗舰模型 / 轻量模型 / Batch API 控制成本 |
| **可观测性与评测** | **Langfuse（开源自托管）+ OpenTelemetry** | 追踪 Supervisor → Sub-Agent → MCP 全链路耗时与 Token 消耗，支撑离线回归评测 |
| **独立手机端 App** | **Flutter（Dart 3 + Riverpod + Dio + SSE）** | 端云采用统一 REST + SSE + WebSocket + Push 协议；Flutter 自绘引擎提供顺滑的流式对话、复杂交互卡片动效与 iOS/Android/鸿蒙原生级一致性体验 |
| **`box-im` 开放侧改造** | **Java 17 + Spring Boot 3.3.1（现有栈）** | 复用现有登录态、Kafka、MySQL 与 `com.boxim.legal`，仅增量增加 OAuth2、只读开放门面与 Webhook 转发 |

---

## 3. 系统总体架构与核心时序

### 3.1 总体分层架构图

```mermaid
flowchart TD
    subgraph Mobile["独立手机端 App (iOS / Android / 鸿蒙)"]
        UI_Chat["总管对话流 & 语音交互"]
        UI_Feed["主动秘书卡片流 (风险 / 行程 / 待办)"]
        UI_Wiki["个人记忆 Wiki (可查看/编辑)"]
        UI_Auth["已连接 App 授权中心"]
        OS_Cap["端侧合规能力: Push / 日历写入 / DeepLink / 短信文本粘贴"]
    end

    subgraph Gateway["Personal Agent API 与实时推送层 (FastAPI)"]
        Auth_MW["JWT 鉴权 & 多租户限流"]
        Stream_API["SSE 流式对话 & WebSocket 卡片推送"]
        Webhook_In["外部事件 Webhook 接收器 (HMAC 验签 + 幂等)"]
        Push_Svc["统一离线推送服务 (uni-push / APNs / FCM)"]
    end

    subgraph Brain["多子 Agent 编排大脑 (LangGraph)"]
        Sup["Supervisor 总控大脑 (意图路由 / 规划 / 汇总)"]
        Board["共享任务白板 TaskBlackboard (云端版 team.md)"]
        Skill_Reg["动态 Skill / Sub-Agent 注册表 (按需加载)"]
        HITL["读写权限门禁 & interrupt 审批流"]
        Sub_Legal["法律助手 Sub-Agent (四维租房分析 / 合同审查)"]
        Sub_Sec["秘书 Sub-Agent (12306 / 天气 / 日程 / 通勤)"]
        Sub_Ext["未来扩展 Sub-Agent (财务 / 健康 / 办公)"]
    end

    subgraph Core["记忆、主动引擎与调度层"]
        Wiki_Mem["实体化个人 Wiki 记忆 (PG + pgvector)"]
        Pro_Eng["Proactive 主动引擎 (事件驱动 + 定时巡检)"]
        Fb_Loop["负反馈夜间自进化器 (策略参数动态调优)"]
        Model_Sch["四级优先级模型调度器 (P0 实时 / P1 事件 / P2 巡检 / P3 夜间)"]
    end

    subgraph Connectors["Connector 与 MCP 网关层"]
        OAuth_Vault["OAuth2 令牌加密托管库 (AES-256-GCM)"]
        MCP_Box["box-im Connector / MCP Client"]
        MCP_12306["12306 MCP Server"]
        MCP_Life["天气 / 高德地图 MCP Server"]
    end

    subgraph External["外部授权与生态服务"]
        BoxIM["租房 App: D:/Project/box-im (OAuth2 + Open API + Webhook)"]
        Rail["12306 实时余票与车次数据"]
        MapW["天气与地理路线 API"]
    end

    Mobile --> Gateway
    Gateway --> Sup
    Webhook_In --> Pro_Eng
    Sup <--> Board
    Sup --> Skill_Reg
    Sup --> HITL
    Sup --> Sub_Legal
    Sup --> Sub_Sec
    Sup -.-> Sub_Ext

    Sub_Legal <--> Board
    Sub_Sec <--> Board
    Sub_Legal <--> Wiki_Mem
    Sub_Sec <--> Wiki_Mem
    Pro_Eng --> Sup
    Pro_Eng --> Push_Svc
    Fb_Loop --> Pro_Eng
    Fb_Loop --> Wiki_Mem
    Sup --> Model_Sch
    Pro_Eng --> Model_Sch

    Sub_Legal --> MCP_Box
    Sub_Sec --> MCP_Box
    Sub_Sec --> MCP_12306
    Sub_Sec --> MCP_Life
    MCP_Box --> OAuth_Vault

    MCP_Box --> BoxIM
    BoxIM -. "签名 Webhook 事件" .-> Webhook_In
    MCP_12306 --> Rail
    MCP_Life --> MapW
    Push_Svc --> OS_Cap
```

### 3.2 核心场景时序图

#### 场景 A：按需 OAuth2 授权 + 跨子 Agent 并行协同
> 用户提问：“我周六要去杭州看王房东那套房，帮我看看合同有没有坑，顺便安排下高铁和天气。”

```mermaid
sequenceDiagram
    actor U as 手机端用户
    participant App as Personal Agent App
    participant Sup as Supervisor 总控 (LangGraph)
    participant Box as 租房 App (box-im)
    participant Legal as 法律助手 Sub-Agent
    participant Sec as 秘书 Sub-Agent
    participant MCP as 12306 & 天气/地图 MCP

    U->>App: 发送自然语言请求
    App->>Sup: POST /api/v1/chat/stream (JWT)
    Sup->>Sup: 检查用户是否已授权 box-im
    alt 尚未授权或 Token 已失效
        Sup-->>App: 推送 oauth_connect_card (按需授权卡)
        U->>Box: 点击卡片拉起 box-im OAuth2 授权页并同意 Scope
        Box-->>App: 回调 auth_code (PKCE)
        App->>Sup: POST /api/v1/connectors/boxim/callback 换取 Token 并自动续跑
    end

    Sup->>Sup: 创建共享任务白板 TaskBlackboard (写明双方职责与权限)
    par 并行派发子 Agent
        Sup->>Legal: 分配任务: 四维租房风险分析
        Legal->>Box: OAuth Bearer 拉取房东脱敏信用 + 房源 + 合同 + 私聊记录
        Box-->>Legal: 返回结构化证据 (含已有规则审查结果)
        Legal->>Legal: 跨源冲突比对 (口头承诺 vs 合同条款) + 法规校验
        Legal-->>Sup: 写入白板: 风险报告摘要 & 证据引用
    and
        Sup->>Sec: 分配任务: 查周六看房行程 + 高铁 + 天气
        Sec->>Box: 读取看房预约时间 & 房源城市/经纬度
        Sec->>MCP: 查周六出发地->杭州 12306 余票 + 杭州天气 + 车站到小区路线
        MCP-->>Sec: 返回车次/天气/通勤时间
        Sec-->>Sup: 写入白板: 出行方案 & 日历写入待审批项
    end

    Sup->>Sup: 汇总白板产出 -> 组装组合卡片 (风险卡 + 出行卡 + 日历确认按钮)
    Sup-->>App: SSE 流式输出文字 + 结构化 CardPayload
    App-->>U: 展示一站式「周六看房行前简报」
```

#### 场景 B：事件驱动主动提醒 + 负反馈自进化闭环

```mermaid
sequenceDiagram
    participant Box as box-im 后端 (Kafka)
    participant Wh as Agent Webhook 接收器
    participant Pro as Proactive 主动引擎
    participant Legal as 法律助手 Sub-Agent
    participant App as 手机端 App (Push)
    participant Night as 夜间复盘任务 (P3)

    Box->>Wh: POST /webhooks/boxim (CONTRACT_PENDING_SIGN, HMAC签名)
    Wh->>Wh: 验签 + event_id 幂等去重
    Wh->>Pro: 投递 P1 事件任务
    Pro->>Pro: 校验用户安静时段 & 免打扰策略
    Pro->>Legal: 静默执行四维风险初审 (只读)
    Legal-->>Pro: 识别出 2 条高危条款 (押金扣留/维修转嫁)
    Pro->>App: 推送「签约前风险预警卡」+ 离线 Push
    App->>Pro: 用户点击卡片反馈: 「稍后提醒」或「不再提醒此类」
    Pro->>Pro: 写入 pa_proactive_feedback
    Note over Night: 每日凌晨 02:00 低谷 Batch 执行
    Night->>Night: 汇总近 14 天反馈 -> 更新用户 pa_user_policy + 增量整理实体 Wiki
```

---

## 4. 多子 Agent 编排与共享白板设计

### 4.1 Supervisor 与子 Agent 分工拓扑

采用 LangGraph 的 **「Supervisor Graph + 子图（Subgraph）」** 模式，避免单一巨型 Prompt 导致工具幻觉：

* **Supervisor 总控节点**：
  1. 读取用户 `pa_entity_wiki` 索引目录（仅摘要，不塞全文）和 `pa_external_connection` 授权状态；
  2. 只加载精简的 **Sub-Agent 注册表摘要**（动态按需加载 Skills，防止上下文膨胀）；
  3. 识别意图：单领域直通单个 Sub-Agent；跨领域则初始化 `TaskBlackboard`，通过 LangGraph `Send` API 并行派发多个 Sub-Agent；
  4. 汇总白板产出，统一做 PII 检查、格式校验和手机卡片组装。

### 4.2 共享任务白板 Schema（云端多租户版 `team.md`）

借鉴 Linger `team.md` 的核心思想，将其工程化为可持久化、按 `user_id` 隔离的结构化状态对象（存入 LangGraph State 与 `pa_task_blackboard` 表）：

```python
class AgentAssignment(BaseModel):
    agent_id: str                  # "legal_agent" | "secretary_agent"
    objective: str                 # 本次子任务目标
    allowed_scopes: list[str]      # 本次允许调用的授权 Scope 白名单
    status: Literal["pending", "running", "waiting_approval", "done", "failed"]
    summary: str | None = None
    output_artifacts: dict = {}    # 结构化产出（风险列表、车次方案等）

class TaskBlackboard(BaseModel):
    task_id: str
    user_id: str
    root_goal: str
    shared_facts: dict = {}        # 子 Agent 间共享的中间事实（如房源城市、看房时间）
    assignments: list[AgentAssignment]
    pending_approvals: list[dict] = []  # 需用户确认的 L2/L3 写操作
    cards: list[dict] = []              # 最终渲染给手机端的卡片数组
```

### 4.3 首批两个核心 Sub-Agent 内部设计

#### 1. 法律助手 Sub-Agent（`legal_agent`）
内部采用**确定性状态流**（禁止纯自由发挥，保证法律严肃性与可追溯性）：

```text
[Scope 检查(未授权则吐授权卡)]
   ↓
[四维证据并行拉取]
   ├── 房东主体信用 (脱敏: 认证状态/产权还是转租授权/有效举报数/评价均分与低分标签)
   ├── 房源信息 (rent_house: 月租/付款方式/面积/配套/地址)
   ├── 合同文本 (rent_contract 快照或 PDF / 聊天合同文件 / 外部拍照上传合同)
   └── 聊天记录 (im_private_message 双方最近未撤回文字消息)
   ↓
[确定性规则核验 + 跨源冲突比对]
   · 重点检测：聊天口头承诺 vs 合同书面条款冲突（押金、维修、提前退租、物业费、涨租）
   · 重点检测：二房东转租授权缺失、高举报房东、霸王违约金条款
   ↓
[法规依据检索与核验]
   · 阶段一：可直接委托调用 box-im 现有 com.boxim.legal 规则审查与三路法规 RAG，叠加本侧房东画像
   · 阶段二：在 Personal Agent 侧独立沉淀《民法典》租赁编及地方条例向量库，支持非平台合同
   ↓
[证据锚点绑定 + 强制免责声明 + 生成 legal_risk_card]
```

#### 2. 秘书 Sub-Agent（`secretary_agent`）
定位为用户的「出行、天气与个人日程管家」：
* **12306 出行模块**：
  * **查票与规划**：通过 MCP Client 连接开源 `12306-mcp`（支持查余票、中转、经停站、车次筛选）；
  * **购票合规闭环**：输出 `train_plan_card`，点击按钮通过 URL Scheme / DeepLink 拉起官方 12306 App 人工实名确认支付；
  * **行程零侵入入库**：支持用户复制/转发 12306 出票短信或订单文本给秘书，用轻量模型抽取 `车次 / 日期 / 出发到达站 / 发车时间 / 座位 / 检票口` 存入 `pa_trip_itinerary`，自动创建发车前提醒任务。
* **天气与通勤模块**：接入天气 MCP + 高德地图 MCP；结合用户的常驻城市或 `box-im` 房源 `longitude/latitude`（GCJ-02），在看房日、出行日自动给穿衣/带伞建议与交通耗时预估。
* **租房全生命周期提醒**：消费 `box-im` 合同与预约数据，自动计算并维护：
  * 看房预约确认 → 看房前 2 小时提醒 + 导航 + 现场验房避坑清单；
  * 电子合同生效 → 按 `pay_type`（押一付一/押一付三等）推算每月交租日前 3 天提醒；
  * 合同到期前 30 天 → 提醒是否续租或提前书面告知退租（防止自动续约/扣押金纠纷）。

### 4.4 Sub-Agent 插件化注册规范（面向未来扩展）
新增子 Agent 只需实现统一 `SubAgentPlugin` 清单并注册到 `SkillRegistry`，无需修改总控核心代码：

```python
class SubAgentManifest(BaseModel):
    agent_id: str                  # 唯一标识，如 "finance_agent"
    display_name: str              # 显示名称
    description: str               # 给 Supervisor 路由看的简短能力描述（控制在 100 字内）
    required_connectors: list[str] # 依赖的外部授权连接器，如 ["boxim"]
    tools: list[ToolPolicy]        # 工具清单及每个工具的权限等级 (L0~L3)
    card_types: list[str]          # 支持输出的前端卡片类型
```

---

## 5. 核心优化设计（多租户云端化改造 Linger 精髓）

### 5.1 三层记忆体系与实体化个人 Wiki（Entity Wiki Memory）
解决多子 Agent 间上下文割裂、传统纯向量碎片难以纠错的问题：

1. **L1 工作记忆（Working Memory）**：存于 Redis 与 LangGraph PostgreSQL Checkpointer，保存当前多轮对话与执行断点（TTL / 滑动压缩）。
2. **L2 事件情景日志（Episodic Memory）**：对话摘要、审查记录、出行历史等时序事实。
3. **L3 实体化个人 Wiki（`pa_entity_wiki`）**：按实体维度维护结构化 Markdown + JSON 事实页，所有子 Agent 共享读取（“告诉一个 Agent，所有 Agent 都知道”），并在手机端对用户**完全透明、可手动修改或删除**：
   * `entity_type = "user_profile"`：常驻城市、通勤偏好、作息安静时段、怕冷/出行习惯；
   * `entity_type = "rental_case"`：意向小区、预算、已绑定房源/房东要点、关键口头承诺、重要租期节点；
   * `entity_type = "travel_profile"`：常用出发车站、席别偏好、近期已购车次；
   * **夜间增量整理（Nightly Consolidation，每日 02:00）**：扫描用户当天新对话与授权事件，用模型做事实归并、冲突覆盖（新事实取代旧事实）并刷新 `embedding`，保持记忆干净紧凑。

### 5.2 主动提醒引擎与负反馈自进化（Proactive + Feedback Loop）
主动秘书最怕沦为“垃圾推送”，通过 **三层防打扰 + 夜间策略自进化** 保证体验克制：

* **硬性防打扰护栏**：
  1. 安静时段（默认 22:30~07:30，仅 `CRITICAL` 级如 2 小时内发车晚点可穿透）；
  2. 同类事件冷却窗口（Redis 分布式锁/去重键，如同一份合同风险 24h 内不重复强 Push）；
  3. 每日强 Push 上限（默认普通提醒最多 3 条/天，其余静默聚合进 App 信息流卡片）。
* **卡片轻反馈机制**：每张主动卡片底部内置 4 个轻操作按钮：
  * `done`（已处理）
  * `snooze`（稍后提醒）
  * `remind_earlier`（下次早点提醒）
  * `mute_category`（减少/关闭此类提醒）
* **夜间策略自进化**：低谷批处理任务读取用户近 14~30 天的 `pa_proactive_feedback`，自动更新该用户 `pa_user_policy` 中的策略 JSON（例如：`train_lead_minutes: 120 -> 180`、`weather_notify_mode: "all" -> "alert_only"`、`chat_risk_sensitivity: "medium" -> "high"`），无需用户去复杂设置页手动调参。

### 5.3 读写权限分级与审批门禁（Read Free / Write Gated）

| 权限级别 | 动作示例 | 执行策略 |
| :--- | :--- | :--- |
| **L0 公共只读** | 查 12306 余票、查天气、查路线、查公开法规 | **静默自动执行**，无需确认 |
| **L1 私有只读** | 拉取已授权 `box-im` 合同/房源/聊天/脱敏房东信用、读个人 Wiki | 校验 OAuth Scope 有效后**静默自动执行**；若未授权则吐出 `oauth_connect_card` |
| **L2 本地状态写入** | 新增个人日程、写入手机系统日历、更新 Wiki 偏好 | 默认触发 LangGraph `interrupt()` 吐出 `approval_action_card`；用户可对该类勾选“以后自动允许” |
| **L3 外部敏感写/外发** | 向房东发送交涉消息、跳转 12306 下单支付、解绑账号 | **强制每次弹窗确认**，绝不允许自动静默执行 |

### 5.4 四级优先级模型调度与成本控制（Priority Model Scheduler）

| 优先级 | 业务场景 | 队列与模型策略 | 成本与稳定性设计 |
| :--- | :--- | :--- | :--- |
| **P0 实时交互** | 手机端用户主动对话、法律追问、审批恢复 | 独立高优协程池 + 主力推理模型（如 `qwen-plus`） | 独立 RPM 限流池，保障首字延迟（TTFT < 1.5s） |
| **P1 即时事件** | `box-im` 待签合同初审、高危聊天预警、临近发车变动 | 异步高优队列（ARQ/Celery `high`）+ 规则前置过滤 + 主力模型 | 聊天关键词先走本地正则/词典过滤，95% 常规闲聊零 LLM 调用 |
| **P2 定时巡检** | 12306 短信解析、早间天气简报、交租/看房提醒文案生成 | 普通队列 + 轻量模型（如 `qwen-turbo` / `qwen-flash`） | 定时任务按用户 ID 哈希打散在时间窗内执行，防整点雪崩 |
| **P3 夜间离线** | 个人实体 Wiki 夜间合并整理、负反馈策略复盘 | 低谷批处理队列（02:00~05:00）+ Batch API | 错峰降本 50%，失败可安全重试不影响白天体验 |

---

## 6. `box-im` 开放授权与双向接口契约

针对 [D:\Project\box-im](file:///D:/Project/box-im/README.md) 的最小侵入式改造方案：

### 6.1 OAuth 2.0（Authorization Code + PKCE）授权契约

* **授权端点（`box-im` 新增）**：
  * `GET /open/oauth/authorize`：展示授权页（需 `box-im` 登录态），列出本次申请的 Scope 中文说明；
  * `POST /open/oauth/approve`：用户确认后生成一次性 `code`（TTL 5 分钟，绑定 `code_challenge`）并重定向回 Personal Agent DeepLink/Callback；
  * `POST /open/oauth/token`：Personal Agent 后端用 `client_id + client_secret + code + code_verifier` 换取 `access_token`（2h）与 `refresh_token`（30d，支持轮换）；
  * `POST /open/oauth/revoke`：用户在任一 App 解绑时立即吊销令牌并停止 Webhook 推送。
* **细粒度 Scope 定义**：

| Scope | 对应 `box-im` 数据源 | 权限与脱敏说明 |
| :--- | :--- | :--- |
| `rent:profile.read` | `im_user` | 仅返回脱敏昵称、头像、用户外部唯一标识（`open_id`） |
| `rent:contract.read` | `rent_contract` + 对象存储 PDF | 仅限 `tenant_id = 授权用户` 的合同；返回条款快照与临时只读解析文本（**不暴露永久公网 URL**） |
| `rent:house.read` | `rent_house`、`rent_house_image` | 仅返回用户咨询/预约/签约关联的房源及经纬度 |
| `rent:chat.read` | `im_private_message`、`im_file_info` | 读取前**先冲刷 Redis 私聊暂存区**，**过滤 `im_message_deletion` 已删消息与撤回消息**；仅返回文字与经 `im_file_info` 校验的合同文件元数据，上限 300 条 |
| `rent:landlord_credit.read` | `im_user`、`rent_landlord_apply`、`rent_house_report`、`rent_house_review` | **严格脱敏聚合**：仅返回是否认证房东、认证凭证类型（房产证/转租授权书）、已核实举报次数与原因分布、租后评分均值与高频标签；**严禁返回房东身份证号、真实手机号与证件原图** |
| `rent:appointment.read` | `rent_appointment` | 仅返回当前用户的看房预约时间、状态与关联房源 ID |
| `rent:legal.invoke` | 现有 `com.boxim.legal` 服务 | 可选复用 `box-im` 已有规则审查与法规检索结果 |
| `rent:events.subscribe` | Kafka 业务事件转发 | 授权向 Personal Agent 推送该用户相关的租房事件 Webhook |

### 6.2 `box-im` 只读 Open API 门面清单

所有接口均通过 `Authorization: Bearer <oauth_access_token>` 鉴权，`box-im` 从 Token 解析授权用户与允许的 Scope（严禁由请求参数决定 `tenantId`）：

| 方法与路径 | 所需 Scope | 用途 |
| :--- | :--- | :--- |
| `GET /open/v1/rent/contracts` | `rent:contract.read` | 获取当前租客的租赁合同列表（含状态、租期、付款方式） |
| `GET /open/v1/rent/contracts/{contractId}/evidence-bundle` | `rent:contract.read` + `rent:house.read` + `rent:chat.read` + `rent:landlord_credit.read` | **一键拉取四维法律分析聚合包**（合同文本/页码块 + 房源 + 脱敏房东信用 + 双方私聊证据，单次 RTT 减少网络开销） |
| `GET /open/v1/rent/chats/{peerOpenId}/messages` | `rent:chat.read` | 拉取与指定房东的最近私聊文字及已登记合同文件列表（支持 `afterSeq` 增量拉取） |
| `GET /open/v1/rent/landlords/{landlordOpenId}/credit` | `rent:landlord_credit.read` | 获取脱敏房东信用画像 |
| `GET /open/v1/rent/appointments` | `rent:appointment.read` | 获取待进行/已确认的看房预约列表（含房源城市与经纬度） |
| `POST /open/v1/rent/legal/rule-check` | `rent:legal.invoke` | （可选）复用 `box-im` 现有规则引擎与法规库执行快速初审 |

### 6.3 签名 Webhook 事件契约（`box-im` → Personal Agent）

* **投递地址**：`POST https://<agent-api>/api/v1/webhooks/boxim`
* **安全验签**：请求头携带 `X-BoxIM-Event-Id`（全局唯一幂等 ID）、`X-BoxIM-Timestamp`（防 5 分钟重放）、`X-BoxIM-Signature`（`HMAC-SHA256(webhook_secret, timestamp + "." + raw_body)`）。
* **事件清单**：
  1. `CONTRACT_PENDING_SIGN`：房东发起电子合同待租客签署 → 触发法律助手静默初审并推预警卡；
  2. `CONTRACT_SIGNED`：合同签署完成 → 触发秘书助手生成交租日与到期前 30 天提醒计划，写入租房实体 Wiki；
  3. `APPOINTMENT_CONFIRMED`：房东确认看房预约 → 触发秘书助手准备看房前提醒、天气与路线/12306 联动建议；
  4. `CHAT_CONTRACT_FILE_SENT`：私聊中对方发送 PDF/DOCX 文件 → 触发轻量提示“收到疑似合同文件，是否立即审查？”；
  5. `CHAT_RISK_SIGNAL`（可选）：`box-im` 侧轻量正则命中高频敏感词（如“先打定金/不退押金/违约金”）且距离上次提醒超过冷却期 → 通知 Personal Agent 决定是否静默提醒租客。

---

## 7. 数据库 Schema 设计

### 7.1 Personal Agent 独立库（PostgreSQL 16 + `pgvector`）

```sql
CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Personal Agent 独立用户表
CREATE TABLE pa_user (
    id              BIGINT PRIMARY KEY,
    phone_hash      VARCHAR(64) UNIQUE,
    nickname        VARCHAR(64) NOT NULL,
    avatar_url      VARCHAR(512) DEFAULT '',
    timezone        VARCHAR(32) NOT NULL DEFAULT 'Asia/Shanghai',
    status          SMALLINT NOT NULL DEFAULT 1, -- 1正常 0禁用
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. 手机推送设备表（支持 uni-push / APNs / FCM）
CREATE TABLE pa_user_device (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES pa_user(id),
    push_cid        VARCHAR(128) NOT NULL UNIQUE,
    platform        VARCHAR(16) NOT NULL, -- android / ios / harmony
    app_version     VARCHAR(32) DEFAULT '',
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_pa_device_user ON pa_user_device(user_id, is_active);

-- 3. 外部 App OAuth2 授权连接表（令牌密文存储）
CREATE TABLE pa_external_connection (
    id                      BIGINT PRIMARY KEY,
    user_id                 BIGINT NOT NULL REFERENCES pa_user(id),
    provider                VARCHAR(32) NOT NULL, -- 'boxim' | 'calendar' | ...
    external_user_id        VARCHAR(128) NOT NULL,
    scopes                  TEXT[] NOT NULL,
    access_token_enc        BYTEA NOT NULL,       -- AES-256-GCM 密文
    refresh_token_enc       BYTEA,
    token_expires_at        TIMESTAMPTZ,
    status                  VARCHAR(16) NOT NULL DEFAULT 'ACTIVE', -- ACTIVE / EXPIRED / REVOKED
    last_synced_at          TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, provider)
);

-- 4. 对话会话与消息表（支持富卡片 JSONB）
CREATE TABLE pa_conversation (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES pa_user(id),
    title           VARCHAR(128) DEFAULT '私人总管',
    thread_id       VARCHAR(64) NOT NULL UNIQUE, -- 对应 LangGraph thread_id
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_pa_conv_user ON pa_conversation(user_id, updated_at DESC);

CREATE TABLE pa_message (
    id              BIGINT PRIMARY KEY,
    conversation_id BIGINT NOT NULL REFERENCES pa_conversation(id),
    user_id         BIGINT NOT NULL,
    role            VARCHAR(16) NOT NULL, -- user / assistant / proactive / system
    agent_id        VARCHAR(32),          -- supervisor / legal_agent / secretary_agent
    content         TEXT NOT NULL DEFAULT '',
    cards_json      JSONB NOT NULL DEFAULT '[]'::jsonb,
    trace_id        VARCHAR(64),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_pa_msg_conv ON pa_message(conversation_id, created_at DESC);

-- 5. 多子 Agent 共享任务白板（云端版 team.md）
CREATE TABLE pa_task_blackboard (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    conversation_id BIGINT NOT NULL,
    root_goal       TEXT NOT NULL,
    state_json      JSONB NOT NULL, -- TaskBlackboard 完整快照
    status          VARCHAR(16) NOT NULL DEFAULT 'RUNNING', -- RUNNING / WAITING_APPROVAL / COMPLETED / FAILED
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_pa_board_user ON pa_task_blackboard(user_id, status, updated_at DESC);

-- 6. 实体化个人 Wiki 记忆表（所有子 Agent 共享 + 用户可见可编辑）
CREATE TABLE pa_entity_wiki (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    entity_type     VARCHAR(32) NOT NULL, -- user_profile / rental_case / travel_profile / contact_note
    entity_key      VARCHAR(128) NOT NULL, -- 如 'boxim:contract:10086' 或 'default_travel'
    title           VARCHAR(128) NOT NULL,
    summary_md      TEXT NOT NULL,        -- 可读可编辑 Markdown 实体档案
    facts_json      JSONB NOT NULL DEFAULT '{}'::jsonb,
    embedding       vector(1536),         -- pgvector 语义检索
    version         INT NOT NULL DEFAULT 1,
    source_tags     TEXT[] NOT NULL DEFAULT '{}', -- ['boxim', 'chat', 'user_edit']
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, entity_type, entity_key)
);
CREATE INDEX idx_pa_wiki_user_type ON pa_entity_wiki(user_id, entity_type);
CREATE INDEX idx_pa_wiki_embedding ON pa_entity_wiki USING hnsw (embedding vector_cosine_ops);

-- 7. 写操作人工审批表（联动 LangGraph interrupt）
CREATE TABLE pa_approval_request (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    thread_id       VARCHAR(64) NOT NULL,
    agent_id        VARCHAR(32) NOT NULL,
    tool_name       VARCHAR(64) NOT NULL,
    risk_level      VARCHAR(8) NOT NULL, -- L2 / L3
    action_summary  VARCHAR(512) NOT NULL,
    payload_json    JSONB NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'PENDING', -- PENDING / APPROVED / REJECTED / EXPIRED
    expires_at      TIMESTAMPTZ NOT NULL,
    decided_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_pa_approval_user ON pa_approval_request(user_id, status, expires_at);

-- 8. 主动提醒任务队列 & 行程表
CREATE TABLE pa_proactive_reminder (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    category        VARCHAR(32) NOT NULL, -- rental_legal / rental_pay / rental_expire / viewing / train_12306 / weather
    dedup_key       VARCHAR(128) NOT NULL,
    priority        SMALLINT NOT NULL DEFAULT 2, -- 1高危强Push 2普通提醒 3静默卡片
    trigger_at      TIMESTAMPTZ NOT NULL,
    title           VARCHAR(128) NOT NULL,
    payload_json    JSONB NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'PENDING', -- PENDING / SENT / SNOOZED / CANCELLED
    sent_at         TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, dedup_key)
);
CREATE INDEX idx_pa_reminder_scan ON pa_proactive_reminder(status, trigger_at);

CREATE TABLE pa_trip_itinerary (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    trip_type       VARCHAR(16) NOT NULL DEFAULT 'TRAIN_12306',
    train_no        VARCHAR(16) NOT NULL,
    depart_station  VARCHAR(64) NOT NULL,
    arrive_station  VARCHAR(64) NOT NULL,
    depart_time     TIMESTAMPTZ NOT NULL,
    arrive_time     TIMESTAMPTZ,
    seat_info       VARCHAR(64) DEFAULT '',
    ticket_gate     VARCHAR(32) DEFAULT '',
    linked_entity   VARCHAR(128), -- 可关联租房看房预约 entity_key
    source          VARCHAR(16) NOT NULL DEFAULT 'TEXT_PARSE', -- TEXT_PARSE / MANUAL
    status          VARCHAR(16) NOT NULL DEFAULT 'UPCOMING',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_pa_trip_user_time ON pa_trip_itinerary(user_id, depart_time);

-- 9. 用户主动策略配置 & 负反馈日志（Linger 式自进化核心）
CREATE TABLE pa_user_policy (
    user_id             BIGINT PRIMARY KEY REFERENCES pa_user(id),
    quiet_start         TIME NOT NULL DEFAULT '22:30',
    quiet_end           TIME NOT NULL DEFAULT '07:30',
    daily_push_cap      SMALLINT NOT NULL DEFAULT 3,
    policy_json         JSONB NOT NULL DEFAULT '{
        "train_lead_minutes": 120,
        "viewing_lead_minutes": 120,
        "rent_pay_lead_days": 3,
        "weather_mode": "alert_only",
        "muted_categories": []
    }'::jsonb,
    last_refined_at     TIMESTAMPTZ,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE pa_proactive_feedback (
    id              BIGINT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    reminder_id     BIGINT NOT NULL,
    category        VARCHAR(32) NOT NULL,
    feedback_type   VARCHAR(24) NOT NULL, -- done / snooze / remind_earlier / mute_category / ignored
    note            VARCHAR(255) DEFAULT '',
    processed       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_pa_fb_nightly ON pa_proactive_feedback(processed, user_id, created_at);

-- 10. 外部 Webhook 幂等防重日志
CREATE TABLE pa_webhook_event_log (
    event_id        VARCHAR(64) PRIMARY KEY,
    provider        VARCHAR(32) NOT NULL,
    event_type      VARCHAR(48) NOT NULL,
    payload_hash    CHAR(64) NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'RECEIVED',
    received_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### 7.2 `box-im` 侧轻量增量表（MySQL 8）
仅需在 `box-im` 增加 3 张表支撑开放平台能力，不改任何原有租房/IM 表结构：
1. `open_oauth_client`（登记 Personal Agent 应用的 `client_id`、加密 `client_secret`、合法 `redirect_uri`、Webhook URL 与 Secret）；
2. `open_oauth_token`（记录 `user_id`、`client_id`、授权 `scopes`、`access_token_hash`、`refresh_token_hash`、过期与撤销时间）；
3. `open_webhook_outbox`（事务性 Outbox 表，保证租房合同/看房预约事件可靠异步投递至 Personal Agent，带重试与死信标记）。

---

## 8. 手机端 App 信息架构与富卡片协议

### 8.1 核心页面设计（4 个主入口）
1. **「总管」首页（主工作台）**：
   * 顶部：今日主动简报条（如“今日 1 条高危合同待看 · 明早 G123 次列车天气提示”）；
   * 主区：类聊天式混合信息流（文字 + 交互卡片 + 语音输入 + 快捷贴入 12306 短信/上传合同图片）；
   * 底部/顶部芯片：一键切入专项上下文（`租房法律审查`、`查 12306`、`今日天气与行程`）。
2. **「提醒」Tab（主动秘书卡片流）**：按时间轴聚合所有待处理卡片（合同预警、交租倒计时、看房预约、高铁发车），每张卡片带 `已处理 / 稍后 / 早点提醒 / 减少此类` 轻反馈按钮。
3. **「记忆」Tab（个人 Wiki 档案）**：可视化展示「我的租房档案」「我的出行习惯」等实体页，允许用户一键纠错、关闭某类记忆或彻底清空。
4. **「连接」Tab（授权 App 管理中心）**：展示已连接/可连接生态（`租房 App (box-im)`、系统日历、离线推送开关），清晰展示已开放 Scope 列表，支持**一键撤销授权**。

### 8.2 端云统一富卡片协议（`CardPayload`）

```json
{
  "card_id": "card_20261125_001",
  "card_type": "legal_risk_card",
  "agent_id": "legal_agent",
  "title": "合同与聊天记录发现 2 处冲突风险",
  "severity": "HIGH",
  "data": {
    "landlord_credit": { "verified": true, "cert_type": "转租授权书", "valid_reports": 1, "avg_rating": 3.8 },
    "risks": [
      {
        "level": "HIGH",
        "title": "押金退还条件与聊天承诺冲突",
        "contract_quote": "第8条：提前退租没收全部押金",
        "chat_quote": "房东(11-20)：提前15天说好找到下家就全退",
        "legal_basis": "《民法典》第585条",
        "suggestion": "签约前将聊天约定写入补充条款"
      }
    ],
    "disclaimer": "结果仅供法律信息参考，不构成正式律师意见。"
  },
  "actions": [
    { "type": "deeplink", "label": "去租房 App 查看合同", "url": "boxim://contract/10086" },
    { "type": "prompt", "label": "帮我起草与房东的修改话术", "text": "帮我针对第8条写一段温和坚定的协商话术" }
  ],
  "feedback_enabled": true
}
```

其他标准卡片类型同构复用：`oauth_connect_card`（按需授权卡）、`train_plan_card`（12306 车次与 DeepLink 购票卡）、`weather_brief_card`（天气与通勤卡）、`approval_action_card`（L2/L3 审批确认卡）。

---

## 9. 安全、隐私、可观测性与评测体系

1. **Token 与隐私数据加密**：
   * `pa_external_connection` 中的 OAuth Token 采用信封加密（AES-256-GCM），密钥托管于环境变量/KMS，禁止明文落日志；
   * **入模 PII 脱敏中间件**：发往云端大模型前，自动对身份证号、银行卡号、精确手机号掩码替换（保留最后 4 位用于核对）；
   * **数据最小化保留**：从 `box-im` 拉取的原始私聊记录仅用于当次分析与证据摘要，默认**不永久复制全量原始聊天明文**，仅沉淀脱敏后的关键法律风险结论与证据锚点。
2. **多租户防越权（防 Prompt Injection 越权读他人数据）**：
   * Tool 执行层通过 LangGraph `RunnableConfig["configurable"]["user_id"]` 注入当前登录用户，**Tool 入参签名中不暴露 `user_id` 给大模型填写**，彻底杜绝提示词注入导致越权查询。
3. **可观测性与自动化评测（Langfuse）**：
   * 每次对话、Webhook 事件和夜间整理分配全局 `trace_id`，记录每个节点延迟、Token 消耗、MCP 调用成功率、人工审批通过率；
   * 建立 3 组核心回归评测集（Eval）：
     * 租房四维冲突识别集（口头承诺 vs 合同条款召回率、法条幻觉率）；
     * 12306 短信解析与余票筛选准确率；
     * 主动提醒精准度（通过 `pa_proactive_feedback` 统计有用率与打扰率）。

---

## 10. 推荐工程目录结构与分期落地路线

### 10.1 `d:\Project\person agent` 推荐目录结构

```text
d:\Project\person agent\
├── docs\
│   └── ARCHITECTURE.md                  # 本架构设计文档
├── deploy\
│   └── docker-compose.yml               # PostgreSQL(pgvector) + Redis + Langfuse + MCP 服务
├── agent-server\                        # Python 独立多子 Agent 后端
│   ├── pyproject.toml
│   ├── app\
│   │   ├── main.py                      # FastAPI 入口
│   │   ├── config.py                    # 环境配置 & 多级模型路由配置
│   │   ├── api\                         # auth / chat(SSE) / approvals / connectors / wiki / webhooks
│   │   ├── graph\
│   │   │   ├── state.py                 # LangGraph 全局 State & TaskBlackboard
│   │   │   ├── supervisor.py            # Supervisor 总控路由与汇总
│   │   │   ├── registry.py              # Sub-Agent / Skill 动态注册中心
│   │   │   └── agents\
│   │   │       ├── legal_agent.py       # 法律助手 Sub-Agent 子图
│   │   │       └── secretary_agent.py   # 秘书 Sub-Agent 子图 (12306/天气/日程)
│   │   ├── connectors\
│   │   │   ├── oauth_vault.py           # OAuth2 Token 加密存储与自动刷新
│   │   │   ├── boxim_client.py          # box-im Open API 封装 (含四维证据包)
│   │   │   └── mcp_manager.py           # 12306-mcp / 天气 / 地图 MCP Client 池
│   │   ├── memory\
│   │   │   ├── wiki_store.py            # 实体化个人 Wiki 读写与向量检索
│   │   │   └── nightly_consolidator.py  # 夜间记忆整理与冲突合并
│   │   ├── proactive\
│   │   │   ├── scheduler.py             # 定时巡检与事件触发分发
│   │   │   ├── policy_refiner.py        # 负反馈夜间策略自进化
│   │   │   └── push_dispatcher.py       # 离线 Push + 冷却频控
│   │   ├── security\
│   │   │   ├── pii_masker.py            # PII 脱敏中间件
│   │   │   └── webhook_verify.py        # HMAC-SHA256 验签
│   │   └── models\                      # SQLAlchemy ORM & Alembic 迁移脚本
│   └── tests\                           # 单元测试 + Agent 回归评测
└── agent-app\                           # 独立手机端 App (Flutter)
    ├── lib\
    │   ├── features\                    # chat(总管对话) / reminders(提醒卡片流) / wiki(个人记忆) / connectors(授权中心)
    │   └── shared\cards\                # 标准化富交互卡片组件库 (CardPayload 渲染器)
```

### 10.2 分期实施路线图

| 阶段 | 目标与交付物 | 验收里程碑 |
| :--- | :--- | :--- |
| **Phase 1：独立底座 + 秘书 Sub-Agent MVP** | 1. 搭建 `agent-server`（FastAPI + LangGraph + PG/pgvector + Redis）与基础设施 Docker Compose；<br>2. 实现 Supervisor + 秘书 Sub-Agent + 接入 `12306-mcp` 与天气 MCP；<br>3. 跑通 12306 短信解析建行程 + 定时主动提醒 + 手机端对话/卡片流 | 手机端可流畅查高铁/天气、粘贴 12306 短信自动建提醒、发车前收到离线推送与反馈按钮 |
| **Phase 2：`box-im` 开放授权 + 法律助手 Sub-Agent** | 1. 在 `D:\Project\box-im` 实现 OAuth 2.0（PKCE）、四维只读 Open API（含脱敏房东信用）与签名 Webhook；<br>2. 在 `agent-server` 实现按需 `oauth_connect_card` + `legal_agent` 四维冲突审查 + 待签合同主动预警 | 手机端首次问租房问题弹出授权卡，授权后自动输出房东信用+房源+合同+聊天四维风险报告；新合同待签自动推送预警 |
| **Phase 3：跨子 Agent 协同 + 实体 Wiki 自进化** | 1. 跑通 `TaskBlackboard` 并行协同（预约看房自动联动合同审查 + 12306 + 天气 + 路线）；<br>2. 上线夜间 `pa_entity_wiki` 整理、手机端记忆编辑页与负反馈策略自进化；<br>3. 接入 Langfuse 全链路观测与回归评测集 | 多 Agent 共享个人实体档案生效，用户点击“早点提醒/减少此类”后次日提醒行为自动适配，具备正式 C 端公测能力 |
