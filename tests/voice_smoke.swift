import Foundation
import Speech

@main
struct CheckVoice {
    @MainActor
    static func main() async throws {
        var gate = SpokenCommand()
        precondition(gate.consume("改", end: 0.2, final: false, busy: true) == [.interrupt])
        precondition(gate.consume("改成", end: 0.3, final: false, busy: true).isEmpty)
        precondition(gate.consume("改成打开时钟", end: 1.2, final: true, busy: true) == [.submit("打开时钟")])
        precondition(gate.consume("改成打开时钟", end: 1.2, final: true, busy: true).isEmpty)
        precondition(gate.consume("停止", end: 1.8, final: false, busy: false) == [.interrupt])
        precondition(gate.consume("停止。", end: 2.0, final: true, busy: false) == [.stop])
        for path in CommandLine.arguments.dropFirst() {
            var input = SpokenCommand()
            var partials = 0
            var transcript = ""
            try await LiveSpeech.replay(URL(fileURLWithPath: path)) { text, end, final in
                if !final { partials += 1 } else { transcript += text }
                for event in input.consume(text, end: end, final: final, busy: true) {
                    print(event)
                }
            }
            guard !transcript.isEmpty else { throw LiveSpeech.Issue.input }
            print("partials=\(partials) final=\(transcript)")
        }
    }
}
