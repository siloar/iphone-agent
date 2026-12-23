import AppIntents
import EventKit
import Foundation
import UIKit

// MARK: - Shared Device Snapshot

struct DeviceStatusSnapshot: Codable, Sendable {
    let deviceName: String
    let systemVersion: String
    let batteryPercent: Int
    let batteryState: String
    let brightness: Double
    let thermalState: String
    let lowPowerMode: Bool

    @MainActor
    static func current() -> DeviceStatusSnapshot {
        let device = UIDevice.current
        device.isBatteryMonitoringEnabled = true
        let rawLevel = device.batteryLevel
        let percent = rawLevel >= 0 ? Int((rawLevel * 100).rounded()) : -1
        let bState: String
        switch device.batteryState {
        case .charging: bState = "charging"
        case .full: bState = "full"
        case .unplugged: bState = "unplugged"
        default: bState = "unknown"
        }

        let thermal: String
        switch ProcessInfo.processInfo.thermalState {
        case .nominal: thermal = "nominal"
        case .fair: thermal = "fair"
        case .serious: thermal = "serious"
        case .critical: thermal = "critical"
        @unknown default: thermal = "unknown"
        }

        return DeviceStatusSnapshot(
            deviceName: device.name,
            systemVersion: device.systemVersion,
            batteryPercent: percent,
            batteryState: bState,
            brightness: Double(UIScreen.main.brightness),
            thermalState: thermal,
            lowPowerMode: ProcessInfo.processInfo.isLowPowerModeEnabled
        )
    }

    func toJSON() -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        guard let data = try? encoder.encode(self),
              let json = String(data: data, encoding: .utf8) else {
            return "{}"
        }
        return json
    }
}

// MARK: - Headless AppIntents (openAppWhenRun = false)

struct ReadClipboardIntent: AppIntent {
    static let title: LocalizedStringResource = "Agent: Read Clipboard"
    static let description = IntentDescription("Returns the current clipboard text without opening the app.")
    static let openAppWhenRun: Bool = false

    func perform() async throws -> some IntentResult & ReturnsValue<String> {
        let text = await MainActor.run {
            UIPasteboard.general.string ?? ""
        }
        return .result(value: text)
    }
}

struct WriteClipboardIntent: AppIntent {
    static let title: LocalizedStringResource = "Agent: Write Clipboard"
    static let description = IntentDescription("Writes text to the system clipboard in the background.")
    static let openAppWhenRun: Bool = false

    @Parameter(title: "Text")
    var text: String

    func perform() async throws -> some IntentResult & ReturnsValue<Bool> {
        await MainActor.run {
            UIPasteboard.general.string = text
        }
        return .result(value: true)
    }
}

struct DeviceStatusIntent: AppIntent {
    static let title: LocalizedStringResource = "Agent: Device Status"
    static let description = IntentDescription("Returns battery, brightness, thermal state, and iOS version as JSON.")
    static let openAppWhenRun: Bool = false

    func perform() async throws -> some IntentResult & ReturnsValue<String> {
        let json = await MainActor.run {
            DeviceStatusSnapshot.current().toJSON()
        }
        return .result(value: json)
    }
}

struct CreateReminderIntent: AppIntent {
    static let title: LocalizedStringResource = "Agent: Create Reminder"
    static let description = IntentDescription("Creates an iOS Reminder headlessly using EventKit.")
    static let openAppWhenRun: Bool = false

    @Parameter(title: "Title")
    var title: String

    @Parameter(title: "Notes", default: nil)
    var notes: String?

    @Parameter(title: "Due ISO-8601", default: nil)
    var dueISO: String?

    func perform() async throws -> some IntentResult & ReturnsValue<String> {
        let store = EKEventStore()
        let granted: Bool
        if #available(iOS 17.0, *) {
            granted = try await store.requestFullAccessToReminders()
        } else {
            granted = try await withCheckedThrowingContinuation { cont in
                store.requestAccess(to: .reminder) { ok, err in
                    if let err {
                        cont.resume(throwing: err)
                    } else {
                        cont.resume(returning: ok)
                    }
                }
            }
        }
        guard granted else {
            throw NSError(
                domain: "iPhoneAgentBridge",
                code: 403,
                userInfo: [NSLocalizedDescriptionKey: "Reminders permission denied."]
            )
        }

        let reminder = EKReminder(eventStore: store)
        reminder.title = title
        reminder.notes = notes
        reminder.calendar = store.defaultCalendarForNewReminders()

        if let dueISO, !dueISO.isEmpty {
            let parser = ISO8601DateFormatter()
            if let dueDate = parser.date(from: dueISO) {
                reminder.dueDateComponents = Calendar.current.dateComponents(
                    [.year, .month, .day, .hour, .minute, .second],
                    from: dueDate
                )
            }
        }

        try store.save(reminder, commit: true)
        return .result(value: reminder.calendarItemIdentifier)
    }
}

struct OpenDeepLinkIntent: AppIntent {
    static let title: LocalizedStringResource = "Agent: Open Deep Link"
    static let description = IntentDescription("Opens a URL scheme or universal link on the device.")
    static let openAppWhenRun: Bool = false

    @Parameter(title: "URL")
    var urlString: String

    func perform() async throws -> some IntentResult & ReturnsValue<Bool> {
        guard let url = URL(string: urlString.trimmingCharacters(in: .whitespacesAndNewlines)) else {
            throw NSError(
                domain: "iPhoneAgentBridge",
                code: 400,
                userInfo: [NSLocalizedDescriptionKey: "Invalid URL: \(urlString)"]
            )
        }
        let opened = await openURLOnMain(url)
        return .result(value: opened)
    }

    @MainActor
    private func openURLOnMain(_ url: URL) async -> Bool {
        await withCheckedContinuation { cont in
            UIApplication.shared.open(url, options: [:]) { success in
                cont.resume(returning: success)
            }
        }
    }
}

// MARK: - Shortcuts Provider

struct AgentBridgeShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: DeviceStatusIntent(),
            phrases: ["Check status with \(.applicationName)"],
            shortTitle: "Device Status",
            systemImageName: "battery.100"
        )
        AppShortcut(
            intent: ReadClipboardIntent(),
            phrases: ["Read clipboard with \(.applicationName)"],
            shortTitle: "Read Clipboard",
            systemImageName: "doc.on.clipboard"
        )
    }
}
