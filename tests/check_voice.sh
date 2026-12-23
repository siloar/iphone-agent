#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
say -v Tingting -r 162 -o "$work/basic.aiff" '打开计算器，然后回到桌面。'
say -v Tingting -r 175 -o "$work/change.aiff" '改成打开计算器然后回到桌面。'
say -v Tingting -r 175 -o "$work/stop.aiff" '停一下。'
swiftflags=(-target arm64-apple-macosx27.0 -parse-as-library -D VOICE_TEST)
xcrun swiftc "${swiftflags[@]}" native/live_speech.swift tests/voice_smoke.swift -o "$work/recognize"
"$work/recognize" "$work/basic.aiff" "$work/change.aiff" "$work/stop.aiff"
if [[ "${1:-}" == "--phone" ]]; then
  xcrun swiftc "${swiftflags[@]}" native/live_speech.swift native/iphone_agent.swift tests/voice_interrupt.swift -o "$work/interrupt"
  "$work/interrupt" "$work/stop.aiff" "$work/change.aiff"
fi
