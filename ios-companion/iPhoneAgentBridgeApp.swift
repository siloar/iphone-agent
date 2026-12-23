import SwiftUI
import UIKit

@main
struct iPhoneAgentBridgeApp: App {
    @StateObject private var server = LocalBridgeServer(port: 8796)

    var body: some Scene {
        WindowGroup {
            BridgeStatusView(server: server)
                .onAppear {
                    UIDevice.current.isBatteryMonitoringEnabled = true
                    server.start()
                }
        }
    }
}

struct BridgeStatusView: View {
    @ObservedObject var server: LocalBridgeServer
    @State private var statusText: String = "Checking..."
    @State private var tokenCopied: Bool = false

    var body: some View {
        NavigationStack {
            List {
                Section("Local Bridge Server") {
                    HStack {
                        Text("State")
                        Spacer()
                        Label(
                            server.isRunning ? "Listening" : "Stopped",
                            systemImage: server.isRunning ? "bolt.fill" : "bolt.slash"
                        )
                        .foregroundStyle(server.isRunning ? .green : .secondary)
                    }
                    HStack {
                        Text("Port")
                        Spacer()
                        Text("\(server.port)")
                            .monospacedDigit()
                            .foregroundStyle(.secondary)
                    }
                    if let token = server.authToken {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text("Auth Token")
                                Spacer()
                                Button(tokenCopied ? "Copied" : "Copy") {
                                    UIPasteboard.general.string = token
                                    tokenCopied = true
                                }
                                .font(.caption)
                            }
                            Text(token)
                                .font(.system(.caption2, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                        }
                    } else {
                        Text("Auth disabled (allowUnauthenticated)")
                            .font(.caption)
                            .foregroundStyle(.orange)
                    }
                    if let error = server.lastError {
                        Text(error)
                            .font(.footnote)
                            .foregroundStyle(.red)
                    }
                    HStack {
                        Button(server.isRunning ? "Restart Server" : "Start Server") {
                            server.restart()
                        }
                        Spacer()
                        if server.isRunning {
                            Button("Stop", role: .destructive) {
                                server.stop()
                            }
                        }
                    }
                }

                Section("Device Snapshot") {
                    Text(statusText)
                        .font(.system(.footnote, design: .monospaced))
                    Button("Refresh") {
                        refreshSnapshot()
                    }
                }

                Section("Endpoints") {
                    Text("GET  /ping")
                    Text("GET  /status")
                    Text("GET  /clipboard")
                    Text("POST /clipboard  {\"text\": \"...\"}")
                    Text("POST /open       {\"url\": \"alipays://...\"}")
                }
                .font(.system(.caption, design: .monospaced))
            }
            .navigationTitle("iPhoneAgent Bridge")
            .onAppear(perform: refreshSnapshot)
        }
    }

    private func refreshSnapshot() {
        let snap = DeviceStatusSnapshot.current()
        statusText = """
        device: \(snap.deviceName)
        ios: \(snap.systemVersion)
        battery: \(snap.batteryPercent)% (\(snap.batteryState))
        brightness: \(Int((snap.brightness * 100).rounded()))%
        thermal: \(snap.thermalState)
        """
    }
}
