"""Device-scoped execution and compact, verifiable turns for AI clients.

One owner may change the screen. Reads stay available during a task. An
interruption fences every following write, including nested skills in threads.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import os_bridge


def elapsed(start: float) -> float:
    return round((time.monotonic() - start) * 1000, 1)


class Locked(Exception):
    def __init__(self):
        super().__init__("iPhone 已锁屏，请在设备上解锁后重新观察")


class Interrupted(Exception):
    pass


@dataclass
class Operation:
    name: str
    start: float = field(default_factory=time.monotonic)
    cancelled: threading.Event = field(default_factory=threading.Event)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    index: int = 0
    total: int = 0
    phase: str = ""

    def stop(self):
        self.cancelled.set()
        self.wake.set()

    def check(self):
        if self.cancelled.is_set():
            raise Interrupted("任务已停止，已送达手机的动作无法撤回")

    def sleep_sync(self, seconds: float):
        self.cancelled.wait(seconds)
        self.check()

    async def sleep(self, seconds: float):
        self.check()
        try:
            await asyncio.wait_for(self.wake.wait(), max(0, seconds))
        except asyncio.TimeoutError:
            pass
        self.check()

    def status(self):
        return dict(task=self.name, index=self.index, total=self.total, phase=self.phase,
                    stopping=self.cancelled.is_set(), elapsed_ms=elapsed(self.start))


current: ContextVar[Operation | None] = ContextVar("iphone_operation", default=None)


def checkpoint():
    owner = current.get()
    if owner is not None:
        owner.check()


def compact_screen(raw: dict, limit: int = 50, query: str = "") -> dict:
    """Build a content-bound reference, never a global or last-seen row index."""
    app = raw.get("app") or {}
    size = raw.get("screen") or []
    rows = []
    seen = set()
    for item in raw.get("elements") or raw.get("items") or []:
        role = str(item.get("t") or "Text")
        if role in ("Window", "Application"):
            continue
        label = str(item.get("l") or item.get("text") or "").strip()
        value = str(item.get("v") or "").strip()
        if "secure" in role.lower():
            value = ""
        if not label and not value:
            continue
        x = round(float(item.get("x", 0) if "t" in item else item["cx"]))
        y = round(float(item.get("y", 0) if "t" in item else item["cy"]))
        if len(size) == 2 and not (0 <= x < size[0] and 0 <= y < size[1]):
            continue
        key = (x, y, label, value)
        if key in seen:
            continue
        seen.add(key)
        row = dict(role=role, text=label or value, x=x, y=y)
        if value and label and value != label:
            row["value"] = value
        if item.get("e") is False:
            row["disabled"] = True
        rows.append(row)
    alert = bool(raw.get("hasAlert"))
    # Include even filtered-out elements so a new overlay invalidates old taps.
    state = [app.get("bundleId"), size, alert, rows]
    view = hashlib.blake2s(json.dumps(state, ensure_ascii=False).encode(), digest_size=6).hexdigest()
    matches = []
    for i, row in enumerate(rows, 1):
        row["ref"] = f"{view}.{i}"
        if not query or match(row, query, False):
            matches.append(row)
    return dict(view=view, app=app.get("bundleId", ""), name=app.get("name", ""),
                screen=size, alert=alert, source=raw.get("via", "tree"),
                count=len(matches), more=max(0, len(matches)-limit), items=matches[:limit])


def match(row: dict, text: str, exact: bool = True) -> bool:
    needle = text.strip().casefold()
    return bool(needle) and any((s == needle if exact else needle in s)
                                for s in (row.get(k, "").strip().casefold() for k in ("text", "value")))


def satisfies(view: dict, expect: dict) -> bool:
    if expect.get("app") and expect["app"] not in (view["app"], view["name"]):
        return False
    if expect.get("text"):
        found = any(match(row, expect["text"], expect.get("exact", False)) for row in view["items"])
        if found == bool(expect.get("gone")):
            return False
    if expect.get("changed_from") and expect["changed_from"] == view["view"]:
        return False
    return True


def condition(value: Any) -> dict:
    if value is None:
        return {}
    if isinstance(value, str):
        value = {"text": value}
    if not isinstance(value, dict) or set(value) - {"text", "app", "gone", "exact", "changed_from"}:
        raise ValueError("expect 支持 text、app、exact、gone、changed_from")
    if not any(value.get(k) for k in ("text", "app", "changed_from")):
        raise ValueError("验证条件不能为空")
    for k in ("app", "text", "changed_from"):
        if k in value and (not isinstance(value[k], str) or not value[k].strip()):
            raise ValueError(f"{k} 需要非空字符串")
    for k in ("gone", "exact"):
        if k in value and (not isinstance(value[k], bool) or not value.get("text")):
            raise ValueError(f"{k} 需为布尔值，且必须提供 text")
    return value


class Turns:
    """One request in, compact observation and per-action outcome out."""

    def __init__(self, engine):
        self.engine = engine
        self.last_navigation = 0.0

    async def settle(self, run: Operation) -> bool:
        """Readiness of the accessibility tree can precede the end of a launch."""
        from PIL import Image, ImageChops, ImageStat

        start = self.last_navigation
        if not start or time.monotonic() - start >= .95:
            return False
        run.phase = "settle"
        previous = None
        while True:
            run.check()
            data, _ = await self.engine.fast_screen_bytes(quality=35, scale=0.12, allow_cache=False)
            with Image.open(io.BytesIO(data)) as image:
                sample = image.convert("L").resize((36, 72))
            age = time.monotonic() - start
            if previous is not None and age >= .35:
                delta = ImageStat.Stat(ImageChops.difference(previous, sample)).mean[0]
                if delta <= 2.0:
                    self.last_navigation = 0.0
                    return True
            if age >= 1.25:
                raise RuntimeError("应用切换后画面仍在变化，请重新观察")
            previous = sample
            await run.sleep(.025)

    async def read(self, backend: str) -> dict:
        checkpoint()
        if backend == "wda" and await self.engine.device_locked(max_age=0.12):
            raise Locked()
        raw = await self.engine.dispatch(dict(action="tree", backend=backend, json=True,
                                              max_lines=250), _record=False)
        if not raw.get("ok"):
            raise RuntimeError(raw.get("error") or "无法读取当前界面")
        raw.setdefault("screen", [self.engine.screen_w, self.engine.screen_h])
        if not raw.get("elements") and not raw.get("items") and backend == "wda":
            ocr = await self.engine.run_ocr(backend=backend, fresh=True)
            if not ocr.get("ok"):
                raise RuntimeError(ocr.get("error") or "界面树为空且 OCR 失败")
            raw.update(items=ocr.get("items"), via="ocr")
        return compact_screen(raw, 250)

    @staticmethod
    def public(view: dict, args: dict) -> dict:
        limit = min(250, max(1, int(args.get("limit", 45))))
        query = str(args.get("query") or "")
        rows = [row for row in view["items"] if not query or match(row, query, False)]
        return dict(view, count=len(rows), more=max(0, len(rows)-limit), items=rows[:limit])

    async def see(self, args: dict) -> dict:
        start = time.monotonic()
        backend = await self.engine.resolve_backend(args.get("backend"))
        try:
            view = self.public(await self.read(backend), args)
        except Locked as exc:
            return dict(ok=False, code="locked", error=str(exc))
        if args.get("since") == view["view"]:
            view.update(unchanged=True, items=[])
        return dict(ok=True, backend=backend, **view, ms=elapsed(start))

    FIELDS = {
        "tap": {"ref", "text", "exact", "gesture", "x", "y", "coord_space", "orient", "hold_ms", "hold_seconds", "count"},
        "swipe": {"x1", "x2", "y1", "y2", "coord_space", "orient", "duration_ms", "hold_ms", "hold_end_ms"},
        "scroll": {"direction", "amount", "duration_ms"},
        "type": {"text", "submit", "replace", "speed"},
        "open": {"app"}, "go": {"spec"}, "key": {"button"}, "shortcut": {"name", "text"},
        "sleep": {"ms"}, "wait": {"text", "exact", "gone", "app", "changed_from"},
    }

    def validate(self, steps: list, args: dict, *, check_screen=False):
        if not isinstance(steps, list) or not 1 <= len(steps) <= 24:
            raise ValueError("steps 需要 1 至 24 个动作")
        condition(args.get("expect"))
        int(args.get("limit", 45))
        if args.get("output", "controls") not in ("controls", "image"):
            raise ValueError("output 支持 controls 或 image")
        if not 0 <= float(args.get("timeout", 2.5)) <= 15:
            raise ValueError("验证超时应在 0 至 15 秒")
        for position, step in enumerate(steps):
            if not isinstance(step, dict) or step.get("op") not in self.FIELDS:
                raise ValueError("未知动作，支持 " + ", ".join(sorted(self.FIELDS)))
            op = step["op"]
            extra = set(step) - self.FIELDS[op] - {"op", "timeout", "expect", "wait_ms"}
            if extra:
                raise ValueError(f"{op} 含有不支持的参数 {sorted(extra)}")
            condition(step.get("expect"))
            for k in ("submit", "replace", "exact", "gone"):
                if k in step and not isinstance(step[k], bool):
                    raise ValueError(f"{k} 需要布尔值")
            if step.get("gesture", "tap") not in ("tap", "long", "double"):
                raise ValueError("不支持该手势")
            if step.get("coord_space", "portrait") not in ("portrait", "landscape"):
                raise ValueError("不支持该坐标系")
            if step.get("orient", 8) not in (6, 8):
                raise ValueError("横屏方向需要 6 或 8")
            for k, bounds in {"count": (1, 3), "hold_ms": (0, 5000), "hold_seconds": (0, 5),
                              "duration_ms": (0, 5000), "hold_end_ms": (0, 5000), "amount": (0, 1),
                              "timeout": (0, 15), "wait_ms": (0, 10000), "speed": (10, 300)}.items():
                if k in step and not bounds[0] <= float(step[k]) <= bounds[1]:
                    raise ValueError(f"无效的 {k}")
            for field in {"open": ["app"], "go": ["spec"], "key": ["button"],
                          "shortcut": ["name"], "type": ["text"], "scroll": ["direction"]}.get(op, []):
                if not isinstance(step.get(field), str) or not step[field].strip():
                    raise ValueError(f"{op} 缺少 {field}")
            if op == "open" and args.get("backend") != "mirror":
                self.engine.open_target(step["app"])
            if op == "go" and not os_bridge.resolve_go(step["spec"]).get("ok"):
                raise ValueError("无法解析跳转目标，未执行任何动作")
            if op == "key" and step["button"] == "lock" and (
                    position < len(steps) - 1 or step.get("expect") or args.get("expect")):
                raise ValueError("锁屏必须是最后一步，不能附带界面验证")
            if op == "key" and step["button"] not in {"home", "volumeUp", "volumeDown", "lock"}:
                raise ValueError("不支持该按键")
            if op == "scroll" and step["direction"] not in ("up", "down", "left", "right"):
                raise ValueError("不支持该滚动方向")
            if op == "wait":
                if "expect" in step or "wait_ms" in step:
                    raise ValueError("wait 请直接指定 text 或 app")
                condition({k: step[k] for k in ("text", "app", "gone", "exact", "changed_from") if k in step})
            if op == "tap":
                if sum(bool(step.get(k)) for k in ("ref", "text")) + int("x" in step or "y" in step) != 1:
                    raise ValueError("tap 需指定唯一的 ref、text 或 x/y")
                if "text" in step and (not isinstance(step["text"], str) or not step["text"].strip()):
                    raise ValueError("tap 需要非空控件文字")
                if "ref" in step and "." not in str(step["ref"]):
                    raise ValueError("ref 应来自最近一次观察")
            if op == "sleep" and not 0 <= float(step.get("ms", -1)) <= 10000:
                raise ValueError("sleep 时长应在 0 至 10000 毫秒")
            if check_screen and (op == "swipe" or (op == "tap" and ("x" in step or "y" in step))):
                w, h = self.engine.screen_w, self.engine.screen_h
                if step.get("coord_space") == "landscape":
                    w, h = h, w
                for suffix in (("1", "2") if op == "swipe" else ("",)):
                    if not (0 <= float(step.get("x"+suffix, -1)) < w and 0 <= float(step.get("y"+suffix, -1)) < h):
                        raise ValueError("坐标不在当前屏幕范围内")

    async def run(self, args: dict) -> dict:
        run = current.get()
        assert run is not None
        steps = args.get("steps")
        results = []
        view = None
        backend = None
        error = code = ""
        uncertain = False
        image = None

        async def verify(expect: dict, timeout: float) -> bool:
            nonlocal view
            until = time.monotonic() + max(0, min(timeout, 15))
            while True:
                run.check()
                view = await self.read(backend)
                if satisfies(view, expect):
                    return True
                left = until - time.monotonic()
                if left <= 0:
                    return False
                await run.sleep(min(.055, left))

        try:
            self.validate(steps, args)
            timeout = float(args.get("timeout", 2.5))
            run.total = len(steps)
            backend = await self.engine.resolve_backend(args.get("backend"))
            if backend == "wda":
                await self.engine.ensure_connected()
            self.validate(steps, dict(args, backend=backend), check_screen=True)
            gesture_ops = {"type", "tap", "swipe", "scroll"}
            if backend == "wda" and steps[0]["op"] in gesture_ops:
                await self.settle(run)
            if args.get("if_view") or args.get("if_app"):
                view = await self.read(backend)
                if (args.get("if_view") and view["view"] != args["if_view"]) or (
                    args.get("if_app") and args["if_app"] not in (view["app"], view["name"])
                ):
                    code = "stale_view"
                    raise ValueError("当前界面与操作前提不符，已取消操作")

            for i, step in enumerate(steps, 1):
                run.check()
                op = run.phase = step["op"]
                run.index = i
                start = time.monotonic()
                wait = float(step.get("timeout", timeout))
                expected = condition(step.get("expect"))
                if op == "sleep":
                    await run.sleep(float(step["ms"]) / 1000)
                    view = None
                elif op == "wait":
                    expected = {k: step[k] for k in ("text", "app", "gone", "exact", "changed_from") if k in step}
                else:
                    if i > 1 and backend == "wda" and op in gesture_ops and await self.settle(run):
                        fresh = await self.read(backend)
                        if view and fresh["app"] != view["app"]:
                            view, code = fresh, "stale_view"
                            raise RuntimeError("等待动画时前台应用发生变化")
                        view = fresh
                        run.phase = op
                    p = {k: v for k, v in step.items() if k not in ("op", "expect", "ref", "wait_ms")}
                    if view and view["alert"] and op in ("type", "tap", "swipe", "scroll") and not step.get("ref"):
                        code = "alert"
                        raise RuntimeError("当前有弹窗，请检查后用 ref 指定控件")
                    if op == "tap" and (step.get("ref") or step.get("text")):
                        # A fresh read prevents replaying old coordinates after manual navigation.
                        if view is None:
                            view = await self.read(backend)
                        if step.get("ref"):
                            if not str(step["ref"]).startswith(view["view"] + "."):
                                code = "stale_view"
                                raise ValueError("页面已变化，请使用当前界面的 ref")
                            hits = [row for row in view["items"] if row["ref"] == step["ref"]]
                        else:
                            hits = [row for row in view["items"] if match(row, step["text"], step.get("exact", True))]
                        if len(hits) != 1 or hits[0].get("disabled"):
                            code = "target_ambiguous" if len(hits) > 1 else "target_unavailable"
                            raise ValueError(f"可定位到 {len(hits)} 个目标，需唯一且可用的控件")
                        if view["alert"] and not step.get("ref"):
                            code = "alert"
                            raise RuntimeError("检测到弹窗，请先检查并使用 ref")
                        p = {k: v for k, v in p.items() if k in ("gesture", "hold_ms", "hold_seconds", "count")}
                        p.update(x=hits[0]["x"], y=hits[0]["y"])
                    run.check()
                    if backend == "wda" and await self.engine.device_locked(max_age=0.12):
                        raise Locked()
                    run.check()
                    view = None
                    sent = time.monotonic()
                    res = await self.engine.dispatch(dict(p, action=op, backend=backend))
                    if not res.get("ok"):
                        uncertain = bool(res.get("uncertain"))
                        code = "outcome_unknown" if uncertain else "action_failed"
                        raise RuntimeError(res.get("error") or f"{op} 执行失败")
                    results.append(dict(op=op, action_ms=elapsed(sent), ms=elapsed(start)))
                    run.check()
                    if op == "key" and step.get("button") == "lock" and backend == "wda":
                        if not await self.engine.device_locked():
                            raise RuntimeError("未确认手机已锁屏")
                        results[-1]["verified"] = True
                        return dict(ok=True, results=results, locked=True, ms=elapsed(run.start))
                    if backend == "wda":
                        if op == "open" and not expected.get("app"):
                            expected = dict(expected, app=self.engine.open_target(step["app"]))
                        elif op == "key" and step["button"] == "home":
                            expected = dict(expected, app="com.apple.springboard")
                    if step.get("wait_ms"):
                        await run.sleep(min(10, float(step["wait_ms"])/1000))
                if op in ("wait", "sleep"):
                    results.append(dict(op=op, ms=elapsed(start)))
                if expected:
                    run.phase = "verify"
                    if not await verify(expected, wait):
                        code = "expect_timeout"
                        raise RuntimeError(f"第 {i} 步未满足界面条件，后续动作已取消")
                    results[-1].update(verified=True, ms=elapsed(start))
            run.phase = "verify"
            if args.get("expect") and not (view and satisfies(view, condition(args["expect"]))):
                if not await verify(condition(args["expect"]), timeout):
                    code = "expect_timeout"
                    raise RuntimeError("结束时未满足指定的界面条件")
            if args.get("output") == "image":
                run.check()
                if backend == "wda" and await self.engine.device_locked(max_age=0.12):
                    raise Locked()
                jpeg, _ = await self.engine.capture_screen_bytes(backend=backend, allow_cache=False, quality=65)
                image = base64.b64encode(jpeg).decode("ascii")
            elif view is None:
                view = await self.read(backend)
            run.check()
        except Locked as exc:
            view = None
            code, error = "locked", str(exc)
        except Interrupted as exc:
            code, error = "stopped", str(exc)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            code = code or ("invalid_plan" if isinstance(exc, (KeyError, TypeError, ValueError)) else "read_failed")
            if view is None and backend and not run.cancelled.is_set() and code == "action_failed":
                try:
                    view = await self.read(backend)
                except Exception:
                    pass
        out = dict(ok=not error, results=results, backend=backend, ms=elapsed(run.start))
        if error:
            if code == "expect_timeout" and results and not results[-1].get("verified"):
                results[-1]["verified"] = False
            out.update(error=error, code=code, failed_step=run.index, uncertain=uncertain)
        if image and not error:
            out.update(image=image, screen=[self.engine.screen_w, self.engine.screen_h])
        elif view is not None:
            out["observation"] = self.public(view, args)
        return out
