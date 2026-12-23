#!/usr/bin/env python3
"""
jcc_ctl.py — 金铲铲之战 / 横屏游戏极速控制 CLI（纯 Python 3.9+ 标准库，直连 /tmp/iphone-agent.sock）
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import shutil
import socket
import sys
from pathlib import Path
from typing import Any

DEFAULT_SOCK = os.environ.get("IPHONE_AGENT_SOCK", "/tmp/iphone-agent.sock")


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path: str, timeout: float = 30.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._sock_path)
        self.sock = s


def _act(payload: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    conn = _UnixHTTPConnection(DEFAULT_SOCK, timeout=timeout)
    try:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn.request("POST", "/api/act", body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = resp.read()
        return json.loads(data.decode("utf-8") or "{}")
    finally:
        conn.close()


def _emit(obj: dict[str, Any], exit_on_err: bool = True) -> int:
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    if exit_on_err and not obj.get("ok", True):
        return 1
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="横屏游戏极速控制 CLI (landscape 912×420)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_look = sub.add_parser("look", help="抓取正立横屏画面 + 100pt 标尺网格 + 热身 OCR")
    p_look.add_argument("--no-grid", action="store_true")
    p_look.add_argument("--no-ocr", action="store_true")
    p_look.add_argument("--fast", action="store_true")
    p_look.add_argument("--quality", type=int, default=65)
    p_look.add_argument("--save", default=None, help="额外复制一份正立画面到指定路径")
    p_look.add_argument("--compact", action="store_true", help="精简输出 [lx,ly] text 列表")

    p_tap = sub.add_parser("tap", help="按正立横屏坐标 (lx, ly) 点击")
    p_tap.add_argument("lx", type=float)
    p_tap.add_argument("ly", type=float)
    p_tap.add_argument("--hold", type=float, default=25.0)
    p_tap.add_argument("--count", type=int, default=1)
    p_tap.add_argument("--orient", type=int, default=None)

    p_drag = sub.add_parser("drag", help="按正立横屏坐标拖拽 (lx1 ly1 lx2 ly2)")
    p_drag.add_argument("lx1", type=float)
    p_drag.add_argument("ly1", type=float)
    p_drag.add_argument("lx2", type=float)
    p_drag.add_argument("ly2", type=float)
    p_drag.add_argument("--hold", type=float, default=60.0)
    p_drag.add_argument("--dur", type=float, default=320.0)
    p_drag.add_argument("--hold-end", type=float, default=60.0)
    p_drag.add_argument("--orient", type=int, default=None)

    p_tt = sub.add_parser("tap-text", help="用 912×420 热身 OCR 识字并直接点击")
    p_tt.add_argument("query")
    p_tt.add_argument("--index", type=int, default=0)
    p_tt.add_argument("--exact", action="store_true")
    p_tt.add_argument("--fast", action="store_true")
    p_tt.add_argument("--hold", type=float, default=25.0)

    p_bat = sub.add_parser("batch", help="单次 /fast/batch 执行多步横屏动作 (JSON 数组)")
    p_bat.add_argument("steps_json")
    p_bat.add_argument("--orient", type=int, default=None)

    args = ap.parse_args()

    if args.cmd == "look":
        res = _act(
            {
                "action": "game_look",
                "grid": not args.no_grid,
                "ocr": not args.no_ocr,
                "fast": args.fast,
                "quality": args.quality,
            }
        )
        if args.save and res.get("ok") and res.get("frame_path"):
            dst = Path(args.save)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(res["frame_path"], dst)
            res["saved_path"] = str(dst)
        if args.compact and res.get("ok"):
            print(
                f"orient={res.get('orient')} {res.get('w')}x{res.get('h')} "
                f"cap={res.get('capture_ms')}ms ocr={res.get('ocr_ms')}ms tot={res.get('total_ms')}ms "
                f"frame={res.get('frame_path')} grid={res.get('grid_path')}"
            )
            for it in res.get("items") or []:
                print(f"  [{it['lx']:.0f},{it['ly']:.0f}] {it['text']}")
            return 0
        return _emit(res)

    if args.cmd == "tap":
        payload: dict[str, Any] = {
            "action": "tap",
            "x": args.lx,
            "y": args.ly,
            "hold_ms": args.hold,
            "count": args.count,
            "coord_space": "landscape",
        }
        if args.orient is not None:
            payload["orient"] = args.orient
        return _emit(_act(payload))

    if args.cmd == "drag":
        payload = {
            "action": "swipe",
            "x1": args.lx1,
            "y1": args.ly1,
            "x2": args.lx2,
            "y2": args.ly2,
            "hold_ms": args.hold,
            "duration_ms": args.dur,
            "hold_end_ms": args.hold_end,
            "coord_space": "landscape",
        }
        if args.orient is not None:
            payload["orient"] = args.orient
        return _emit(_act(payload))

    if args.cmd == "tap-text":
        return _emit(
            _act(
                {
                    "action": "ocr_tap",
                    "text": args.query,
                    "index": args.index,
                    "exact": args.exact,
                    "fast": args.fast,
                    "hold_ms": args.hold,
                    "backend": "wda",
                }
            )
        )

    if args.cmd == "batch":
        src = Path(args.steps_json)
        raw = src.read_text(encoding="utf-8") if src.exists() else args.steps_json
        steps = json.loads(raw)
        if isinstance(steps, dict) and "steps" in steps:
            steps = steps["steps"]
        payload = {"action": "batch", "steps": steps, "coord_space": "landscape"}
        if args.orient is not None:
            payload["orient"] = args.orient
        return _emit(_act(payload, timeout=60.0))

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
