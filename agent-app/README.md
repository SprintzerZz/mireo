# Personal Agent Flutter App (`agent-app`)

独立多子智能体手机端 App（Material 3 + SSE 流式对话 + 统一富交互卡片 + 实体 Wiki 记忆 + 主动提醒反馈闭环）。

## 本地运行步骤

### 1. 确保已启动后端 `agent-server`

```powershell
cd "d:\Project\person agent\agent-server"
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### 2. 补齐 Android / iOS 原生 Runner 目录并安装依赖

> 本目录已包含完整 `lib/`、`test/` 与 `pubspec.yaml`。首次在安装有 Flutter SDK 的机器上运行前，先生成平台外壳目录（不会覆盖 `lib/` 和 `pubspec.yaml`）：

```powershell
cd "d:\Project\person agent\agent-app"
flutter create . --platforms=android,ios
flutter pub get
```

### 3. 运行测试与启动 App

```powershell
flutter analyze
flutter test

# Android 模拟器连接宿主机 8000 端口（默认）
flutter run --dart-define=API_BASE_URL=http://10.0.2.2:8000

# iOS 模拟器
flutter run --dart-define=API_BASE_URL=http://127.0.0.1:8000

# 真机调试（替换为电脑局域网 IP）
flutter run --dart-define=API_BASE_URL=http://192.168.x.x:8000
```

> 登录页和「连接」Tab 均支持运行时修改服务端地址，便于真机随时切换环境。
