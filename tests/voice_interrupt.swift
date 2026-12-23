// End-to-end voice test. Use only the generated fixtures in tests/check_voice.sh.
// No microphone access. After a read-only observation goal, redirect to Calculator.
import Foundation

@main
struct CheckInterruption {
    struct Failure: Error {
        let message: String
    }

    @MainActor
    static func main() async {
        do {
            try await test()
        } catch {
            print("Live voice test failed", error)
            exit(1)
        }
    }

    @MainActor
    static func test() async throws {
        let phone = Phone()
        phone.autonomous = true
        await phone.refresh()
        guard phone.connected, !phone.locked, phone.progress.isEmpty else {
            throw Failure(message:"phone unavailable or busy")
        }
        for (index, path) in CommandLine.arguments.dropFirst().enumerated() {
            let view = try await phone.send("see", ["backend":"wda", "query":"__exclude_all_labels__"])
            guard view["app"] as? String == "com.apple.springboard", view["alert"] as? Bool == false else {
                throw Failure(message:"return to the home screen first")
            }
            let initial = try await phone.send("live_start", [
                "goal":"只观察，连续等待十次，不打开任何应用，保持在主屏幕。", "filtered":true, "max_steps":12])
            let first = initial["generation"] as? Int ?? -1
            try await Task.sleep(nanoseconds: 550_000_000)
            await phone.refresh()
            guard phone.agentRunning else { throw Failure(message:"observation task ended early") }
            let started = Date()
            var firstText: Date?
            try await LiveSpeech.replay(URL(fileURLWithPath: path)) { text, end, final in
                if firstText == nil { firstText = Date() }
                phone.transcript(text, end: end, final: final)
            }
            var stopped = false
            var finished = false
            for _ in 0..<150 {
                try await Task.sleep(nanoseconds: 100_000_000)
                let status = try await phone.send("live_status")
                let generation = status["generation"] as? Int ?? -1
                if generation > first && !stopped {
                    stopped = true
                    print("interruption observed", Int(1000 * Date().timeIntervalSince(firstText ?? started)), "ms after first transcript")
                }
                let events = status["events"] as? [Object] ?? []
                let ops = events.compactMap { $0["op"] as? String }
                if index == 0 && status["state"] as? String == "stopped" && generation == first + 1 {
                    try await Task.sleep(nanoseconds: 500_000_000)
                    let final = try await phone.send("live_status")
                    guard final["generation"] as? Int == generation else {
                        throw Failure(message:"late speech restarted a stopped task")
                    }
                    print("voice stop passed")
                    finished = true
                    break
                }
                if index == 1 && generation >= first + 2 && status["running"] as? Bool == false {
                    print("new plan", ops)
                    guard status["state"] as? String == "done", ops.contains("open"), ops.contains("home") else {
                        throw Failure(message:"replacement goal incomplete")
                    }
                    print("voice redirect passed")
                    finished = true
                    break
                }
            }
            if !finished {
                _ = try? await phone.send("halt")
                throw Failure(message:"timeout")
            }
        }
    }
}
