# iPhoneAgentBridge (Optional iOS Companion)

Lightweight SwiftUI + `AppIntents` companion app that pairs with `src/os_bridge.py` for headless clipboard access, device telemetry, reminder creation, and deep-link opening.

> Note: Most L0 workflows work immediately without installing this app using `src/os_bridge.py` (`pymobiledevice3` + URL schemes) and the zero-signing guide in [`SHORTCUTS.md`](SHORTCUTS.md).

## Files

- [`iPhoneAgentBridgeApp.swift`](iPhoneAgentBridgeApp.swift) — Minimal SwiftUI status view that starts `LocalBridgeServer` on port `8796`.
- [`AgentIntents.swift`](AgentIntents.swift) — Headless `AppIntent` structs (`openAppWhenRun = false`):
  - `ReadClipboardIntent`
  - `WriteClipboardIntent`
  - `DeviceStatusIntent` (battery, brightness, thermal state, iOS version, Low Power Mode)
  - `CreateReminderIntent` (EventKit)
  - `OpenDeepLinkIntent`
- [`LocalBridgeServer.swift`](LocalBridgeServer.swift) — Zero-dependency `Network.framework` (`NWListener`) HTTP/1.1 JSON server exposing `/ping`, `/status`, `/clipboard` (GET/POST), and `/open` (POST) while the app is active. Auto-generates a random 16-byte hex `authToken` by default (`X-Bridge-Token` or `Authorization: Bearer <token>`, displayed in the app UI); pass `allowUnauthenticated: true` only for isolated local testing.

> **Security note:** `LocalBridgeServer` binds all interfaces on port `8796` and enforces its auto-generated 32-char hex `authToken` by default (exempting `GET /ping`). Copy the token from the companion app screen and send it via `-H "X-Bridge-Token: <token>"` or `-H "Authorization: Bearer <token>"`.
- [`SHORTCUTS.md`](SHORTCUTS.md) — 1-page setup guide for zero-signing iOS Shortcuts actions.

## Building in Xcode

1. Create a new iOS **App** target named `iPhoneAgentBridge` (SwiftUI, iOS 16+ recommended; iOS 17+ uses `requestFullAccessToReminders`).
2. Add the three `.swift` files from this directory to the target.
3. Add these `Info.plist` keys:
   - `NSRemindersFullAccessUsageDescription` (iOS 17+) / `NSRemindersUsageDescription` — needed by `CreateReminderIntent`.
   - `NSLocalNetworkUsageDescription` — allows LAN clients to reach port `8796`.
4. Sign with your Personal Team (free Apple ID works for 7-day dev builds) or paid Developer Team, then run on your iPhone.

## Quick Test (while app is foregrounded)

```bash
curl http://<iphone-ip>:8796/ping
curl http://<iphone-ip>:8796/status
curl -X POST http://<iphone-ip>:8796/clipboard -H 'Content-Type: application/json' -d '{"text":"hello"}'
curl http://<iphone-ip>:8796/clipboard
curl -X POST http://<iphone-ip>:8796/open -H 'Content-Type: application/json' -d '{"url":"alipays://platformapi/startapp?appId=20000056"}'
```
