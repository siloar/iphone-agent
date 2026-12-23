#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
app="bin/iPhone Agent.app"
binary="$app/Contents/MacOS/iphone-agent"
if [[ ! -x "$binary" || native/iphone_agent.swift -nt "$binary" || native/live_speech.swift -nt "$binary" || native/Agent-Info.plist -nt "$binary" ]]; then
  mkdir -p "$app/Contents/MacOS"
  cp native/Agent-Info.plist "$app/Contents/Info.plist"
  xcrun swiftc -target arm64-apple-macosx27.0 -parse-as-library -O native/iphone_agent.swift native/live_speech.swift -o "$binary"
  codesign --force --sign - "$app"
  ln -sfn "iPhone Agent.app/Contents/MacOS/iphone-agent" bin/iphone-agent.new
  mv -f bin/iphone-agent.new bin/iphone-agent
fi
./ia studio --no-open >/dev/null
if [[ "$#" -gt 0 ]]; then exec "$binary" "$@"; fi
exec /usr/bin/open "$app"
