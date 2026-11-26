# Personal Agent

独立多子智能体（Multi-Agent）个人助手后端与移动端平台。

- 完整架构设计文档：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 独立后端服务：`agent-server/`（Python + FastAPI + LangGraph + MCP + PostgreSQL/pgvector + Redis）
- 基础设施编排：`deploy/docker-compose.yml`
- 独立移动端（Flutter）：`agent-app/`（Material 3 + SSE 流式对话 + 统一富卡片 + 提醒/记忆/连接 4 Tab，见 [agent-app/README.md](agent-app/README.md)）

## 快速启动（Phase 1）

### 1. 启动基础设施（可选，默认开发模式也支持本地 SQLite 零依赖启动）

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
