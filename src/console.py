#!/opt/homebrew/bin/uv run --with iphone-mcp==1.3.1 python3
"""
iphone-agent 常驻低延迟引擎 + 实时流式 Web 控制台
- 监听 TCP (127.0.0.1:8795) 与 Unix Socket (/tmp/iphone-agent.sock)，供 CLI/SDK/AI Agent 毫秒级调用
- 保持持久 HTTP keep-alive 直连定制 Fast WDA (/fast/*)，绕开每步 /status、/wda/locked 与 2s 静止等待
- 透传 WDA 9100 端口原生 30-60fps MJPEG 流并缓存最新帧于内存，同时提供类 scrcpy 实时鼠标/键盘直操界面
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import mimetypes
import os
import plistlib
import shlex
import signal
import struct
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

os.environ.setdefault("IPHONE_MCP_LANG", "zh")
os.environ.setdefault("IPHONE_MCP_KEEP_AWAKE", "0")

from iphone_mcp import paths as wda_paths
from iphone_mcp import server as wda_srv
from iphone_mcp.connection import coredevice_devices, url_host, usbmux_connect, usbmux_devices_all
from iphone_mcp.forwarder import LocalForwarder

_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import commands  # noqa: E402
import agent_runtime  # noqa: E402
import live_agent  # noqa: E402
import local_agent  # noqa: E402
import os_bridge  # noqa: E402
import skills as skill_engine  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = PROJECT_ROOT / "ui"
BACKUP_PLIST = PROJECT_ROOT / "outputs" / "icon_state_backup.plist"
VISION_BIN = PROJECT_ROOT / "bin" / "iphone-vision"
DEFAULT_SOCK = "/tmp/iphone-agent.sock"
MJPEG_PORT_DEFAULT = 9100
WDA_PORT = 8100
_ASSET_MIME: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".mov": "video/quicktime",
    ".mp4": "video/mp4",
}
RECORDED_ACTIONS = {
    "open",
    "go",
    "deeplink",
    "url",
    "shortcut",
    "tap",
    "tap_text",
    "ocr_tap",
    "swipe",
    "scroll",
    "type",
    "key",
    "wait",
}
INTERACTIVE_ACTIONS = {
    "tap",
    "tap_text",
    "ocr_tap",
    "swipe",
    "scroll",
    "type",
    "key",
    "open",
    "go",
    "deeplink",
    "do",
    "url",
    "shortcut",
    "batch",
    "run_dsl",
    "skill_run", "step", "close", "clipboard", "lock", "unlock", "alert", "mirror",
}
KEEP_AWAKE_IDLE_S = 20.0
MIRROR_KEY_MAP = {
    "home": "home",
    "spotlight": "spotlight",
    "switcher": "switcher",
    "enter": "enter",
    "return": "enter",
    "backspace": "backspace",
    "delete": "backspace",
    "escape": "escape",
    "esc": "escape",
    "tab": "tab",
    "space": "space",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
}

# 常用中英文别名 + 系统直达协议，确保 0.01ms 内存解析
APP_ALIASES: dict[str, str] = {
    "设置": "com.apple.Preferences",
    "settings": "com.apple.Preferences",
    "safari": "com.apple.mobilesafari",
    "浏览器": "com.apple.mobilesafari",
    "地图": "com.apple.Maps",
    "苹果地图": "com.apple.Maps",
    "maps": "com.apple.Maps",
    "微信": "com.tencent.xin",
    "wechat": "com.tencent.xin",
    "支付宝": "com.alipay.iphoneclient",
    "alipay": "com.alipay.iphoneclient",
    "小红书": "com.xingin.discover",
    "抖音": "com.ss.iphone.ugc.Aweme",
    "tiktok": "com.zhiliaoapp.musically",
    "b站": "tv.danmaku.bilianime",
    "哔哩哔哩": "tv.danmaku.bilianime",
    "bilibili": "tv.danmaku.bilianime",
    "youtube": "com.google.ios.youtube",
    "美团": "com.meituan.imeituan",
    "大众点评": "com.dianping.dpscope",
    "饿了么": "me.ele.ios.eleme",
    "淘宝": "com.taobao.taobao4iphone",
    "京东": "com.360buy.jdmobile",
    "拼多多": "com.xunmeng.pinduoduo",
    "闲鱼": "com.taobao.fleamarket",
    "高德": "com.autonavi.amap",
    "高德地图": "com.autonavi.amap",
    "12306": "cn.12306.rails12306",
    "携程": "ctrip.com",
    "飞书": "com.bytedance.ee.lark",
    "lark": "com.bytedance.ee.lark",
    "qq": "com.tencent.mqq",
    "telegram": "ph.telegra.Telegraph",
    "tg": "ph.telegra.Telegraph",
    "discord": "com.hammerandchisel.discord",
    "whatsapp": "net.whatsapp.WhatsApp",
    "知乎": "com.zhihu.ios",
    "gemini": "com.google.gemini",
    "chatgpt": "com.openai.chat",
    "deepseek": "com.deepseek.chat",
    "grok": "ai.x.GrokApp",
    "豆包": "com.bot.doubao",
    "gmail": "com.google.Gmail",
    "chrome": "com.google.chrome.ios",
    "相机": "com.apple.camera",
    "camera": "com.apple.camera",
    "相册": "com.apple.mobileslideshow",
    "照片": "com.apple.mobileslideshow",
    "photos": "com.apple.mobileslideshow",
    "备忘录": "com.apple.mobilenotes",
    "notes": "com.apple.mobilenotes",
    "日历": "com.apple.mobilecal",
    "calendar": "com.apple.mobilecal",
    "时钟": "com.apple.mobiletimer",
    "clock": "com.apple.mobiletimer",
    "天气": "com.apple.weather",
    "weather": "com.apple.weather",
    "信息": "com.apple.MobileSMS",
    "messages": "com.apple.MobileSMS",
    "电话": "com.apple.mobilephone",
    "phone": "com.apple.mobilephone",
    "音乐": "com.apple.Music",
    "music": "com.apple.Music",
    "快捷指令": "com.apple.shortcuts",
    "shortcuts": "com.apple.shortcuts",
    "app store": "com.apple.AppStore",
    "文件": "com.apple.DocumentsApp",
    "钱包": "com.apple.Passbook",
    "健康": "com.apple.Health",
    "计算器": "com.apple.calculator",
}

SETTINGS_URLS: dict[str, str] = {
    "wifi": "App-prefs:WIFI",
    "无线局域网": "App-prefs:WIFI",
    "bluetooth": "App-prefs:Bluetooth",
    "蓝牙": "App-prefs:Bluetooth",
    "battery": "App-prefs:BATTERY_USAGE",
    "电池": "App-prefs:BATTERY_USAGE",
    "general": "App-prefs:General",
    "通用": "App-prefs:General",
    "cellular": "App-prefs:MOBILE_DATA_SETTINGS_ID",
    "蜂窝网络": "App-prefs:MOBILE_DATA_SETTINGS_ID",
    "display": "App-prefs:DISPLAY",
    "显示": "App-prefs:DISPLAY",
}


def _jpeg_exif_orientation(jpeg: bytes) -> int:
    """纯 Python 解析 JPEG APP1 EXIF Orientation (tag 0x0112)，未找到时返回 1。"""
    n = len(jpeg)
    if n < 4 or jpeg[:2] != b"\xff\xd8":
        return 1
    pos = 2
    while pos + 4 <= n:
        if jpeg[pos] != 0xFF:
            pos += 1
            continue
        marker = jpeg[pos + 1]
        if marker in (0xDA, 0xD9):  # SOS / EOI
            break
        if marker in (0xD8, 0x01) or (0xD0 <= marker <= 0xD7):
            pos += 2
            continue
        seg_len = struct.unpack(">H", jpeg[pos + 2 : pos + 4])[0]
        if seg_len < 2 or pos + 2 + seg_len > n:
            break
        seg = jpeg[pos + 4 : pos + 2 + seg_len]
        if marker == 0xE1 and seg.startswith(b"Exif\x00\x00") and len(seg) >= 14:
            tiff = seg[6:]
            endian = "<" if tiff[:2] == b"II" else (">" if tiff[:2] == b"MM" else None)
            if endian is None:
                return 1
            magic = struct.unpack(endian + "H", tiff[2:4])[0]
            if magic != 42:
                return 1
            ifd_off = struct.unpack(endian + "I", tiff[4:8])[0]
            if ifd_off + 2 > len(tiff):
                return 1
            count = struct.unpack(endian + "H", tiff[ifd_off : ifd_off + 2])[0]
            for i in range(count):
                entry = ifd_off + 2 + i * 12
                if entry + 12 > len(tiff):
                    break
                tag = struct.unpack(endian + "H", tiff[entry : entry + 2])[0]
                if tag == 0x0112:
                    orient = struct.unpack(endian + "H", tiff[entry + 8 : entry + 10])[0]
                    return orient if 1 <= orient <= 8 else 1
            return 1
        pos += 2 + seg_len
    return 1


def _map_landscape_pt(
    lx: float,
    ly: float,
    orient: int,
    portrait_w: int = 420,
    portrait_h: int = 912,
) -> tuple[float, float]:
    """将正立横屏坐标 (lx, ly) 映射回 WDA 竖屏逻辑坐标 (wx, wy)。"""
    if orient == 8:
        return round(float(portrait_w) - float(ly), 1), round(float(lx), 1)
    if orient == 6:
        return round(float(ly), 1), round(float(portrait_h) - float(lx), 1)
    if orient == 3:
        return round(float(portrait_w) - float(lx), 1), round(float(portrait_h) - float(ly), 1)
    return round(float(lx), 1), round(float(ly), 1)


def _save_upright_and_grid(jpeg: bytes, frame_path: Path, grid_path: Path | None, target_w: int, target_h: int) -> bool:
    """将 JPEG EXIF 转正并保存 frame_path；若 grid_path 不为空则叠加 100pt 坐标标尺网格。"""
    import io as _io
    from PIL import Image, ImageDraw, ImageOps

    img = Image.open(_io.BytesIO(jpeg))
    img = ImageOps.exif_transpose(img).convert("RGB")
    frame_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(frame_path, "JPEG", quality=82)
    if grid_path is None:
        return True

    base = img.convert("RGBA")
    iw, ih = base.size
    overlay = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    sx = iw / float(target_w)
    sy = ih / float(target_h)

    # 50pt 极淡辅助线
    for gx in range(50, target_w, 100):
        px = int(round(gx * sx))
        draw.line([(px, 0), (px, ih)], fill=(255, 255, 255, 42), width=1)
    for gy in range(50, target_h, 100):
        py = int(round(gy * sy))
        draw.line([(0, py), (iw, py)], fill=(255, 255, 255, 42), width=1)

    # 100pt 主标尺线 + 半透明黑底白字标签（显式加 x/y 前缀，避免 VLM 误读为金币或血量）
    for gx in range(100, target_w, 100):
        px = int(round(gx * sx))
        draw.line([(px, 0), (px, ih)], fill=(0, 229, 255, 115), width=1)
        label = f"x{gx}"
        draw.rectangle([px - 15, 2, px + 18, 15], fill=(0, 0, 0, 180))
        draw.text((px - 12, 3), label, fill=(0, 255, 220, 255))
        draw.rectangle([px - 15, ih - 15, px + 18, ih - 2], fill=(0, 0, 0, 180))
        draw.text((px - 12, ih - 14), label, fill=(0, 255, 220, 255))
    for gy in range(100, target_h, 100):
        py = int(round(gy * sy))
        draw.line([(0, py), (iw, py)], fill=(255, 214, 0, 115), width=1)
        label = f"y{gy}"
        draw.rectangle([2, py - 7, 34, py + 7], fill=(0, 0, 0, 180))
        draw.text((4, py - 6), label, fill=(255, 225, 80, 255))
        draw.rectangle([iw - 34, py - 7, iw - 2, py + 7], fill=(0, 0, 0, 180))
        draw.text((iw - 32, py - 6), label, fill=(255, 225, 80, 255))

    grid_path.parent.mkdir(parents=True, exist_ok=True)
    Image.alpha_composite(base, overlay).convert("RGB").save(grid_path, "JPEG", quality=82)
    return True


async def run_vision_cmd(*args: str, timeout: float = 30.0) -> dict[str, Any]:
    """调用本地原生 Swift 工具 bin/iphone-vision 并解析单行 JSON 输出。"""
    if not VISION_BIN.exists():
        return {"ok": False, "error": f"未找到原生视觉工具: {VISION_BIN}（请先运行 native/build.sh）"}
    try:
        proc = await asyncio.create_subprocess_exec(
            str(VISION_BIN),
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
        )
    except OSError as exc:
        return {"ok": False, "error": f"启动 iphone-vision 失败: {exc}"}
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        return {"ok": False, "error": f"iphone-vision {' '.join(args[:2])} 超时 ({timeout}s)"}

    out_txt = stdout_b.decode("utf-8", errors="replace").strip()
    err_txt = stderr_b.decode("utf-8", errors="replace").strip()
    raw = out_txt if (proc.returncode == 0 and out_txt) else (err_txt or out_txt)
    if raw:
        try:
            data = json.loads(raw.splitlines()[-1])
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    if proc.returncode == 0:
        return {"ok": True, "output": out_txt}
    return {"ok": False, "error": err_txt or out_txt or f"iphone-vision exit {proc.returncode}"}


class VisionOCRClient:
    """懒启动、崩溃自愈的常驻 iphone-vision ocr-daemon JSONL 客户端。"""

    def __init__(self, binary: Path = VISION_BIN) -> None:
        self.binary = binary
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._req_id = 0
        self._stderr_task: asyncio.Task[None] | None = None

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        try:
            while await stream.readline():
                pass
        except Exception:
            pass

    async def _kill_proc(self) -> None:
        proc, self._proc = self._proc, None
        stask, self._stderr_task = self._stderr_task, None
        if proc is not None:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    with contextlib.suppress(Exception):
                        await proc.wait()
        if stask is not None and not stask.done():
            stask.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await stask

    async def _ensure_proc(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        if not self.binary.exists():
            raise RuntimeError(f"未找到原生视觉工具: {self.binary}")
        await self._kill_proc()
        proc = await asyncio.create_subprocess_exec(
            str(self.binary),
            "ocr-daemon",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
        )
        self._proc = proc
        if proc.stderr is not None:
            self._stderr_task = asyncio.create_task(self._drain_stderr(proc.stderr))
        return proc

    async def request(self, payload: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
        async with self._lock:
            last_err = "ocr-daemon unavailable"
            for attempt in range(2):
                try:
                    proc = await self._ensure_proc()
                    assert proc.stdin is not None and proc.stdout is not None
                    self._req_id += 1
                    rid = self._req_id
                    req = dict(payload)
                    req["id"] = rid
                    line = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
                    proc.stdin.write(line)
                    await proc.stdin.drain()
                    deadline = time.monotonic() + timeout
                    while True:
                        line = await asyncio.wait_for(proc.stdout.readline(), deadline - time.monotonic())
                        if not line:
                            raise EOFError("ocr-daemon EOF")
                        data = json.loads(line)
                        if isinstance(data, dict) and data.get("id") == rid:
                            return data
                        # A cancelled caller may have left its reply in the pipe.
                except Exception as exc:
                    last_err = str(exc)
                    await self._kill_proc()
                    if attempt == 0:
                        continue
            return {"ok": False, "error": f"ocr-daemon 请求失败: {last_err}"}

    async def ocr(
        self,
        *,
        path: str | None = None,
        b64: str | None = None,
        w: int = 420,
        h: int = 912,
        fast: bool = False,
        langs: list[str] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        req: dict[str, Any] = {"w": w, "h": h, "fast": bool(fast)}
        if path is not None:
            req["path"] = path
        elif b64 is not None:
            req["b64"] = b64
        else:
            return {"ok": False, "error": "ocr 需要提供 path 或 b64"}
        if langs:
            req["langs"] = langs
        return await self.request(req, timeout=timeout)

    async def close(self) -> None:
        async with self._lock:
            if self._proc is not None and self._proc.returncode is None and self._proc.stdin is not None:
                with contextlib.suppress(Exception):
                    self._proc.stdin.write(b'{"id":0,"cmd":"quit"}\n')
                    await self._proc.stdin.drain()
                    await asyncio.wait_for(self._proc.wait(), timeout=1.0)
            await self._kill_proc()


class FastDeviceEngine:
    """持久化低延迟真机引擎：单 TCP 长连接直通定制 WDA /fast/* + MJPEG 实时流中继 + Mirror/USB/OCR 多后端 + 内存应用目录。"""

    def __init__(self) -> None:
        self.wda_url: str | None = None
        self.mjpeg_url: str | None = None
        self.transport: str = "-"
        self.fast_version: str | None = None
        self.screen_w: int = 420
        self.screen_h: int = 912
        self.screen_scale: float = 3.0
        self.mjpeg_port: int = MJPEG_PORT_DEFAULT

        self._http: httpx.AsyncClient | None = None
        self._wda_fwd: LocalForwarder | None = None
        self._mjpeg_fwd: LocalForwarder | None = None
        self._connect_lock = asyncio.Lock()

        # 原生 Swift 视觉 OCR 常驻守护进程
        self.ocr_daemon = VisionOCRClient()

        # L1 轨迹录制器状态
        self._recorder: skill_engine.SkillRecorder | None = None
        self._recording_active: bool = False
        self._last_trace_path: Path | None = None

        # 缓存最新后台状态供 /api/health 零阻塞读取
        self._last_active_backend: str = "none"
        self._last_mirror_running: bool = False

        # 仅在显式开启后维持唤醒，避免空闲时注入触摸
        self.keep_awake: bool = False
        self._last_activity_ts: float = time.monotonic()
        self._busy_actions: int = 0
        self._keep_awake_task: asyncio.Task[None] | None = None
        self._keep_awake_nudges: int = 0
        self._last_nudge = 0.
        self._nudge_failed = False
        self._last_exif_orientation: int = 1

        self.turns = agent_runtime.Turns(self)
        self._lock_checked = 0.0
        self._locked = None
        self._lock_probe = asyncio.Lock()
        self.operation: agent_runtime.Operation | None = None
        self.local_agent = local_agent.LocalAgentRunner(engine=self)
        self.live = live_agent.LiveAgent(self)

        # 内存应用名称 -> bundleId 缓存
        self.app_map: dict[str, str] = {}
        self.app_display: dict[str, str] = {}  # bundleId -> displayName
        self._apps_loaded_live = False
        self._load_backup_apps()

        # MJPEG 按需推流状态（仅在有订阅者时拉流，平时零手机耗电）
        self._stream_subscribers: set[asyncio.Queue[bytes]] = set()
        self._stream_task: asyncio.Task[None] | None = None
        self.latest_jpeg: bytes | None = None
        self.latest_jpeg_ts: float = 0.0
        self.stream_fps: float = 0.0

    def _load_backup_apps(self) -> None:
        for k, v in APP_ALIASES.items():
            self.app_map[k.lower()] = v
        if not BACKUP_PLIST.exists():
            return
        try:
            pages = plistlib.loads(BACKUP_PLIST.read_bytes())
        except Exception:
            return
        for page in pages:
            if not isinstance(page, list):
                continue
            for it in page:
                if not isinstance(it, dict):
                    continue
                items = [sub for fp in it.get("iconLists", []) for sub in fp] if "iconLists" in it else [it]
                for app in items:
                    if not isinstance(app, dict):
                        continue
                    bid = app.get("bundleIdentifier")
                    name = (app.get("displayName") or "").strip("\u200e\u200f ")
                    if bid and name:
                        self.app_display[bid] = name
                        self.app_map.setdefault(name.lower(), bid)

    async def refresh_live_apps(self, timeout: float = 2.5) -> int:
        try:
            live = await asyncio.wait_for(wda_srv.installed_apps(), timeout=timeout)
            for name, bid in live.items():
                clean = name.strip("\u200e\u200f ")
                if clean and bid:
                    self.app_display[bid] = clean
                    self.app_map[clean.lower()] = bid
            self._apps_loaded_live = True
            return len(self.app_display)
        except Exception:
            return len(self.app_display)

    def resolve_app(self, app: str) -> str:
        raw = app.strip()
        if "." in raw and " " not in raw:
            return raw
        key = raw.lower()
        if key in self.app_map:
            return self.app_map[key]
        matches = {bid for name, bid in self.app_map.items() if key and key in name}
        if len(matches) == 1:
            return matches.pop()
        if len(matches) > 1:
            raise RuntimeError(f"多个应用匹配 {app!r}，请提供完整名称或 Bundle ID")
        raise RuntimeError(f"未找到应用 '{app}'，可先调用 apps 查看已安装列表或传 Bundle ID")

    def open_target(self, app: str) -> str:
        if app.strip().lower() in SETTINGS_URLS:
            return "com.apple.Preferences"
        return self.resolve_app(app)

    def _ensure_keep_awake_task(self) -> None:
        if not self.keep_awake or self._http is None or not self.fast_version:
            return
        if self._keep_awake_task is not None and not self._keep_awake_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._last_activity_ts = time.monotonic()
        self._keep_awake_task = loop.create_task(self._smart_keep_awake_loop())

    async def _stop_keep_awake_task(self) -> None:
        task, self._keep_awake_task = self._keep_awake_task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def awake_status(self):
        age = time.monotonic() - self._last_nudge if self._last_nudge else None
        connected = bool(self._http and self.fast_version)
        if not self.keep_awake:
            state = "off"
        elif not connected:
            state = "disconnected"
        elif self._locked:
            state = "locked"
        elif self._nudge_failed:
            state = "failed"
        elif age is not None and age < KEEP_AWAKE_IDLE_S + 8:
            state = "active"
        else:
            state = "armed"
        return dict(ok=True, keep_awake=self.keep_awake, state=state, connected=connected,
                    idle_interval_s=int(KEEP_AWAKE_IDLE_S), nudges=self._keep_awake_nudges,
                    last_success_s=round(age, 1) if age is not None else None)

    async def _smart_keep_awake_loop(self) -> None:
        """智能静默防锁屏：仅在 WDA 已连接且空闲 >=20s 且无动作执行时发送一次 -5,-5 微触控保活。"""
        try:
            while self._http is not None:
                await asyncio.sleep(3.0)
                if not self.keep_awake or self._http is None or not self.fast_version:
                    continue
                if self._busy_actions > 0 or self.local_agent.running or self.live.in_action:
                    continue
                idle_s = time.monotonic() - self._last_activity_ts
                if idle_s < KEEP_AWAKE_IDLE_S:
                    continue
                try:
                    if await self.device_locked() or self._busy_actions or not self.keep_awake or self.live.in_action:
                        continue
                    r = await self._http.post(
                        "/fast/tap",
                        json={"x": -5, "y": -5, "hold_ms": 5, "count": 1},
                        timeout=3.0,
                    )
                    value = r.json().get("value") if r.status_code == 200 else None
                    self._nudge_failed = not isinstance(value, dict) or value.get("ok") is not True
                    if self._nudge_failed:
                        self._last_activity_ts = time.monotonic()
                        continue
                    self._last_nudge = time.monotonic()
                    self._keep_awake_nudges += 1
                    self._last_activity_ts = time.monotonic()
                except Exception:
                    self._nudge_failed = True
                    self._last_activity_ts = time.monotonic()
        except asyncio.CancelledError:
            return

    async def _close_links(self) -> None:
        await self._stop_keep_awake_task()
        self._last_nudge = 0.
        self._nudge_failed = False
        await self._stop_mjpeg_pump()
        if self._http is not None:
            await self._http.aclose()
            self._http = None
        for attr in ("_wda_fwd", "_mjpeg_fwd"):
            fwd = getattr(self, attr)
            setattr(self, attr, None)
            if fwd is not None:
                await fwd.stop()
        self._locked, self._lock_checked = None, 0.0
        self.wda_url = None
        self.mjpeg_url = None
        self.transport = "-"
        self.fast_version = None

    async def _probe_url(self, wda_url: str, mjpeg_url: str | None, transport: str) -> bool:
        client = httpx.AsyncClient(
            base_url=wda_url,
            timeout=httpx.Timeout(15.0, connect=3.0),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )
        try:
            r = await client.get("/fast/ping")
            if r.status_code == 200:
                val = r.json().get("value") or {}
                if val.get("ok"):
                    self._http = client
                    self.wda_url = wda_url
                    self.mjpeg_url = mjpeg_url
                    self.transport = transport
                    self.fast_version = str(val.get("fast", "v1"))
                    self.screen_w = int(val.get("w") or self.screen_w)
                    self.screen_h = int(val.get("h") or self.screen_h)
                    self.screen_scale = float(val.get("scale") or self.screen_scale)
                    self.mjpeg_port = int(val.get("mjpegPort") or MJPEG_PORT_DEFAULT)
                    await self._tune_fast_config()
                    self._ensure_keep_awake_task()
                    return True
            # 兼容未编译 Fast 补丁的标准 WDA
            r2 = await client.get("/status")
            if r2.status_code == 200:
                self._http = client
                self.wda_url = wda_url
                self.mjpeg_url = mjpeg_url
                self.transport = f"{transport} (stock WDA)"
                self.fast_version = None
                return True
        except Exception:
            pass
        await client.aclose()
        return False

    async def _tune_fast_config(self) -> None:
        if self._http is None or not self.fast_version:
            return
        with contextlib.suppress(Exception):
            await self._http.post(
                "/fast/config",
                json={
                    "animationCoolOffTimeout": 0,
                    "waitForIdleTimeout": 0,
                    "mjpegServerFramerate": 30,
                    "mjpegScalingFactor": 40,
                    "mjpegServerScreenshotQuality": 55,
                    "mjpegFixOrientation": True,
                },
            )

    async def ensure_connected(self, force_reconnect: bool = False) -> httpx.AsyncClient:
        if self._http is not None and not force_reconnect:
            return self._http

        async with self._connect_lock:
            if self._http is not None and not force_reconnect:
                return self._http

            old_url = self.wda_url
            old_mjpeg = self.mjpeg_url
            old_transport = self.transport
            if force_reconnect:
                await self._close_links()
                if old_url and not old_url.startswith("http://127.0.0.1:"):
                    if await self._probe_url(old_url, old_mjpeg, old_transport):
                        return self._http  # type: ignore[return-value]

            udid = os.environ.get("IPHONE_MCP_UDID") or wda_paths.load(wda_paths.WDA_FILE).get("udid")

            # 1. 显式固定地址
            if manual := os.environ.get("IPHONE_MCP_WDA_URL"):
                mjpeg = os.environ.get("IPHONE_AGENT_MJPEG_URL")
                if await self._probe_url(manual.rstrip("/"), mjpeg, f"fixed ({manual})"):
                    return self._http  # type: ignore[return-value]

            # 2. 优先 USB usbmux 直连转发（~15ms 发现，线缆直通极低 RTT，支持 8100 + 9100）
            for dev in await usbmux_devices_all():
                if udid and dev.serial != udid:
                    continue
                if dev.connection_type != "USB":
                    continue
                wda_fwd = LocalForwarder(lambda s=dev.serial: usbmux_connect(s, "USB", WDA_PORT))
                mjpeg_fwd = LocalForwarder(lambda s=dev.serial: usbmux_connect(s, "USB", MJPEG_PORT_DEFAULT))
                try:
                    p8100 = await wda_fwd.start()
                    p9100 = await mjpeg_fwd.start()
                    if await self._probe_url(f"http://127.0.0.1:{p8100}", f"http://127.0.0.1:{p9100}", "USB (usbmux)"):
                        self._wda_fwd = wda_fwd
                        self._mjpeg_fwd = mjpeg_fwd
                        asyncio.create_task(self.refresh_live_apps())
                        return self._http  # type: ignore[return-value]
                except Exception:
                    pass
                await wda_fwd.stop()
                await mjpeg_fwd.stop()

            # 3. Xcode CoreDevice 加密隧道（同时支持 USB 和 Wi-Fi）
            for dev in await coredevice_devices():
                if udid and dev.get("udid") != udid:
                    continue
                if dev.get("tunnelState") == "connected" and dev.get("tunnelIPAddress"):
                    host = url_host(dev["tunnelIPAddress"])
                    via = "USB" if dev.get("transportType") == "wired" else "Wi-Fi"
                    if await self._probe_url(
                        f"http://{host}:{WDA_PORT}",
                        f"http://{host}:{MJPEG_PORT_DEFAULT}",
                        f"{via} (CoreDevice tunnel)",
                    ):
                        asyncio.create_task(self.refresh_live_apps())
                        return self._http  # type: ignore[return-value]

            raise RuntimeError("未连接到真机 WDA，请先执行 `./src/iphone_driver.py start`（或点击页面启动按钮）")

    async def start_wda(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            await self.ensure_connected()
        except RuntimeError:
            try:
                msg = await asyncio.wait_for(wda_srv.iphone_start_agent(), timeout=110.0)
            except asyncio.TimeoutError:
                return {
                    "ok": False,
                    "error": (
                        "启动 Fast WDA 超时（110s）：可能是 macOS CoreDevice 隧道被 VPN/TUN 拦截、"
                        "数据线不稳定或手机未解锁。"
                    ),
                }
            if msg.startswith("Error:"):
                return {"ok": False, "error": msg}
            await self.ensure_connected(force_reconnect=True)
        await self.refresh_live_apps()
        self._last_activity_ts = time.monotonic()
        self._ensure_keep_awake_task()
        return {
            "ok": True,
            "transport": self.transport,
            "fast": self.fast_version,
            "screen": [self.screen_w, self.screen_h],
            "apps_cached": len(self.app_display),
            "keep_awake": self.keep_awake,
            "ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    async def stop_wda(self) -> dict[str, Any]:
        await self.halt()
        # 先通知手机端 WDA 进程主动退出，避免杀掉 xcodebuild 后真机端仍残留旧进程或遮罩
        if self._http is not None:
            with contextlib.suppress(Exception):
                await self._http.get("/wda/shutdown", timeout=1.5)
        await self._close_links()
        message = await wda_srv.iphone_stop_agent()
        return {"ok": not message.startswith("Error:"), "message": message}

    async def fast_json(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        for attempt in range(2):
            client = await self.ensure_connected(force_reconnect=(attempt > 0))
            if not self.fast_version:
                raise RuntimeError("当前真机运行的是未打补丁的标准 WDA，请先运行 `./src/build_fast_wda.py` 重新编译并重启 WDA")
            try:
                agent_runtime.checkpoint()
                options = {}
                if path == "/fast/wait" and payload:
                    options["timeout"] = max(15, min(60, float(payload.get("timeout", 10))) + 3)
                if path == "/fast/batch":
                    options["timeout"] = 95
                r = await client.request(method, path, json=payload, **options)
                if r.status_code >= 400:
                    raise RuntimeError(f"WDA HTTP {r.status_code}，请检查设备后再操作")
                data = r.json()
                val = data.get("value") if isinstance(data, dict) else data
                if isinstance(val, dict):
                    val.setdefault("total_ms", round((time.perf_counter() - t0) * 1000, 1))
                    return val
                return {"ok": r.status_code < 400, "value": val, "total_ms": round((time.perf_counter() - t0) * 1000, 1)}
            except (httpx.HTTPError, ValueError, RuntimeError) as exc:
                if method.upper() != "GET":
                    return {"ok": False, "uncertain": True, "error":
                            f"操作结果未知，已禁止自动重试。请重新观察手机。{type(exc).__name__}: {exc}"}
                if attempt == 0:
                    continue
                raise RuntimeError(f"WDA 通信失败: {exc}") from exc
        raise RuntimeError("WDA unreachable")

    async def device_locked(self, max_age: float = 0.0) -> bool:
        async with self._lock_probe:
            if self._locked is not None and time.monotonic() - self._lock_checked < max_age:
                return self._locked
            res = await self.fast_json("GET", "/wda/locked")
            if not res.get("ok") or not isinstance(res.get("value"), bool):
                raise RuntimeError("无法确认锁屏状态，请检查 WDA 连接")
            self._locked, self._lock_checked = res["value"], time.monotonic()
            return self._locked

    async def refresh_connection(self):
        if self._http and self.fast_version and not self.progress():
            try:
                await self.device_locked(max_age=2.0)
            except Exception:
                self._lock_checked, self._locked = 0.0, None

    async def fast_screen_bytes(self, quality: int = 55, scale: float | None = None, allow_cache: bool = True) -> tuple[bytes, dict[str, str]]:
        # 若 MJPEG 直播流正在运行且内存帧新鲜 (<150ms)，直接 0ms 从内存返回
        if allow_cache and self.latest_jpeg and (time.monotonic() - self.latest_jpeg_ts) < 0.15 and scale is None:
            return self.latest_jpeg, {
                "X-Screen-Width": str(self.screen_w),
                "X-Screen-Height": str(self.screen_h),
                "X-Capture-Ms": "0.1",
                "X-Source": "mjpeg-ram",
            }
        qs = f"?quality={max(10, min(quality, 95))}"
        if scale is not None:
            qs += f"&scale={max(0.1, min(scale, 1.0)):.3f}"
        for attempt in range(2):
            client = await self.ensure_connected(force_reconnect=(attempt > 0))
            try:
                r = await client.get(f"/fast/screen{qs}")
                if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/jpeg"):
                    hdrs = {
                        "X-Screen-Width": r.headers.get("X-Screen-Width", str(self.screen_w)),
                        "X-Screen-Height": r.headers.get("X-Screen-Height", str(self.screen_h)),
                        "X-Capture-Ms": r.headers.get("X-Capture-Ms", "?"),
                        "X-Source": "fast-screen",
                    }
                    return r.content, hdrs
                raise RuntimeError(f"fast/screen error ({r.status_code}): {r.text[:160]}")
            except httpx.HTTPError as exc:
                if attempt == 0:
                    continue
                raise RuntimeError(f"截屏失败: {exc}") from exc
        raise RuntimeError("截屏失败")

    # ---------- MJPEG 实时流按需中继 ----------
    async def subscribe_stream(self) -> asyncio.Queue[bytes]:
        await self.ensure_connected()
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=2)
        self._stream_subscribers.add(q)
        if self._stream_task is None or self._stream_task.done():
            self._stream_task = asyncio.create_task(self._mjpeg_pump())
        return q

    async def unsubscribe_stream(self, q: asyncio.Queue[bytes]) -> None:
        self._stream_subscribers.discard(q)
        if not self._stream_subscribers:
            await self._stop_mjpeg_pump()

    async def _stop_mjpeg_pump(self) -> None:
        task, self._stream_task = self._stream_task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.stream_fps = self.latest_jpeg_ts = 0.0
        self.latest_jpeg = None
        for queue in self._stream_subscribers:
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(b"")
        self._stream_subscribers.clear()

    async def _mjpeg_pump(self) -> None:
        """从 WDA 9100 端口持续拆出 JPEG 帧并广播给所有订阅方（自动丢旧帧保最低延迟）。"""
        while self._stream_subscribers:
            if not self.mjpeg_url:
                await asyncio.sleep(0.5)
                continue
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(6.0, connect=5.0)) as mc:
                    async with mc.stream("GET", self.mjpeg_url) as resp:
                        resp.raise_for_status()
                        buf = bytearray()
                        frame_count = 0
                        fps_t0 = time.monotonic()
                        async for chunk in resp.aiter_bytes(chunk_size=16384):
                            if not self._stream_subscribers:
                                return
                            buf.extend(chunk)
                            if len(buf) > 16000000:
                                raise RuntimeError("MJPEG 数据异常")
                            # 提取完整 JPEG 帧 (FFD8 .. FFD9)
                            while True:
                                soi = buf.find(b"\xff\xd8")
                                if soi == -1:
                                    if len(buf) > 131072:
                                        buf.clear()
                                    break
                                if soi > 0:
                                    del buf[:soi]
                                eoi = buf.find(b"\xff\xd9", 2)
                                if eoi == -1:
                                    break
                                frame = bytes(buf[: eoi + 2])
                                del buf[: eoi + 2]
                                self.latest_jpeg = frame
                                self.latest_jpeg_ts = time.monotonic()
                                frame_count += 1
                                dt = self.latest_jpeg_ts - fps_t0
                                if dt >= 1.0:
                                    self.stream_fps = round(frame_count / dt, 1)
                                    frame_count = 0
                                    fps_t0 = self.latest_jpeg_ts
                                for q in list(self._stream_subscribers):
                                    if q.full():
                                        with contextlib.suppress(asyncio.QueueEmpty):
                                            q.get_nowait()
                                    with contextlib.suppress(asyncio.QueueFull):
                                        q.put_nowait(frame)
            except asyncio.CancelledError:
                return
            except Exception:
                self.stream_fps = 0.0
                await asyncio.sleep(0.6)

    # ---------- 多后端路由 (auto | wda | mirror | usb) 与视觉 OCR ----------
    async def mirror_status(self) -> dict[str, Any]:
        ms = await run_vision_cmd("mirror", "status", "--w", str(self.screen_w), "--h", str(self.screen_h))
        self._last_mirror_running = bool(ms.get("ok") and ms.get("running"))
        if self._http is not None:
            self._last_active_backend = "wda"
        elif self._last_mirror_running:
            self._last_active_backend = "mirror"
        else:
            self._last_active_backend = "none"
        return ms

    async def resolve_backend(self, requested: str | None = None, *, allow_usb: bool = False) -> str:
        req = str(requested or "auto").strip().lower()
        if req == "usb" and not allow_usb:
            raise RuntimeError("USB 捕获仅支持读取画面")
        if req in ("wda", "mirror", "usb"):
            return req
        if req != "auto":
            raise RuntimeError(f"不支持的 backend: {req}（可选 auto|wda|mirror|usb）")
        if self._http is not None and self.fast_version:
            self._last_active_backend = "wda"
            return "wda"
        ms = await self.mirror_status()
        if ms.get("ok") and ms.get("running"):
            self._last_active_backend = "mirror"
            return "mirror"
        try:
            await self.ensure_connected()
            self._last_active_backend = "wda"
            return "wda"
        except RuntimeError as exc:
            if allow_usb:
                ud = await run_vision_cmd("usb-devices")
                if ud.get("ok") and int(ud.get("ios_screen_count") or 0) > 0:
                    self._last_active_backend = "usb"
                    return "usb"
            raise RuntimeError(
                "未检测到可用控制后端：请先打开 macOS『iPhone 镜像』(iPhone Mirroring，免 WDA 零遮罩)，"
                "或运行 `./src/iphone_driver.py start` 启动 Fast WDA。"
            ) from exc

    async def _capture_via_vision(
        self,
        backend: str,
        quality: int = 75,
        out_path: str | None = None,
    ) -> tuple[bytes, dict[str, str]]:
        t0 = time.perf_counter()
        tmp_path: Path | None = None
        if out_path:
            target = Path(out_path)
            if not target.is_absolute():
                target = PROJECT_ROOT / target
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            fd, raw = tempfile.mkstemp(prefix=f"iphone_{backend}_", suffix=".jpg")
            os.close(fd)
            tmp_path = Path(raw)
            target = tmp_path

        q_float = max(0.1, min(quality / 100.0, 1.0))
        try:
            if backend == "mirror":
                res = await run_vision_cmd(
                    "mirror",
                    "capture",
                    "--out",
                    str(target),
                    "--w",
                    str(self.screen_w),
                    "--h",
                    str(self.screen_h),
                    "--quality",
                    f"{q_float:.2f}",
                )
            else:
                res = await run_vision_cmd(
                    "usb-capture",
                    "--out",
                    str(target),
                    "--w",
                    str(self.screen_w),
                    "--h",
                    str(self.screen_h),
                    "--quality",
                    f"{q_float:.2f}",
                )
            if not res.get("ok"):
                raise RuntimeError(str(res.get("error") or f"{backend} capture failed"))
            jpeg = target.read_bytes()
            hdrs = {
                "X-Screen-Width": str(self.screen_w),
                "X-Screen-Height": str(self.screen_h),
                "X-Capture-Ms": str(res.get("ms", round((time.perf_counter() - t0) * 1000, 1))),
                "X-Source": backend,
            }
            return jpeg, hdrs
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink()

    async def capture_screen_bytes(
        self,
        backend: str | None = None,
        quality: int = 55,
        scale: float | None = None,
        allow_cache: bool = True,
    ) -> tuple[bytes, dict[str, str]]:
        be = await self.resolve_backend(backend, allow_usb=True)
        if be == "wda":
            return await self.fast_screen_bytes(quality=quality, scale=scale, allow_cache=allow_cache)
        return await self._capture_via_vision(be, quality=max(quality, 60))

    async def run_ocr(
        self,
        *,
        path: str | None = None,
        fast: bool = False,
        backend: str | None = None,
        langs: list[str] | None = None,
        quality: int = 75,
        fresh: bool = True,
        out_path: str | None = None,
        w: int | None = None,
        h: int | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        if path:
            img_path = Path(path)
            if not img_path.is_absolute():
                img_path = PROJECT_ROOT / img_path
            orient = 1
            if img_path.exists() and img_path.suffix.lower() in (".jpg", ".jpeg"):
                with contextlib.suppress(Exception):
                    orient = _jpeg_exif_orientation(img_path.read_bytes())
            sw = int(w) if w else (max(self.screen_w, self.screen_h) if orient in (6, 8) else self.screen_w)
            sh = int(h) if h else (min(self.screen_w, self.screen_h) if orient in (6, 8) else self.screen_h)
            res = await self.ocr_daemon.ocr(
                path=str(img_path),
                w=sw,
                h=sh,
                fast=fast,
                langs=langs,
            )
            res.setdefault("source", "file")
            res.setdefault("backend", "file")
            res["exif_orientation"] = orient
            res["w"] = sw
            res["h"] = sh
            res["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            return res

        be = await self.resolve_backend(backend, allow_usb=True)
        mode_flag = "--fast" if fast else "--accurate"
        if be in ("mirror", "usb"):
            args: list[str] = ["mirror", "capture"] if be == "mirror" else ["usb-capture"]
            args += ["--ocr", mode_flag, "--w", str(w or self.screen_w), "--h", str(h or self.screen_h)]
            if out_path:
                op = Path(out_path)
                if not op.is_absolute():
                    op = PROJECT_ROOT / op
                op.parent.mkdir(parents=True, exist_ok=True)
                args += ["--out", str(op)]
            res = await run_vision_cmd(*args, timeout=30.0)
            res.setdefault("backend", be)
            res.setdefault("source", be)
            res["exif_orientation"] = 1
            res["w"] = int(w or self.screen_w)
            res["h"] = int(h or self.screen_h)
            res["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            return res

        # WDA 截屏 -> 自动检测 EXIF 横屏旋转 -> base64 直送常驻 ocr-daemon（零磁盘 I/O）
        jpeg, hdrs = await self.fast_screen_bytes(quality=quality, allow_cache=not fresh)
        if out_path:
            op = Path(out_path)
            if not op.is_absolute():
                op = PROJECT_ROOT / op
            op.parent.mkdir(parents=True, exist_ok=True)
            op.write_bytes(jpeg)
        orient = _jpeg_exif_orientation(jpeg)
        self._last_exif_orientation = orient
        raw_w = int(hdrs.get("X-Screen-Width") or self.screen_w)
        raw_h = int(hdrs.get("X-Screen-Height") or self.screen_h)
        if w is not None and h is not None:
            sw, sh = int(w), int(h)
        elif orient in (6, 8):
            sw, sh = max(raw_w, raw_h), min(raw_w, raw_h)
        else:
            sw, sh = raw_w, raw_h
        b64 = base64.b64encode(jpeg).decode("ascii")
        res = await self.ocr_daemon.ocr(b64=b64, w=sw, h=sh, fast=fast, langs=langs)
        res["backend"] = "wda"
        res["source"] = hdrs.get("X-Source", "fast-screen")
        res["capture_ms"] = hdrs.get("X-Capture-Ms")
        res["exif_orientation"] = orient
        res["w"] = sw
        res["h"] = sh
        res["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return res

    async def game_look(self, payload: dict[str, Any]) -> dict[str, Any]:
        """单次获取横屏/游戏正立截屏 + 可选 100pt 标尺网格 + 常驻热身 OCR。"""
        t0 = time.perf_counter()
        quality = int(payload.get("quality", 65))
        want_grid = bool(payload.get("grid", True))
        want_ocr = bool(payload.get("ocr", True))
        fast_ocr = bool(payload.get("fast", False))
        out_raw = payload.get("out_path") or ".scratch/jcc/frame.jpg"
        grid_raw = payload.get("grid_path") or ".scratch/jcc/grid.jpg"
        frame_path = Path(str(out_raw))
        if not frame_path.is_absolute():
            frame_path = PROJECT_ROOT / frame_path
        grid_path: Path | None = None
        if want_grid:
            grid_path = Path(str(grid_raw))
            if not grid_path.is_absolute():
                grid_path = PROJECT_ROOT / grid_path

        jpeg, hdrs = await self.fast_screen_bytes(quality=quality, allow_cache=False)
        capture_ms = hdrs.get("X-Capture-Ms")
        orient = _jpeg_exif_orientation(jpeg)
        self._last_exif_orientation = orient
        raw_w = int(hdrs.get("X-Screen-Width") or self.screen_w)
        raw_h = int(hdrs.get("X-Screen-Height") or self.screen_h)
        w, h = (max(raw_w, raw_h), min(raw_w, raw_h)) if orient in (6, 8) else (raw_w, raw_h)

        grid_ok = False
        try:
            grid_ok = await asyncio.to_thread(_save_upright_and_grid, jpeg, frame_path, grid_path, w, h)
        except Exception:
            frame_path.parent.mkdir(parents=True, exist_ok=True)
            frame_path.write_bytes(jpeg)
            grid_path = None

        items: list[dict[str, Any]] = []
        ocr_ms: float | None = None
        ocr_err: str | None = None
        if want_ocr:
            b64 = base64.b64encode(jpeg).decode("ascii")
            ocr_res = await self.ocr_daemon.ocr(b64=b64, w=w, h=h, fast=fast_ocr)
            if ocr_res.get("ok"):
                ocr_ms = ocr_res.get("ms")
                for it in ocr_res.get("items") or []:
                    items.append({
                        "text": it.get("text", ""),
                        "lx": round(float(it.get("cx", 0)), 1),
                        "ly": round(float(it.get("cy", 0)), 1),
                        "w": round(float(it.get("w", 0)), 1),
                        "h": round(float(it.get("h", 0)), 1),
                    })
            else:
                ocr_err = str(ocr_res.get("error") or "ocr failed")

        out: dict[str, Any] = {
            "ok": True,
            "orient": orient,
            "w": w,
            "h": h,
            "frame_path": str(frame_path),
            "grid_path": str(grid_path) if (grid_ok and grid_path is not None) else None,
            "capture_ms": float(capture_ms) if capture_ms and str(capture_ms).replace(".", "", 1).isdigit() else capture_ms,
            "ocr_ms": ocr_ms,
            "items": items,
            "total_ms": round((time.perf_counter() - t0) * 1000, 1),
        }
        if ocr_err:
            out["ocr_error"] = ocr_err
        return out

    @staticmethod
    def _match_ocr_items(items: list[dict[str, Any]], query: str, exact: bool = False) -> list[dict[str, Any]]:
        q = query.strip().lower()
        if exact:
            return [it for it in items if str(it.get("text", "")).strip().lower() == q]
        return [it for it in items if q in str(it.get("text", "")).lower()]

    async def ocr_tap(self, payload: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        target = str(payload["text"])
        exact = bool(payload.get("exact", False))
        idx = int(payload.get("index", 0))
        fast = bool(payload.get("fast", False))
        req_be = payload.get("backend")

        ocr_res = await self.run_ocr(
            path=payload.get("path"),
            fast=fast,
            backend=req_be,
            langs=payload.get("langs"),
            fresh=bool(payload.get("fresh", True)),
        )
        if not ocr_res.get("ok"):
            return ocr_res

        items = ocr_res.get("items") or []
        matches = self._match_ocr_items(items, target, exact=exact)
        if not matches:
            return {
                "ok": False,
                "error": f"OCR 未找到文字: {target!r}",
                "backend": ocr_res.get("backend"),
                "ocr_ms": ocr_res.get("ms"),
                "count": len(items),
                "visible_text": str(ocr_res.get("text") or "")[:400],
                "total_ms": round((time.perf_counter() - t0) * 1000, 1),
            }
        if idx < 0 or idx >= len(matches):
            return {
                "ok": False,
                "error": f"OCR 匹配到 {len(matches)} 项，但 index={idx} 越界",
                "matches": matches,
                "total_ms": round((time.perf_counter() - t0) * 1000, 1),
            }

        chosen = matches[idx]
        tap_be_req = req_be if req_be in ("wda", "mirror") else (
            ocr_res.get("backend") if ocr_res.get("backend") in ("wda", "mirror") else "auto"
        )
        tap_be = await self.resolve_backend(tap_be_req)
        if tap_be not in ("wda", "mirror"):
            tap_be = await self.resolve_backend("auto")

        tap_payload: dict[str, Any] = {
            "action": "tap",
            "x": float(chosen["cx"]),
            "y": float(chosen["cy"]),
            "gesture": payload.get("gesture", "tap"),
            "hold_ms": payload.get("hold_ms", 20),
            "hold_seconds": payload.get("hold_seconds", 0.8),
            "count": payload.get("count", 1),
            "backend": tap_be,
        }
        orient = int(ocr_res.get("exif_orientation") or 1)
        if tap_be == "wda" and orient in (6, 8):
            tap_payload["coord_space"] = "landscape"
            tap_payload["orient"] = orient
        tap_res = await self.dispatch(tap_payload, _record=False)
        return {
            "ok": bool(tap_res.get("ok", False)),
            "tapped": chosen,
            "matched_count": len(matches),
            "backend": tap_be,
            "ocr_ms": ocr_res.get("ms"),
            "tap_result": tap_res,
            "total_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    async def ocr_wait(self, payload: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        target = str(payload["text"])
        timeout = float(payload.get("timeout", 10.0))
        gone = bool(payload.get("gone", False))
        exact = bool(payload.get("exact", False))
        fast = bool(payload.get("fast", False))
        poll_interval = float(payload.get("poll_interval", 0.25))
        req_be = payload.get("backend")

        deadline = time.monotonic() + max(0.0, timeout)
        polls = 0
        last_res: dict[str, Any] = {}
        while True:
            polls += 1
            ocr_res = await self.run_ocr(
                fast=fast,
                backend=req_be,
                langs=payload.get("langs"),
                fresh=True,
            )
            last_res = ocr_res
            if not ocr_res.get("ok"):
                return {**ocr_res, "polls": polls, "total_ms": round((time.perf_counter() - t0) * 1000, 1)}
            matches = self._match_ocr_items(ocr_res.get("items") or [], target, exact=exact)
            found = bool(matches)
            if (not gone and found) or (gone and not found):
                return {
                    "ok": True,
                    "found": found,
                    "gone": gone,
                    "text": target,
                    "match": matches[0] if matches else None,
                    "polls": polls,
                    "backend": ocr_res.get("backend"),
                    "total_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "ok": False,
                    "found": found,
                    "gone": gone,
                    "text": target,
                    "error": f"OCR 等待超时 ({timeout:.1f}s): {'未消失' if gone else '未出现'} {target!r}",
                    "polls": polls,
                    "backend": ocr_res.get("backend"),
                    "visible_text": str(ocr_res.get("text") or "")[:400],
                    "total_ms": round((time.perf_counter() - t0) * 1000, 1),
                }
            await asyncio.sleep(min(poll_interval, remaining))

    async def _mirror_action(self, sub: str, payload: dict[str, Any]) -> dict[str, Any]:
        fg_flag = ["--foreground"] if payload.get("foreground") else []
        wh_flags = ["--w", str(self.screen_w), "--h", str(self.screen_h)]
        if sub == "status":
            return await self.mirror_status()
        if sub == "capture":
            args = ["mirror", "capture", *wh_flags]
            if out := payload.get("out"):
                op = Path(str(out))
                if not op.is_absolute():
                    op = PROJECT_ROOT / op
                op.parent.mkdir(parents=True, exist_ok=True)
                args += ["--out", str(op)]
            if payload.get("ocr"):
                args.append("--ocr")
                args.append("--fast" if payload.get("fast") else "--accurate")
            if payload.get("no_crop"):
                args.append("--no-crop")
            if payload.get("quality") is not None:
                q = float(payload["quality"])
                if q > 1.0:
                    q = q / 100.0
                args += ["--quality", f"{max(0.1, min(q, 1.0)):.2f}"]
            return await run_vision_cmd(*args, timeout=30.0)
        if sub == "tap":
            x = str(float(payload["x"]))
            y = str(float(payload["y"]))
            gesture = payload.get("gesture", "tap")
            count = 2 if gesture == "double" else int(payload.get("count", 1))
            res: dict[str, Any] = {"ok": False}
            for i in range(max(1, count)):
                agent_runtime.checkpoint()
                res = await run_vision_cmd("mirror", "tap", x, y, *wh_flags, *fg_flag)
                if not res.get("ok"):
                    return res
                if i + 1 < count:
                    await asyncio.sleep(0.08)
            res["backend"] = "mirror"
            return res
        if sub == "swipe":
            if sys_panel := payload.get("system"):
                sw, sh = self.screen_w, self.screen_h
                if sys_panel == "notification_center":
                    x1, y1, x2, y2, dur = sw * 0.3, 2.0, sw * 0.3, sh * 0.6, 280.0
                else:
                    x1, y1, x2, y2, dur = sw - 24.0, 2.0, sw - 24.0, sh * 0.35, 280.0
            elif "points" in payload and payload["points"]:
                pts = payload["points"]
                x1, y1 = float(pts[0][0]), float(pts[0][1])
                x2, y2 = float(pts[-1][0]), float(pts[-1][1])
                dur = float(pts[-1][2]) if len(pts[-1]) >= 3 and pts[-1][2] else float(payload.get("duration_ms", 200))
            else:
                x1 = float(payload["x1"])
                y1 = float(payload["y1"])
                x2 = float(payload["x2"])
                y2 = float(payload["y2"])
                dur = float(payload.get("duration_ms", 200))
            steps_val = int(payload.get("steps", 16))
            res = await run_vision_cmd(
                "mirror",
                "swipe",
                str(x1),
                str(y1),
                str(x2),
                str(y2),
                str(int(dur)),
                *wh_flags,
                "--steps",
                str(steps_val),
                *fg_flag,
            )
            res["backend"] = "mirror"
            return res
        if sub == "scroll":
            if "dx" in payload or "dy" in payload:
                dx = int(payload.get("dx", 0))
                dy = int(payload.get("dy", 0))
            else:
                direction = str(payload.get("direction", "down")).lower()
                amount = float(payload.get("amount", 0.5))
                if direction == "down":
                    dx, dy = 0, -int(round(360 * amount))
                elif direction == "up":
                    dx, dy = 0, int(round(360 * amount))
                elif direction == "right":
                    dx, dy = -int(round(240 * amount)), 0
                elif direction == "left":
                    dx, dy = int(round(240 * amount)), 0
                else:
                    return {"ok": False, "error": f"未知滚动方向: {direction}"}
            at_x = str(payload.get("x", self.screen_w * 0.5))
            at_y = str(payload.get("y", self.screen_h * 0.5))
            res = await run_vision_cmd(
                "mirror",
                "scroll",
                str(dx),
                str(dy),
                "--x",
                at_x,
                "--y",
                at_y,
                *wh_flags,
                *fg_flag,
            )
            res["backend"] = "mirror"
            return res
        if sub == "type":
            txt = str(payload.get("text", ""))
            res = {"ok": True, "backend": "mirror"}
            if txt:
                res = await run_vision_cmd("mirror", "type", txt, *fg_flag)
                res["backend"] = "mirror"
                if not res.get("ok"):
                    return res
            if payload.get("submit"):
                kres = await run_vision_cmd("mirror", "key", "enter", *fg_flag)
                res["submit"] = kres
                res["ok"] = bool(res.get("ok") and kres.get("ok"))
            return res
        if sub == "key":
            raw_k = str(payload.get("key") or payload.get("button") or "home").strip().lower()
            mapped = MIRROR_KEY_MAP.get(raw_k)
            if not mapped:
                return {"ok": False, "error": f"mirror 后端不支持按键: {raw_k!r}"}
            res = await run_vision_cmd("mirror", "key", mapped, *fg_flag)
            res["backend"] = "mirror"
            return res
        return {"ok": False, "error": f"未知 mirror 子动作: {sub}"}

    async def _run_skill(self, payload: dict[str, Any]) -> dict[str, Any]:
        target = payload.get("skill") if payload.get("skill") is not None else payload.get("name")
        if not target:
            return {"ok": False, "error": "skill_run 需要提供 name 或 skill"}
        params = payload.get("params") or {}
        start_step = int(payload.get("start_step", 0))
        req_be = payload.get("backend")

        try:
            active_be = await self.resolve_backend(req_be)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        loop = asyncio.get_running_loop()

        def _call(coro: Any, timeout: float = 60.0) -> dict[str, Any]:
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            try:
                return future.result(timeout=timeout)
            except TimeoutError:
                future.cancel()
                raise RuntimeError("技能步骤超时，结果未知，已停止")

        def executor(step: dict[str, Any]) -> dict[str, Any]:
            agent_runtime.checkpoint()
            op = step.get("op")
            extra = {k: v for k, v in step.items() if k not in ("op", "expect", "expect_not", "optional", "retries", "wait_ms", "via", "case_sensitive")}
            if op == "deeplink":
                p = {"action": "go", "target": step.get("target"), "query": step.get("query"), "backend": active_be}
            elif op == "shortcut":
                p = {"action": "shortcut", "name": step.get("name") or step.get("target"), "text": step.get("text"), "backend": active_be}
            elif op == "open":
                app = step.get("app") or step.get("bundleId") or step.get("target")
                p = {"action": "open", "app": app, "backend": active_be}
            elif op == "url":
                p = {"action": "url", "url": step.get("url"), "backend": active_be}
            elif op == "key":
                p = {"action": "key", "button": step.get("button") or step.get("key") or "home", "backend": active_be}
            elif op in ("tap", "tap_text", "ocr_tap", "swipe", "scroll", "type", "wait"):
                p = {"action": op, **extra, "backend": active_be}
            else:
                return {"ok": False, "error": f"Unsupported skill op: {op}"}
            timeout = float(step.get("timeout", 15.0)) + 15.0 if op in ("wait", "ocr_tap") else 45.0
            return _call(self.dispatch(p, _record=False), timeout=timeout)

        def observer(mode: str = "auto") -> str:
            agent_runtime.checkpoint()
            use_ocr = (mode == "ocr") or (active_be == "mirror")
            if use_ocr:
                res = _call(self.run_ocr(fast=False, backend=active_be, fresh=True), timeout=30.0)
            else:
                res = _call(self.dispatch({"action": "tree", "max_lines": 250, "backend": "wda", "json": True}, _record=False), timeout=20.0)
            if not res.get("ok"):
                raise RuntimeError(res.get("error") or "读取界面失败")
            if res.get("elements"):
                return "\n".join(str(row[k]) for row in res["elements"] for k in ("l", "v") if row.get(k))
            return str(res.get("text") or res.get("tree") or "")

        batch_exec = None
        if payload.get("native_batch") and active_be == "wda" and self.fast_version:
            def batch_exec(steps: list[dict[str, Any]]) -> dict[str, Any]:
                return _call(
                    self.dispatch({"action": "batch", "steps": steps, "stop_on_error": True, "backend": "wda"}, _record=False),
                    timeout=90.0,
                )

        runner = skill_engine.SkillRunner(
            executor=executor,
            observer=observer,
            batch_executor=batch_exec,
            sleep_fn=agent_runtime.current.get().sleep_sync if agent_runtime.current.get() else time.sleep,
            default_wait_timeout=float(payload.get("wait_timeout", 5.0)),
            poll_interval=float(payload.get("poll_interval", 0.25)),
        )
        try:
            res = await asyncio.to_thread(runner.run, target, params, start_step=start_step)
        except Exception as exc:
            return {"ok": False, "error": str(exc), "error_type": type(exc).__name__, "backend": active_be}
        if isinstance(res, dict):
            res.setdefault("backend", active_be)
        return res

    def _record_event(self, action: str, payload: dict[str, Any], res: dict[str, Any]) -> None:
        if not self._recording_active or self._recorder is None or action not in RECORDED_ACTIONS:
            return
        with contextlib.suppress(Exception):
            rec_op = action
            rec_params = {k: v for k, v in payload.items() if k not in ("action", "backend")}
            if action == "go":
                resolved = res.get("resolved") if isinstance(res, dict) else None
                if isinstance(resolved, dict) and resolved.get("key") and resolved.get("key") not in ("raw_url", "shortcut"):
                    rec_op = "deeplink"
                    rec_params = {"target": resolved["key"]}
                    if resolved.get("query"):
                        rec_params["query"] = resolved["query"]
                elif isinstance(resolved, dict) and resolved.get("kind") == "shortcut":
                    rec_op = "shortcut"
                    rec_params = {"name": resolved.get("name") or ""}
                    if resolved.get("text") is not None:
                        rec_params["text"] = resolved["text"]
                elif isinstance(res, dict) and res.get("url"):
                    rec_op = "url"
                    rec_params = {"url": res["url"]}
            self._recorder.record(
                rec_op,
                rec_params,
                ok=bool(res.get("ok", False)),
                error=str(res["error"]) if not res.get("ok") and res.get("error") else None,
                ms=float(res.get("total_ms") or res.get("ms") or 0) or None,
            )

    def _recording_status(self) -> dict[str, Any]:
        rec = self._recorder
        path = rec.path if rec is not None else self._last_trace_path
        events: list[dict[str, Any]] = []
        if path is not None and path.exists():
            with contextlib.suppress(Exception):
                events = skill_engine.load_trace(path)
        count = len(events)
        return {
            "ok": True,
            "active": self._recording_active,
            "recording": self._recording_active,
            "session": rec.session if rec is not None else None,
            "path": str(path) if path is not None else None,
            "count": count,
            "event_count": count,
            "events": events[-100:],
        }

    async def _open_via_mirror_spotlight(self, app: str) -> dict[str, Any]:
        """在免 WDA 的 iPhone Mirroring 模式下，通过 Cmd+3 Spotlight -> 输入应用名 -> 回车启动 App。"""
        label = app.strip()
        if "." in label and " " not in label and label in self.app_display:
            label = self.app_display[label]
        k1 = await run_vision_cmd("mirror", "key", "spotlight")
        if not k1.get("ok"):
            return {"ok": False, "backend": "mirror", "step": "spotlight", "error": k1.get("error") or "spotlight failed"}
        await asyncio.sleep(0.35)
        agent_runtime.checkpoint()
        t_res = await run_vision_cmd("mirror", "type", label)
        if not t_res.get("ok"):
            return {"ok": False, "backend": "mirror", "step": "type", "error": t_res.get("error") or "type failed"}
        await asyncio.sleep(0.45)
        agent_runtime.checkpoint()
        k2 = await run_vision_cmd("mirror", "key", "enter")
        return {
            "ok": bool(k2.get("ok")),
            "backend": "mirror",
            "via": "spotlight",
            "app": label,
            "error": k2.get("error") if not k2.get("ok") else None,
        }

    async def run_bench(self, backend: str | None = None) -> dict[str, Any]:
        """运行结构化实机/本地延迟基准（供 CLI 与 Studio 遥测卡片复用）。"""
        t_start = time.perf_counter()
        report: dict[str, Any] = {"ok": True, "metrics": {}}
        try:
            be = await self.resolve_backend(backend, allow_usb=True)
        except Exception as exc:
            return {"ok": False, "error": str(exc), "metrics": {}}
        report["backend"] = be

        if be == "wda":
            pings: list[float] = []
            for _ in range(5):
                t0 = time.perf_counter()
                r = await self.fast_json("GET", "/fast/ping")
                if not r.get("ok"):
                    return {"ok": False, "error": f"ping failed: {r}"}
                pings.append((time.perf_counter() - t0) * 1000)
            report["metrics"]["ping"] = {
                "min_ms": round(min(pings), 1),
                "avg_ms": round(sum(pings) / len(pings), 1),
                "max_ms": round(max(pings), 1),
            }

            scrs_e2e: list[float] = []
            scrs_dev: list[float] = []
            sizes: list[int] = []
            last_jpeg: bytes | None = None
            for _ in range(3):
                t0 = time.perf_counter()
                jpeg, hdrs = await self.fast_screen_bytes(quality=55, allow_cache=False)
                scrs_e2e.append((time.perf_counter() - t0) * 1000)
                with contextlib.suppress(ValueError):
                    scrs_dev.append(float(hdrs.get("X-Capture-Ms", 0)))
                sizes.append(len(jpeg))
                last_jpeg = jpeg
            report["metrics"]["screen"] = {
                "avg_e2e_ms": round(sum(scrs_e2e) / len(scrs_e2e), 1),
                "avg_device_ms": round(sum(scrs_dev) / len(scrs_dev), 1) if scrs_dev else None,
                "avg_kb": round((sum(sizes) / len(sizes)) / 1024, 1),
            }

            trees_e2e: list[float] = []
            trees_dev: list[float] = []
            cnt = 0
            for _ in range(3):
                t0 = time.perf_counter()
                r = await self.fast_json("GET", "/fast/tree?max=250&json=0")
                trees_e2e.append((time.perf_counter() - t0) * 1000)
                trees_dev.append(float(r.get("ms", 0)))
                cnt = int(r.get("count", 0))
            report["metrics"]["tree"] = {
                "count": cnt,
                "avg_e2e_ms": round(sum(trees_e2e) / len(trees_e2e), 1),
                "avg_device_ms": round(sum(trees_dev) / len(trees_dev), 1),
            }

            if last_jpeg is not None:
                b64 = base64.b64encode(last_jpeg).decode("ascii")
                ocr_acc = await self.ocr_daemon.ocr(b64=b64, w=self.screen_w, h=self.screen_h, fast=False)
                ocr_fast = await self.ocr_daemon.ocr(b64=b64, w=self.screen_w, h=self.screen_h, fast=True)
                report["metrics"]["ocr"] = {
                    "accurate_ms": ocr_acc.get("ms"),
                    "accurate_items": ocr_acc.get("count"),
                    "fast_ms": ocr_fast.get("ms"),
                    "fast_items": ocr_fast.get("count"),
                }
        else:
            t0 = time.perf_counter()
            ocr_acc = await self.run_ocr(fast=False, backend=be, fresh=True)
            acc_e2e = round((time.perf_counter() - t0) * 1000, 1)
            t1 = time.perf_counter()
            ocr_fast = await self.run_ocr(fast=True, backend=be, fresh=True)
            fast_e2e = round((time.perf_counter() - t1) * 1000, 1)
            report["metrics"]["ocr"] = {
                "accurate_ms": ocr_acc.get("ms"),
                "accurate_e2e_ms": acc_e2e,
                "accurate_items": ocr_acc.get("count"),
                "fast_ms": ocr_fast.get("ms"),
                "fast_e2e_ms": fast_e2e,
                "fast_items": ocr_fast.get("count"),
            }
        report["total_ms"] = round((time.perf_counter() - t_start) * 1000, 1)
        return report

    # ---------- 高层便捷动作 & DSL 编译 ----------
    def compile_dsl(self, dsl: str) -> tuple[list[dict[str, Any]], str]:
        """把快捷一行指令编译成 on-device /fast/batch 步骤列表。"""
        steps: list[dict[str, Any]] = []
        finish = "none"
        raw_cmds: list[str] = []
        for line in dsl.splitlines():
            for part in line.split(";"):
                s = part.strip()
                if s and not s.startswith("#"):
                    raw_cmds.append(s)

        for cmd in raw_cmds:
            toks = shlex.split(cmd)
            if not toks:
                continue
            op = toks[0].lower()
            args = toks[1:]
            if op in {"open", "launch"} and args:
                target = args[0]
                if target.lower() in SETTINGS_URLS:
                    steps.append({"op": "url", "url": SETTINGS_URLS[target.lower()]})
                else:
                    steps.append({"op": "launch", "bundleId": self.resolve_app(target)})
            elif op == "url" and args:
                steps.append({"op": "url", "url": args[0]})
            elif op == "shortcut" and args:
                name = urllib.parse.quote(args[0])
                u = f"shortcuts://run-shortcut?name={name}"
                if len(args) > 1:
                    u += "&input=text&text=" + urllib.parse.quote(" ".join(args[1:]))
                steps.append({"op": "url", "url": u})
            elif op == "tap" and len(args) >= 2:
                st: dict[str, Any] = {"op": "tap", "x": float(args[0]), "y": float(args[1])}
                if len(args) >= 3:
                    st["hold_ms"] = float(args[2])
                steps.append(st)
            elif op == "dtap" and len(args) >= 2:
                steps.append({"op": "tap", "x": float(args[0]), "y": float(args[1]), "count": 2})
            elif op == "long" and len(args) >= 2:
                hold = float(args[2]) if len(args) >= 3 else 800.0
                steps.append({"op": "tap", "x": float(args[0]), "y": float(args[1]), "hold_ms": hold})
            elif op in {"tap-text", "click", "tt"} and args:
                exact = "--exact" in args
                idx = 0
                clean_parts: list[str] = []
                i = 0
                while i < len(args):
                    if args[i] == "--exact":
                        i += 1
                    elif args[i] in ("-i", "--index") and i + 1 < len(args):
                        idx = int(args[i + 1])
                        i += 2
                    else:
                        clean_parts.append(args[i])
                        i += 1
                steps.append({"op": "tap_text", "text": " ".join(clean_parts), "exact": exact, "index": idx})
            elif op == "swipe" and len(args) >= 4:
                dur = float(args[4]) if len(args) >= 5 else 200.0
                steps.append({
                    "op": "swipe",
                    "x1": float(args[0]),
                    "y1": float(args[1]),
                    "x2": float(args[2]),
                    "y2": float(args[3]),
                    "duration_ms": dur,
                })
            elif op == "scroll":
                direction = args[0] if args else "down"
                amount = float(args[1]) if len(args) >= 2 else 0.5
                steps.append({"op": "scroll", "direction": direction, "amount": amount})
            elif op == "type" and args:
                submit = "--submit" in args
                text_parts = [t for t in args if t != "--submit"]
                steps.append({"op": "type", "text": " ".join(text_parts), "submit": submit})
            elif op == "home":
                steps.append({"op": "key", "button": "home"})
            elif op == "key":
                steps.append({"op": "key", "button": args[0] if args else "home"})
            elif op == "wait" and args:
                gone = "--gone" in args
                exact = "--exact" in args
                timeout = 10.0
                clean_parts = []
                i = 0
                while i < len(args):
                    if args[i] in ("--gone", "--exact"):
                        i += 1
                    elif args[i] in ("-t", "--timeout") and i + 1 < len(args):
                        timeout = float(args[i + 1])
                        i += 2
                    else:
                        clean_parts.append(args[i])
                        i += 1
                steps.append({"op": "wait", "text": " ".join(clean_parts), "gone": gone, "exact": exact, "timeout": timeout})
            elif op == "sleep" and args:
                steps.append({"op": "sleep", "ms": float(args[0])})
            elif op == "tree":
                finish = "tree"
            else:
                raise RuntimeError(f"无法解析 DSL 指令: {cmd}")
        return steps, finish

    def _map_path(self, points, orient):
        orient = int(orient or (self._last_exif_orientation if self._last_exif_orientation in (6, 8) else 8))
        return [[*_map_landscape_pt(float(x), float(y), orient, self.screen_w, self.screen_h), *rest]
                for x, y, *rest in points]

    def progress(self) -> dict[str, Any]:
        if self.operation is not None:
            return self.operation.status()
        if self.live.running:
            return dict(task="live", phase=self.live.phase, index=self.live.steps, total=self.live.max_steps)
        a = self.local_agent
        if a.running:
            return dict(task="agent", phase=a.state, index=a.step, total=a.max_steps)
        return {}

    async def halt(self) -> dict[str, Any]:
        active = self.progress()
        if self.operation:
            self.operation.stop()
        await self.live.stop()
        if self.local_agent.running:
            await self.local_agent.stop()
        return {"ok": True, "interrupted": active, "busy": bool(self.progress())}

    async def dispatch(self, payload: dict[str, Any], _record: bool = True) -> dict[str, Any]:
        action = str(payload.get("action") or "")
        if action == "command":
            return await commands.command(self, payload)
        if action in ("halt", "agent_stop"):
            return await self.halt()
        if action == "live_status":
            return self.live.status(details=True)
        if action == "live_start":
            return await self.live.start(payload)
        if action == "agent_steer":
            goal = str(payload.get("goal") or "").strip()
            if goal and self.local_agent.running and self.operation:
                self.operation.stop()
            return await self.local_agent.steer(goal)
        if action == "progress":
            await self.refresh_connection()
            a = self.local_agent
            live = self.live.status()
            if not payload.get("include_result"):
                live.pop("answer", None)
                live.pop("error", None)
            return {"ok": True, "active": self.progress(), "agent": a.state, "live": live,
                    "connected": bool(self._http and self.fast_version), "locked": self._locked, "step": a.step,
                    "awake": self.awake_status(),
                    "agent_ready": bool(a.config.base_url and a.config.model),
                    "model": a.config.model}
        parent = agent_runtime.current.get()
        agent_runtime.checkpoint()
        writes = action in INTERACTIVE_ACTIONS and not (
            action in ("go", "do", "deeplink") and payload.get("dry_run"))
        own = None
        if parent is None and (writes or action == "agent_start"):
            if (self.operation or (self.live.running and asyncio.current_task() is not self.live.task)
                    or (self.local_agent.running and asyncio.current_task() is not self.local_agent._task)):
                return {"ok": False, "code": "busy", "active": self.progress(),
                        "error": "手机正在执行任务，请先等待完成或调用 halt 接管"}
            if writes:
                self.operation = agent_runtime.Operation(action)
                own = agent_runtime.current.set(self.operation)
                self._busy_actions += 1
                self._last_activity_ts = time.monotonic()
        try:
            res = await self._dispatch_inner(action, payload)
            if (action in {"open", "url", "shortcut", "go", "deeplink"} or
                    (action == "key" and payload.get("button") == "home")) and res.get("ok") and not payload.get("dry_run"):
                self.turns.last_navigation = time.monotonic()
            if _record and isinstance(res, dict):
                self._record_event(action, payload, res)
            return res
        except agent_runtime.Interrupted as exc:
            return {"ok": False, "code": "stopped", "error": str(exc)}
        finally:
            if own is not None:
                # Fence late callbacks from a worker which outlived its request.
                self.operation.stop()
                self.operation = None
                agent_runtime.current.reset(own)
                self._busy_actions -= 1
                self._last_activity_ts = time.monotonic()

    async def _dispatch_inner(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        req_backend = payload.get("backend")

        if action == "frame":
            if await self.device_locked():
                return {"ok": False, "code": "locked", "error": "手机已锁屏，请在设备上解锁"}
            raw, _ = await self.fast_screen_bytes(quality=65, allow_cache=False)
            return {"ok": True, "image": base64.b64encode(raw).decode("ascii")}
        if action == "see":
            return await self.turns.see(payload)
        if action == "step":
            return await self.turns.run(payload)
        if action == "start":
            return await self.start_wda()
        if req_backend == "mirror" and action in {
                "batch", "run_dsl", "url", "close", "lock", "unlock", "shortcut", "clipboard",
                "alert", "game_look", "agent_start", "config"}:
            return {"ok": False, "backend": "mirror", "error": f"镜像模式不支持 {action}，请显式选择 WDA"}
        if req_backend == "usb" and action in INTERACTIVE_ACTIONS:
            return {"ok": False, "error": "USB 捕获仅支持读取画面"}
        if action == "lock" or (action == "key" and payload.get("button") == "lock"):
            self.keep_awake = False
        if action == "stop":
            return await self.stop_wda()
        if action == "keep_awake":
            if "enabled" in payload and payload["enabled"] is not None:
                enable = bool(payload["enabled"])
                if self.keep_awake != enable:
                    self._last_nudge = 0.
                    self._nudge_failed = False
                    self._last_activity_ts = time.monotonic()
                self.keep_awake = enable
                if enable:
                    self._ensure_keep_awake_task()
                else:
                    await self._stop_keep_awake_task()
            return self.awake_status()
        if action == "status":
            wda_ok = False
            ping: dict[str, Any] | None = None
            wda_err: str | None = None
            if self._http is not None:
                try:
                    ping = await self.fast_json("GET", "/fast/ping")
                    wda_ok = True
                except Exception as exc:
                    wda_err = str(exc)
            ms = await self.mirror_status()
            mirror_running = bool(ms.get("ok") and ms.get("running"))
            active_be = "wda" if wda_ok else ("mirror" if mirror_running else "none")
            return {
                "ok": True,
                "connected": wda_ok,
                "active_backend": active_be,
                "transport": self.transport,
                "fast": self.fast_version,
                "screen": [self.screen_w, self.screen_h],
                "fps": self.stream_fps,
                "apps_cached": len(self.app_display),
                "keep_awake": self.keep_awake,
                "keep_awake_idle_s": int(KEEP_AWAKE_IDLE_S),
                "ocr_daemon_alive": self.ocr_daemon.alive,
                "vision_bin": VISION_BIN.exists(),
                "mirror": ms,
                "recording": self._recording_status(),
                "ping": ping,
                "wda_error": wda_err,
            }

        # L0 无头 OS 桥接（永不启动 WDA）
        if action == "deeplinks":
            items = os_bridge.list_deeplinks(payload.get("category"))
            return {"ok": True, "count": len(items), "items": items, "deeplinks": items}
        if action == "bench":
            return await self.run_bench(backend=req_backend)
        if action == "do":
            text = str(payload.get("text") or "").strip()
            if not text:
                return {"ok": False, "error": "do 需要提供自然语言指令 text"}
            if not hasattr(os_bridge, "resolve_natural_intent"):
                resolved = os_bridge.resolve_go(text)
                if resolved.get("ok"):
                    resolved = {**resolved, "kind": "deeplink" if resolved.get("kind") == "url" else resolved.get("kind")}
            else:
                skill_names = [s["name"] for s in skill_engine.list_skills()]
                resolved = os_bridge.resolve_natural_intent(text, app_map=self.app_map, skill_names=skill_names)
            if not resolved.get("ok") or payload.get("dry_run"):
                return {**resolved, "dry_run": bool(payload.get("dry_run"))}
            kind = str(resolved.get("kind") or "")
            if kind == "device_info":
                exec_res = await os_bridge.async_device_info(fast=bool(payload.get("fast", True)))
            elif kind == "skill":
                sk_name = resolved.get("name") or resolved.get("skill")
                exec_res = await self._run_skill({"name": sk_name, "params": resolved.get("params") or {}, "backend": req_backend})
            elif kind == "open":
                app_target = resolved.get("app") or resolved.get("bundleId") or resolved.get("target") or text
                exec_res = await self.dispatch({"action": "open", "app": app_target, "backend": req_backend}, _record=True)
            elif kind == "key":
                raw_btn = str(resolved.get("button") or resolved.get("key") or "home")
                btn = {"volume_up": "volumeUp", "volume_down": "volumeDown"}.get(raw_btn, raw_btn)
                exec_res = await self.dispatch({"action": "key", "button": btn, "backend": req_backend}, _record=True)
            elif kind == "screen":
                try:
                    jpeg, hdrs = await self.capture_screen_bytes(backend=req_backend, quality=70, allow_cache=False)
                    out_p = PROJECT_ROOT / "outputs" / "latest_screen.jpg"
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_bytes(jpeg)
                    exec_res = {
                        "ok": True,
                        "path": str(out_p),
                        "bytes": len(jpeg),
                        "source": hdrs.get("X-Source"),
                        "capture_ms": hdrs.get("X-Capture-Ms"),
                    }
                except Exception as exc:
                    exec_res = {"ok": False, "error": str(exc)}
            elif kind == "shortcut":
                sc_name = resolved.get("name") or ""
                if resolved.get("url") and not req_backend == "mirror":
                    exec_res = await self.dispatch({"action": "url", "url": resolved["url"], "backend": req_backend}, _record=True)
                else:
                    exec_res = await self.dispatch({"action": "shortcut", "name": sc_name, "backend": req_backend}, _record=True)
            elif kind in ("deeplink", "url"):
                url = resolved.get("url")
                rk = str(resolved.get("key") or "")
                if rk and rk not in ("raw_url", "shortcut"):
                    exec_res = await self.dispatch(
                        {"action": "go", "target": rk, "query": resolved.get("query"), "backend": req_backend},
                        _record=True,
                    )
                elif url:
                    exec_res = await self.dispatch({"action": "url", "url": url, "backend": req_backend}, _record=True)
                elif resolved.get("target"):
                    exec_res = await self.dispatch(
                        {"action": "go", "target": resolved.get("target"), "query": resolved.get("query"), "backend": req_backend},
                        _record=True,
                    )
                else:
                    exec_res = {"ok": False, "error": "intent 缺少目标 URL"}
            elif kind == "ocr":
                exec_res = await self.run_ocr(fast=bool(resolved.get("fast", False)), backend=req_backend, fresh=True)
            elif kind in ("lock", "unlock"):
                exec_res = await self.dispatch({"action": kind, "backend": req_backend}, _record=True)
            else:
                exec_res = {"ok": False, "error": f"暂不支持自动执行该意图类型: {kind!r}"}
            return {**exec_res, "resolved": resolved}
        if action in ("go", "deeplink"):
            spec = payload.get("spec")
            target = payload.get("target")
            query = payload.get("query")
            if spec is not None and str(spec).strip():
                resolved = os_bridge.resolve_go(str(spec))
            elif target is not None and str(target).strip():
                resolved = os_bridge.resolve_deeplink(str(target), query=str(query) if query is not None else None)
            else:
                return {"ok": False, "error": "go/deeplink 需要提供 spec 或 target"}
            if not resolved.get("ok"):
                return resolved
            if payload.get("dry_run"):
                return {**resolved, "dry_run": True}
            if req_backend == "mirror" or (req_backend in (None, "auto") and self._http is None):
                use_mirror = req_backend == "mirror"
                if not use_mirror:
                    ms = await self.mirror_status()
                    use_mirror = bool(ms.get("ok") and ms.get("running"))
                if use_mirror:
                    rk = str(resolved.get("key") or "")
                    if rk and ":" not in rk and rk not in ("raw_url", "shortcut") and not resolved.get("query"):
                        sp = await self._open_via_mirror_spotlight(str(resolved.get("label") or rk))
                        return {**sp, "resolved": resolved, "url": resolved["url"]}
                    if req_backend == "mirror":
                        return {
                            "ok": False,
                            "backend": "mirror",
                            "error": "iPhone Mirroring 不支持直接唤起深链 URL；请连接 Fast WDA 后重试，或直接打开对应 App。",
                            "resolved": resolved,
                            "url": resolved["url"],
                        }
            try:
                launch_res = await self.fast_json("POST", "/fast/launch", {"url": resolved["url"]})
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"已解析直达链接，但真机 WDA 未连接无法下发: {exc}",
                    "resolved": resolved,
                    "url": resolved["url"],
                }
            return {**launch_res, "resolved": resolved, "url": resolved["url"]}
        if action == "device_info":
            return await os_bridge.async_device_info(
                serial=payload.get("serial"),
                timeout=float(payload.get("timeout", 10.0)),
                fast=bool(payload.get("fast", True)),
            )
        if action in ("files", "list_files"):
            return await os_bridge.async_list_files(
                path=str(payload.get("path") or "/DCIM"),
                serial=payload.get("serial"),
                recursive=bool(payload.get("recursive", False)),
                max_entries=int(payload.get("max_entries", 200)),
                timeout=float(payload.get("timeout", 15.0)),
            )
        if action in ("pull", "pull_file"):
            if not payload.get("remote_path") or not payload.get("local_path"):
                return {"ok": False, "error": "pull 需要提供 remote_path 与 local_path"}
            return await os_bridge.async_pull_file(
                remote_path=str(payload["remote_path"]),
                local_path=str(payload["local_path"]),
                serial=payload.get("serial"),
                timeout=float(payload.get("timeout", 60.0)),
            )

        # 原生视觉 OCR & USB & Mirror 专用入口
        if action == "game_look":
            return await self.game_look(payload)
        if action == "ocr":
            return await self.run_ocr(
                path=payload.get("path"),
                fast=bool(payload.get("fast", False)),
                backend=req_backend,
                langs=payload.get("langs"),
                quality=int(payload.get("quality", 75)),
                fresh=bool(payload.get("fresh", True)),
                out_path=payload.get("out"),
                w=int(payload["w"]) if payload.get("w") is not None else None,
                h=int(payload["h"]) if payload.get("h") is not None else None,
            )
        if action == "ocr_tap":
            return await self.ocr_tap(payload)
        if action == "ocr_wait":
            return await self.ocr_wait(payload)
        if action == "mirror":
            sub = str(payload.get("subaction") or payload.get("subcmd") or "status").lower()
            return await self._mirror_action(sub, payload)
        if action == "usb_devices":
            return await run_vision_cmd("usb-devices")
        if action == "usb_capture":
            args = ["usb-capture", "--w", str(self.screen_w), "--h", str(self.screen_h)]
            if out := payload.get("out"):
                op = Path(str(out))
                if not op.is_absolute():
                    op = PROJECT_ROOT / op
                op.parent.mkdir(parents=True, exist_ok=True)
                args += ["--out", str(op)]
            if payload.get("ocr"):
                args.append("--ocr")
                args.append("--fast" if payload.get("fast") else "--accurate")
            if payload.get("device"):
                args += ["--device", str(payload["device"])]
            if payload.get("timeout") is not None:
                args += ["--timeout", str(payload["timeout"])]
            return await run_vision_cmd(*args, timeout=30.0)

        # L1 技能库与轨迹录制
        if action == "skill_list":
            items = skill_engine.list_skills()
            return {"ok": True, "count": len(items), "skills": items}
        if action == "skill_show":
            name = str(payload.get("name") or "")
            if not name:
                return {"ok": False, "error": "skill_show 需要提供 name"}
            try:
                sk = skill_engine.load_skill(name, validate=False)
                errs = skill_engine.validate_skill(sk)
                return {"ok": len(errs) == 0, "skill": sk, "errors": errs}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        if action == "skill_validate":
            name = payload.get("name")
            if name:
                try:
                    sk = skill_engine.load_skill(str(name), validate=False)
                    errs = skill_engine.validate_skill(sk)
                    return {"ok": len(errs) == 0, "name": str(name), "errors": errs}
                except Exception as exc:
                    return {"ok": False, "name": str(name), "errors": [str(exc)]}
            results = []
            all_ok = True
            for meta in skill_engine.list_skills():
                nm = meta["name"]
                try:
                    sk = skill_engine.load_skill(nm, validate=False)
                    errs = skill_engine.validate_skill(sk)
                except Exception as exc:
                    errs = [str(exc)]
                ok = len(errs) == 0
                if not ok:
                    all_ok = False
                results.append({"name": nm, "ok": ok, "errors": errs})
            return {"ok": all_ok, "count": len(results), "results": results}
        if action == "skill_run":
            return await self._run_skill(payload)
        if action == "skill_save":
            sk = payload.get("skill")
            if not isinstance(sk, dict):
                return {"ok": False, "error": "skill_save 需要提供 skill 对象"}
            try:
                p = skill_engine.save_skill(sk, overwrite=bool(payload.get("overwrite", True)))
                return {"ok": True, "skill": sk, "path": str(p)}
            except Exception as exc:
                return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}
        if action == "skill_delete":
            name = str(payload.get("name") or "").strip()
            if not name:
                return {"ok": False, "error": "skill_delete 需要提供 name"}
            try:
                deleted = skill_engine.delete_skill(name)
                return {"ok": deleted, "name": name, "error": None if deleted else f"未找到技能: {name}"}
            except Exception as exc:
                return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}
        if action == "record_start":
            try:
                rec = skill_engine.SkillRecorder(session=payload.get("session"))
            except Exception as exc:
                return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}
            self._recorder = rec
            self._recording_active = True
            self._last_trace_path = rec.path
            return {"ok": True, "recording": True, "session": rec.session, "path": str(rec.path)}
        if action == "record_stop":
            self._recording_active = False
            st = self._recording_status()
            return st
        if action == "record_status":
            return self._recording_status()
        if action == "record_compile":
            trace_raw = payload.get("trace_path")
            trace_path = Path(str(trace_raw)) if trace_raw else (self._recorder.path if self._recorder else self._last_trace_path)
            if trace_path is None or not trace_path.exists():
                return {"ok": False, "error": "没有找到可编译的录制轨迹，请先执行 record_start"}
            name = str(payload.get("name") or "").strip()
            if not name:
                return {"ok": False, "error": "record_compile 需要提供 name"}
            desc = str(payload.get("description") or f"Compiled skill {name}")
            raw_pvals = payload.get("param_values") if payload.get("param_values") is not None else payload.get("params")
            param_values = raw_pvals if isinstance(raw_pvals, dict) else None
            save = bool(payload.get("save", True))
            try:
                events = skill_engine.load_trace(trace_path)
                raw_end_expect = payload.get("end_expect")
                if isinstance(raw_end_expect, str):
                    norm_end_expect: list[str] | None = [raw_end_expect] if raw_end_expect else None
                elif isinstance(raw_end_expect, list):
                    norm_end_expect = [str(x) for x in raw_end_expect if str(x)]
                else:
                    norm_end_expect = None
                compiled = skill_engine.compile_trace(
                    events,
                    name=name,
                    description=desc,
                    param_values=param_values,
                    save=save,
                    end_expect=norm_end_expect,
                )
                return {
                    "ok": True,
                    "skill": compiled,
                    "trace_path": str(trace_path),
                    "path": str(skill_engine.SKILLS_DIR / f"{compiled['name']}.json") if save else None,
                }
            except Exception as exc:
                return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}

        if action == "ping":
            return await self.fast_json("GET", "/fast/ping")

        # 可路由到 WDA 或 iPhone Mirroring 的核心输入动作
        if action in ("tap", "swipe", "scroll", "type", "key", "tap_text", "wait", "tree"):
            be = await self.resolve_backend(req_backend)
            if be == "mirror":
                if action in ("tap", "swipe", "scroll", "type", "key"):
                    return await self._mirror_action(action, payload)
                if action == "tap_text":
                    return await self.ocr_tap({**payload, "backend": "mirror"})
                if action == "wait":
                    return await self.ocr_wait({**payload, "backend": "mirror"})
                if action == "tree":
                    ocr_res = await self.run_ocr(fast=False, backend="mirror", fresh=True)
                    if not ocr_res.get("ok"):
                        return ocr_res
                    lines = [
                        f"[{i}] ({it.get('cx', 0):.0f},{it.get('cy', 0):.0f}) {it.get('text', '')}"
                        for i, it in enumerate(ocr_res.get("items") or [])
                    ]
                    return {
                        "ok": True,
                        "backend": "mirror",
                        "via": "ocr",
                        "app": {"name": "iPhone Mirroring", "bundleId": "com.apple.ScreenContinuity"},
                        "count": len(lines),
                        "tree": "\n".join(lines),
                        "items": ocr_res.get("items") or [],
                        "ms": ocr_res.get("ms"),
                        "total_ms": ocr_res.get("total_ms"),
                    }

        if action == "tap":
            gesture = payload.get("gesture", "tap")
            hold_ms = float(payload.get("hold_ms", 20))
            count = int(payload.get("count", 1))
            if gesture == "double":
                count = 2
            elif gesture == "long":
                hold_ms = float(payload.get("hold_seconds", 0.8)) * 1000.0
            tx, ty = float(payload["x"]), float(payload["y"])
            if str(payload.get("coord_space") or "").lower() == "landscape":
                orient = int(payload.get("orient") or (self._last_exif_orientation if self._last_exif_orientation in (6, 8) else 8))
                tx, ty = _map_landscape_pt(tx, ty, orient, self.screen_w, self.screen_h)
            res = await self.fast_json(
                "POST",
                "/fast/tap",
                {"x": tx, "y": ty, "hold_ms": hold_ms, "count": count},
            )
            res.setdefault("backend", "wda")
            return res
        if action == "tap_text":
            gesture = payload.get("gesture", "tap")
            hold_ms = float(payload.get("hold_ms", 20))
            count = int(payload.get("count", 1))
            if gesture == "double":
                count = 2
            elif gesture == "long":
                hold_ms = float(payload.get("hold_seconds", 0.8)) * 1000.0
            res = await self.fast_json(
                "POST",
                "/fast/tap_text",
                {
                    "text": str(payload["text"]),
                    "exact": bool(payload.get("exact", False)),
                    "index": int(payload.get("index", 0)),
                    "hold_ms": hold_ms,
                    "count": count,
                },
            )
            res.setdefault("backend", "wda")
            return res
        if action == "swipe":
            if sys_panel := payload.get("system"):
                await self.ensure_connected()
                sw, sh = self.screen_w, self.screen_h
                if sys_panel == "notification_center":
                    body = {"x1": sw * 0.3, "y1": 2, "x2": sw * 0.3, "y2": sh * 0.6, "duration_ms": 280}
                else:
                    body = {"x1": sw - 24, "y1": 2, "x2": sw - 24, "y2": sh * 0.35, "duration_ms": 280}
                res = await self.fast_json("POST", "/fast/swipe", body)
                res.setdefault("backend", "wda")
                return res
            if "points" in payload:
                points = payload["points"]
                if payload.get("coord_space") == "landscape":
                    points = self._map_path(points, payload.get("orient"))
                res = await self.fast_json(
                    "POST",
                    "/fast/swipe",
                    {"points": points, "hold_end_ms": float(payload.get("hold_end_ms", 0))},
                )
                res.setdefault("backend", "wda")
                return res
            sx1, sy1 = float(payload["x1"]), float(payload["y1"])
            sx2, sy2 = float(payload["x2"]), float(payload["y2"])
            if str(payload.get("coord_space") or "").lower() == "landscape":
                orient = int(payload.get("orient") or (self._last_exif_orientation if self._last_exif_orientation in (6, 8) else 8))
                sx1, sy1 = _map_landscape_pt(sx1, sy1, orient, self.screen_w, self.screen_h)
                sx2, sy2 = _map_landscape_pt(sx2, sy2, orient, self.screen_w, self.screen_h)
            res = await self.fast_json(
                "POST",
                "/fast/swipe",
                {
                    "x1": sx1,
                    "y1": sy1,
                    "x2": sx2,
                    "y2": sy2,
                    "duration_ms": float(payload.get("duration_ms", 200)),
                    "hold_ms": float(payload.get("hold_ms", 0)),
                    "hold_end_ms": float(payload.get("hold_end_ms", 0)),
                },
            )
            res.setdefault("backend", "wda")
            return res
        if action == "scroll":
            res = await self.fast_json(
                "POST",
                "/fast/scroll",
                {
                    "direction": str(payload.get("direction", "down")),
                    "amount": float(payload.get("amount", 0.5)),
                    "duration_ms": float(payload.get("duration_ms", 220)),
                },
            )
            res.setdefault("backend", "wda")
            return res
        if action == "type":
            if payload.get("replace"):
                out = await wda_srv.iphone_type(
                    text=str(payload.get("text", "")),
                    submit=bool(payload.get("submit", False)),
                    replace=True,
                )
                return {"ok": not out.startswith("Error:"), "result": out, "backend": "wda"}
            res = await self.fast_json(
                "POST",
                "/fast/type",
                {
                    "text": str(payload.get("text", "")),
                    "submit": bool(payload.get("submit", False)),
                    "speed": int(payload.get("speed", 120)),
                },
            )
            res.setdefault("backend", "wda")
            return res
        if action == "open":
            app = str(payload["app"]).strip()
            be_open = None
            if req_backend == "mirror":
                be_open = "mirror"
            elif req_backend in (None, "auto") and self._http is None:
                ms = await self.mirror_status()
                if ms.get("ok") and ms.get("running"):
                    be_open = "mirror"
            if be_open == "mirror":
                return await self._open_via_mirror_spotlight(app)
            if app.lower() in SETTINGS_URLS:
                return await self.fast_json("POST", "/fast/launch", {"url": SETTINGS_URLS[app.lower()]})
            bid = self.resolve_app(app)
            return await self.fast_json("POST", "/fast/launch", {"bundleId": bid})
        if action == "close":
            bid = self.resolve_app(str(payload["app"]))
            return await self.fast_json("POST", "/fast/launch", {"terminate": bid})
        if action == "url":
            return await self.fast_json("POST", "/fast/launch", {"url": str(payload["url"])})
        if action == "shortcut":
            u = os_bridge.shortcut_url(str(payload["name"]), payload.get("text"))
            return await self.fast_json("POST", "/fast/launch", {"url": u})
        if action == "key":
            res = await self.fast_json("POST", "/fast/key", {"button": str(payload.get("button", "home"))})
            res.setdefault("backend", "wda")
            return res
        if action in {"lock", "unlock"}:
            return await self.fast_json("POST", "/fast/key", {"button": action})
        if action == "alert":
            sub_action = str(payload.get("alert_action") or payload.get("mode") or "read")
            body: dict[str, Any] = {"action": sub_action}
            if payload.get("button"):
                body["button"] = str(payload["button"])
            return await self.fast_json("POST", "/fast/alert", body)
        if action == "wait":
            res = await self.fast_json(
                "POST",
                "/fast/wait",
                {
                    "text": str(payload["text"]),
                    "timeout": float(payload.get("timeout", 10.0)),
                    "gone": bool(payload.get("gone", False)),
                    "exact": bool(payload.get("exact", False)),
                },
            )
            res.setdefault("backend", "wda")
            return res
        if action == "clipboard":
            out = await wda_srv.iphone_set_clipboard(text=str(payload["text"]))
            return {"ok": not out.startswith("Error:"), "result": out}
        if action == "apps":
            if payload.get("refresh") or not self.app_display:
                await self.refresh_live_apps()
            q = str(payload.get("query") or "").strip().lower()
            items = sorted(self.app_display.items(), key=lambda kv: kv[1].lower())
            if q:
                items = [(b, n) for b, n in items if q in n.lower() or q in b.lower()]
            return {"ok": True, "count": len(items), "apps": [{"name": n, "bundleId": b} for b, n in items]}
        if action == "tree":
            max_lines = int(payload.get("max_lines", 250))
            as_json = 1 if payload.get("json") else 0
            res = await self.fast_json("GET", f"/fast/tree?max={max_lines}&json={as_json}")
            res.setdefault("backend", "wda")
            return res
        if action == "batch":
            steps = payload.get("steps") or []
            batch_cs = str(payload.get("coord_space") or "").lower()
            batch_orient = int(payload.get("orient") or (self._last_exif_orientation if self._last_exif_orientation in (6, 8) else 8))
            # 允许在 batch 里直接写 app 名而非 bundleId，并支持 coord_space="landscape"
            norm_steps: list[dict[str, Any]] = []
            for st in steps:
                s = dict(st)
                if s.get("op") in {"open", "launch"} and s.get("app") and not s.get("bundleId"):
                    s["op"] = "launch"
                    s["bundleId"] = self.resolve_app(str(s.pop("app")))
                step_cs = str(s.pop("coord_space", None) or batch_cs).lower()
                step_orient = int(s.pop("orient", None) or batch_orient)
                if s.get("op") == "drag":
                    s["op"] = "swipe"
                if step_cs == "landscape" and s.get("op") == "tap":
                    lx = s.pop("lx", s.get("x", 0))
                    ly = s.pop("ly", s.get("y", 0))
                    s["x"], s["y"] = _map_landscape_pt(float(lx), float(ly), step_orient, self.screen_w, self.screen_h)
                elif step_cs == "landscape" and s.get("op") == "swipe" and "points" in s:
                    s["points"] = self._map_path(s["points"], step_orient)
                elif step_cs == "landscape" and s.get("op") == "swipe":
                    lx1 = s.pop("lx1", s.get("x1", 0))
                    ly1 = s.pop("ly1", s.get("y1", 0))
                    lx2 = s.pop("lx2", s.get("x2", 0))
                    ly2 = s.pop("ly2", s.get("y2", 0))
                    s["x1"], s["y1"] = _map_landscape_pt(float(lx1), float(ly1), step_orient, self.screen_w, self.screen_h)
                    s["x2"], s["y2"] = _map_landscape_pt(float(lx2), float(ly2), step_orient, self.screen_w, self.screen_h)
                norm_steps.append(s)
            return await self.fast_json(
                "POST",
                "/fast/batch",
                {
                    "steps": norm_steps,
                    "stop_on_error": bool(payload.get("stop_on_error", True)),
                    "finish": str(payload.get("finish", "none")),
                },
            )
        if action == "run_dsl":
            steps, dsl_finish = self.compile_dsl(str(payload.get("dsl") or ""))
            finish = str(payload.get("finish") or dsl_finish)
            if payload.get("dry_run"):
                return {"ok": True, "steps": steps, "finish": finish}
            if not steps and finish == "tree":
                return await self.fast_json("GET", "/fast/tree?max=250")
            return await self.dispatch({**payload, "action": "batch", "steps": steps, "finish": finish}, _record=False)
        if action == "config":
            return await self.fast_json("POST", "/fast/config", payload.get("settings") or {})
        if action == "agent_status":
            return self.local_agent.status()
        if action == "agent_config":
            return await self.local_agent.update_config(payload)
        if action == "agent_start":
            if req_backend not in ("auto", None, "wda"):
                return {"ok": False, "error": "本地自主模式需要 Fast WDA"}
            return await self.local_agent.start(payload)
        if action == "agent_sessions":
            return self.local_agent.list_sessions()
        if action == "agent_session_new":
            return self.local_agent.new_session()
        if action == "agent_session_load":
            return self.local_agent.load_session(str(payload.get("session_id") or ""))
        if action == "agent_session_delete":
            return self.local_agent.delete_session(str(payload.get("session_id") or ""))
        if action == "agent_compact":
            return await self.local_agent.compact()
        if action == "devices":
            txt = await wda_srv.iphone_list_devices()
            return {"ok": True, "result": txt}
        return {"ok": False, "error": f"未知动作: {action}"}


ENGINE = FastDeviceEngine()


def _guess_mime(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in _ASSET_MIME:
        return _ASSET_MIME[ext]
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _load_ui_asset(rel_path: str) -> tuple[bytes, str] | None:
    """安全读取 ui/ 目录下的静态资源（严格防止目录穿越）。"""
    clean = urllib.parse.unquote(rel_path).lstrip("/")
    if not clean or "\x00" in clean:
        return None
    ui_root = UI_DIR.resolve()
    target = (ui_root / clean).resolve()
    try:
        target.relative_to(ui_root)
    except ValueError:
        return None
    if not target.is_file():
        return None
    return target.read_bytes(), _guess_mime(target.name)


def _http_response(status: str, ctype: str, body: bytes, extra_headers: dict[str, str] | None = None) -> bytes:
    lines = [
        f"HTTP/1.1 {status}",
        f"Content-Type: {ctype}",
        f"Content-Length: {len(body)}",
        "Cache-Control: no-store, no-cache, must-revalidate",
        "Pragma: no-cache",
        "Expires: 0",
        "Connection: close",
    ]
    if extra_headers:
        for k, v in extra_headers.items():
            lines.append(f"{k}: {v}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        req_line = await reader.readline()
        if not req_line:
            return
        parts = req_line.decode("utf-8", errors="replace").strip().split(" ")
        method = parts[0] if parts else "GET"
        raw_path = parts[1] if len(parts) >= 2 else "/"
        path, _, qs = raw_path.partition("?")
        query = urllib.parse.parse_qs(qs)

        headers = {}
        while True:
            hline = await reader.readline()
            if not hline or hline in (b"\r\n", b"\n"):
                break
            low = hline.decode("utf-8", errors="replace").lower()
            key, _, value = low.partition(":")
            headers[key.strip()] = value.strip()
        content_len = int(headers.get("content-length", 0))
        origin = headers.get("origin")
        host = headers.get("host", "")
        if (origin and origin != "http://" + host) or headers.get("sec-fetch-site") == "cross-site":
            writer.write(_http_response("403 Forbidden", "application/json", b'{"ok":false,"error":"origin"}'))
            await writer.drain()
            return
        if not 0 <= content_len <= 4 * 1024 * 1024:
            writer.write(_http_response("413 Payload Too Large", "application/json", b'{"ok":false}'))
            await writer.drain()
            return
        body_bytes = await reader.readexactly(content_len) if content_len > 0 else b""

        if method == "GET" and path == "/favicon.ico":
            writer.write(_http_response("204 No Content", "image/x-icon", b""))
            await writer.drain()
            return

        if method == "GET" and path == "/":
            loaded = _load_ui_asset("index.html")
            if loaded is not None:
                data, ctype = loaded
                writer.write(_http_response("200 OK", ctype, data))
            else:
                fallback = (
                    "<!doctype html><meta charset=utf-8><title>iPhone Agent Studio</title>"
                    "<body style='font-family:-apple-system,sans-serif;padding:40px'>"
                    "<h2>iPhone Agent Studio UI 资源缺失</h2>"
                    "<p>未找到 <code>ui/index.html</code>，API 端点仍可正常调用。</p></body>"
                ).encode("utf-8")
                writer.write(_http_response("200 OK", "text/html; charset=utf-8", fallback))
            await writer.drain()
            return

        if method == "GET" and path.startswith("/assets/"):
            rel = path[len("/assets/"):]
            loaded = _load_ui_asset(rel)
            if loaded is None:
                writer.write(_http_response("404 Not Found", "application/json; charset=utf-8", b'{"ok":false,"error":"asset_not_found"}'))
            else:
                data, ctype = loaded
                writer.write(_http_response("200 OK", ctype, data))
            await writer.drain()
            return

        if method == "GET" and path == "/api/health":
            await ENGINE.refresh_connection()
            rec_st = ENGINE._recording_status()
            active_be = "wda" if ENGINE._http is not None else (
                "mirror" if ENGINE._last_mirror_running else (
                    ENGINE._last_active_backend if ENGINE._last_active_backend in ("usb", "mirror") else "none"
                )
            )
            payload = {
                "ok": True,
                "pid": os.getpid(),
                "active": ENGINE.progress(),
                "locked": ENGINE._locked,
                "connected": ENGINE._http is not None,
                "active_backend": active_be,
                "fast": ENGINE.fast_version,
                "transport": ENGINE.transport,
                "screen": [ENGINE.screen_w, ENGINE.screen_h],
                "fps": ENGINE.stream_fps,
                "keep_awake": ENGINE.keep_awake,
                "recording": {
                    "active": rec_st["active"],
                    "session": rec_st["session"],
                    "count": rec_st["count"],
                    "path": rec_st["path"],
                },
            }
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(payload, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "GET" and path == "/api/files/download":
            remote = (query.get("path", [""])[0] or "").strip()
            if not remote:
                writer.write(_http_response("400 Bad Request", "application/json; charset=utf-8", b'{"ok":false,"error":"missing path"}'))
                await writer.drain()
                return
            serial = query.get("serial", [None])[0]
            force_dl = query.get("download", ["0"])[0] in ("1", "true")
            fres = await os_bridge.async_read_file_bytes(remote, serial=serial)
            if not fres.get("ok"):
                err_b = json.dumps(fres, ensure_ascii=False).encode("utf-8")
                writer.write(_http_response("404 Not Found", "application/json; charset=utf-8", err_b))
                await writer.drain()
                return
            raw_bytes: bytes = fres.get("data") if isinstance(fres.get("data"), (bytes, bytearray)) else (
                fres.get("bytes") if isinstance(fres.get("bytes"), (bytes, bytearray)) else b""
            )
            fname = str(fres.get("name") or Path(remote).name or "file.bin")
            ctype = str(fres.get("content_type") or _guess_mime(fname))
            disp_kind = "attachment" if (force_dl or not ctype.startswith(("image/", "video/", "text/", "application/pdf"))) else "inline"
            quoted_fn = urllib.parse.quote(fname)
            hdrs = {
                "Content-Disposition": f"{disp_kind}; filename*=UTF-8''{quoted_fn}",
            }
            writer.write(_http_response("200 OK", ctype, bytes(raw_bytes), hdrs))
            await writer.drain()
            return

        if method == "GET" and path == "/api/stream":
            q = await ENGINE.subscribe_stream()
            try:
                hdr = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: multipart/x-mixed-replace; boundary=frame\r\n"
                    "Cache-Control: no-store, no-cache\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                writer.write(hdr)
                await writer.drain()
                while True:
                    frame = await asyncio.wait_for(q.get(), 10)
                    if not frame:
                        break
                    chunk = (
                        f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n".encode("ascii")
                        + frame
                        + b"\r\n"
                    )
                    writer.write(chunk)
                    await writer.drain()
            except (ConnectionResetError, BrokenPipeError, asyncio.TimeoutError, asyncio.CancelledError):
                pass
            finally:
                await ENGINE.unsubscribe_stream(q)
            return

        if method == "GET" and path == "/api/screen.jpg":
            q_val = int(query.get("quality", ["55"])[0])
            scale_raw = query.get("scale", [None])[0]
            scale_val = float(scale_raw) if scale_raw is not None else None
            no_cache = query.get("fresh", ["0"])[0] in ("1", "true")
            be_val = query.get("backend", [None])[0]
            jpeg, hdrs = await ENGINE.capture_screen_bytes(
                backend=be_val,
                quality=q_val,
                scale=scale_val,
                allow_cache=not no_cache,
            )
            writer.write(_http_response("200 OK", "image/jpeg", jpeg, hdrs))
            await writer.drain()
            return

        if method == "GET" and path == "/api/tree":
            max_lines = int(query.get("max", ["250"])[0])
            as_json = query.get("json", ["0"])[0] in ("1", "true")
            res = await ENGINE.dispatch({"action": "tree", "max_lines": max_lines, "json": as_json})
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "GET" and path == "/api/agent/status":
            res = ENGINE.local_agent.status()
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "POST" and path == "/api/agent/config":
            req = json.loads(body_bytes.decode("utf-8") or "{}")
            res = await ENGINE.local_agent.update_config(req)
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "POST" and path == "/api/agent/start":
            req = json.loads(body_bytes.decode("utf-8") or "{}")
            res = await ENGINE.dispatch({**req, "action": "agent_start"})
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "POST" and path == "/api/agent/stop":
            res = await ENGINE.halt()
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "GET" and path == "/api/agent/sessions":
            res = ENGINE.local_agent.list_sessions()
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "POST" and path == "/api/agent/sessions/new":
            res = ENGINE.local_agent.new_session()
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "POST" and path == "/api/agent/sessions/load":
            req = json.loads(body_bytes.decode("utf-8") or "{}")
            res = ENGINE.local_agent.load_session(str(req.get("session_id") or ""))
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "POST" and path == "/api/agent/sessions/delete":
            req = json.loads(body_bytes.decode("utf-8") or "{}")
            res = ENGINE.local_agent.delete_session(str(req.get("session_id") or ""))
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "POST" and path == "/api/agent/compact":
            res = await ENGINE.local_agent.compact()
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "POST" and path == "/api/act":
            req = json.loads(body_bytes.decode("utf-8") or "{}")
            res = await ENGINE.dispatch(req)
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            return

        if method == "POST" and path == "/api/shutdown":
            res = await ENGINE.stop_wda()
            writer.write(_http_response("200 OK", "application/json; charset=utf-8", json.dumps(res, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
            asyncio.get_running_loop().call_later(0.1, lambda: os.kill(os.getpid(), signal.SIGTERM))
            return

        writer.write(_http_response("404 Not Found", "application/json; charset=utf-8", b'{"ok":false,"error":"not_found"}'))
        await writer.drain()
    except Exception as exc:
        err = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8")
        with contextlib.suppress(Exception):
            writer.write(_http_response("500 Internal Server Error", "application/json; charset=utf-8", err))
            await writer.drain()
    finally:
        with contextlib.suppress(Exception):
            writer.close()


async def serve(host: str, port: int, sock_path: str | None) -> None:
    servers: list[asyncio.base_events.Server] = []
    tcp_srv = await asyncio.start_server(handle_client, host, port)
    servers.append(tcp_srv)

    if sock_path:
        sp = Path(sock_path)
        if sp.is_symlink() or (sp.exists() and not sp.is_socket()):
            raise RuntimeError(f"拒绝覆盖已有文件 {sp}")
        if sp.exists():
            try:
                _, peer = await asyncio.open_unix_connection(sock_path)
            except ConnectionRefusedError:
                sp.unlink(missing_ok=True)
            else:
                peer.close()
                raise RuntimeError(f"已有引擎正在使用 {sp}")
        unix_srv = await asyncio.start_unix_server(handle_client, path=sock_path)
        os.chmod(sock_path, 0o600)
        servers.append(unix_srv)

    print(f"iPhone Agent Fast Engine listening on http://{host}:{port} & unix://{sock_path}", flush=True)

    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_ev.set)

    try:
        await stop_ev.wait()
    finally:
        await ENGINE.halt()
        await ENGINE.local_agent.aclose()
        await ENGINE.ocr_daemon.close()
        await ENGINE._close_links()
        for srv in servers:
            srv.close()
            await srv.wait_closed()
        if sock_path and Path(sock_path).exists():
            with contextlib.suppress(OSError):
                Path(sock_path).unlink()


def main() -> int:
    ap = argparse.ArgumentParser(description="启动 iphone-agent 常驻低延迟引擎与实时 Web 控制台")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8795)
    ap.add_argument("--sock", default=DEFAULT_SOCK)
    args = ap.parse_args()
    asyncio.run(serve(args.host, args.port, args.sock))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
