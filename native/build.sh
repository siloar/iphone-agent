#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SRC="$SCRIPT_DIR/iphone_vision.swift"
OUT_DIR="$REPO_ROOT/bin"
OUT="$OUT_DIR/iphone-vision"

mkdir -p "$OUT_DIR"

echo "Building $OUT (arm64, swiftc -O)..." >&2
swiftc -O -parse-as-library \
  -target arm64-apple-macosx14.0 \
  "$SRC" \
  -o "$OUT" \
  -framework Foundation \
  -framework AppKit \
  -framework Vision \
  -framework AVFoundation \
  -framework CoreMedia \
  -framework CoreMediaIO \
  -framework CoreVideo \
  -framework CoreGraphics \
  -framework ScreenCaptureKit \
  -framework CoreImage \
  -framework ImageIO \
  -framework UniformTypeIdentifiers \
  -framework ApplicationServices

chmod +x "$OUT"
echo "Built: $OUT" >&2
