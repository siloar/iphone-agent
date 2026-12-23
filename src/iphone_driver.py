#!/usr/bin/env python3
"""Headless iPhone controller, CLI and stdio MCP launcher."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
DAEMON_SCRIPT = Path(__file__).resolve().parent / "console.py"
BUILD_WDA_SCRIPT = Path(__file__).resolve().parent / "build_fast_wda.py"
VISION_BIN = PROJECT_ROOT / "bin" / "iphone-vision"
DAEMON_LOG = PROJECT_ROOT / ".scratch" / "fast_daemon.log"
DEFAULT_SOCK = os.environ.get("IPHONE_AGENT_SOCK", "/tmp/iphone-agent.sock")
DEFAULT_TCP = os.environ.get("IPHONE_AGENT_URL", "")  # e.g. http://127.0.0.1:8795
UVX_BIN = "/opt/homebrew/bin/uvx"


def _ensure_src_path() -> None:
    src_dir = str(Path(__file__).resolve().parent)
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)


def _load_os_bridge() -> Any:
    _ensure_src_path()
    import os_bridge
    return os_bridge


def _load_skills() -> Any:
    _ensure_src_path()
    import skills
    return skills


def _run_vision(*args: str, timeout: float = 30.0) -> dict[str, Any]:
    if not VISION_BIN.exists():
        return {"ok": False, "error": f"未找到原生视觉工具: {VISION_BIN}"}
    try:
        cp = subprocess.run(
            [str(VISION_BIN), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"iphone-vision {' '.join(args[:2])} 超时 ({timeout}s)"}
    except OSError as exc:
        return {"ok": False, "error": f"启动 iphone-vision 失败: {exc}"}
    raw = (cp.stdout.strip() if cp.returncode == 0 and cp.stdout.strip() else (cp.stderr.strip() or cp.stdout.strip()))
    if raw:
        try:
            data = json.loads(raw.splitlines()[-1])
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return {"ok": cp.returncode == 0, "output": raw} if cp.returncode == 0 else {"ok": False, "error": raw or f"exit {cp.returncode}"}


def _parse_kv_pairs(items: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"参数格式应为 key=value，收到: {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = v
    return out


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path: str, timeout: float = 30.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        try:
            s.connect(self._sock_path)
        except OSError:
            s.close()
            raise
        self.sock = s


def _cli_env() -> dict[str, str]:
    env = os.environ.copy()
    extra = f"/opt/homebrew/bin:{Path.home()}/.local/bin"
    env["PATH"] = f"{extra}:{env.get('PATH', '')}"
    env.setdefault("IPHONE_MCP_LANG", "zh")
    env.setdefault("IPHONE_MCP_KEEP_AWAKE", "0")
    return env


def _open_conn(sock_path: str, tcp_url: str, timeout: float) -> http.client.HTTPConnection:
    if tcp_url:
        u = urllib.parse.urlparse(tcp_url)
        return http.client.HTTPConnection(u.hostname or "127.0.0.1", u.port or 8795, timeout=timeout)
    return _UnixHTTPConnection(sock_path, timeout=timeout)


def _daemon_alive(sock_path: str = DEFAULT_SOCK, tcp_url: str = DEFAULT_TCP) -> bool:
    try:
        c = _open_conn(sock_path, tcp_url, timeout=1.0)
        c.request("GET", "/api/health")
        resp = c.getresponse()
        resp.read()
        c.close()
        return resp.status == 200
    except OSError:
        return False


def ensure_daemon(sock_path: str = DEFAULT_SOCK, tcp_url: str = DEFAULT_TCP, wait_sec: float = 20.0) -> None:
    if _daemon_alive(sock_path, tcp_url):
        return
    if tcp_url:
        raise RuntimeError(f"远程/TCP 引擎 {tcp_url} 未运行，请先启动 `./src/console.py`")
    DAEMON_LOG.parent.mkdir(parents=True, exist_ok=True)
    with DAEMON_LOG.open("a", encoding="utf-8") as logf:
        subprocess.Popen(
            [str(DAEMON_SCRIPT), "--sock", sock_path],
            stdout=logf,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=_cli_env(),
            start_new_session=True,
        )
    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        if _daemon_alive(sock_path, tcp_url):
            return
        time.sleep(0.1)
    raise RuntimeError(f"常驻引擎启动超时，请查看日志: {DAEMON_LOG}")


class IPhoneController:
    """零第三方依赖的极速真机控制器 SDK（可直接从任意 Python 脚本或 AI Agent import 调用）。"""

    def __init__(
        self,
        sock_path: str = DEFAULT_SOCK,
        tcp_url: str = DEFAULT_TCP,
        timeout: float = 45.0,
        backend: str = "auto",
    ) -> None:
        self.sock_path = sock_path
        self.tcp_url = tcp_url
        self.timeout = timeout
        self.backend = backend
        OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)

    def _raw(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        auto_start_daemon: bool = True,
    ) -> tuple[int, dict[str, str], bytes]:
        c = _open_conn(self.sock_path, self.tcp_url, timeout=timeout or self.timeout)
        try:
            # Only a connection failure before any bytes were sent is retryable.
            try:
                c.connect()
            except (FileNotFoundError, ConnectionRefusedError):
                if not auto_start_daemon or self.tcp_url:
                    raise
                ensure_daemon(self.sock_path, self.tcp_url)
                c.connect()
            c.request(method, path, body=body, headers=headers or {})
            resp = c.getresponse()
            data = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, data
        finally:
            c.close()

    def act(self, action: str, http_timeout: float | None = None, **params: Any) -> dict[str, Any]:
        if "backend" not in params and self.backend and self.backend != "auto":
            params["backend"] = self.backend
        payload = json.dumps({"action": action, **params}, ensure_ascii=False).encode("utf-8")
        status, _, data = self._raw(
            "POST",
            "/api/act",
            body=payload,
            headers={"Content-Type": "application/json"},
            timeout=http_timeout,
        )
        res = json.loads(data.decode("utf-8") or "{}")
        if status >= 400 and "ok" not in res:
            res["ok"] = False
        return res

    def start(self) -> dict[str, Any]:
        try:
            return self.act("start", http_timeout=150.0)
        except (socket.timeout, TimeoutError, OSError) as exc:
            return {
                "ok": False,
                "error": f"启动 Fast WDA 超时或连接中断: {exc}",
            }

    def stop(self, stop_daemon: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": False, "error": "目标引擎未运行，未更改设备状态"}
        if _daemon_alive(self.sock_path, self.tcp_url):
            try:
                path = "/api/shutdown" if stop_daemon else "/api/act"
                body = b"" if stop_daemon else b'{"action":"stop"}'
                _, _, data = self._raw(
                    "POST",
                    path,
                    body=body,
                    headers={"Content-Type": "application/json"},
                    timeout=10.0,
                    auto_start_daemon=False,
                )
                out = json.loads(data.decode("utf-8") or "{}")
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            if stop_daemon:
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline and _daemon_alive(self.sock_path, self.tcp_url):
                    time.sleep(0.05)
        return out

    def see(self, query: str = "", limit: int = 45, since: str = "") -> dict[str, Any]:
        return self.act("see", query=query, limit=limit, since=since)

    def step(self, steps: list[dict[str, Any]], *, expect=None, if_app="", if_view="",
             timeout=2.5, limit=45, query="", output="controls") -> dict[str, Any]:
        return self.act("step", steps=steps, expect=expect, if_app=if_app, if_view=if_view,
                        timeout=timeout, limit=limit, query=query, output=output, http_timeout=150)

    def halt(self) -> dict[str, Any]:
        return self.act("halt", http_timeout=5)

    def ping(self) -> dict[str, Any]:
        return self.act("ping")

    def status(self) -> dict[str, Any]:
        return self.act("status")

    def devices(self) -> str:
        r = self.act("devices")
        return str(r.get("result") or r.get("error") or r)

    def apps(self, query: str | None = None, refresh: bool = False) -> dict[str, Any]:
        return self.act("apps", query=query, refresh=refresh)

    def open_app(self, app: str) -> dict[str, Any]:
        return self.act("open", app=app)

    def close_app(self, app: str) -> dict[str, Any]:
        return self.act("close", app=app)

    def open_url(self, target_url: str) -> dict[str, Any]:
        return self.act("url", url=target_url)

    def shortcut(self, name: str, text: str | None = None) -> dict[str, Any]:
        return self.act("shortcut", name=name, text=text)

    def ui_tree(self, max_lines: int = 250, as_json: bool = False) -> dict[str, Any]:
        return self.act("tree", max_lines=max_lines, json=as_json)

    def screenshot(
        self,
        save_path: str | Path | None = None,
        quality: int = 55,
        scale: float | None = None,
        fresh: bool = False,
        backend: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        qs = f"?quality={quality}&fresh={1 if fresh else 0}"
        if scale is not None:
            qs += f"&scale={scale}"
        be = backend or self.backend
        if be and be != "auto":
            qs += f"&backend={urllib.parse.quote(be)}"
        status, hdrs, data = self._raw("GET", f"/api/screen.jpg{qs}")
        if status != 200 or not hdrs.get("content-type", "").startswith("image/jpeg"):
            raise RuntimeError(data.decode("utf-8", errors="replace"))
        out_path = Path(save_path) if save_path else (OUTPUTS_DIR / "latest_screen.jpg")
        if not out_path.is_absolute():
            out_path = PROJECT_ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        return {
            "ok": True,
            "path": str(out_path),
            "bytes": len(data),
            "screen": [hdrs.get("x-screen-width", "?"), hdrs.get("x-screen-height", "?")],
            "capture_ms": hdrs.get("x-capture-ms", "?"),
            "source": hdrs.get("x-source", "?"),
            "total_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    def observe(
        self,
        max_lines: int = 250,
        screen_path: str | Path | None = None,
        as_json: bool = False,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        res = self.ui_tree(max_lines=max_lines, as_json=as_json)
        if screen_path is not None:
            res["screenshot"] = self.screenshot(save_path=screen_path or None)
        res["cli_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return res

    def tap(self, x: float, y: float, gesture: str = "tap", hold_seconds: float = 0.8) -> dict[str, Any]:
        return self.act("tap", x=x, y=y, gesture=gesture, hold_seconds=hold_seconds)

    def tap_text(
        self,
        text: str,
        index: int = 0,
        exact: bool = False,
        gesture: str = "tap",
        hold_seconds: float = 0.8,
    ) -> dict[str, Any]:
        return self.act("tap_text", text=text, index=index, exact=exact, gesture=gesture, hold_seconds=hold_seconds)

    def scroll(self, direction: str = "down", amount: float = 0.5, duration_ms: int = 220) -> dict[str, Any]:
        return self.act("scroll", direction=direction, amount=amount, duration_ms=duration_ms)

    def swipe(
        self,
        x1: float | None = None,
        y1: float | None = None,
        x2: float | None = None,
        y2: float | None = None,
        duration_ms: int = 200,
        hold_ms: int = 0,
        hold_end_ms: int = 0,
        system: str | None = None,
    ) -> dict[str, Any]:
        if system:
            return self.act("swipe", system=system)
        return self.act(
            "swipe",
            x1=x1,
            y1=y1,
            x2=x2,
            y2=y2,
            duration_ms=duration_ms,
            hold_ms=hold_ms,
            hold_end_ms=hold_end_ms,
        )

    def type_text(self, text: str, submit: bool = False, replace: bool = False, speed: int = 120) -> dict[str, Any]:
        return self.act("type", text=text, submit=submit, replace=replace, speed=speed)

    def press_key(self, button: str = "home") -> dict[str, Any]:
        return self.act("key", button=button)

    def set_lock(self, action: str = "unlock") -> dict[str, Any]:
        return self.act(action)

    def alert(self, action: str = "read", button: str | None = None) -> dict[str, Any]:
        return self.act("alert", alert_action=action, button=button)

    def set_clipboard(self, text: str) -> dict[str, Any]:
        return self.act("clipboard", text=text)

    def wait_for(self, text: str, timeout: float = 10.0, gone: bool = False, exact: bool = False) -> dict[str, Any]:
        return self.act("wait", http_timeout=timeout + 5.0, text=text, timeout=timeout, gone=gone, exact=exact)

    def batch(self, steps: list[dict[str, Any]], stop_on_error: bool = True, finish: str = "none") -> dict[str, Any]:
        return self.act("batch", http_timeout=120.0, steps=steps, stop_on_error=stop_on_error, finish=finish)

    def set_keep_awake(self, enabled: bool | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if enabled is not None:
            params["enabled"] = bool(enabled)
        return self.act("keep_awake", **params)

    def run_dsl(self, dsl: str, finish: str = "", stop_on_error: bool = True) -> dict[str, Any]:
        return self.act("run_dsl", http_timeout=120.0, dsl=dsl, finish=finish, stop_on_error=stop_on_error)

    # ---------- L0 无头 OS 桥接 ----------
    def do(self, text: str, dry_run: bool = False) -> dict[str, Any]:
        if dry_run:
            osb = _load_os_bridge()
            sk_mod = _load_skills()
            skill_names = [s["name"] for s in sk_mod.list_skills()]
            if hasattr(osb, "resolve_natural_intent"):
                res = osb.resolve_natural_intent(text, skill_names=skill_names)
            else:
                res = osb.resolve_go(text)
            return {**res, "dry_run": True}
        return self.act("do", http_timeout=120.0, text=text, dry_run=dry_run)

    def go(self, spec: str, dry_run: bool = False) -> dict[str, Any]:
        if dry_run:
            return {**_load_os_bridge().resolve_go(spec), "dry_run": True}
        return self.act("go", spec=spec, dry_run=dry_run)

    def deeplink(self, target: str, query: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        if dry_run:
            return {**_load_os_bridge().resolve_deeplink(target, query=query), "dry_run": True}
        return self.act("deeplink", target=target, query=query, dry_run=dry_run)

    def deeplinks(self, category: str | None = None) -> dict[str, Any]:
        items = _load_os_bridge().list_deeplinks(category)
        return {"ok": True, "count": len(items), "deeplinks": items}

    def device_info(self, serial: str | None = None) -> dict[str, Any]:
        return self.act("device_info", serial=serial)

    def list_files(
        self,
        path: str = "/DCIM",
        recursive: bool = False,
        max_entries: int = 200,
        serial: str | None = None,
    ) -> dict[str, Any]:
        return self.act("files", path=path, recursive=recursive, max_entries=max_entries, serial=serial)

    def pull_file(self, remote_path: str, local_path: str, serial: str | None = None) -> dict[str, Any]:
        return self.act("pull", http_timeout=120.0, remote_path=remote_path, local_path=local_path, serial=serial)

    # ---------- 原生视觉 OCR / iPhone Mirroring / USB ----------
    def ocr(
        self,
        path: str | None = None,
        fast: bool = False,
        backend: str | None = None,
        fresh: bool = True,
        out: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"fast": fast, "fresh": fresh}
        if path is not None:
            params["path"] = path
        if backend is not None:
            params["backend"] = backend
        if out is not None:
            params["out"] = out
        return self.act("ocr", **params)

    def ocr_tap(
        self,
        text: str,
        index: int = 0,
        exact: bool = False,
        fast: bool = False,
        backend: str | None = None,
        gesture: str = "tap",
        hold_seconds: float = 0.8,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "text": text,
            "index": index,
            "exact": exact,
            "fast": fast,
            "gesture": gesture,
            "hold_seconds": hold_seconds,
        }
        if backend is not None:
            params["backend"] = backend
        return self.act("ocr_tap", **params)

    def ocr_wait(
        self,
        text: str,
        timeout: float = 10.0,
        gone: bool = False,
        exact: bool = False,
        fast: bool = False,
        backend: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "text": text,
            "timeout": timeout,
            "gone": gone,
            "exact": exact,
            "fast": fast,
        }
        if backend is not None:
            params["backend"] = backend
        return self.act("ocr_wait", http_timeout=timeout + 10.0, **params)

    def mirror(self, subaction: str = "status", **params: Any) -> dict[str, Any]:
        return self.act("mirror", subaction=subaction, **params)

    def usb_devices(self) -> dict[str, Any]:
        return _run_vision("usb-devices")

    def usb_capture(
        self,
        out: str | None = None,
        ocr: bool = False,
        fast: bool = False,
        device: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        args: list[str] = ["usb-capture"]
        if out:
            op = Path(out)
            if not op.is_absolute():
                op = PROJECT_ROOT / op
            op.parent.mkdir(parents=True, exist_ok=True)
            args += ["--out", str(op)]
        if ocr:
            args.append("--ocr")
            args.append("--fast" if fast else "--accurate")
        if device:
            args += ["--device", device]
        if timeout is not None:
            args += ["--timeout", str(timeout)]
        return _run_vision(*args, timeout=max(30.0, (timeout or 3.0) + 10.0))

    # ---------- L1 技能库与轨迹录制 ----------
    def skill_list(self) -> dict[str, Any]:
        items = _load_skills().list_skills()
        return {"ok": True, "count": len(items), "skills": items}

    def skill_show(self, name: str) -> dict[str, Any]:
        sk_mod = _load_skills()
        sk = sk_mod.load_skill(name, validate=False)
        errs = sk_mod.validate_skill(sk)
        return {"ok": len(errs) == 0, "skill": sk, "errors": errs}

    def skill_validate(self, name: str | None = None) -> dict[str, Any]:
        sk_mod = _load_skills()
        if name:
            sk = sk_mod.load_skill(name, validate=False)
            errs = sk_mod.validate_skill(sk)
            return {"ok": len(errs) == 0, "name": name, "errors": errs}
        results = []
        all_ok = True
        for meta in sk_mod.list_skills():
            nm = meta["name"]
            try:
                sk = sk_mod.load_skill(nm, validate=False)
                errs = sk_mod.validate_skill(sk)
            except Exception as exc:
                errs = [str(exc)]
            ok = len(errs) == 0
            if not ok:
                all_ok = False
            results.append({"name": nm, "ok": ok, "errors": errs})
        return {"ok": all_ok, "count": len(results), "results": results}

    def skill_delete(self, name: str) -> dict[str, Any]:
        deleted = _load_skills().delete_skill(name)
        return {"ok": deleted, "name": name, "error": None if deleted else f"未找到技能: {name}"}

    def skill_run(
        self,
        name: str,
        params: dict[str, Any] | None = None,
        start_step: int = 0,
        backend: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name, "params": params or {}, "start_step": start_step}
        if backend is not None:
            payload["backend"] = backend
        return self.act("skill_run", http_timeout=180.0, **payload)

    def record_start(self, session: str | None = None) -> dict[str, Any]:
        return self.act("record_start", session=session)

    def record_stop(self) -> dict[str, Any]:
        return self.act("record_stop")

    def record_status(self) -> dict[str, Any]:
        return self.act("record_status")

    def record_compile(
        self,
        name: str,
        description: str = "",
        params: dict[str, str] | None = None,
        trace_path: str | None = None,
        end_expect: str | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        return self.act(
            "record_compile",
            name=name,
            description=description,
            params=params,
            trace_path=trace_path,
            end_expect=end_expect,
            save=save,
        )

    # ---------- 本地/LAN SGLang 自主 Agent ----------
    def agent_status(self) -> dict[str, Any]:
        _, _, data = self._raw("GET", "/api/agent/status", timeout=10.0)
        return json.loads(data.decode("utf-8") or "{}")

    def agent_config(self, **params: Any) -> dict[str, Any]:
        body = json.dumps(params, ensure_ascii=False).encode("utf-8")
        _, _, data = self._raw(
            "POST",
            "/api/agent/config",
            body=body,
            headers={"Content-Type": "application/json"},
            timeout=15.0,
        )
        return json.loads(data.decode("utf-8") or "{}")

    def agent_start(
        self,
        goal: str,
        *,
        mode: str = "general",
        max_steps: int | None = None,
        thinking: bool | None = None,
        vision: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        session_id: str | None = None,
        continue_session: bool | None = None,
        new_session: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"goal": goal, "mode": mode, "backend": self.backend}
        if max_steps is not None:
            payload["max_steps"] = max_steps
        if thinking is not None:
            payload["thinking"] = thinking
        if vision is not None:
            payload["vision"] = vision
        if base_url is not None:
            payload["base_url"] = base_url
        if model is not None:
            payload["model"] = model
        if session_id is not None:
            payload["session_id"] = session_id
        if continue_session is not None:
            payload["continue_session"] = continue_session
        if new_session:
            payload["new_session"] = True
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        _, _, data = self._raw(
            "POST",
            "/api/agent/start",
            body=body,
            headers={"Content-Type": "application/json"},
            timeout=15.0,
        )
        return json.loads(data.decode("utf-8") or "{}")

    def agent_stop(self) -> dict[str, Any]:
        _, _, data = self._raw(
            "POST",
            "/api/agent/stop",
            body=b"{}",
            headers={"Content-Type": "application/json"},
            timeout=10.0,
        )
        return json.loads(data.decode("utf-8") or "{}")

    def agent_sessions(self) -> dict[str, Any]:
        _, _, data = self._raw("GET", "/api/agent/sessions", timeout=10.0)
        return json.loads(data.decode("utf-8") or "{}")

    def agent_new_session(self) -> dict[str, Any]:
        _, _, data = self._raw(
            "POST",
            "/api/agent/sessions/new",
            body=b"{}",
            headers={"Content-Type": "application/json"},
            timeout=10.0,
        )
        return json.loads(data.decode("utf-8") or "{}")

    def agent_load_session(self, session_id: str) -> dict[str, Any]:
        body = json.dumps({"session_id": session_id}, ensure_ascii=False).encode("utf-8")
        _, _, data = self._raw(
            "POST",
            "/api/agent/sessions/load",
            body=body,
            headers={"Content-Type": "application/json"},
            timeout=10.0,
        )
        return json.loads(data.decode("utf-8") or "{}")

    def agent_delete_session(self, session_id: str) -> dict[str, Any]:
        body = json.dumps({"session_id": session_id}, ensure_ascii=False).encode("utf-8")
        _, _, data = self._raw(
            "POST",
            "/api/agent/sessions/delete",
            body=body,
            headers={"Content-Type": "application/json"},
            timeout=10.0,
        )
        return json.loads(data.decode("utf-8") or "{}")

    def agent_compact(self) -> dict[str, Any]:
        _, _, data = self._raw(
            "POST",
            "/api/agent/compact",
            body=b"{}",
            headers={"Content-Type": "application/json"},
            timeout=45.0,
        )
        return json.loads(data.decode("utf-8") or "{}")


def run_lifecycle_cmd(*subargs: str) -> int:
    return subprocess.run([UVX_BIN, "iphone-mcp", *subargs], env=_cli_env()).returncode


def _print_result(obj: Any, raw_json: bool = False) -> None:
    if raw_json or not isinstance(obj, dict):
        print(json.dumps(obj, ensure_ascii=False, indent=2) if isinstance(obj, (dict, list)) else str(obj))
        return
    if "tree" in obj and isinstance(obj["tree"], str):
        app = obj.get("app") or {}
        alert_tag = " [ALERT]" if obj.get("hasAlert") else ""
        tot = f" / total {obj['total_ms']}ms" if "total_ms" in obj else ""
        print(
            f"# {app.get('name', '?')} ({app.get('bundleId', '?')}){alert_tag} | "
            f"{obj.get('count', 0)} elements | device {obj.get('ms', '?')}ms{tot}"
        )
        if obj["tree"]:
            print(obj["tree"])
        if "screenshot" in obj:
            sc = obj["screenshot"]
            print(f"# screenshot: {sc['path']} ({sc['bytes']}B, {sc['total_ms']}ms via {sc['source']})")
        return
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def compact_result(result: dict[str, Any]) -> str:
    """Small, line-oriented tool result. Labels remain untrusted JSON strings."""
    screen = result.get("observation") or result
    head = {k: v for k, v in result.items() if k not in ("items", "observation")}
    if screen is not result:
        head["observation"] = {k: v for k, v in screen.items() if k != "items"}
    lines = [json.dumps(head, ensure_ascii=False, separators=(",", ":"))]
    for row in screen.get("items") or []:
        text = json.dumps(row["text"], ensure_ascii=False)
        if row.get("value"):
            text += " = " + json.dumps(row["value"], ensure_ascii=False)
        disabled = " disabled" if row.get("disabled") else ""
        lines.append(f"{row['ref']} {row['role']} {text}{disabled} @{row['x']},{row['y']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="iphone-agent 极速真机掌控 CLI")
    p.add_argument("--json", action="store_true", help="强制以 JSON 输出")
    p.add_argument(
        "--backend",
        choices=["auto", "wda", "mirror"],
        default="auto",
        help="选择执行后端（auto 自动优先已连 WDA，其次免 WDA 的 iPhone Mirroring）",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    see = sub.add_parser("see", help="查看当前应用和带 ref 的控件，默认只读")
    see.add_argument("--since", default="", help="界面未变时不重复返回控件")
    step = sub.add_parser("step", help="执行 JSON 动作并返回验证结果和新界面")
    step.add_argument("steps", help="JSON 数组、单个对象或 - 从标准输入读取")
    step.add_argument("--if-view", default="")
    step.add_argument("--if-app", default="")
    step.add_argument("--expect", help="操作后验证文字")
    step.add_argument("--expect-app", help="操作后验证前台应用")
    step.add_argument("--timeout", type=float, default=2.5)
    for cmd in (step, see):
        cmd.add_argument("-q", "--query", default="", help="只返回匹配文字的控件")
        cmd.add_argument("--limit", type=int, default=45)
    sub.add_parser("halt", help="停止后续操作并保留 WDA 连接")
    ask = sub.add_parser("ask", help="执行一句或多句指令，返回操作后的界面")
    ask.add_argument("text", nargs="+")
    ask.add_argument("--dry-run", action="store_true")
    ask.add_argument("--limit", type=int, default=45)
    steer = sub.add_parser("steer", help="中断本地自主任务并在同一会话中更改目标")
    steer.add_argument("text", nargs="+")
    sub.add_parser("mcp", help="通过标准输入输出提供手机操作工具")
    sub.add_parser("mcp-config", help="输出当前项目的 MCP 配置，不修改客户端")
    sub.add_parser("live", help="启动 macOS 指令浮窗")
    live_run = sub.add_parser("watch", help="启动持续视觉任务。运行中再次调用可改口")
    live_run.add_argument("text", nargs="+")
    live_run.add_argument("--full-screen", action="store_true", help="将完整应用画面和控件发送给已配置的推理服务")
    live_run.add_argument("--steps", type=int, default=24)
    sub.add_parser("watch-status", help="最近一次持续视觉任务的进度和耗时")
    sub.add_parser("progress", help="查询当前任务进度，无屏幕内容")
    sub.add_parser("doctor", help="检查 Xcode、签名证书与真机连接状态")
    p_setup = sub.add_parser("setup", help="首次编译并安装 WebDriverAgent 到真机")
    p_setup.add_argument("--team")
    p_setup.add_argument("--udid")

    p_bw = sub.add_parser("build-wda", help="应用并重编译定制 Fast WDA (/fast/* 极速内核)")
    p_bw.add_argument("--udid")
    p_bw.add_argument("--revert", action="store_true")

    sub.add_parser("start", help="启动常驻引擎与 Fast WDA（支持拔线走 Wi-Fi）")
    p_stop = sub.add_parser("stop", help="立即停止真机 WDA 并消除屏幕遮罩")
    p_stop.add_argument("--daemon", action="store_true", help="同时退出本地常驻引擎")

    sub.add_parser("selftest", help="执行标准无害动作自检")
    sub.add_parser("status", help="查看当前连接通道、分辨率与缓存状态")
    sub.add_parser("ping", help="探测 Fast WDA 延迟与屏幕点尺寸")
    sub.add_parser("devices", help="列出可见的 iPhone 设备")
    sub.add_parser("bench", help="运行真机实测延迟基准（ping/tap/screen/tree）")

    p_obs = sub.add_parser("observe", help="单次感知：前台 App + 弹窗标记 + 扁平 UI 控件树（可选附带极速截图）")
    p_obs.add_argument("-n", "--max-lines", type=int, default=250)
    p_obs.add_argument("-s", "--screen", nargs="?", const="outputs/latest_screen.jpg", default=None, help="同时保存截图")

    p_apps = sub.add_parser("apps", help="查询真机已安装 App（毫秒级内存缓存）")
    p_apps.add_argument("query", nargs="?", default=None)
    p_apps.add_argument("--refresh", action="store_true", help="重新从真机刷新列表")

    p_open = sub.add_parser("open", help="秒开应用（支持中文名如 微信/设置/wifi 或 Bundle ID）")
    p_open.add_argument("app")

    p_close = sub.add_parser("close", help="强制关闭指定 App")
    p_close.add_argument("app")

    p_url = sub.add_parser("url", help="打开网页链接或 App Deep Link")
    p_url.add_argument("target")

    p_sh = sub.add_parser("shortcut", help="直接运行 iPhone 上的『快捷指令』")
    p_sh.add_argument("name", help="快捷指令名称")
    p_sh.add_argument("text", nargs="?", default=None, help="可选传入文本参数")

    p_tree = sub.add_parser("tree", help="极速读取当前屏幕扁平 UI 控件树")
    p_tree.add_argument("-n", "--max-lines", type=int, default=250)

    p_scr = sub.add_parser("screen", help="极速截取 iOS 点坐标 JPEG 图像")
    p_scr.add_argument("-o", "--out", default="outputs/latest_screen.jpg")
    p_scr.add_argument("-q", "--quality", type=int, default=55)
    p_scr.add_argument("--scale", type=float, default=None)
    p_scr.add_argument("--fresh", action="store_true", help="跳过 MJPEG 内存帧直接重截")

    p_tap = sub.add_parser("tap", help="按 iOS 点坐标极速点击")
    p_tap.add_argument("x", type=float)
    p_tap.add_argument("y", type=float)
    p_tap.add_argument("-g", "--gesture", choices=["tap", "double", "long"], default="tap")
    p_tap.add_argument("--hold", type=float, default=0.8)

    p_tt = sub.add_parser("tap-text", help="机上单次查找并直接点击屏幕文字")
    p_tt.add_argument("text")
    p_tt.add_argument("-i", "--index", type=int, default=0)
    p_tt.add_argument("--exact", action="store_true")
    p_tt.add_argument("-g", "--gesture", choices=["tap", "double", "long"], default="tap")
    p_tt.add_argument("--hold", type=float, default=0.8)

    p_sc = sub.add_parser("scroll", help="滚动屏幕视图（up / down / left / right）")
    p_sc.add_argument("direction", choices=["up", "down", "left", "right"], default="down", nargs="?")
    p_sc.add_argument("-a", "--amount", type=float, default=0.5)
    p_sc.add_argument("-d", "--duration", type=int, default=220)

    p_sw = sub.add_parser("swipe", help="自定义坐标滑动或呼出通知/控制中心")
    p_sw.add_argument("coords", nargs="*", type=float)
    p_sw.add_argument("--system", choices=["notification_center", "control_center"])
    p_sw.add_argument("-d", "--duration", type=int, default=200)
    p_sw.add_argument("--hold", type=int, default=0)
    p_sw.add_argument("--hold-end", type=int, default=0)

    p_ty = sub.add_parser("type", help="高速键入中英文文本（无 2s 静止阻塞）")
    p_ty.add_argument("text")
    p_ty.add_argument("--submit", action="store_true")
    p_ty.add_argument("--replace", action="store_true")
    p_ty.add_argument("--speed", type=int, default=120)

    p_key = sub.add_parser("key", help="按下按键（WDA: home/volumeUp/volumeDown；Mirror: home/spotlight/switcher/enter/backspace 等）")
    p_key.add_argument("button", default="home", nargs="?")

    sub.add_parser("lock", help="锁屏")
    sub.add_parser("unlock", help="亮屏解锁")
    p_ka = sub.add_parser("keep-awake", help="控制智能静默防锁屏保活（on / off / status）")
    p_ka.add_argument("mode", choices=["on", "off", "status"], default="status", nargs="?")

    p_al = sub.add_parser("alert", help="读取或处理系统权限弹窗")
    p_al.add_argument("action", choices=["read", "accept", "dismiss"], default="read", nargs="?")
    p_al.add_argument("--button")

    p_cb = sub.add_parser("clipboard", help="写入文本到 iPhone 剪贴板")
    p_cb.add_argument("text")

    p_wt = sub.add_parser("wait", help="机上轮询等待某文字出现或消失")
    p_wt.add_argument("text")
    p_wt.add_argument("-t", "--timeout", type=float, default=10.0)
    p_wt.add_argument("--gone", action="store_true")
    p_wt.add_argument("--exact", action="store_true")

    p_run = sub.add_parser("run", help="一行 DSL 机上原子流水线（如: open 设置; wait 无线局域网; tap-text 无线局域网; tree）")
    p_run.add_argument("dsl", help="分号分隔的快捷指令序列")
    p_run.add_argument("--tree", action="store_true", help="执行完顺便返回最新 UI 树")

    p_bat = sub.add_parser("batch", help="执行 JSON 步骤数组（传入 JSON 字符串或 .json 文件路径）")
    p_bat.add_argument("source", help="JSON 字符串或文件路径")
    p_bat.add_argument("--tree", action="store_true")

    # L0 直达 & 无头 OS 服务
    p_do = sub.add_parser("do", help="一句话中英文自然语言控手机（如：导航去虹桥站 / 淘宝搜耳机 / 查看电量 / 回到桌面）")
    p_do.add_argument("text", nargs="+", help="自然语言指令")
    p_do.add_argument("--dry-run", action="store_true", help="仅离线解析意图，不执行")

    p_studio = sub.add_parser("studio", help="启动 iPhone Agent Studio 商业级 Web 工作台")
    p_studio.add_argument("--port", type=int, default=8795)
    p_studio.add_argument("--no-open", action="store_true", help="仅启动服务，不自动打开浏览器")

    p_go = sub.add_parser("go", help="语义直达 App 内页 / 快捷指令（支持中文如：高德导航 虹桥站、支付宝付款码）")
    p_go.add_argument("spec", nargs="+", help="直达描述词或 URL")
    p_go.add_argument("--dry-run", action="store_true", help="仅离线解析并打印 URL，不连接真机")

    p_dls = sub.add_parser("deeplinks", help="列出内置 App Deep-Link 注册表（离线零延迟）")
    p_dls.add_argument("category", nargs="?", default=None)

    p_di = sub.add_parser("device-info", help="免 WDA 直读设备信息（pymobiledevice3）")
    p_di.add_argument("--serial", default=None)

    p_fl = sub.add_parser("files", help="免 WDA 浏览设备 AFC 文件（默认 /DCIM）")
    p_fl.add_argument("path", nargs="?", default="/DCIM")
    p_fl.add_argument("--recursive", action="store_true")
    p_fl.add_argument("--max", type=int, default=200)
    p_fl.add_argument("--serial", default=None)

    p_pl = sub.add_parser("pull", help="免 WDA 拉取设备文件到本地")
    p_pl.add_argument("remote")
    p_pl.add_argument("local")
    p_pl.add_argument("--serial", default=None)

    # 原生视觉 OCR / iPhone Mirroring / USB
    p_ocr = sub.add_parser("ocr", help="原生 Vision OCR 识字（默认 accurate 支持中文，--fast 仅 ASCII 极速）")
    p_ocr.add_argument("--fast", action="store_true")
    p_ocr.add_argument("--image", default=None, help="识别本地图片路径")
    p_ocr.add_argument("-o", "--out", default=None, help="同时保存抓屏图像")
    p_ocr.add_argument("--cached", action="store_true", help="允许复用 MJPEG 内存帧")

    p_ow = sub.add_parser("ocr-wait", help="等待文字出现或消失")
    p_ow.add_argument("text")
    p_ow.add_argument("--gone", action="store_true")
    p_ow.add_argument("--exact", action="store_true")
    p_ow.add_argument("--fast", action="store_true")
    p_ow.add_argument("--timeout", type=float, default=10)
    p_ot = sub.add_parser("ocr-tap", help="OCR 识字并直接点击匹配项（兼容微信/游戏/WebView/Mirror）")
    p_ot.add_argument("text")
    p_ot.add_argument("--exact", action="store_true")
    p_ot.add_argument("-i", "--index", type=int, default=0)
    p_ot.add_argument("--fast", action="store_true")
    p_ot.add_argument("-g", "--gesture", choices=["tap", "double", "long"], default="tap")
    p_ot.add_argument("--hold", type=float, default=0.8)

    p_mir = sub.add_parser("mirror", help="操控 macOS iPhone 镜像 (免 WDA / 零遮罩)")
    p_mir.add_argument("subaction", choices=["status", "capture", "tap", "swipe", "scroll", "type", "key"])
    p_mir.add_argument("args", nargs="*")
    p_mir.add_argument("-o", "--out", default=None)
    p_mir.add_argument("--ocr", action="store_true")
    p_mir.add_argument("--fast", action="store_true")
    p_mir.add_argument("--no-crop", action="store_true")
    p_mir.add_argument("--foreground", action="store_true")
    p_mir.add_argument("--steps", type=int, default=16)
    p_mir.add_argument("--x", type=float, default=None)
    p_mir.add_argument("--y", type=float, default=None)
    p_mir.add_argument("-q", "--quality", type=float, default=None)

    sub.add_parser("usb-devices", help="枚举可见的 USB / CoreMediaIO 屏幕采集设备")

    p_uc = sub.add_parser("usb-capture", help="从 USB 屏幕采集抓单帧（可选内存 OCR）")
    p_uc.add_argument("-o", "--out", default=None)
    p_uc.add_argument("--ocr", action="store_true")
    p_uc.add_argument("--fast", action="store_true")
    p_uc.add_argument("--device", default=None)
    p_uc.add_argument("--timeout", type=float, default=None)

    # L1 技能库与轨迹录制
    p_sk = sub.add_parser("skill", help="确定性技能库：list / show / validate / run")
    p_sk_sub = p_sk.add_subparsers(dest="skill_cmd", required=True)
    p_sk_sub.add_parser("list", help="列出可用技能")
    p_sk_show = p_sk_sub.add_parser("show", help="查看技能详情")
    p_sk_show.add_argument("name")
    p_sk_val = p_sk_sub.add_parser("validate", help="校验技能 schema")
    p_sk_val.add_argument("name", nargs="?", default=None)
    p_sk_run = p_sk_sub.add_parser("run", help="执行技能（支持 k=v 参数）")
    p_sk_run.add_argument("name")
    p_sk_run.add_argument("kv", nargs="*", help="key=value 参数列表")
    p_sk_run.add_argument("--start-step", type=int, default=0)
    p_sk_del = p_sk_sub.add_parser("delete", help="删除指定技能")
    p_sk_del.add_argument("name")

    p_rec = sub.add_parser("record", help="操作轨迹录制与编译：start / stop / status / compile")
    p_rec_sub = p_rec.add_subparsers(dest="rec_cmd", required=True)
    p_rs = p_rec_sub.add_parser("start", help="开始录制动作轨迹")
    p_rs.add_argument("session", nargs="?", default=None)
    p_rec_sub.add_parser("stop", help="停止录制")
    p_rec_sub.add_parser("status", help="查看录制状态")
    p_rc = p_rec_sub.add_parser("compile", help="将最近轨迹编译为可复用技能")
    p_rc.add_argument("name")
    p_rc.add_argument("--desc", default="")
    p_rc.add_argument("--param", action="append", default=[], help="参数化值 k=v，可多次指定")
    p_rc.add_argument("--trace", default=None)
    p_rc.add_argument("--end-expect", default=None)
    p_rc.add_argument("--no-save", action="store_true")

    # 本地/LAN SGLang 自主 Agent
    p_lcfg = sub.add_parser("llm-config", help="配置并测试本地或局域网模型服务")
    p_lcfg.add_argument("--url", default=None, help="OpenAI 兼容地址，如 http://192.168.1.50:30000")
    p_lcfg.add_argument("--key", default=None, help="可选 API Key")
    p_lcfg.add_argument("--model", default=None, help="模型名（仅服务提供唯一模型时可自动识别）")
    p_lcfg.add_argument("--thinking", choices=["on", "off"], default=None, help="思考模式开关（默认关·极速）")
    p_lcfg.add_argument("--vision", choices=["auto", "on", "off"], default=None, help="视觉读图模式")
    p_lcfg.add_argument("--max-steps", type=int, default=None)
    p_lcfg.add_argument("--step-delay-ms", type=int, default=None)
    p_lcfg.add_argument("--test", action="store_true", help="测试 /models，成功后保存")

    p_ag = sub.add_parser("agent", help="启动本地自主 Agent 任务")
    p_ag.add_argument("goal", nargs="+", help="任务目标描述")
    p_ag.add_argument("--mode", choices=["general", "jcc", "game"], default="general")
    p_ag.add_argument("--steps", type=int, default=None)
    p_ag.add_argument("--url", default=None)
    p_ag.add_argument("--model", default=None)
    p_ag.add_argument("--thinking", action="store_true")
    p_ag.add_argument("--vision", choices=["auto", "on", "off"], default=None)
    p_ag.add_argument("--session", default=None, help="指定要继续的持久化会话 ID")
    p_ag.add_argument("--continue", dest="continue_session", action="store_true", help="延续当前同模式会话上下文")
    p_ag.add_argument("--new", dest="new_session", action="store_true", help="开启全新会话上下文")

    sub.add_parser("agent-status", help="查看本地自主 Agent 状态与最近推理遥测")
    sub.add_parser("agent-stop", help="急停本地自主 Agent")
    sub.add_parser("agent-sessions", help="列出已持久化的本地 Agent 会话")
    sub.add_parser("agent-compact", help="手动压缩当前会话上下文")

    return p


def main() -> int:
    args = build_parser().parse_args()

    if args.cmd == "doctor":
        return run_lifecycle_cmd("doctor")
    if args.cmd == "setup":
        extra: list[str] = ["setup"]
        if args.team:
            extra += ["--team", args.team]
        if args.udid:
            extra += ["--udid", args.udid]
        return run_lifecycle_cmd(*extra)
    if args.cmd == "build-wda":
        cmd = [sys.executable, str(BUILD_WDA_SCRIPT)]
        if args.udid:
            cmd += ["--udid", args.udid]
        if args.revert:
            cmd.append("--revert")
        return subprocess.run(cmd).returncode
    if args.cmd == "selftest":
        return run_lifecycle_cmd("selftest")

    # 离线极速命令（零守护进程、零 WDA 冷启动）
    if args.cmd == "do" and args.dry_run:
        ctl_tmp = IPhoneController(backend=args.backend)
        res = ctl_tmp.do(" ".join(args.text), dry_run=True)
        _print_result(res, args.json)
        return 0 if res.get("ok") else 1
    if args.cmd == "studio":
        tcp_url = f"http://127.0.0.1:{args.port}"
        if not _daemon_alive(tcp_url=tcp_url):
            DAEMON_LOG.parent.mkdir(parents=True, exist_ok=True)
            with DAEMON_LOG.open("a", encoding="utf-8") as logf:
                subprocess.Popen(
                    [str(DAEMON_SCRIPT), "--port", str(args.port), "--sock", DEFAULT_SOCK],
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    env=_cli_env(),
                    start_new_session=True,
                )
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                if _daemon_alive(tcp_url=tcp_url):
                    break
                time.sleep(0.1)
            else:
                print(f"Studio 启动超时，请查看日志: {DAEMON_LOG}", file=sys.stderr)
                return 1
        if not args.no_open:
            webbrowser.open(tcp_url)
        print(json.dumps({"ok": True, "url": tcp_url, "opened": not args.no_open}, ensure_ascii=False))
        return 0
    if args.cmd == "go" and args.dry_run:
        res = {**_load_os_bridge().resolve_go(" ".join(args.spec)), "dry_run": True}
        _print_result(res, args.json)
        return 0 if res.get("ok") else 1
    if args.cmd == "deeplinks":
        items = _load_os_bridge().list_deeplinks(args.category)
        if args.json:
            _print_result({"ok": True, "count": len(items), "deeplinks": items}, True)
        else:
            for it in items:
                label = it.get("label") or it.get("key")
                qtag = " [query]" if it.get("requires_query") else ""
                print(f"{it['key']:<22} {label}{qtag}  ({it.get('category', '-')})")
        return 0
    if args.cmd == "usb-devices":
        res = _run_vision("usb-devices")
        _print_result(res, args.json)
        return 0 if res.get("ok") else 1
    if args.cmd == "usb-capture":
        ctl_tmp = IPhoneController(backend=args.backend)
        res = ctl_tmp.usb_capture(out=args.out, ocr=args.ocr, fast=args.fast, device=args.device, timeout=args.timeout)
        _print_result(res, args.json)
        return 0 if res.get("ok") else 1
    if args.cmd == "skill" and args.skill_cmd in ("list", "show", "validate", "delete"):
        ctl_tmp = IPhoneController(backend=args.backend)
        if args.skill_cmd == "list":
            res = ctl_tmp.skill_list()
            if not args.json:
                for sk in res.get("skills", []):
                    pnames = ", ".join(sk.get("params") or [])
                    pinfo = f"  [{pnames}]" if pnames else ""
                    print(f"{sk['name']:<20} {sk.get('description', '')}{pinfo}")
                return 0
        elif args.skill_cmd == "show":
            try:
                res = ctl_tmp.skill_show(args.name)
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
        elif args.skill_cmd == "delete":
            try:
                res = ctl_tmp.skill_delete(args.name)
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
        else:
            try:
                res = ctl_tmp.skill_validate(args.name)
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
        _print_result(res, args.json)
        return 0 if res.get("ok") else 1

    ctl = IPhoneController(backend=args.backend)

    if args.cmd == "mcp":
        script = str(PROJECT_ROOT / "src" / "iphone_tools.py")
        os.execv(script, [script])
    if args.cmd == "mcp-config":
        _print_result({"mcpServers": {"iphone": {"command": str(PROJECT_ROOT / "ia"), "args": ["mcp"]}}})
        return 0
    if args.cmd == "live":
        return subprocess.run([str(PROJECT_ROOT / "Start iPhone Agent.command")]).returncode
    if args.cmd in ("watch", "watch-status"):
        if args.cmd == "watch":
            res = ctl.act("live_start", goal=" ".join(args.text), filtered=not args.full_screen, max_steps=args.steps)
        else:
            res = ctl.act("live_status")
        _print_result(res, args.json)
        return 0 if res.get("ok") and res.get("state") not in ("blocked", "error", "limit") else 1
    if args.cmd == "steer":
        res = ctl.act("agent_steer", goal=" ".join(args.text))
        _print_result(res, args.json)
        return 0 if res.get("ok") else 1
    if args.cmd == "ask":
        res = ctl.act("command", text=" ".join(args.text), dry_run=args.dry_run, limit=args.limit, http_timeout=150)
        print(json.dumps(res, ensure_ascii=False) if args.json else compact_result(res))
        return 0 if res.get("ok") else 1
    if args.cmd == "stop":
        res = ctl.stop(stop_daemon=args.daemon)
        _print_result(res, args.json)
        return 0 if res.get("ok") else 1
    if args.cmd == "start":
        res = ctl.start()
        _print_result(res, args.json)
        return 0 if res.get("ok") else 1
    if args.cmd in ("see", "step"):
        if args.cmd == "see":
            res = ctl.see(args.query, args.limit, args.since)
        else:
            try:
                steps = json.loads(sys.stdin.read() if args.steps == "-" else args.steps)
            except ValueError as exc:
                _print_result({"ok": False, "error": str(exc)}, args.json)
                return 2
            expect = {k: v for k, v in (("text", args.expect), ("app", args.expect_app)) if v}
            res = ctl.step([steps] if isinstance(steps, dict) else steps, expect=expect or None,
                           if_app=args.if_app, if_view=args.if_view, timeout=args.timeout,
                           query=args.query, limit=args.limit)
        print(json.dumps(res, ensure_ascii=False) if args.json else compact_result(res))
        return 0 if res.get("ok") else 1
    if args.cmd in ("bench", "progress", "halt"):
        res = ctl.act(args.cmd)
    elif args.cmd == "status":
        res = ctl.status()
    elif args.cmd == "ping":
        res = ctl.ping()
    elif args.cmd == "devices":
        print(ctl.devices())
        return 0
    elif args.cmd == "observe":
        res = ctl.observe(max_lines=args.max_lines, screen_path=args.screen, as_json=args.json)
    elif args.cmd == "apps":
        res = ctl.apps(args.query, refresh=args.refresh)
        if not args.json and res.get("ok"):
            for item in res.get("apps", []):
                print(f"{item['name']} — {item['bundleId']}")
            return 0
    elif args.cmd == "open":
        res = ctl.open_app(args.app)
    elif args.cmd == "close":
        res = ctl.close_app(args.app)
    elif args.cmd == "url":
        res = ctl.open_url(args.target)
    elif args.cmd == "shortcut":
        res = ctl.shortcut(args.name, args.text)
    elif args.cmd == "tree":
        res = ctl.ui_tree(args.max_lines, as_json=args.json)
    elif args.cmd == "screen":
        res = ctl.screenshot(args.out, quality=args.quality, scale=args.scale, fresh=args.fresh)
    elif args.cmd == "tap":
        res = ctl.tap(args.x, args.y, gesture=args.gesture, hold_seconds=args.hold)
    elif args.cmd == "tap-text":
        res = ctl.tap_text(args.text, index=args.index, exact=args.exact, gesture=args.gesture, hold_seconds=args.hold)
    elif args.cmd == "scroll":
        res = ctl.scroll(args.direction, args.amount, duration_ms=args.duration)
    elif args.cmd == "swipe":
        if args.system:
            res = ctl.swipe(system=args.system)
        elif len(args.coords) == 4:
            x1, y1, x2, y2 = args.coords
            res = ctl.swipe(x1, y1, x2, y2, duration_ms=args.duration, hold_ms=args.hold, hold_end_ms=args.hold_end)
        else:
            print("请提供 4 个坐标 (x1 y1 x2 y2) 或 --system", file=sys.stderr)
            return 2
    elif args.cmd == "type":
        res = ctl.type_text(args.text, submit=args.submit, replace=args.replace, speed=args.speed)
    elif args.cmd == "key":
        res = ctl.press_key(args.button)
    elif args.cmd in {"lock", "unlock"}:
        res = ctl.set_lock(args.cmd)
    elif args.cmd == "keep-awake":
        if args.mode == "status":
            res = ctl.set_keep_awake(None)
        else:
            res = ctl.set_keep_awake(args.mode == "on")
    elif args.cmd == "alert":
        res = ctl.alert(args.action, args.button)
    elif args.cmd == "clipboard":
        res = ctl.set_clipboard(args.text)
    elif args.cmd == "wait":
        res = ctl.wait_for(args.text, timeout=args.timeout, gone=args.gone, exact=args.exact)
    elif args.cmd == "run":
        res = ctl.run_dsl(args.dsl, finish="tree" if args.tree else "")
        if not args.json and isinstance(res, dict) and isinstance(res.get("tree"), dict):
            print(f"# batch ok={res.get('ok')} steps={len(res.get('results', []))} device={res.get('ms')}ms total={res.get('total_ms')}ms")
            _print_result(res["tree"], raw_json=False)
            return 0 if res.get("ok") else 1
    elif args.cmd == "batch":
        src = Path(args.source)
        raw = src.read_text(encoding="utf-8") if src.exists() else args.source
        steps = json.loads(raw)
        if isinstance(steps, dict) and "steps" in steps:
            steps = steps["steps"]
        res = ctl.batch(steps, finish="tree" if args.tree else "none")
    elif args.cmd == "do":
        res = ctl.do(" ".join(args.text), dry_run=args.dry_run)
    elif args.cmd == "go":
        res = ctl.go(" ".join(args.spec), dry_run=args.dry_run)
    elif args.cmd == "device-info":
        res = ctl.device_info(serial=args.serial)
    elif args.cmd == "files":
        res = ctl.list_files(path=args.path, recursive=args.recursive, max_entries=args.max, serial=args.serial)
    elif args.cmd == "pull":
        res = ctl.pull_file(args.remote, args.local, serial=args.serial)
    elif args.cmd == "ocr":
        res = ctl.ocr(path=args.image, fast=args.fast, fresh=not args.cached, out=args.out)
    elif args.cmd == "ocr-wait":
        res = ctl.ocr_wait(args.text, args.timeout, args.gone, args.exact, args.fast)
    elif args.cmd == "ocr-tap":
        res = ctl.ocr_tap(args.text, index=args.index, exact=args.exact, fast=args.fast, gesture=args.gesture, hold_seconds=args.hold)
    elif args.cmd == "mirror":
        mp: dict[str, Any] = {
            "foreground": args.foreground,
            "steps": args.steps,
        }
        if args.out:
            mp["out"] = args.out
        if args.ocr:
            mp["ocr"] = True
        if args.fast:
            mp["fast"] = True
        if args.no_crop:
            mp["no_crop"] = True
        if args.quality is not None:
            mp["quality"] = args.quality
        if args.subaction == "tap" and len(args.args) >= 2:
            mp["x"], mp["y"] = float(args.args[0]), float(args.args[1])
        elif args.subaction == "swipe" and len(args.args) >= 4:
            mp["x1"], mp["y1"], mp["x2"], mp["y2"] = map(float, args.args[:4])
            if len(args.args) >= 5:
                mp["duration_ms"] = float(args.args[4])
        elif args.subaction == "scroll" and len(args.args) >= 2:
            mp["dx"], mp["dy"] = int(args.args[0]), int(args.args[1])
            if args.x is not None:
                mp["x"] = args.x
            if args.y is not None:
                mp["y"] = args.y
        elif args.subaction == "type":
            mp["text"] = " ".join(args.args)
        elif args.subaction == "key" and args.args:
            mp["key"] = args.args[0]
        res = ctl.mirror(args.subaction, **mp)
    elif args.cmd == "skill" and args.skill_cmd == "run":
        params = _parse_kv_pairs(args.kv)
        res = ctl.skill_run(args.name, params=params, start_step=args.start_step)
    elif args.cmd == "record":
        if args.rec_cmd == "start":
            res = ctl.record_start(session=args.session)
        elif args.rec_cmd == "stop":
            res = ctl.record_stop()
        elif args.rec_cmd == "status":
            res = ctl.record_status()
        elif args.rec_cmd == "compile":
            res = ctl.record_compile(
                name=args.name,
                description=args.desc,
                params=_parse_kv_pairs(args.param) or None,
                trace_path=args.trace,
                end_expect=args.end_expect,
                save=not args.no_save,
            )
        else:
            return 2
    elif args.cmd == "llm-config":
        cfg_p: dict[str, Any] = {}
        if args.url is not None:
            cfg_p["base_url"] = args.url
        if args.key is not None:
            cfg_p["api_key"] = args.key
        if args.model is not None:
            cfg_p["model"] = args.model
        if args.thinking is not None:
            cfg_p["thinking"] = args.thinking == "on"
        if args.vision is not None:
            cfg_p["vision"] = args.vision
        if args.max_steps is not None:
            cfg_p["max_steps"] = args.max_steps
        if args.step_delay_ms is not None:
            cfg_p["step_delay_ms"] = args.step_delay_ms
        if args.test:
            cfg_p["test"] = True
        res = ctl.agent_config(**cfg_p)
    elif args.cmd == "agent":
        cont_flag: bool | None = True if args.continue_session else (False if args.new_session else None)
        res = ctl.agent_start(
            " ".join(args.goal),
            mode=args.mode,
            max_steps=args.steps,
            thinking=True if args.thinking else None,
            vision=args.vision,
            base_url=args.url,
            model=args.model,
            session_id=args.session,
            continue_session=cont_flag,
            new_session=args.new_session,
        )
    elif args.cmd == "agent-status":
        res = ctl.agent_status()
    elif args.cmd == "agent-stop":
        res = ctl.agent_stop()
    elif args.cmd == "agent-sessions":
        res = ctl.agent_sessions()
    elif args.cmd == "agent-compact":
        res = ctl.agent_compact()
    else:
        return 2

    _print_result(res, args.json)
    return 0 if (not isinstance(res, dict) or res.get("ok", True)) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        # An interrupted client cannot assume the last operation failed.
        if any(cmd in sys.argv[1:3] for cmd in ("step", "do", "run", "skill", "ask")):
            IPhoneController().halt()
        raise SystemExit(130)
    except (OSError, RuntimeError, http.client.HTTPException) as exc:
        _print_result({"ok": False, "error": str(exc), "hint": "请检查当前设备状态，避免重复执行"}, True)
        raise SystemExit(1)
