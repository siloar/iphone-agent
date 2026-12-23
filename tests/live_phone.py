"""Live Qwen checks for a Chinese-language iPhone. Run from an unlocked home screen."""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from iphone_driver import IPhoneController

CASES = {
    "menu": ("依次打开计算器，点击更改模式，确认菜单里有没有“科学”，收起菜单。然后打开时钟切到秒表，只查看，不开始计时。最后回到主屏幕，简短报告两个应用中的发现。",
             ["计算器", "时钟", "秒表", "主屏幕"], ["科学", "启动", "分段"], ["科学", "秒表"]),
    "tabs": ("打开设置，确认日期与时间页面是否有24小时制和时区。不要改变任何设置。然后打开时钟，切到世界时钟，确认标签后切回闹钟，不编辑。最后回到主屏幕，简短报告结果。",
             ["设置", "时钟", "世界时钟", "闹钟", "主屏幕"], ["时区", "24小时制"], ["时区", "世界时钟"]),
    "vision": ("打开计算器，从键盘截图观察最右列运算键的底色。然后打开设置，查看日期与时间页面是否有24小时制和时区，不修改任何配置。再打开时钟，切到秒表但不计时，切回闹钟，回到主屏幕。最后报告底色和检查结果。",
               ["计算器", "设置", "时钟", "秒表", "闹钟", "主屏幕"], ["24小时制", "时区", "分段"], ["橙", "时区"]),
    "nested": ("打开时钟，切到秒表，查看是否有启动和分段，不开始计时，切回闹钟。接着打开设置，进入通用，再进入日期与时间，确认是否有时区，不能修改设置。然后打开计算器，确认看到更改模式。最后回到主屏幕，简短报告你核实的结果。",
               ["时钟", "秒表", "闹钟", "设置", "通用", "日期与时间", "计算器", "主屏幕"],
               ["启动", "分段", "时区", "更改模式"], ["时区", "更改模式"]),
}


def at_home(phone):
    view = phone.see(query="__exclude_labels__")
    return view.get("app") == "com.apple.springboard" and view.get("alert") is False


def run(phone, name):
    goal, pages, labels, claims = CASES[name]
    info = phone.act("progress")
    if not info.get("connected") or info.get("locked") or info.get("active") or not at_home(phone):
        raise RuntimeError("需连接空闲的手机并返回主屏幕，未启动任务")
    task = phone.act("live_start", goal=goal, filtered=True, max_steps=20,
                     if_generation=info["live"]["generation"])
    if not task.get("ok"):
        raise RuntimeError("启动失败，请检查手机推理配置和设备状态")
    until = time.monotonic() + 45
    while True:
        data = phone.act("live_status")
        if data.get("generation") != task["generation"]:
            raise RuntimeError("任务已被接管，停止测试")
        if not data["running"]:
            break
        if time.monotonic() > until:
            phone.halt()
            raise RuntimeError("测试超时，已请求停止")
        time.sleep(.15)
    visible = {label for e in data["events"] for label in e["visible"]}
    checks = dict(home=at_home(phone), pages=data["verified_pages"] == pages,
                  labels=set(labels) <= visible, answer=all(c in data["answer"] for c in claims),
                  finished=data["state"] == "done" and not data["remaining"])
    if name == "vision":
        checks["color"] = "橙" in data["observations"].get("计算器", "")
    if name == "menu":
        checks["dismissed"] = any(e["op"] == "dismiss" and e.get("ok") for e in data["events"])
    if name == "nested":
        taps = [e.get("target") for e in data["events"] if e["op"] == "tap" and e.get("ok")]
        checks["navigation"] = "通用" in taps and "日期与时间" in taps
        checks["no_extra_tap"] = "更改模式" not in taps
    report = {k:data[k] for k in ("state", "ms", "step", "calls", "frames", "images", "stale")}
    print(json.dumps(dict(case=name, **report, checks=checks), ensure_ascii=False), flush=True)
    return all(checks.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", choices=[*CASES, "all"], required=True)
    args = parser.parse_args()
    phone = IPhoneController(backend="wda")
    for name in (CASES if args.run == "all" else [args.run]):
        if not run(phone, name):
            raise SystemExit(1)
