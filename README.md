# Mireo

> **Mireo**（*Memory + Relay*）— 基于 **LangGraph** 的 **Supervisor + Sub-Agent** 跨场景个人多智能体平台。

- 完整架构设计文档：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 独立后端服务：`agent-server/`（Python 3.12 + FastAPI + LangGraph + MCP + PostgreSQL/pgvector + Redis）
- 独立移动端（Flutter）：`agent-app/`（Material 3 + SSE 流式对话 + 双向 WebSocket + 统一富卡片 + 提醒/记忆/连接，见 [agent-app/README.md](agent-app/README.md)）
- 基础设施编排：`deploy/docker-compose.yml`

## 核心特性

- **Supervisor + 可插拔 Sub-Agent 编排**：由 1 个 Supervisor 总控统一负责意图路由、槽位缺口推断与 DAG 分波并发调度，通过 `TaskBlackboard` 协同内置子 Agent（秘书助手 / 法律助手 / Android 手机长手）及用户自定义 Agent。
- **L1 / L2 / L3 三层混合记忆**：结合短期滑动窗口与卡片槽位追问消解（L1）、带水位步长防抖的滚动增量摘要（L2）、以及基于 PG + `pgvector` 的实体化个人 Wiki 混合检索与夜间整理（L3），配合 `ContextBudgetPlanner` 精确控制 Token 预算。
- **MCP 协议与安全审批护栏（Sentinel + HITL）**：支持 `stdio` / `streamable_http` / `sse` 接入 12306、天气等 MCP 服务，经 OAuth 2.0 联动外部租房系统（`box-im`）；按 `L0~L3` 权限分级，写操作与端侧操控须经审批卡片确认，全链路 `trace_id` 审计留痕。
- **主动式交互与无状态横向扩展**：内置 `APScheduler` 定时巡检与每日简报推送，支持 PostgreSQL/Redis 外置 Checkpointer、Redis Pub/Sub 跨节点 WebSocket 广播、分布式锁与每用户令牌桶限流。

## 快速启动

### 1. 启动基础设施（可选，默认开发模式支持本地 SQLite 零依赖启动）

```powershell
cd deploy
docker compose up -d postgres redis
```

### 2. 初始化并启动 `agent-server`

```powershell
cd agent-server
copy .env.example .env
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

访问交互式 API 文档：`http://localhost:8000/docs`  
健康检查：`http://localhost:8000/health`

### 3. 开启 12306 MCP 与大模型增强

编辑 `agent-server/.env`：
- 配置 `LLM_API_KEY`（如阿里云 DashScope Key）与 `LLM_BASE_URL`；
- 设置 `MCP_12306_ENABLED=true`（需本机可用 `npx -y 12306-mcp`，或通过 `MCP_12306_TRANSPORT=streamable_http` 连接远程 MCP 服务）；
- 天气默认支持 `MCP_WEATHER_ENABLED=true` 接入自定义天气 MCP，或自动降级至免 Key 的 Open-Meteo 预报接口。

### 4. 运行自动化测试

```powershell
cd agent-server
uv run pytest -v
```
