import Foundation
import AVFoundation
import Speech

// Use the same streaming transcriber for microphone input and recorded test fixtures.
struct SpokenCommand {
    enum Event: Equatable {
        case interrupt
        case submit(String)
        case stop
    }
    private var interrupted = false
    private var through = -1.0

    mutating func consume(_ raw: String, end: Double, final: Bool, busy: Bool) -> [Event] {
        guard end > through else { return [] }
        let ignored = CharacterSet.whitespacesAndNewlines.union(.punctuationCharacters)
        var phrase = raw.trimmingCharacters(in: ignored)
        guard !phrase.isEmpty else { return [] }
        // Mandarin partials routinely confuse 停 with 听. An isolated homophone
        // must not start a new action after the interruption was acknowledged.
        let stop = ["停", "停下", "停一下", "停止", "别动", "等等", "取消任务", "急停",
                    "听", "听下", "听一下", "先停", "暂停", "停止执行", "算了", "别点了",
                    "马上停", "停下来", "停止操作", "不要继续", "stop", "halt"]
        let correction = ["改成", "改为", "换成", "不对", "算了", "先停一下", "停一下", "停止", "停下"]
        let shouldStop = stop.contains(phrase.lowercased().filter { !$0.isWhitespace })
        let changing = correction.contains { phrase.hasPrefix($0) }
        var events: [Event] = []
        if !interrupted && (busy || shouldStop || changing) {
            interrupted = true
            events.append(.interrupt)
        }
        guard final else { return events }
        through = end
        interrupted = false
        if shouldStop { return events + [.stop] }
        while let prefix = correction.first(where: { phrase.hasPrefix($0) }) {
            phrase = String(phrase.dropFirst(prefix.count)).trimmingCharacters(in: ignored)
        }
        if phrase.isEmpty || stop.contains(phrase.lowercased().filter { !$0.isWhitespace }) { return events + [.stop] }
        return events + [.submit(phrase)]
    }
}

@available(macOS 27.0, *)
@MainActor
final class LiveSpeech {
    typealias Callback = (String, Double, Bool) -> Void
    private var capture: CaptureInputSequenceProvider?
    private var analyzer: SpeechAnalyzer?
    private var listening: Task<Void, Never>?
    private var serial = 0

    enum Issue: LocalizedError {
        case permission, input, locale
        var errorDescription: String? {
            switch self {
            case .permission: return "请在系统设置的隐私与安全性中允许 iPhone Agent 使用麦克风。"
            case .input: return "找不到可用的麦克风。"
            case .locale: return "本机缺少简体中文听写资源，请在系统键盘设置中安装。"
            }
        }
    }

    static func recognizer() async throws -> SpeechTranscriber {
        guard let locale = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: "zh-CN")) else {
            throw Issue.locale
        }
        let module = SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
        guard await AssetInventory.status(forModules: [module]) != .unsupported else { throw Issue.locale }
        return module
    }

    static func replay(_ url: URL, onText: @escaping Callback) async throws {
        let module = try await recognizer()
        let engine = SpeechAnalyzer(modules: [module])
        let file = try AVAudioFile(forReading: url)
        try await engine.start(inputAudioFile: file, finishAfterFile: true)
        for try await part in module.results {
            onText(String(part.text.characters), part.range.end.seconds, part.isFinal)
        }
    }

    func start(onReady: @escaping () -> Void, onText: @escaping Callback,
               onError: @escaping (String) -> Void) {
        stop()
        let token = serial
        listening = Task { [weak self] in
            guard let self else { return }
            do {
                let module = try await Self.recognizer()
                guard token == self.serial else { return }
                guard await AVCaptureDevice.requestAccess(for: .audio) else { throw Issue.permission }
                guard token == self.serial else { return }
                guard let mic = AVCaptureDevice.default(for: .audio) else { throw Issue.input }
                let source = try await CaptureInputSequenceProvider.providerWithSession(
                    from: mic, compatibleWith: [module], priority: .userInitiated)
                guard token == self.serial else { return }
                let engine = SpeechAnalyzer(modules: [module])
                self.capture = source
                self.analyzer = engine
                try await engine.start(inputSequence: source.analyzerInputs)
                guard token == self.serial else { return }
                self.beginCapture(source)
                onReady()
                for try await part in module.results {
                    guard token == self.serial else { return }
                    onText(String(part.text.characters), part.range.end.seconds, part.isFinal)
                }
                if token == self.serial {
                    self.stop()
                    onError("语音流已结束，请重新开启麦克风。")
                }
            } catch {
                if token == self.serial {
                    self.stop()
                    onError(error.localizedDescription)
                }
            }
        }
    }

    private func beginCapture(_ source: CaptureInputSequenceProvider) {
        if !source.captureSession.isRunning { source.captureSession.startRunning() }
    }

    func stop() {
        serial += 1
        listening?.cancel()
        listening = nil
        if let session = capture?.captureSession, session.isRunning { session.stopRunning() }
        capture = nil
        if let active = analyzer {
            Task { await active.cancelAndFinishNow() }
        }
        analyzer = nil
    }
}
