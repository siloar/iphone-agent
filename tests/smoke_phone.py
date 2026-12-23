#!/usr/bin/env python3
"""Live smoke test. No writes by default. No saved screenshots or personal labels."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from iphone_driver import IPhoneController

HOME = "com.apple.springboard"
CALC = "com.apple.calculator"


def require(success, message):
    if not success:
        raise RuntimeError(message)


def check(phone, count, cycle):
    report = {}
    status = phone.act("progress")
    require(not status.get("active"), "设备正忙，未执行测试")
    ping = phone.ping()
    require(ping.get("ok"), "Fast WDA 未连接")
    report["ping_ms"] = ping.get("total_ms")
    view = phone.see()
    if view.get("code") == "locked":
        return dict(report, ok=False, code="locked", error="手机已锁屏，未读取界面或写入")
    require(view.get("ok"), "无法读取手机界面")
    reads = []
    frames = []
    for _ in range(count):
        t = time.monotonic()
        current = phone.see(limit=2)
        reads.append((time.monotonic() - t) * 1000)
        require(current.get("ok"), "读取控件失败")
        t = time.monotonic()
        frame = phone.act("frame")
        frames.append((time.monotonic() - t) * 1000)
        require(frame.get("ok") and frame.get("image"), "读取画面失败")
    report.update(samples=count, controls_median_ms=round(statistics.median(reads), 1),
                  frame_median_ms=round(statistics.median(frames), 1))
    if not cycle:
        return dict(report, ok=True)
    require(view.get("app") == HOME and not view["alert"] and any(
        item["role"] == "Icon" for item in view["items"]), "请先回到主屏幕并关闭弹窗")
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        future = pool.submit(phone.step, [{"op": "sleep", "ms": 5000}, {"op": "sleep", "ms": 1}])
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and not future.done():
            active = phone.act("progress").get("active", {})
            if active.get("phase") == "sleep" and active.get("total") == 2:
                break
            time.sleep(.01)
        else:
            raise RuntimeError("未观察到等待任务")
        t = time.monotonic()
        phone.halt()
        outcome = future.result(2)
        report["halt_ms"] = round((time.monotonic() - t) * 1000, 1)
        require(outcome.get("code") == "stopped" and not outcome["results"], "中断没有生效")
    current = phone.see()
    require(current.get("app") == HOME and not current.get("alert"), "用户已接管，请重新测试")
    result = phone.step([dict(op="open", app="计算器"), dict(op="key", button="home")],
                        if_view=current["view"], limit=1)
    require(result.get("ok") and result["observation"]["app"] == HOME and
            all(r.get("verified") for r in result["results"]), "未确认完整往返，请检查当前界面")
    return dict(report, ok=True, cycle_ms=result["ms"], steps=result["results"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cycle", action="store_true", help="显式测试中断与打开计算器再返回主屏幕")
    parser.add_argument("-n", type=int, default=5, choices=range(1, 31))
    args = parser.parse_args()
    try:
        report = check(IPhoneController(backend="wda"), args.n, args.cycle)
    except Exception as error:
        report = {"ok": False, "error": str(error)}
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report["ok"] else 1)
