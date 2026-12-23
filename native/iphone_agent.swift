import AppKit
import SwiftUI

typealias Object = [String: Any]

@MainActor
final class Phone: ObservableObject {
    @Published var draft = ""
    @Published var autonomous = false
    @Published var connected = false
    @Published var locked = false
    @Published var progress = ""
    @Published var model = ""
    @Published var result = "按回车执行，或点麦克风连续说指令。"
    @Published var failed = false
    @Published var agentRunning = false
    @Published var mic = false
    @Published var requestingMic = false
    @Published var caption = ""
    @Published var fullScreen = false
    @Published var telemetry = ""
    private let speech = LiveSpeech()
    private var gate = SpokenCommand()
    private var fence: Task<Bool, Never>?
    private var lastRun = -1
    private var voiceSerial = 0
    @Published var pending = false
    private var generation = 0
    private var polling = false
    private let session = URLSession(configuration: .ephemeral)

    func send(_ action: String, _ parameters: Object = [:]) async throws -> Object {
        var request = URLRequest(url: URL(string: "http://127.0.0.1:8795/api/act")!)
        request.httpMethod = "POST"
        request.timeoutInterval = ["progress","halt","ping"].contains(action) ? 6 : 150
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body = parameters
        body["action"] = action
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, _) = try await session.data(for: request)
        guard let response = try JSONSerialization.jsonObject(with: data) as? Object,
              response["ok"] as? Bool == true else {
            let value = try? JSONSerialization.jsonObject(with: data) as? Object
            throw NSError(domain: "iPhone", code: 1, userInfo: [
                NSLocalizedDescriptionKey: value?["error"] as? String ?? "没有收到有效回执，请先检查手机"
            ])
        }
        return response
    }

    func listen() {
        if mic || requestingMic {
            stopListening()
            return
        }
        requestingMic = true
        caption = "正在准备本机语音识别…"
        gate = SpokenCommand()
        speech.start(onReady: { [weak self] in
            self?.requestingMic = false
            self?.mic = true
            self?.caption = "正在听 · 说完一句即执行，随时说「停」"
        }, onText: { [weak self] text, end, final in
            self?.transcript(text, end: end, final: final)
        }, onError: { [weak self] message in
            self?.requestingMic = false
            self?.mic = false
            self?.result = message
            self?.failed = true
        })
    }

    func stopListening() {
        voiceSerial += 1
        speech.stop()
        mic = false
        requestingMic = false
        caption = ""
        gate = SpokenCommand()
    }

    func transcript(_ text: String, end: Double, final: Bool) {
        caption = text
        let events = gate.consume(text, end: end, final: final,
                                  busy: agentRunning || pending || !progress.isEmpty)
        for event in events {
            switch event {
            case .interrupt:
                interrupt()
            case .stop:
                caption = "已收到停止指令 · 继续聆听"
            case .submit(let phrase):
                voiceSerial += 1
                let token = voiceSerial
                let previous = fence
                Task {
                    if let previous, !(await previous.value) { return }
                    guard token == voiceSerial else { return }
                    self.execute(phrase)
                }
            }
        }
    }

    func refresh(waitForPoll: Bool = false) async {
        if waitForPoll {
            while polling && !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 10_000_000)
            }
        }
        guard !polling else { return }
        polling = true
        defer { polling = false }
        let epoch = generation
        do {
            let data = try await send("progress", ["include_result":true])
            guard epoch == generation else { return }
            connected = data["connected"] as? Bool ?? false
            locked = data["locked"] as? Bool ?? false
            model = data["agent_ready"] as? Bool == true ? data["model"] as? String ?? "" : ""
            let active = data["active"] as? Object ?? [:]
            let live = data["live"] as? Object ?? [:]
            let state = live["state"] as? String ?? ""
            let run = live["generation"] as? Int ?? 0
            let wasRunning = agentRunning
            agentRunning = live["running"] as? Bool ?? false
            let frames = live["frames"] as? Int ?? 0
            let calls = live["calls"] as? Int ?? 0
            let steps = live["step"] as? Int ?? 0
            telemetry = frames > 0 ? "\(frames) 帧  ·  \(calls) 次判断  ·  \(steps) 步" : ""
            if !agentRunning && (wasRunning || (run != lastRun && lastRun >= 0)) && !pending {
                failed = ["error","blocked","limit"].contains(state)
                if failed { result = live["error"] as? String ?? "运行中断" }
                if state == "done" { result = (live["answer"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "任务已完成" }
                if state == "stopped" { result = "任务已停止" }
            }
            lastRun = run
            if (!connected || locked) && (mic || requestingMic) { stopListening() }
            if let name = active["task"] as? String {
                let phase = active["phase"] as? String ?? ""
                let index = active["index"] as? Int ?? 0
                let total = active["total"] as? Int ?? 0
                let action = phase.isEmpty ? name : phase
                let label = ["observe":"正在看屏","infer":"Qwen 判断中","dismiss":"收起菜单","home":"返回主屏幕","verify":"验证界面","settle":"等待界面稳定","open":"打开应用","running":"自主执行","starting":"连接模型",
                             "stopping":"正在停止","sleep":"等待","wait":"等待界面","key":"按键",
                             "scroll":"滚动","tap":"点按","type":"输入","go":"跳转","step":"准备执行",
                             "skill_run":"运行技能","swipe":"滑动"][action] ?? action
                progress = total > 0 ? "\(label)  \(index)/\(total)" : label
            } else {
                progress = ""
            }
        } catch {
            connected = false
            if mic || requestingMic { stopListening() }
            progress = ""
            failed = true
            result = "引擎未响应，重新打开指令窗可启动引擎。"
        }
    }

    func halt() {
        stopListening()
        interrupt()
    }

    func interrupt() {
        voiceSerial += 1
        generation += 1
        let epoch = generation
        pending = false
        progress = "正在打断…"
        fence = Task {
            defer { if epoch == generation { fence = nil } }
            do {
                let data = try await send("halt")
                guard epoch == generation else { return false }
                if data["busy"] as? Bool == true {
                    for _ in 0..<30 {
                        try await Task.sleep(nanoseconds: 60_000_000)
                        let status = try await send("progress")
                        if (status["active"] as? Object)?.isEmpty == true { break }
                    }
                }
                await refresh(waitForPoll: true)
                guard epoch == generation else { return false }
                failed = !connected || locked || !progress.isEmpty
                result = failed ? "未确认可以继续，已取消后续操作。" : "已停止，可以输入新的指令。"
                return !failed
            } catch {
                result = "未确认停止，请检查设备。"
                failed = true
                return false
            }
        }
    }

    func execute(_ text: String, start: Bool = false) {
        let value = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if ["停止","停","急停","停下","stop","halt"].contains(value.lowercased()) { halt(); return }
        guard !pending, fence == nil, start || !value.isEmpty else { return }
        pending = true
        failed = false
        generation += 1
        let epoch = generation
        let ai = autonomous && !start
        let steer = ai && agentRunning
        let filtered = !fullScreen
        result = start ? "正在启动设备服务…" : "正在执行…"
        Task {
            defer { if epoch == generation { pending = false } }
            do {
                guard epoch == generation else { return }
                var data: Object
                if start {
                    data = try await send("start")
                } else if ai {
                    var request: Object = ["goal":value, "filtered":filtered]
                    if lastRun >= 0 { request["if_generation"] = lastRun }
                    data = try await send("live_start", request)
                } else {
                    data = try await send("command", ["text":value, "limit":1, "backend":"wda"])
                }
                guard epoch == generation else { return }
                if start {
                    result = "设备服务已启动"
                } else if ai {
                    lastRun = data["generation"] as? Int ?? lastRun
                    agentRunning = true
                    result = steer ? "已更改指令，正在重新观察手机。" : "已启动自主任务，可输入新指令改向。"
                } else if let battery = data["battery"] as? Object, let level = battery["level"] as? Int {
                    result = "iPhone 电量 \(level)%"
                } else {
                    let view = data["observation"] as? Object ?? data
                    let app = view["app"] as? String == "com.apple.springboard" ? "主屏幕" : (view["name"] as? String ?? "已完成")
                    let count = (data["results"] as? [Object])?.count ?? 0
                    let ms = Int(data["ms"] as? Double ?? 0)
                    result = (count > 0 ? "已执行 \(count) 步   ·   " : "") + app + "   ·   \(ms) ms"
                }
                if !start && draft == text { draft = "" }
                pending = false
                await refresh()
            } catch {
                guard epoch == generation else { return }
                failed = true
                result = error.localizedDescription
            }
        }
    }
}

struct CommandBar: View {
    @ObservedObject var phone: Phone
    @FocusState private var focused: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack(spacing: 9) {
                Image(systemName: "iphone.gen3").font(.system(size: 17, weight: .medium))
                Text("iPhone Agent").font(.system(size: 14, weight: .semibold))
                Circle().fill(phone.connected && !phone.locked ? Color.green : Color.orange).frame(width: 7, height: 7)
                Text(phone.locked ? "请在手机上解锁" : (phone.connected ? "已连接" : "待连接")).foregroundStyle(.secondary)
                Spacer()
                if !phone.connected {
                    Button("启动 WDA") { phone.execute("", start: true) }.disabled(phone.pending)
                }
                Picker("", selection: $phone.autonomous) {
                    Text("本地指令").tag(false)
                    Text("实时 AI").tag(true)
                }.pickerStyle(.segmented).labelsHidden().fixedSize().disabled(phone.pending || phone.agentRunning || phone.mic)
            }
            HStack(spacing: 8) {
                TextField(phone.autonomous ? (phone.agentRunning ? "输入新的目标" : "描述要完成的任务") : "打开计算器，然后回到桌面", text: $phone.draft)
                    .font(.system(size: 18)).textFieldStyle(.plain).focused($focused)
                    .onSubmit { submit() }.onAppear { focused = true }
                Button { phone.listen() } label: {
                    Image(systemName: phone.mic ? "waveform.circle.fill" : "mic.circle")
                        .font(.system(size: 28))
                        .foregroundStyle(phone.mic ? Color.red : Color.secondary)
                }.buttonStyle(.plain).help(phone.mic ? "结束聆听" : "开启连续语音，识别完成后自动执行")
                    .disabled((phone.locked || !phone.connected) && !phone.mic && !phone.requestingMic)
                Button(action: submit) {
                    Image(systemName: "arrow.up.circle.fill").font(.system(size: 28))
                        .foregroundStyle(canSend ? Color.accentColor : Color.secondary.opacity(0.4))
                }.buttonStyle(.plain).disabled(!canSend).help("执行指令")
            }.padding(12).background(.primary.opacity(0.055), in: RoundedRectangle(cornerRadius: 13))
            if phone.mic || phone.requestingMic {
                HStack(spacing: 7) {
                    Circle().fill(.red).frame(width: 7, height: 7)
                    Text(phone.caption).lineLimit(2)
                    Spacer()
                    Button("结束聆听") { phone.stopListening() }.controlSize(.small)
                }
            }
            HStack {
                if !phone.progress.isEmpty || phone.pending {
                    ProgressView().controlSize(.small)
                }
                Text(phone.progress.isEmpty ? phone.result : phone.progress)
                    .foregroundStyle(phone.failed ? Color.red : Color.secondary)
                    .lineLimit(4).textSelection(.enabled)
                Spacer(minLength: 8)
                Button("停止  Esc", role: .destructive) { phone.halt() }
                    .keyboardShortcut(.cancelAction)
            }.frame(minHeight: 28)
            if phone.autonomous {
                HStack {
                    Text(phone.model == "Qwen4-35B-A3B" ? phone.model : "请配置 Qwen4-35B-A3B")
                    Spacer()
                    Text(phone.telemetry).monospacedDigit()
                }.font(.caption).foregroundStyle(.secondary)
                HStack {
                    Toggle("完整应用画面", isOn: $phone.fullScreen).disabled(phone.agentRunning || phone.mic || phone.pending)
                    Text(phone.fullScreen ? "将应用截图和文字发送给模型服务" : "仅三款系统应用，发送筛选标签及键盘或时钟标签栏裁剪图")
                        .foregroundStyle(.secondary)
                    Spacer()
                }.font(.caption)
            } else {
                Text("本地解析   ·   用「然后」连接多步指令   ·   麦克风开启后自动执行")
                    .foregroundStyle(.secondary).font(.caption)
            }
        }.padding(18).frame(width: 552).background(.regularMaterial)
        .onDisappear { phone.stopListening() }
        .task {
            _ = try? await phone.send("ping")
            while !Task.isCancelled {
                await phone.refresh()
                try? await Task.sleep(nanoseconds: phone.progress.isEmpty ? 900_000_000 : 180_000_000)
            }
        }
    }
    var canSend: Bool {
        phone.connected && !phone.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
        !phone.pending && !phone.locked && (!phone.autonomous || phone.model == "Qwen4-35B-A3B")
    }
    func submit() { if canSend { phone.execute(phone.draft) } }
}

#if !VOICE_TEST
@main @MainActor
final class Launcher: NSObject, NSApplicationDelegate {
    private var window: NSWindow?
    private let phone = Phone()
    static func main() {
        let app = NSApplication.shared
        let delegate = Launcher()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        withExtendedLifetime(delegate) { app.run() }
    }
    func applicationDidFinishLaunching(_ notification: Notification) {
        let content = NSHostingView(rootView: CommandBar(phone: phone))
        let panel = NSWindow(contentRect: NSRect(origin: .zero, size: content.fittingSize),
                             styleMask: [.titled, .closable], backing: .buffered, defer: false)
        panel.title = "iPhone Agent"
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.isMovableByWindowBackground = true
        panel.level = .floating
        content.sizingOptions = [.preferredContentSize, .minSize, .maxSize]
        panel.contentView = content
        panel.isReleasedWhenClosed = false
        panel.center()
        self.window = panel
        if CommandLine.arguments.contains("--check") {
            Task {
                await phone.refresh()
                let initial = content.bounds.size
                phone.autonomous = true
                phone.caption = "中文指令"
                phone.requestingMic = true
                try? await Task.sleep(nanoseconds: 100_000_000)
                content.layoutSubtreeIfNeeded()
                let expanded = content.bounds.size
                print("Connected \(phone.connected), local \(Int(initial.width))x\(Int(initial.height)), voice \(Int(expanded.width))x\(Int(expanded.height))")
                if expanded.height <= initial.height || expanded.width != initial.width {
                    print("窗口未随语音栏调整，请检查窗口布局")
                    exit(1)
                }
                NSApp.terminate(nil)
            }
            return
        }
        let menu = NSMenu()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "退出", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let applicationItem = NSMenuItem()
        applicationItem.submenu = appMenu
        menu.addItem(applicationItem)
        let edit = NSMenu()
        edit.title = "编辑"
        for (title, selector, key) in [("剪切", "cut:", "x"), ("复制", "copy:", "c"),
                                        ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")] {
            edit.addItem(withTitle: title, action: Selector(selector), keyEquivalent: key)
        }
        let editItem = NSMenuItem()
        editItem.submenu = edit
        menu.addItem(editItem)
        NSApp.mainMenu = menu
        panel.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
    func applicationWillTerminate(_ notification: Notification) { phone.stopListening() }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

#endif
