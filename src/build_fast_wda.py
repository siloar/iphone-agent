#!/usr/bin/env python3
"""
Patch & recompile WebDriverAgent with iphone-agent's on-device FBFastCommands fast-path.
Uses the existing device/team/bundle_id config from ~/.config/iphone-mcp/wda.json
and writes build output directly into iphone-mcp's DerivedData so `start` uses it immediately.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FAST_INC_SRC = PROJECT_ROOT / "wda" / "FBFastCommands.inc"
WDA_CONFIG = Path.home() / ".config" / "iphone-mcp" / "wda.json"
WDA_SRC = Path.home() / "Library" / "Application Support" / "iphone-mcp" / "WebDriverAgent"
WDA_DERIVED = Path.home() / "Library" / "Application Support" / "iphone-mcp" / "DerivedData"
TARGET_CMD_DIR = WDA_SRC / "WebDriverAgentLib" / "Commands"
TARGET_TOUCH_M = TARGET_CMD_DIR / "FBTouchActionCommands.m"
TARGET_INC = TARGET_CMD_DIR / "FBFastCommands.inc"
BUILD_LOG = PROJECT_ROOT / ".scratch" / "fast_wda_build.log"

INCLUDE_MARKER = '#include "FBFastCommands.inc" // iphone-agent-fast-path'


def patch_wda() -> None:
    if not FAST_INC_SRC.exists():
        raise SystemExit(f"Missing patch source: {FAST_INC_SRC}")
    if not TARGET_TOUCH_M.exists():
        raise SystemExit(f"WebDriverAgent source not found at {WDA_SRC}; run `./src/iphone_driver.py setup` first.")

    shutil.copy2(FAST_INC_SRC, TARGET_INC)
    src = TARGET_TOUCH_M.read_text(encoding="utf-8")
    if INCLUDE_MARKER not in src:
        TARGET_TOUCH_M.write_text(src.rstrip() + "\n\n" + INCLUDE_MARKER + "\n", encoding="utf-8")
        print(f"✓ Patched {TARGET_TOUCH_M}")
    else:
        print(f"✓ Updated {TARGET_INC} (include hook already present)")


def revert_wda() -> None:
    if TARGET_TOUCH_M.exists():
        lines = [ln for ln in TARGET_TOUCH_M.read_text(encoding="utf-8").splitlines() if INCLUDE_MARKER not in ln]
        TARGET_TOUCH_M.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    if TARGET_INC.exists():
        TARGET_INC.unlink()
    print("✓ Reverted FBFastCommands patch from WebDriverAgent source.")


def load_setup(udid_override: str | None = None) -> dict[str, str]:
    if not WDA_CONFIG.exists():
        raise SystemExit(f"Missing {WDA_CONFIG}; run `./src/iphone_driver.py setup` first.")
    cfg = json.loads(WDA_CONFIG.read_text(encoding="utf-8"))
    if udid_override and udid_override in cfg.get("devices", {}):
        return cfg["devices"][udid_override]
    return {
        "udid": udid_override or cfg["udid"],
        "team": cfg["team"],
        "bundle_id": cfg["bundle_id"],
        "derived_data": cfg.get("derived_data", str(WDA_DERIVED)),
        "name": cfg.get("name", "iPhone"),
    }


def build(udid_override: str | None = None) -> int:
    info = load_setup(udid_override)
    derived = Path(info["derived_data"])
    BUILD_LOG.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "xcodebuild",
        "build-for-testing",
        "-project",
        str(WDA_SRC / "WebDriverAgent.xcodeproj"),
        "-scheme",
        "WebDriverAgentRunner",
        "-destination",
        f"id={info['udid']}",
        "-derivedDataPath",
        str(derived),
        "-allowProvisioningUpdates",
        f"DEVELOPMENT_TEAM={info['team']}",
        "CODE_SIGN_STYLE=Automatic",
        f"PRODUCT_BUNDLE_IDENTIFIER={info['bundle_id']}",
    ]
    print(f"→ Building Fast WDA for {info['name']} ({info['udid']}) ...")
    with BUILD_LOG.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        assert proc.stdout is not None
        for line in proc.stdout:
            log.write(line)
            if " error:" in line or line.startswith("** ") or "BUILD " in line:
                print("  " + line.rstrip(), flush=True)
        proc.wait()

    if proc.returncode != 0:
        tail = "".join(BUILD_LOG.read_text(encoding="utf-8").splitlines(keepends=True)[-30:])
        print(f"✗ Build failed (see {BUILD_LOG}):\n{tail}", file=sys.stderr)
        return proc.returncode
    print(f"✓ Fast WDA built successfully! Log: {BUILD_LOG}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Build custom ultra-low-latency WebDriverAgent")
    ap.add_argument("--udid", help="Target iPhone UDID")
    ap.add_argument("--patch-only", action="store_true", help="Copy patch without compiling")
    ap.add_argument("--revert", action="store_true", help="Remove fast-path patch from WDA source")
    args = ap.parse_args()

    if args.revert:
        revert_wda()
        return 0
    patch_wda()
    if args.patch_only:
        return 0
    return build(args.udid)


if __name__ == "__main__":
    raise SystemExit(main())
