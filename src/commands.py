"""Small local language for live commands. Never forwards a failed parse to an LLM."""
from __future__ import annotations

import re

import os_bridge

STOP = frozenset(("停", "停止", "停下", "急停", "中止", "取消任务", "stop", "halt"))
SEE = frozenset(("看一下", "看看屏幕", "当前界面", "当前应用", "查看屏幕", "see"))
SCROLL = {"向下滚动": "down", "向上滚动": "up", "向下翻": "down", "向上翻": "up",
          "往下翻": "down", "往上翻": "up", "下翻": "down", "上翻": "up"}


def parse_command(text, engine):
    """Resolve all clauses before allowing the first device action."""
    text = text.strip().rstrip("。！!?？")
    if text.lower() in STOP:
        return {"action": "halt"}
    if text.lower() in SEE:
        return {"action": "see"}
    if not text:
        raise ValueError("请输入指令")
    steps = []
    parts = re.split(r"\s*(?:[，,]?\s*然后|[，,]再|[；;]|\s+then\s+)\s*", text, flags=re.I)
    for part in parts:
        part = part.strip().rstrip("。")
        if part in SCROLL:
            steps.append({"op": "scroll", "direction": SCROLL[part]})
            continue
        m = re.fullmatch(r"(点击|轻点|点按|等待出现|等待消失|等到|等待|输入)\s*(.+)", part)
        if m:
            name, label = m.groups()
            label = label.strip().strip("“”「」\"")
            if not label:
                raise ValueError("缺少控件文字")
            if name == "输入":
                steps.append({"op": "type", "text": label})
            elif name.startswith("等"):
                steps.append({"op": "wait", "text": label, "gone": name == "等待消失"})
            else:
                steps.append({"op": "tap", "text": label, "exact": True})
            continue
        resolved = os_bridge.resolve_natural_intent(part, app_map=engine.app_map)
        kind = resolved.get("kind")
        if not resolved.get("ok"):
            raise ValueError(f"未识别第 {len(steps)+1} 条指令，没有执行任何动作")
        if kind == "open":
            app = resolved["app"]
            engine.open_target(app)
            steps.append({"op": "open", "app": app})
        elif kind == "key":
            key = resolved["button"]
            steps.append({"op": "key", "button": {"volume_up":"volumeUp", "volume_down":"volumeDown"}.get(key, key)})
        elif kind == "deeplink":
            steps.append({"op": "go", "spec": resolved["url"]})
        elif kind == "device_info" and len(parts) == 1:
            return {"action": "device_info"}
        else:
            raise ValueError("该指令请使用专用工具，未执行任何动作")
    return {"action": "step", "steps": steps}


async def command(engine, args):
    try:
        plan = parse_command(str(args.get("text") or ""), engine)
        if args.get("dry_run"):
            if plan["action"] == "step":
                engine.turns.validate(plan["steps"], {})
            return {"ok": True, "plan": plan, "dry_run": True}
        result = await engine.dispatch(dict(plan, backend=args.get("backend") or "wda",
                                           limit=args.get("limit", 45), query=args.get("query") or ""))
        if plan["action"] == "device_info" and result.get("ok"):
            battery = result.get("battery") or {}
            return {"ok": True, "battery": {k: battery.get(k) for k in ("level", "is_charging")}}
        return result
    except (ValueError, RuntimeError) as exc:
        return {"ok": False, "error": str(exc)}
