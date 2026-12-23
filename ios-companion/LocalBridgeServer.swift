import Foundation
import Network
import Security
import UIKit

/// Minimal Network.framework HTTP/1.1 JSON bridge listening while the app is active.
/// Endpoints:
///   GET  /ping       -> {"ok": true, "service": "iPhoneAgentBridge"}
///   GET  /status     -> {"ok": true, "status": {...}}
///   GET  /clipboard  -> {"ok": true, "text": "..."}
///   POST /clipboard  -> body {"text": "..."} -> {"ok": true}
///   POST /open       -> body {"url": "..."}  -> {"ok": true|false, "opened": true|false}
final class LocalBridgeServer: ObservableObject {
    @Published private(set) var isRunning: Bool = false
    @Published private(set) var lastError: String?

    let port: UInt16
    let authToken: String?
    private var listener: NWListener?
    private let queue = DispatchQueue(label: "com.iphoneagent.bridge.server", qos: .userInitiated)

    init(port: UInt16 = 8796, authToken: String? = nil, allowUnauthenticated: Bool = false) {
        self.port = port
        if allowUnauthenticated {
            self.authToken = nil
        } else if let explicit = authToken, !explicit.isEmpty {
            self.authToken = explicit
        } else {
            self.authToken = Self.generateAuthToken()
        }
    }

    static func generateAuthToken(byteCount: Int = 16) -> String {
        var bytes = [UInt8](repeating: 0, count: byteCount)
        let status = SecRandomCopyBytes(kSecRandomDefault, byteCount, &bytes)
        if status != errSecSuccess {
            return UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    func start() {
        guard listener == nil else { return }
        guard let nwPort = NWEndpoint.Port(rawValue: port) else {
            DispatchQueue.main.async { self.lastError = "Invalid port: \(self.port)" }
            return
        }

        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true

        do {
            let newListener = try NWListener(using: params, on: nwPort)
            newListener.stateUpdateHandler = { [weak self] state in
                DispatchQueue.main.async {
                    guard let self else { return }
                    switch state {
                    case .ready:
                        self.isRunning = true
                        self.lastError = nil
                    case .failed(let err):
                        self.isRunning = false
                        self.lastError = err.localizedDescription
                    case .cancelled:
                        self.isRunning = false
                    default:
                        break
                    }
                }
            }
            newListener.newConnectionHandler = { [weak self] conn in
                self?.handle(connection: conn)
            }
            newListener.start(queue: queue)
            listener = newListener
        } catch {
            DispatchQueue.main.async {
                self.isRunning = false
                self.lastError = error.localizedDescription
            }
        }
    }

    func stop() {
        listener?.cancel()
        listener = nil
        DispatchQueue.main.async {
            self.isRunning = false
        }
    }

    func restart() {
        stop()
        start()
    }

    private func handle(connection: NWConnection) {
        connection.start(queue: queue)
        receiveRequest(connection: connection, buffer: Data())
    }

    private func receiveRequest(connection: NWConnection, buffer: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] chunk, _, isComplete, error in
            guard let self else {
                connection.cancel()
                return
            }
            if let error {
                self.sendJSON(connection: connection, status: 500, payload: ["ok": false, "error": error.localizedDescription])
                return
            }
            var data = buffer
            if let chunk {
                data.append(chunk)
            }

            if let parsed = Self.tryParseHTTP(data: data) {
                Task {
                    await self.route(request: parsed, connection: connection)
                }
                return
            }

            if isComplete {
                self.sendJSON(connection: connection, status: 400, payload: ["ok": false, "error": "Malformed HTTP request"])
            } else if data.count > 1_048_576 {
                self.sendJSON(connection: connection, status: 413, payload: ["ok": false, "error": "Request too large"])
            } else {
                self.receiveRequest(connection: connection, buffer: data)
            }
        }
    }

    private struct HTTPRequest {
        let method: String
        let path: String
        let headers: [String: String]
        let body: Data
    }

    private static func tryParseHTTP(data: Data) -> HTTPRequest? {
        guard let separatorRange = data.range(of: Data("\r\n\r\n".utf8)) else {
            return nil
        }
        let headerData = data[..<separatorRange.lowerBound]
        guard let headerString = String(data: headerData, encoding: .utf8) else {
            return nil
        }
        let lines = headerString.components(separatedBy: "\r\n")
        guard let requestLine = lines.first else { return nil }
        let parts = requestLine.split(separator: " ")
        guard parts.count >= 2 else { return nil }
        let method = String(parts[0]).uppercased()
        let rawPath = String(parts[1])
        let path = rawPath.split(separator: "?", maxSplits: 1).first.map(String.init) ?? rawPath

        var contentLength = 0
        var headers: [String: String] = [:]
        for line in lines.dropFirst() {
            if let idx = line.firstIndex(of: ":") {
                let name = line[..<idx].trimmingCharacters(in: .whitespaces).lowercased()
                let value = line[line.index(after: idx)...].trimmingCharacters(in: .whitespaces)
                headers[name] = value
                if name == "content-length", let n = Int(value), n >= 0 {
                    contentLength = n
                }
            }
        }

        let bodyStart = separatorRange.upperBound
        let availableBody = data.count - bodyStart
        guard availableBody >= contentLength else {
            return nil
        }
        let body = data[bodyStart..<(bodyStart + contentLength)]
        return HTTPRequest(method: method, path: path, headers: headers, body: Data(body))
    }

    private func isAuthorized(_ request: HTTPRequest) -> Bool {
        guard let token = authToken, !token.isEmpty else { return true }
        if request.headers["x-bridge-token"] == token {
            return true
        }
        if let auth = request.headers["authorization"],
           auth.lowercased().hasPrefix("bearer "),
           String(auth.dropFirst(7)) == token {
            return true
        }
        return false
    }

    private func route(request: HTTPRequest, connection: NWConnection) async {
        if !(request.method == "GET" && request.path == "/ping") && !isAuthorized(request) {
            sendJSON(connection: connection, status: 401, payload: [
                "ok": false,
                "error": "Unauthorized",
            ])
            return
        }
        switch (request.method, request.path) {
        case ("GET", "/ping"):
            sendJSON(connection: connection, status: 200, payload: [
                "ok": true,
                "service": "iPhoneAgentBridge",
                "port": Int(port),
            ])

        case ("GET", "/status"):
            let snap = await MainActor.run { DeviceStatusSnapshot.current() }
            let encoded = (try? JSONEncoder().encode(snap)).flatMap {
                try? JSONSerialization.jsonObject(with: $0) as? [String: Any]
            } ?? [:]
            sendJSON(connection: connection, status: 200, payload: [
                "ok": true,
                "status": encoded,
            ])

        case ("GET", "/clipboard"):
            let text = await MainActor.run { UIPasteboard.general.string ?? "" }
            sendJSON(connection: connection, status: 200, payload: [
                "ok": true,
                "text": text,
            ])

        case ("POST", "/clipboard"):
            guard let json = try? JSONSerialization.jsonObject(with: request.body) as? [String: Any],
                  let text = json["text"] as? String else {
                sendJSON(connection: connection, status: 400, payload: [
                    "ok": false,
                    "error": "Expected JSON body: {\"text\": \"...\"}",
                ])
                return
            }
            await MainActor.run { UIPasteboard.general.string = text }
            sendJSON(connection: connection, status: 200, payload: [
                "ok": true,
                "length": text.count,
            ])

        case ("POST", "/open"):
            guard let json = try? JSONSerialization.jsonObject(with: request.body) as? [String: Any],
                  let rawURL = json["url"] as? String,
                  let url = URL(string: rawURL.trimmingCharacters(in: .whitespacesAndNewlines)) else {
                sendJSON(connection: connection, status: 400, payload: [
                    "ok": false,
                    "error": "Expected JSON body: {\"url\": \"...\"}",
                ])
                return
            }
            let opened = await Self.openURLOnMain(url)
            sendJSON(connection: connection, status: opened ? 200 : 422, payload: [
                "ok": opened,
                "opened": opened,
                "url": rawURL,
            ])

        default:
            sendJSON(connection: connection, status: 404, payload: [
                "ok": false,
                "error": "Not found: \(request.method) \(request.path)",
            ])
        }
    }

    @MainActor
    private static func openURLOnMain(_ url: URL) async -> Bool {
        await withCheckedContinuation { cont in
            UIApplication.shared.open(url, options: [:]) { success in
                cont.resume(returning: success)
            }
        }
    }

    private func sendJSON(connection: NWConnection, status: Int, payload: [String: Any]) {
        let body = (try? JSONSerialization.data(withJSONObject: payload, options: [])) ?? Data("{}".utf8)
        let reason: String
        switch status {
        case 200: reason = "OK"
        case 400: reason = "Bad Request"
        case 401: reason = "Unauthorized"
        case 404: reason = "Not Found"
        case 413: reason = "Payload Too Large"
        case 422: reason = "Unprocessable Entity"
        default: reason = "Internal Server Error"
        }

        let header = [
            "HTTP/1.1 \(status) \(reason)",
            "Content-Type: application/json; charset=utf-8",
            "Content-Length: \(body.count)",
            "Connection: close",
            "",
            "",
        ].joined(separator: "\r\n")

        var packet = Data(header.utf8)
        packet.append(body)

        connection.send(content: packet, completion: .contentProcessed { _ in
            connection.cancel()
        })
    }
}
