# iPhone Agent

把 USB 连接的 iPhone 交给本地模型或现有 AI 客户端操控的低延迟自动化引擎，集成定制 Fast WDA、Mac 原生视觉/OCR、实时语音打断浮窗、MCP 服务、多轮持久化本地 Agent 与 Web Studio。

## 核心能力

- **极速真机底座（Fast WDA + Unix Socket）**：绕开 WDA 2s 静止等待与重复 Session 往返，提供机上原子 `/fast/batch`、实时 MJPEG 画面流、扁平 UI 控件树与横屏 EXIF 自动坐标映射（`wda/FBFastCommands.inc`、`src/console.py`）。
- **Mac 原生视觉与零 WDA 桥接**：基于 Apple Silicon Swift 原生 Vision OCR / 截屏引擎（`native/iphone_vision.swift`）、零 WDA 设备信息/文件桥接（`src/os_bridge.py`）与可选 iOS Companion App（`ios-companion/`）。
- **实时 AI 浮窗 & 语音打断**：原生 macOS 浮窗（`native/iphone_agent.swift`、`native/live_speech.swift`）+ 分离式观察/推理循环（`src/live_agent.py`），支持中文语音实时打断与中途改口。
- **MCP 与 CLI / Python SDK**：通过 `./ia mcp` 为任意支持 MCP 的客户端暴露 `iphone_see`、`iphone_step`、`iphone_screen`、`iphone_live`、`iphone_control` 等工具（`src/iphone_tools.py`、`src/iphone_driver.py`）。
- **本地多轮自主 Agent & 技能系统**：支持接入局域网/本地 OpenAI 兼容推理服务（如 SGLang / Qwen），具备追加式多轮对话上下文、自动上下文压缩、磁盘会话持久化（`src/local_agent.py`）与可录制/校验的确定性技能（`src/skills.py`、`skills/`）。
- **Web Studio 控制台**：`http://127.0.0.1:8795` 实时投屏（自动横竖屏适配）、1:1 OCR/控件树透视、快捷命令与本地 Agent 思维链监控（`ui/`）。

## 快速开始

环境要求：macOS、Xcode、Python 3.9+ 与 `uv`（Homebrew 路径）。首次连接真机请先完成设备信任、开发者模式与 WDA 签名配置。

```bash
# 1. 环境自检与 Fast WDA 编译部署
./ia doctor
./ia setup
./ia build-wda

# 2. 连接真机并查看当前界面
./ia start
./ia ping
./ia see --limit 10

# 3. 执行短指令或启动实时浮窗 / Web Studio
./ia ask '打开计算器，然后回到桌面'
./ia live       # 或双击 "Start iPhone Agent.command"
./ia studio     # 启动并打开 http://127.0.0.1:8795

# 4. 接入外部 AI 客户端（输出当前目录对应的 MCP 配置）
./ia mcp-config

# 5. 可选：配置本地/局域网模型（如 SGLang）
./ia llm-config --url "http://192.168.1.50:30000/v1" --model Qwen4-35B-A3B --test
```

## 文档与验证

- 完整使用说明、安全边界与架构说明：[PROJECT.md](PROJECT.md)
- 真机实测与语音打断记录：[LIVE_REPORT.md](LIVE_REPORT.md)

```bash
uv run --with iphone-mcp==1.3.1 python3 -B -m unittest discover -s tests
python3 -B src/skills.py self-test
node --check ui/app.js
```
