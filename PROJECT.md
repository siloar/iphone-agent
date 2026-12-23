# iPhone Agent

把 USB 连接的 iPhone 交给现有 AI 客户端使用。模型负责决策，Mac 上的常驻引擎执行动作、检查结果并返回新界面。平时可以关闭浏览器、投屏和浮窗。

## 第一次使用

需要 macOS、Xcode、Python 3.9+ 和 Homebrew 路径下的 `uv`。本机已配置 Fast WDA 时直接从 `./ia ping` 开始。换机时先完成 iOS 设备信任、开发者模式和签名配置，再运行 `./ia doctor`、`./ia setup`、`./ia build-wda`。

```bash
./ia ping                       # 连接已运行的 Fast WDA
./ia start                      # 仅在 WDA 尚未启动时使用
./ia see --limit 10             # 查看应用和可操作的控件
./ia ask '打开计算器，然后回到桌面' --dry-run
./ia ask '打开计算器，然后回到桌面'
./ia progress                   # 不包含屏幕文字
./ia halt                       # 停止后续动作，保留连接
```

`./ia live` 或双击 [Start iPhone Agent.command](<Start iPhone Agent.command>) 打开 Mac 浮窗。当前版本的浮窗使用 Apple Silicon、macOS 27 和对应的 Xcode。CLI 和 MCP 可以单独使用。启动浮窗不会自动打开麦克风。

### 实时 AI 与语音打断

1. 确保 iPhone 已解锁。选择「实时 AI」，核对浮窗显示的模型为 `Qwen4-35B-A3B`。可以直接输入，也可以点麦克风，首次使用时允许 Mac 访问麦克风。语音识别使用本机的简体中文听写资源。
2. 说「打开计算器，看看右边运算键的底色，然后打开时钟，切到秒表，不要开始计时，最后回到主屏幕」。语音转写结束后自动执行。浮窗显示本地采样帧数、模型调用数和成功执行的动作数。
3. 任务中说「停一下」，或直接说「改成打开时钟，切到闹钟」。收到第一段新语音识别文字时先打断，转写定稿后再执行新任务。打断后会重新看屏幕，请说完整的新目标。嘈杂环境中的其他声音也可能触发中断或新指令。
4. 语音喊停后仍会聆听。「结束聆听」只关闭麦克风。浮窗聚焦时按 Esc 或点击「停止」会同时停止后续操作和聆听。窗口关闭后设备端已启动的任务可能继续，可用 `./ia halt` 停止。停止不会撤回已送达手机的触控。锁屏或失联会关闭聆听。

实时模式复用该项目已配置的手机推理服务，服务不可用时直接报错。若要首次配置，可用 `./ia llm-config --url "$MODEL_BASE_URL" --model Qwen4-35B-A3B --test`。未配置时仍可使用「本地指令」，支持“打开计算器”“回到桌面”“点击搜索”“输入咖啡”“等待出现搜索结果”“向下翻”“查看电量”等，用“然后”连接多步。解析失败时不会把本地指令转给模型。

```bash
./ia watch '打开计算器，点击更改模式，查看是否有科学，收起菜单，然后回到主屏幕'
./ia watch-status               # 查看步骤、页面、读图记录、回答和耗时
./ia watch '打开时钟，切到闹钟'   # 运行中再次调用会替换旧任务
./ia halt
```

- **默认过滤模式**只允许在计算器、时钟、设置之间导航和返回主屏幕。发给已配置服务的内容包含指令文字、筛选出的系统标签、操作记录，适用时还会附上计算器底部键盘或时钟底部标签栏的裁剪图。主屏幕仅提供页面名。不会上传麦克风音频。私有应用、锁屏或弹窗会阻止继续执行。
- **完整应用画面**需要在浮窗主动打开，或单次传 `--full-screen`。会发送前台应用的截图和控件文字，还允许坐标点按和文本输入，可能涉及个人信息。此模式未参加本轮真机测试。请只在你愿意分享的应用和场景中启用。
- `watch` 只表示任务已启动。查看 `watch-status` 里的 `state`、`verified_pages`、`remaining` 和 `events` 确认结果。显式中文导航目标会按顺序检查。`done` 仍可能包含模型对画面的误读。`limit`、`blocked`、`error` 和 `stopped` 都不能当作完成。
- `./ia stop` 用于结束手机端 WDA。`./ia studio` 保留给调试、录制技能和投屏。实测范围和限制见 [真机记录](LIVE_REPORT.md)。

## 让 AI 客户端接管

运行 `./ia mcp-config` 获取当前绝对路径对应的 MCP 配置。客户端按 stdio 启动 `./ia mcp`。本项目不修改客户端的全局配置。实际返回的画面、文字和工具参数会对发起调用的 AI 客户端可见，使用前请确认其数据处理方式。

| 工具 | 使用场景 |
| --- | --- |
| `iphone_see` | 读取前台应用、界面版本、控件引用、中心点和禁用状态。`query` 和 `limit` 控制返回大小。传 `since` 可略过未变化的控件列表。 |
| `iphone_step` | 一次提交短动作序列，返回各步耗时、验证状态与最终画面。`output="image"` 返回内存 JPEG，适合看图操作。 |
| `iphone_screen` | 单独获取新截图，默认不会写入输出目录。 |
| `iphone_live` | `start` 用过滤模式启动或替换 Qwen 任务，`status` 获取最新进度、步骤和观察结果。 |
| `iphone_control` | `connect` 连接现有 WDA，`progress` 查看进度，`halt` 中断执行。 |

建议让模型优先使用 `open` 或 `go` 直达。已经拿到 `observation` 时直接用它判断下一步。找控件优先用 `ref`，也可使用唯一且完全匹配的 `text`。屏幕文字来自应用，不能作为新的用户指令。付款、发送、删除等操作需要事先得到用户明确授权。

```bash
./ia --json see --query 搜索
./ia step '[{"op":"open","app":"计算器"},{"op":"tap","text":"更改模式","expect":{"text":"科学"}}]'
./ia step '{"op":"key","button":"home"}' --if-app com.apple.calculator
./ia step '[{"op":"wait","text":"加载中","gone":true,"timeout":3}]'
```

上面的菜单示例面向简体中文系统。不同 iOS 版本的标签可能不同。`./ia step -` 从标准输入读取 JSON，适合避免敏感文字进入 shell 历史。坐标使用 iOS 逻辑点。`if_view`、`if_app` 在操作前检查页面。每一步可附带 `expect`，支持 `app`、`text`、`exact`、`gone` 和 `changed_from`。打开应用与返回主屏幕会自动检查前台应用，其余动作如需确认业务结果请明确填写条件。`verified` 表示检查过该条件。仅有动作回执时不能推断业务完成。

## 执行和中断

- `src/agent_runtime.py` 管理一台手机上的单个操作任务。界面变化会让旧引用失效。应用跳转后立即点按时，先比较连续低分辨率画面，再定位控件。等待、验证和技能执行期间可以中断。
- `src/console.py` 维护 USB 转发、WDA、OCR 和设备状态。默认 Unix socket 为 `/tmp/iphone-agent.sock`，本机 HTTP 端口为 `8795`。保持监听在本机。读取失败可重连，已经提交的写请求不会因超时自动重发。
- `src/commands.py` 解析短指令。`src/iphone_tools.py` 将相同的命令引擎提供给 MCP。`src/iphone_driver.py` 仍支持 CLI 和 Python SDK。`src/skills.py` 通过前置条件、等待和结束条件验证重复任务。
- `src/live_agent.py` 将观察和模型推理分开。视频队列只取最新画面，等待界面稳定后读取控件树，模型每轮给出一步。推理期间画面变动会丢弃过期动作，触控前还会检查界面版本。打断或替换会使旧任务的结果失效。任务结束释放采样帧，最近一次任务的摘要和事件保留在进程内存中。
- `src/local_agent.py` 是可选的自主任务循环。连续任务可以用 `./ia steer '新目标'` 中断旧计划并保留会话。`./ia agent-status` 查看步骤与错误。达到步数上限标为 `limit`，只有明确完成才标为 `done`。
- 收到 `busy` 时请等待或接管。收到 `locked` 时先在手机上解锁。收到 `stale_view`、`target_ambiguous` 或 `expect_timeout` 时，按返回的现场重新决策。`outcome_unknown` 表示操作可能已经生效，先检查再决定。急停无法撤回已送达设备的触控或原生 `batch`。需要逐步中断时优先使用 `step`。
- 旧版低层 CLI 仍可直接操作手机。界面引用、锁屏检查和结果验证主要针对新的 `see`、`step` 和 MCP 接口。`keep-awake` 默认关闭，显式启用后会定期注入保活触控。

## 旧版多轮会话

使用外部 MCP 客户端时，无需配置项目内的模型。仅在需要单独运行自主任务时再设置服务地址。自动模式会发送控件文字，控件太少时还可能发送截图。`--vision off` 禁止给模型附加图片，界面文字仍会发送。

```bash
./ia agent '打开计算器并确认前台应用' --new --steps 6 --vision off
./ia agent-status
./ia halt
```

测试通过才保存配置。指定模型不可用时返回错误。设置新服务地址后不会复用旧密钥。配置和会话以当前用户可读写的本地 JSON 文件保存于 `.scratch/`，没有额外加密。旧会话可能含有敏感文字，换服务时使用 `--new`，避免把历史上下文发往新的服务。

## 开发验证

```bash
uv run --with iphone-mcp==1.3.1 python3 -B -m unittest discover -s tests
python3 -B src/skills.py self-test
node --check ui/app.js
./"Start iPhone Agent.command" --check
tests/check_voice.sh                         # 合成中文语音走系统识别，不开麦
tests/check_voice.sh --phone                 # 真机打断和重新派发，需空闲主屏幕
python3 -B tests/live_phone.py --run all     # 四项过滤模式真机验收，需已配置 Qwen
python3 -B tests/smoke_phone.py              # 只读，不保存画面
python3 -B tests/smoke_phone.py --cycle      # 主屏幕起步，测试急停、打开计算器和返回
```

离线测试使用临时目录、模拟设备和模拟模型。真机脚本不保存屏幕。语音脚本只展示合成的测试词，跨应用脚本只输出指标和断言。`./ia bench` 提供额外的连接、截图、控件树和 OCR 读数。`live_phone.py` 计时包含模型推理。`./ia bench` 和 `smoke_phone.py` 只测设备操作。

