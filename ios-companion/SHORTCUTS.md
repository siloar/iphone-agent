# Zero-Signing iOS Shortcuts Bridge (1-Page Setup)

Run OS-level iPhone actions headlessly in ~50–150ms without signing a companion app or launching WDA.
Call any shortcut from Mac/CLI via `os_bridge.py`:

```bash
python3 src/os_bridge.py shortcut "IA-SetBrightness" "0.6"
python3 src/os_bridge.py resolve "shortcut IA-GetClipboard"
```

## 1. Headless Clipboard Bridge

Create two tiny shortcuts in the **Shortcuts** app:

| Shortcut Name | Actions | Notes |
| --- | --- | --- |
| `IA-GetClipboard` | `Get Clipboard` → `Copy to Clipboard` (or `Stop and Output` `Clipboard`) | Returns current clipboard text to caller via x-callback-url or Action output. |
| `IA-SetClipboard` | `Copy [Shortcut Input] to Clipboard` | Pass text via `&input=text&text=...`. |

## 2. Brightness Control

| Shortcut Name | Actions |
| --- | --- |
| `IA-SetBrightness` | `Number` (`Shortcut Input`) → `Set Brightness to [Number]` (0.0–1.0) |

Tip: Setting brightness to `0.05` before long automation saves battery; restore to `0.6` when done.

## 3. Wi-Fi / Bluetooth / Focus (DND) Toggles

iOS Shortcuts exposes system toggles that third-party apps cannot call directly:

| Shortcut Name | Actions |
| --- | --- |
| `IA-ToggleWifi` | `Set Wi-Fi` → `Ask Each Time` or `Turn [On/Off]` using `If Shortcut Input is "on"` |
| `IA-ToggleBT` | `Set Bluetooth` → branch on `Shortcut Input` (`on` / `off`) |
| `IA-ToggleDND` | `Set Focus` → `Do Not Disturb` `Turn [On/Off]` until turned off |

Example URL:
```text
shortcuts://run-shortcut?name=IA-ToggleDND&input=text&text=on
```

## 4. Deep-Link Opener (Universal Fallback)

| Shortcut Name | Actions |
| --- | --- |
| `IA-OpenURL` | `URL` (`Shortcut Input`) → `Open URLs` |

Useful when triggering URL schemes (like `alipays://platformapi/startapp?appId=20000056` or `iosamap://...`) from Shortcuts or automation rules.

## 5. Action Button / Back Tap Trigger

On iPhone 15 Pro+ (or via **Settings → Accessibility → Touch → Back Tap**):
1. Bind **Action Button** (or **Double Back Tap**) to a Shortcut named `IA-PingAgent`.
2. Add one action: `Get Contents of URL` → `POST http://<mac-lan-ip>:8795/...` with JSON payload `{"event": "action_button"}`.
3. This gives you a physical one-press trigger from the iPhone straight into your Mac `iphone-agent` daemon.

## Best Practices
- Turn off **Show When Run** on every action so Shortcuts stay quiet.
- Run each shortcut once manually to approve any first-time privacy prompt (`Allow`).
- Keep names ASCII (`IA-*`) or URL-encode Chinese names via `os_bridge.shortcut_url(name, text)`.
