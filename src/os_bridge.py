#!/usr/bin/env python3
"""
L0 Headless OS & App-Protocol Bridge for iphone-agent.

Bypasses GUI clicking for common iPhone tasks (10-80ms, zero WDA watermark):
- Deep-Link & URL-Scheme Super Router (China + Global high-frequency apps,
  iOS system settings, and Shortcuts URL builder with clean percent encoding).
- Zero-WDA pymobiledevice3 direct OS services (read-only Lockdown, Diagnostics,
  AFC photo/file listing & pulling, and InstallationProxy app lookup).

Constraints:
- Pure Python 3.9+ standard library at import time (fast under /usr/bin/python3).
- `pymobiledevice3` is lazily imported only inside device-service functions.
- Never launches or depends on WebDriverAgent.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import inspect
import json
import os
import posixpath
import re
import shlex
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Coroutine, Optional, TypeVar

T = TypeVar("T")

_MISSING_PMD3_HINT = (
    "Run with `uv run --with iphone-mcp python3 src/os_bridge.py ...` "
    "or install `pymobiledevice3` in the current Python environment."
)

# ---------------------------------------------------------------------------
# Deep-Link & URL-Scheme Super Router
# ---------------------------------------------------------------------------


def _build_scheme_with_query(scheme: str, value: str, safe_addr: str) -> str:
    """Encode address/number for sms:/mailto: while preserving optional ?query strings."""
    cleaned = value.strip()
    addr, sep, qs = cleaned.partition("?")
    encoded_addr = urllib.parse.quote(addr, safe=safe_addr)
    if not sep:
        return f"{scheme}:{encoded_addr}"
    encoded_qs = urllib.parse.quote(qs, safe="=&+%._-/:@")
    return f"{scheme}:{encoded_addr}?{encoded_qs}"


def _normalize_afc_path(path: str) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    """Normalize an AFC remote path and reject parent traversal ('..') segments."""
    raw = (path or "").strip()
    if not raw:
        return None, {"ok": False, "error": "AFC path must not be empty", "error_type": "ValueError"}
    if "\x00" in raw:
        return None, {"ok": False, "error": "AFC path contains null byte", "error_type": "ValueError"}
    parts = [p for p in raw.split("/") if p]
    if any(p == ".." for p in parts):
        return None, {
            "ok": False,
            "error": f"AFC path must not contain '..' segments: {raw}",
            "error_type": "ValueError",
        }
    normalized = "/" + "/".join(parts)
    return normalized, None


def _q(value: str) -> str:
    """RFC 3986 percent-encoding safe for URL query values (UTF-8)."""
    return urllib.parse.quote(value, safe="")


def _encode_jd_search(query: str) -> str:
    payload = json.dumps(
        {"category": "jump", "des": "search", "keyWord": query},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"openapp.jdmobile://virtual?params={_q(payload)}"


def shortcut_url(name: str, text: Optional[str] = None) -> str:
    """Build an iOS Shortcuts execution URL with optional text input."""
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("shortcut name must not be empty")
    url = f"shortcuts://run-shortcut?name={_q(clean_name)}"
    if text is not None:
        url += f"&input=text&text={_q(text)}"
    return url


def _entry(
    key: str,
    label: str,
    category: str,
    url: str,
    *,
    aliases: tuple[str, ...] = (),
    requires_query: bool = False,
    kind: str = "url",
    builder: Optional[Callable[[str], str]] = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "category": category,
        "url": url,
        "aliases": aliases,
        "requires_query": requires_query,
        "kind": kind,
        "builder": builder,
    }


DEEPLINK_REGISTRY: dict[str, dict[str, Any]] = {
    # --- Alipay ---
    "alipay": _entry(
        "alipay",
        "支付宝",
        "finance",
        "alipays://",
        aliases=("支付宝", "ali"),
    ),
    "alipay:pay": _entry(
        "alipay:pay",
        "支付宝付款码",
        "finance",
        "alipays://platformapi/startapp?appId=20000056",
        aliases=("付款码", "支付宝付款码", "paycode", "alipay_pay"),
    ),
    "alipay:scan": _entry(
        "alipay:scan",
        "支付宝扫一扫",
        "finance",
        "alipays://platformapi/startapp?appId=10000007",
        aliases=("支付宝扫一扫", "alipay_scan"),
    ),
    "alipay:bill": _entry(
        "alipay:bill",
        "支付宝账单",
        "finance",
        "alipays://platformapi/startapp?appId=20000003",
        aliases=("账单", "支付宝账单", "alipay_bill"),
    ),
    "alipay:transfer": _entry(
        "alipay:transfer",
        "支付宝转账",
        "finance",
        "alipays://platformapi/startapp?appId=20000116",
        aliases=("转账", "支付宝转账", "alipay_transfer"),
    ),
    "alipay:transit": _entry(
        "alipay:transit",
        "支付宝乘车码",
        "finance",
        "alipays://platformapi/startapp?appId=200011235",
        aliases=("乘车码", "地铁码", "公交码", "支付宝乘车码", "alipay_transit"),
    ),
    # --- WeChat ---
    "wechat": _entry(
        "wechat",
        "微信",
        "social",
        "weixin://",
        aliases=("微信", "weixin", "wx"),
    ),
    "wechat:scan": _entry(
        "wechat:scan",
        "微信扫一扫",
        "social",
        "weixin://scanqrcode",
        aliases=("微信扫一扫", "wx:scan", "wechat_scan"),
    ),
    # --- Shopping & Life ---
    "taobao": _entry(
        "taobao",
        "淘宝",
        "shopping",
        "taobao://",
        aliases=("淘宝",),
    ),
    "taobao:search": _entry(
        "taobao:search",
        "淘宝搜索",
        "shopping",
        "taobao://s.taobao.com/search?q={q}",
        aliases=("淘宝搜索", "淘宝搜", "taobao_search"),
        requires_query=True,
    ),
    "jd": _entry(
        "jd",
        "京东",
        "shopping",
        "openapp.jdmobile://",
        aliases=("京东",),
    ),
    "jd:search": _entry(
        "jd:search",
        "京东搜索",
        "shopping",
        "openapp.jdmobile://virtual?params={q}",
        aliases=("京东搜索", "京东搜", "jd_search"),
        requires_query=True,
        builder=_encode_jd_search,
    ),
    "meituan": _entry(
        "meituan",
        "美团",
        "life",
        "imeituan://",
        aliases=("美团",),
    ),
    "dianping": _entry(
        "dianping",
        "大众点评",
        "life",
        "dianping://",
        aliases=("大众点评", "点评"),
    ),
    "dianping:search": _entry(
        "dianping:search",
        "大众点评搜索",
        "life",
        "dianping://searchshoplist?keyword={q}",
        aliases=("大众点评搜索", "点评搜索", "点评搜", "dianping_search"),
        requires_query=True,
    ),
    "eleme": _entry(
        "eleme",
        "饿了么",
        "life",
        "eleme://",
        aliases=("饿了么",),
    ),
    # --- Content & Social ---
    "xhs": _entry(
        "xhs",
        "小红书",
        "content",
        "xhsdiscover://",
        aliases=("小红书", "xiaohongshu"),
    ),
    "xhs:search": _entry(
        "xhs:search",
        "小红书搜索",
        "content",
        "xhsdiscover://search/result?keyword={q}",
        aliases=("小红书搜索", "小红书搜", "xhs_search"),
        requires_query=True,
    ),
    "bilibili": _entry(
        "bilibili",
        "B站",
        "content",
        "bilibili://",
        aliases=("b站", "B站", "哔哩哔哩"),
    ),
    "bilibili:search": _entry(
        "bilibili:search",
        "B站搜索",
        "content",
        "bilibili://search?keyword={q}",
        aliases=("b站搜索", "B站搜索", "b站搜", "B站搜", "哔哩哔哩搜索", "bilibili_search"),
        requires_query=True,
    ),
    "douyin": _entry(
        "douyin",
        "抖音",
        "content",
        "snssdk1128://",
        aliases=("抖音",),
    ),
    "zhihu": _entry(
        "zhihu",
        "知乎",
        "content",
        "zhihu://",
        aliases=("知乎",),
    ),
    "zhihu:search": _entry(
        "zhihu:search",
        "知乎搜索",
        "content",
        "zhihu://search?q={q}",
        aliases=("知乎搜索", "知乎搜", "zhihu_search"),
        requires_query=True,
    ),
    "youtube": _entry(
        "youtube",
        "YouTube",
        "content",
        "youtube://",
        aliases=("yt",),
    ),
    "youtube:search": _entry(
        "youtube:search",
        "YouTube搜索",
        "content",
        "youtube://results?search_query={q}",
        aliases=("youtube搜索", "YouTube搜索", "yt搜索", "yt:search", "youtube_search"),
        requires_query=True,
    ),
    # --- Maps & Travel ---
    "amap": _entry(
        "amap",
        "高德地图",
        "maps",
        "iosamap://",
        aliases=("高德", "高德地图"),
    ),
    "amap:search": _entry(
        "amap:search",
        "高德搜索",
        "maps",
        "iosamap://poi?sourceApplication=iphoneagent&name={q}",
        aliases=("高德搜索", "高德搜", "amap_search"),
        requires_query=True,
    ),
    "amap:nav": _entry(
        "amap:nav",
        "高德导航",
        "maps",
        "iosamap://path?sourceApplication=iphoneagent&dname={q}&dev=0&t=0",
        aliases=("高德导航", "导航到", "amap_nav"),
        requires_query=True,
    ),
    "maps:search": _entry(
        "maps:search",
        "苹果地图搜索",
        "maps",
        "maps://?q={q}",
        aliases=("地图搜索", "苹果地图搜索", "maps_search"),
        requires_query=True,
    ),
    # --- System & Protocols ---
    "tel": _entry(
        "tel",
        "拨打电话",
        "system",
        "tel:{q}",
        aliases=("call", "phone", "电话", "拨号", "拨打"),
        requires_query=True,
        builder=lambda q: f"tel:{urllib.parse.quote(q.strip(), safe='+*#,;')}",
    ),
    "sms": _entry(
        "sms",
        "发送短信",
        "system",
        "sms:{q}",
        aliases=("短信", "发短信"),
        requires_query=True,
        builder=lambda q: _build_scheme_with_query("sms", q, safe_addr="+"),
    ),
    "mailto": _entry(
        "mailto",
        "发送邮件",
        "system",
        "mailto:{q}",
        aliases=("email", "mail", "邮件", "发邮件"),
        requires_query=True,
        builder=lambda q: _build_scheme_with_query("mailto", q, safe_addr="@.+_-"),
    ),
    "settings": _entry(
        "settings",
        "系统设置",
        "system",
        "App-prefs:",
        aliases=("设置", "prefs"),
    ),
    "wifi": _entry(
        "wifi",
        "无线局域网设置",
        "system",
        "App-prefs:WIFI",
        aliases=("无线局域网", "wi-fi", "prefs:wifi"),
    ),
    "bluetooth": _entry(
        "bluetooth",
        "蓝牙设置",
        "system",
        "App-prefs:Bluetooth",
        aliases=("蓝牙", "bt", "prefs:bluetooth"),
    ),
    "battery": _entry(
        "battery",
        "电池设置",
        "system",
        "App-prefs:BATTERY_USAGE",
        aliases=("电池", "prefs:battery"),
    ),
    "general": _entry(
        "general",
        "通用设置",
        "system",
        "App-prefs:General",
        aliases=("通用", "prefs:general"),
    ),
    "calendar": _entry(
        "calendar",
        "日历",
        "system",
        "calshow://",
        aliases=("日历",),
    ),
    "notes": _entry(
        "notes",
        "备忘录",
        "system",
        "mobilenotes://",
        aliases=("备忘录",),
    ),
    "reminders": _entry(
        "reminders",
        "提醒事项",
        "system",
        "x-apple-reminderkit://",
        aliases=("提醒事项", "提醒"),
    ),
}

# Build case-insensitive alias -> canonical key lookup table.
_ALIAS_INDEX: dict[str, str] = {}
for _key, _meta in DEEPLINK_REGISTRY.items():
    _ALIAS_INDEX[_key.lower()] = _key
    for _alias in _meta["aliases"]:
        _ALIAS_INDEX[_alias.lower()] = _key

_RAW_URL_PREFIXES = (
    "http://",
    "https://",
    "alipays://",
    "weixin://",
    "taobao://",
    "openapp.jdmobile://",
    "imeituan://",
    "dianping://",
    "eleme://",
    "xhsdiscover://",
    "bilibili://",
    "snssdk1128://",
    "zhihu://",
    "youtube://",
    "iosamap://",
    "maps://",
    "shortcuts://",
    "calshow://",
    "mobilenotes://",
    "x-apple-reminderkit://",
    "tel:",
    "sms:",
    "mailto:",
    "App-prefs:",
    "app-prefs:",
)
_RAW_URL_PREFIXES_LOWER = tuple(p.lower() for p in _RAW_URL_PREFIXES)


def list_deeplinks(category: Optional[str] = None) -> list[dict[str, Any]]:
    """Return serializable metadata for registered deep links."""
    cat_filter = category.strip().lower() if category else None
    items: list[dict[str, Any]] = []
    for key, meta in DEEPLINK_REGISTRY.items():
        if cat_filter and meta["category"].lower() != cat_filter:
            continue
        items.append(
            {
                "key": key,
                "label": meta["label"],
                "category": meta["category"],
                "url": meta["url"],
                "aliases": list(meta["aliases"]),
                "requires_query": bool(meta["requires_query"]),
                "kind": meta["kind"],
            }
        )
    return items


def resolve_deeplink(target: str, query: Optional[str] = None) -> dict[str, Any]:
    """
    Resolve a registered deep-link key or alias (with optional query) into a URL dict.

    Returns:
      {"ok": True, "kind": "url"|"shortcut", "key": ..., "label": ..., "url": ..., "query": ...}
    or:
      {"ok": False, "error": ..., "target": ...}
    """
    raw_target = (target or "").strip()
    if not raw_target:
        return {"ok": False, "error": "empty target", "target": target}

    key = _ALIAS_INDEX.get(raw_target.lower())
    if key is None:
        return {"ok": False, "error": f"unknown deeplink target: {raw_target}", "target": raw_target}

    meta = DEEPLINK_REGISTRY[key]
    clean_query = query.strip() if isinstance(query, str) else None

    if meta["requires_query"]:
        if not clean_query:
            return {
                "ok": False,
                "error": f"deeplink '{key}' requires a query parameter",
                "target": raw_target,
                "key": key,
            }
        builder = meta.get("builder")
        if callable(builder):
            url = builder(clean_query)
        else:
            url = meta["url"].format(q=_q(clean_query))
    else:
        url = meta["url"]

    result: dict[str, Any] = {
        "ok": True,
        "kind": meta["kind"],
        "key": key,
        "label": meta["label"],
        "url": url,
    }
    if clean_query:
        result["query"] = clean_query
    return result


def _parse_shortcut_spec(rest: str) -> dict[str, Any]:
    rest = rest.strip()
    if not rest:
        return {"ok": False, "error": "shortcut requires a name", "spec": "shortcut"}
    try:
        tokens = shlex.split(rest)
    except ValueError:
        tokens = rest.split(None, 1)
    name = tokens[0]
    text = " ".join(tokens[1:]) if len(tokens) > 1 else None
    url = shortcut_url(name, text=text)
    res: dict[str, Any] = {
        "ok": True,
        "kind": "shortcut",
        "key": "shortcut",
        "label": f"快捷指令: {name}",
        "name": name,
        "url": url,
    }
    if text is not None:
        res["text"] = text
    return res


def resolve_go(spec: str) -> dict[str, Any]:
    """
    Parse a human-friendly shorthand command into a deep link or Shortcut URL.

    Examples:
      - "付款码" -> Alipay paycode URL
      - "淘宝搜索 耳机" -> Taobao search URL
      - "小红书搜索 上海咖啡" -> Xiaohongshu search URL
      - "高德导航 虹桥站" -> Amap navigation URL
      - "b站搜索 swift" -> Bilibili search URL
      - "shortcut 打卡 ok" -> Shortcuts URL with input text "ok"
      - "tel:10086" -> tel:10086
    """
    raw = (spec or "").strip()
    if not raw:
        return {"ok": False, "error": "empty spec", "spec": spec}

    # 1. Shortcut command: "shortcut <name> [text]" or "快捷指令 <name> [text]"
    parts = raw.split(None, 1)
    head = parts[0]
    tail = parts[1].strip() if len(parts) > 1 else ""
    if head.lower() in ("shortcut", "shortcuts", "快捷指令"):
        return _parse_shortcut_spec(tail)

    # 2. Raw URL passthrough (case-insensitive scheme matching, incl. tel:, sms:, mailto:, App-prefs:)
    raw_lower = raw.lower()
    if raw_lower.startswith(_RAW_URL_PREFIXES_LOWER):
        kind = "shortcut" if raw_lower.startswith("shortcuts://") else "url"
        # Canonicalize tel/sms/mailto/App-prefs if a query-like body exists
        for scheme in ("tel", "sms", "mailto"):
            if raw_lower.startswith(f"{scheme}:"):
                body = raw[len(scheme) + 1 :].strip()
                if not body:
                    return {"ok": False, "error": f"{scheme}: requires a target", "spec": raw}
                return resolve_deeplink(scheme, body)
        return {
            "ok": True,
            "kind": kind,
            "key": "raw_url",
            "label": raw.split(":", 1)[0],
            "url": raw,
        }

    # 3. Exact registry match (key or alias)
    exact = resolve_deeplink(raw)
    if exact["ok"]:
        return exact
    if "requires a query" in exact.get("error", ""):
        return {**exact, "spec": raw}

    # 4. Head + query split on whitespace (e.g. "淘宝搜索 耳机", "b站搜索 swift")
    if tail:
        by_head = resolve_deeplink(head, tail)
        if by_head["ok"]:
            return by_head

    # 5. Match longest registered alias prefix when separated by ":" (e.g. "taobao:search:耳机")
    if ":" in raw:
        left, right = raw.split(":", 1)
        left_clean = left.strip().lower()
        right_clean = right.strip()
        if left_clean in ("tel", "sms", "mailto") and right_clean:
            return resolve_deeplink(left_clean, right_clean)
        for sep_idx in reversed([i for i, ch in enumerate(raw) if ch == ":"]):
            prefix = raw[:sep_idx].strip()
            suffix = raw[sep_idx + 1 :].strip()
            alias_key = _ALIAS_INDEX.get(prefix.lower())
            if alias_key and suffix and DEEPLINK_REGISTRY[alias_key]["requires_query"]:
                candidate = resolve_deeplink(prefix, suffix)
                if candidate["ok"]:
                    return candidate

    return {"ok": False, "error": f"cannot resolve shorthand: {raw}", "spec": raw}


# ---------------------------------------------------------------------------
# Zero-LLM Natural-Language Intent Router (Chinese + English)
# ---------------------------------------------------------------------------

_KEY_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("home", ("回到桌面", "回桌面", "返回桌面", "去桌面", "回主页", "回到主页", "主页", "go home", "home")),
    ("lock", ("锁屏", "熄屏", "锁定屏幕", "关屏", "lock screen", "lock")),
    ("unlock", ("解锁", "唤醒屏幕", "亮屏", "唤醒", "unlock screen", "unlock")),
    ("volume_up", ("音量加", "加大音量", "增大音量", "提高音量", "声音大一点", "大声点", "volume up", "vol+")),
    ("volume_down", ("音量减", "减小音量", "降低音量", "声音小一点", "小声点", "volume down", "vol-")),
    ("switcher", ("多任务", "后台任务", "应用切换", "切换应用", "app switcher", "switcher")),
    ("spotlight", ("聚焦搜索", "全局搜索", "spotlight")),
    ("enter", ("回车", "确认键", "enter")),
    ("backspace", ("退格", "删除键", "backspace")),
]

_SCREEN_PHRASES = ("截屏", "截图", "拍屏", "看看屏幕", "查看屏幕", "当前屏幕", "screenshot", "screen", "capture")
_DEVICE_INFO_PHRASES = (
    "查看电量",
    "看电量",
    "查询电量",
    "电量多少",
    "还有多少电",
    "剩余电量",
    "电量",
    "电池状态",
    "电池信息",
    "设备信息",
    "手机信息",
    "查看设备",
    "device info",
    "battery info",
    "battery status",
    "check battery",
    "battery level",
    "battery",
)

_SEARCH_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Maps / Navigation
    (re.compile(r"^(?:请|帮我)?(?:高德)?(?:导航去|导航到|导航|开车去|路线去|去往|带我去)\s*(.+)$", re.I), "amap:nav"),
    (re.compile(r"^(?:please\s+)?(?:navigate|route|directions)\s+(?:to\s+)?(.+)$", re.I), "amap:nav"),
    (re.compile(r"^(?:请|帮我)?(?:在)?(?:高德(?:地图)?)(?:搜索|搜一下|搜|查找|查|找)\s*(.+)$", re.I), "amap:search"),
    (re.compile(r"^(?:请|帮我)?(?:在)?(?:苹果地图|地图)(?:搜索|搜一下|搜|查找|查|找)\s*(.+)$", re.I), "maps:search"),
    (re.compile(r"^(?:maps?|apple\s*maps?)\s+(?:search|find)\s+(.+)$", re.I), "maps:search"),
    # Shopping & Life
    (re.compile(r"^(?:请|帮我)?(?:在|去|打开)?淘宝(?:上)?(?:搜索|搜一下|搜|查找|找一下|找|买)\s*(.+)$", re.I), "taobao:search"),
    (re.compile(r"^taobao\s+(?:search|find)\s+(.+)$", re.I), "taobao:search"),
    (re.compile(r"^(?:请|帮我)?(?:在|去|打开)?京东(?:上)?(?:搜索|搜一下|搜|查找|找一下|找|买)\s*(.+)$", re.I), "jd:search"),
    (re.compile(r"^jd\s+(?:search|find)\s+(.+)$", re.I), "jd:search"),
    (re.compile(r"^(?:请|帮我)?(?:在|去|打开)?(?:大众点评|点评)(?:上)?(?:搜索|搜一下|搜|查找|找一下|找)\s*(.+)$", re.I), "dianping:search"),
    (re.compile(r"^dianping\s+(?:search|find)\s+(.+)$", re.I), "dianping:search"),
    # Content & Social
    (re.compile(r"^(?:请|帮我)?(?:在|去|打开)?(?:小红书|xhs)(?:上)?(?:搜索|搜一下|搜|查找|找一下|找|看)\s*(.+)$", re.I), "xhs:search"),
    (re.compile(r"^(?:请|帮我)?(?:在|去|打开)?(?:b站|哔哩哔哩|bilibili)(?:上)?(?:搜索|搜一下|搜|查找|找一下|找|看)\s*(.+)$", re.I), "bilibili:search"),
    (re.compile(r"^(?:b站|bilibili)\s+(?:search|find)\s+(.+)$", re.I), "bilibili:search"),
    (re.compile(r"^(?:请|帮我)?(?:在|去|打开)?(?:知乎|zhihu)(?:上)?(?:搜索|搜一下|搜|查找|找一下|找|查)\s*(.+)$", re.I), "zhihu:search"),
    (re.compile(r"^(?:请|帮我)?(?:在|去|打开)?(?:youtube|yt)(?:上)?(?:搜索|搜一下|搜|查找|找一下|找)\s*(.+)$", re.I), "youtube:search"),
    (re.compile(r"^(?:youtube|yt)\s+(?:search|find)\s+(.+)$", re.I), "youtube:search"),
]

_DIRECT_DEEPLINK_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^(?:请|帮我)?(?:打开|出示|显示|亮出|调出|进入)?(?:支付宝)?(?:付款码|支付码|收付款)$", re.I), "alipay:pay"),
    (re.compile(r"^(?:请|帮我)?(?:打开|出示|显示|亮出|调出)?(?:支付宝)?(?:乘车码|地铁码|公交码)$", re.I), "alipay:transit"),
    (re.compile(r"^(?:请|帮我)?(?:打开|使用)?支付宝扫一扫$", re.I), "alipay:scan"),
    (re.compile(r"^(?:请|帮我)?(?:打开|使用)?(?:微信)?扫一扫$", re.I), "wechat:scan"),
    (re.compile(r"^(?:请|帮我)?(?:打开|查看|看)?(?:支付宝)?账单$", re.I), "alipay:bill"),
    (re.compile(r"^(?:请|帮我)?(?:打开)?(?:支付宝)?转账$", re.I), "alipay:transfer"),
    (re.compile(r"^(?:请|帮我)?(?:打开|查看|看)?(?:wifi|无线局域网|无线网)(?:设置)?$", re.I), "wifi"),
    (re.compile(r"^(?:请|帮我)?(?:打开|查看|看)?(?:蓝牙|bluetooth)(?:设置)?$", re.I), "bluetooth"),
    (re.compile(r"^(?:请|帮我)?(?:打开|查看|看)?(?:电池)(?:设置)$", re.I), "battery"),
    (re.compile(r"^(?:请|帮我)?(?:打开|查看|看)?(?:通用)(?:设置)$", re.I), "general"),
]

_OPEN_APP_RE = re.compile(r"^(?:请|帮我)?(?:打开|启动|开启|切换到|切到|open|launch|start)\s*(.+)$", re.I)
_SKILL_RE = re.compile(r"^(?:请|帮我)?(?:运行|执行|调用)?(?:技能|skill)\s+([A-Za-z0-9][A-Za-z0-9_-]*)(?:\s+(.*))?$", re.I)
_SHORTCUT_NL_RE = re.compile(r"^(?:请|帮我)?(?:运行|执行|触发|调用)?(?:快捷指令|shortcuts?|run\s+shortcut)\s+(.+)$", re.I)


def _match_app_map(name: str, app_map: Optional[dict[str, str]]) -> tuple[Optional[str], Optional[str]]:
    """Lookup an app name in app_map (exact, case-insensitive, then substring)."""
    if not app_map:
        return None, None
    needle = name.strip()
    if not needle:
        return None, None
    if needle in app_map:
        return needle, app_map[needle]
    low = needle.lower()
    for k, v in app_map.items():
        if k.lower() == low:
            return k, v
    # Never silently turn a longer instruction into a partial app name.
    candidates = [(k, v) for k, v in app_map.items() if low in k.lower()]
    if len({bid for _, bid in candidates}) == 1:
        candidates.sort(key=lambda kv: abs(len(kv[0]) - len(needle)))
        return candidates[0]
    return None, None


def _parse_kv_tokens(raw_args: str) -> dict[str, str]:
    params: dict[str, str] = {}
    if not raw_args.strip():
        return params
    try:
        tokens = shlex.split(raw_args)
    except ValueError:
        tokens = raw_args.split()
    for tok in tokens:
        if "=" in tok:
            k, v = tok.split("=", 1)
            k = k.strip()
            if k:
                params[k] = v
    return params


def resolve_natural_intent(
    text: str,
    app_map: Optional[dict[str, str]] = None,
    skill_names: Optional[list[str]] = None,
) -> dict[str, Any]:
    """
    Zero-LLM Chinese/English natural-language intent router.

    Returns a structured dict with `kind` in:
      "deeplink" | "skill" | "open" | "device_info" | "key" | "screen" | "shortcut" | "url"
    or `{"ok": False, "error": ..., "text": text}` when unrecognized.
    """
    raw = (text or "").strip()
    if not raw:
        return {"ok": False, "error": "empty intent text", "text": text}
    low = raw.lower()
    normalized = raw.rstrip("。.！!？?")

    # 1. Explicit skill invocation: "运行技能 taobao_search query=耳机" / "skill alipay_paycode"
    m_skill = _SKILL_RE.match(normalized)
    if m_skill:
        sname = m_skill.group(1)
        sargs = m_skill.group(2) or ""
        if skill_names is None or sname in skill_names:
            return {
                "ok": True,
                "kind": "skill",
                "name": sname,
                "params": _parse_kv_tokens(sargs),
                "label": f"技能: {sname}",
                "text": raw,
            }
        return {"ok": False, "error": f"unknown skill: {sname}", "text": raw}

    # 2. Exact match on provided skill name
    if skill_names:
        for sname in skill_names:
            if normalized.lower() == sname.lower():
                return {
                    "ok": True,
                    "kind": "skill",
                    "name": sname,
                    "params": {},
                    "label": f"技能: {sname}",
                    "text": raw,
                }

    # 3. Shortcut natural phrasing: "运行快捷指令 打卡" / "shortcut 打卡 ok"
    m_sc = _SHORTCUT_NL_RE.match(normalized)
    if m_sc:
        res = _parse_shortcut_spec(m_sc.group(1))
        if res["ok"]:
            res["text_input"] = raw
            return res
        return {**res, "text": raw}

    # 4. Raw URL passthrough
    if low.startswith(_RAW_URL_PREFIXES_LOWER):
        go_url = resolve_go(raw)
        if go_url["ok"]:
            return {
                **go_url,
                "kind": "shortcut" if go_url["kind"] == "shortcut" else "url",
                "text": raw,
            }
        return go_url

    # 5. Hardware / system keys
    norm_low = normalized.lower()
    for button, phrases in _KEY_PATTERNS:
        if norm_low in phrases:
            return {
                "ok": True,
                "kind": "key",
                "button": button,
                "label": f"按键: {button}",
                "text": raw,
            }

    # 6. Screenshot / screen
    if norm_low in _SCREEN_PHRASES:
        return {
            "ok": True,
            "kind": "screen",
            "label": "截屏",
            "text": raw,
        }

    # 7. Device info / battery
    if norm_low in _DEVICE_INFO_PHRASES:
        return {
            "ok": True,
            "kind": "device_info",
            "label": "设备与电量信息",
            "text": raw,
        }

    # 8. Direct Chinese/English deep-link patterns (paycode, scan, transit, bill, settings toggles)
    for pat, key in _DIRECT_DEEPLINK_PATTERNS:
        if pat.match(normalized):
            resolved = resolve_deeplink(key)
            if resolved["ok"]:
                return {**resolved, "kind": "deeplink", "text": raw}

    # 9. Natural search / navigation patterns ("导航去虹桥站", "淘宝搜降噪耳机", etc.)
    for pat, key in _SEARCH_PATTERNS:
        m = pat.match(normalized)
        if m:
            query = m.group(1).strip().strip("。.！!？?")
            if query:
                resolved = resolve_deeplink(key, query)
                if resolved["ok"]:
                    return {**resolved, "kind": "deeplink", "text": raw}

    # 10. Exact/shorthand `resolve_go` (handles "付款码", "淘宝搜索 耳机", "b站搜索 swift", "tel:10086", etc.)
    go_res = resolve_go(normalized)
    if go_res["ok"]:
        kind = "shortcut" if go_res["kind"] == "shortcut" else "deeplink"
        if go_res.get("key") == "raw_url":
            kind = "url"
        return {**go_res, "kind": kind, "text": raw}

    # 11. Natural "打开 <App>" / "open <App>"
    m_open = _OPEN_APP_RE.match(normalized)
    if m_open:
        target = m_open.group(1).strip()
        if target:
            # First check if target itself is a deeplink alias (e.g. "打开付款码", "打开微信扫一扫")
            dl = resolve_deeplink(target)
            if dl["ok"] and dl["key"] in (
                "alipay:pay",
                "alipay:scan",
                "alipay:bill",
                "alipay:transfer",
                "alipay:transit",
                "wechat:scan",
                "wifi",
                "bluetooth",
                "battery",
                "general",
            ):
                return {**dl, "kind": "deeplink", "text": raw}
            matched_name, bundle_id = _match_app_map(target, app_map)
            if matched_name:
                return {
                    "ok": True,
                    "kind": "open",
                    "app": matched_name,
                    "bundle_id": bundle_id,
                    "label": f"打开 {matched_name}",
                    "text": raw,
                }
            if dl["ok"]:
                return {**dl, "kind": "deeplink", "text": raw}
            return {
                "ok": True,
                "kind": "open",
                "app": target,
                "label": f"打开 {target}",
                "text": raw,
            }

    # 12. Bare installed app name match when app_map is provided
    matched_name, bundle_id = _match_app_map(normalized, app_map)
    if matched_name and matched_name.lower() == norm_low:
        return {
            "ok": True,
            "kind": "open",
            "app": matched_name,
            "bundle_id": bundle_id,
            "label": f"打开 {matched_name}",
            "text": raw,
        }

    return {"ok": False, "error": f"cannot resolve intent: {raw}", "text": raw}


# ---------------------------------------------------------------------------
# Zero-WDA pymobiledevice3 Direct OS Services (lazy imports, read-only)
# ---------------------------------------------------------------------------


def _json_safe(value: Any) -> Any:
    """Convert dates, bytes, paths, and custom objects to JSON-serializable data."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if hasattr(value, "__dict__"):
        return {str(k): _json_safe(v) for k, v in vars(value).items() if not k.startswith("_")}
    return str(value)


async def _maybe_await(value: T) -> T:
    """Support both async and sync pymobiledevice3 APIs across versions."""
    if inspect.isawaitable(value):
        return await value  # type: ignore[misc]
    return value


def _run_coro(coro: Coroutine[Any, Any, T]) -> T:
    """Run an async coroutine cleanly from sync code."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # If called from inside an already-running event loop, execute in a helper thread.
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _import_pmd3() -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """Lazily import pymobiledevice3 components. Returns (modules_dict, error_dict)."""
    try:
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.afc import AfcService
        from pymobiledevice3.services.diagnostics import DiagnosticsService
        from pymobiledevice3.services.installation_proxy import InstallationProxyService
    except Exception as exc:
        return None, {
            "ok": False,
            "error": f"pymobiledevice3 unavailable: {exc}",
            "error_type": type(exc).__name__,
            "hint": _MISSING_PMD3_HINT,
        }
    return {
        "create_using_usbmux": create_using_usbmux,
        "AfcService": AfcService,
        "DiagnosticsService": DiagnosticsService,
        "InstallationProxyService": InstallationProxyService,
    }, None


def _format_device_error(exc: BaseException, action: str) -> dict[str, Any]:
    return {
        "ok": False,
        "action": action,
        "error": str(exc) or type(exc).__name__,
        "error_type": type(exc).__name__,
    }


async def _close_quietly(obj: Any) -> None:
    for method_name in ("aclose", "close"):
        fn = getattr(obj, method_name, None)
        if callable(fn):
            try:
                await _maybe_await(fn())
            except Exception:
                pass
            return


async def _open_lockdown(mods: dict[str, Any], serial: Optional[str] = None) -> Any:
    create_fn = mods["create_using_usbmux"]
    kwargs: dict[str, Any] = {}
    if serial:
        kwargs["serial"] = serial
    return await _maybe_await(create_fn(**kwargs))


async def _get_lockdown_value(lockdown: Any, key: str) -> Any:
    getter = getattr(lockdown, "get_value", None)
    if callable(getter):
        try:
            return await _maybe_await(getter(key=key))
        except Exception:
            pass
    all_values = getattr(lockdown, "all_values", None)
    if isinstance(all_values, dict):
        return all_values.get(key)
    return None


async def _get_lockdown_domain(lockdown: Any, domain: str) -> dict[str, Any]:
    getter = getattr(lockdown, "get_value", None)
    if callable(getter):
        try:
            res = await _maybe_await(getter(domain=domain))
            if isinstance(res, dict):
                return res
        except Exception:
            pass
    return {}


async def async_device_info(
    serial: Optional[str] = None,
    timeout: float = 10.0,
    *,
    fast: bool = False,
    skip_diagnostics: bool = False,
    service_timeout: float = 1.5,
) -> dict[str, Any]:
    """
    Read device metadata, battery state, and storage info without WDA.

    Fast path reads Lockdown domains (`com.apple.mobile.battery`, `com.apple.disk_usage`)
    first (~60ms, zero extra service sockets). Optional `DiagnosticsService` (cycle count,
    temperature) and `AfcService` storage fallback run with a short `service_timeout`
    unless `fast=True` or `skip_diagnostics=True`.
    """
    t0 = time.perf_counter()
    mods, err = _import_pmd3()
    if err:
        return err

    skip_extras = bool(fast or skip_diagnostics)

    async def _impl() -> dict[str, Any]:
        lockdown = None
        try:
            lockdown = await _open_lockdown(mods, serial=serial)

            all_values_raw: dict[str, Any] = {}
            raw_attr = getattr(lockdown, "all_values", None)
            if isinstance(raw_attr, dict):
                all_values_raw = raw_attr
            else:
                try:
                    fetched = await _maybe_await(lockdown.get_value())
                    if isinstance(fetched, dict):
                        all_values_raw = fetched
                except Exception:
                    pass

            def _pick(k: str) -> Any:
                return all_values_raw.get(k)

            info: dict[str, Any] = {
                "device_name": _pick("DeviceName") or await _get_lockdown_value(lockdown, "DeviceName"),
                "ios_version": _pick("ProductVersion") or await _get_lockdown_value(lockdown, "ProductVersion"),
                "build_version": _pick("BuildVersion") or await _get_lockdown_value(lockdown, "BuildVersion"),
                "product_type": _pick("ProductType") or await _get_lockdown_value(lockdown, "ProductType"),
                "model_number": _pick("ModelNumber") or await _get_lockdown_value(lockdown, "ModelNumber"),
                "udid": _pick("UniqueDeviceID") or getattr(lockdown, "udid", None),
                "serial_number": _pick("SerialNumber"),
                "time_zone": _pick("TimeZone"),
                "time_interval_since_1970": _pick("TimeIntervalSince1970"),
                "device_time_utc": None,
            }
            ts = info["time_interval_since_1970"]
            if isinstance(ts, (int, float)):
                info["device_time_utc"] = datetime.datetime.fromtimestamp(
                    ts, tz=datetime.timezone.utc
                ).isoformat()

            warnings: list[str] = []

            # 1. Fast path: battery & disk usage straight from Lockdown domains (~60ms total)
            battery_out: dict[str, Any] = {}
            ld_batt = await _get_lockdown_domain(lockdown, "com.apple.mobile.battery")
            if ld_batt:
                battery_out = {
                    "level": ld_batt.get("BatteryCurrentCapacity"),
                    "is_charging": ld_batt.get("BatteryIsCharging"),
                    "external_connected": ld_batt.get("ExternalConnected"),
                    "fully_charged": ld_batt.get("FullyCharged"),
                    "source": "lockdown",
                    "raw": _json_safe(ld_batt),
                }

            storage_out: dict[str, Any] = {}
            ld_disk = await _get_lockdown_domain(lockdown, "com.apple.disk_usage")
            if ld_disk:
                total = ld_disk.get("TotalDiskCapacity")
                free = ld_disk.get("AmountDataAvailable")
                if free is None:
                    free = ld_disk.get("TotalDataAvailable")
                total_int = int(total) if isinstance(total, (int, float)) else None
                free_int = int(free) if isinstance(free, (int, float)) else None
                storage_out = {
                    "total_bytes": total_int,
                    "free_bytes": free_int,
                    "total_gb": round(total_int / (1024**3), 2) if total_int is not None else None,
                    "free_gb": round(free_int / (1024**3), 2) if free_int is not None else None,
                    "source": "lockdown",
                }

            # 2. Optional DiagnosticsService (cycle count, temperature) with short timeout
            if not skip_extras:
                diag = None
                try:
                    async def _read_diag() -> Optional[dict[str, Any]]:
                        nonlocal diag
                        diag = mods["DiagnosticsService"](lockdown)
                        if hasattr(diag, "connect"):
                            await _maybe_await(diag.connect())
                        return await _maybe_await(diag.get_battery())

                    batt = await asyncio.wait_for(_read_diag(), timeout=service_timeout)
                    if isinstance(batt, dict):
                        merged_raw = dict(battery_out.get("raw") or {})
                        merged_raw.update(_json_safe(batt))
                        battery_out = {
                            "level": batt.get("CurrentCapacity", battery_out.get("level")),
                            "is_charging": batt.get("IsCharging", battery_out.get("is_charging")),
                            "external_connected": batt.get("ExternalConnected", battery_out.get("external_connected")),
                            "fully_charged": batt.get("FullyCharged", battery_out.get("fully_charged")),
                            "cycle_count": batt.get("CycleCount"),
                            "temperature_c": (
                                round(batt["Temperature"] / 100.0, 2)
                                if isinstance(batt.get("Temperature"), (int, float))
                                else None
                            ),
                            "source": "diagnostics",
                            "raw": merged_raw,
                        }
                except Exception as exc:
                    warnings.append(f"diagnostics: {str(exc) or type(exc).__name__}")
                finally:
                    if diag is not None:
                        await _close_quietly(diag)

            # 3. Optional AFC storage fallback only if Lockdown disk_usage was unavailable
            if not skip_extras and not storage_out:
                afc = None
                try:
                    async def _read_afc_storage() -> Any:
                        nonlocal afc
                        afc = mods["AfcService"](lockdown)
                        if hasattr(afc, "connect"):
                            await _maybe_await(afc.connect())
                        return await _maybe_await(afc.get_device_info())

                    dev_info = await asyncio.wait_for(_read_afc_storage(), timeout=service_timeout)
                    if isinstance(dev_info, dict):
                        total = int(dev_info["FSTotalBytes"]) if "FSTotalBytes" in dev_info else None
                        free = int(dev_info["FSFreeBytes"]) if "FSFreeBytes" in dev_info else None
                        storage_out = {
                            "model": dev_info.get("Model"),
                            "total_bytes": total,
                            "free_bytes": free,
                            "total_gb": round(total / (1024**3), 2) if total is not None else None,
                            "free_gb": round(free / (1024**3), 2) if free is not None else None,
                            "source": "afc",
                        }
                except Exception as exc:
                    warnings.append(f"afc_storage: {str(exc) or type(exc).__name__}")
                finally:
                    if afc is not None:
                        await _close_quietly(afc)

            result: dict[str, Any] = {
                "ok": True,
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "device": _json_safe(info),
                "battery": _json_safe(battery_out),
                "storage": _json_safe(storage_out),
            }
            if warnings:
                result["warnings"] = warnings
            return result
        except Exception as exc:
            return _format_device_error(exc, "device_info")
        finally:
            if lockdown is not None:
                await _close_quietly(lockdown)

    try:
        return await asyncio.wait_for(_impl(), timeout=timeout)
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "action": "device_info",
            "error": f"timed out after {timeout}s",
            "error_type": "TimeoutError",
        }


def device_info(
    serial: Optional[str] = None,
    timeout: float = 10.0,
    *,
    fast: bool = False,
    skip_diagnostics: bool = False,
    service_timeout: float = 1.5,
) -> dict[str, Any]:
    """Sync wrapper for `async_device_info`."""
    return _run_coro(
        async_device_info(
            serial=serial,
            timeout=timeout,
            fast=fast,
            skip_diagnostics=skip_diagnostics,
            service_timeout=service_timeout,
        )
    )


async def async_list_files(
    path: str = "/DCIM",
    serial: Optional[str] = None,
    recursive: bool = False,
    max_entries: int = 200,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """List files/directories on the iPhone via read-only AfcService."""
    t0 = time.perf_counter()
    mods, err = _import_pmd3()
    if err:
        return err

    target_path, path_err = _normalize_afc_path(path)
    if path_err or target_path is None:
        return path_err or {"ok": False, "error": "invalid AFC path"}

    async def _impl() -> dict[str, Any]:
        lockdown = None
        afc = None
        try:
            lockdown = await _open_lockdown(mods, serial=serial)
            afc = mods["AfcService"](lockdown)
            if hasattr(afc, "connect"):
                await _maybe_await(afc.connect())

            entries: list[dict[str, Any]] = []
            truncated = False

            async def _collect(cur_dir: str) -> None:
                nonlocal truncated
                if len(entries) >= max_entries:
                    truncated = True
                    return
                names = await _maybe_await(afc.listdir(cur_dir))
                for name in sorted(names):
                    if len(entries) >= max_entries:
                        truncated = True
                        return
                    full_path = posixpath.join(cur_dir, name)
                    st: dict[str, Any] = {}
                    try:
                        st = await _maybe_await(afc.stat(full_path))
                    except Exception:
                        pass
                    ifmt = st.get("st_ifmt", "")
                    if ifmt == "S_IFDIR":
                        ftype = "dir"
                    elif ifmt == "S_IFLNK":
                        ftype = "link"
                    elif ifmt == "S_IFREG":
                        ftype = "file"
                    else:
                        ftype = str(ifmt or "unknown")
                    item: dict[str, Any] = {
                        "name": name,
                        "path": full_path,
                        "type": ftype,
                        "size": st.get("st_size"),
                        "mtime": _json_safe(st.get("st_mtime")),
                    }
                    entries.append(item)
                    if recursive and ftype == "dir":
                        await _collect(full_path)

            await _collect(target_path)
            return {
                "ok": True,
                "path": target_path,
                "count": len(entries),
                "truncated": truncated,
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "entries": entries,
            }
        except Exception as exc:
            return _format_device_error(exc, "list_files")
        finally:
            if afc is not None:
                await _close_quietly(afc)
            if lockdown is not None:
                await _close_quietly(lockdown)

    try:
        return await asyncio.wait_for(_impl(), timeout=timeout)
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "action": "list_files",
            "error": f"timed out after {timeout}s",
            "error_type": "TimeoutError",
        }


def list_files(
    path: str = "/DCIM",
    serial: Optional[str] = None,
    recursive: bool = False,
    max_entries: int = 200,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Sync wrapper for `async_list_files`."""
    return _run_coro(
        async_list_files(
            path=path,
            serial=serial,
            recursive=recursive,
            max_entries=max_entries,
            timeout=timeout,
        )
    )


async def async_read_file_bytes(
    remote_path: str,
    serial: Optional[str] = None,
    max_bytes: int = 25 * 1024 * 1024,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Read a single AFC file into memory with a hard size cap (for browser preview/download)."""
    t0 = time.perf_counter()
    mods, err = _import_pmd3()
    if err:
        return err

    src, path_err = _normalize_afc_path(remote_path)
    if path_err or src is None:
        return path_err or {"ok": False, "error": "invalid AFC path"}

    async def _impl() -> dict[str, Any]:
        lockdown = None
        afc = None
        handle = None
        try:
            lockdown = await _open_lockdown(mods, serial=serial)
            afc = mods["AfcService"](lockdown)
            if hasattr(afc, "connect"):
                await _maybe_await(afc.connect())

            resolved = src
            if hasattr(afc, "resolve_path"):
                try:
                    resolved = await _maybe_await(afc.resolve_path(src))
                except Exception:
                    resolved = src

            st = await _maybe_await(afc.stat(resolved))
            if st.get("st_ifmt") == "S_IFDIR":
                return {
                    "ok": False,
                    "action": "read_file_bytes",
                    "error": f"remote path is a directory: {src}",
                    "error_type": "IsADirectoryError",
                }

            total_size = int(st.get("st_size") or 0)
            if max_bytes > 0 and total_size > max_bytes:
                return {
                    "ok": False,
                    "action": "read_file_bytes",
                    "error": f"file too large ({total_size} bytes > limit {max_bytes} bytes): {src}",
                    "error_type": "FileTooLargeError",
                    "size": total_size,
                    "max_bytes": max_bytes,
                }

            if all(hasattr(afc, m) for m in ("fopen", "fread", "fclose")) and total_size > 0:
                handle = await _maybe_await(afc.fopen(resolved, "r"))
                if not handle:
                    raise RuntimeError(f"failed to open remote file: {resolved}")
                remaining = total_size
                buf = bytearray()
                chunk_size = 1024 * 1024
                while remaining > 0:
                    to_read = min(chunk_size, remaining)
                    chunk = await _maybe_await(afc.fread(handle, to_read))
                    if not chunk:
                        break
                    buf.extend(chunk)
                    remaining -= len(chunk)
                data = bytes(buf)
            else:
                data = await _maybe_await(afc.get_file_contents(resolved))

            if st.get("st_size") is not None and len(data) != total_size:
                raise IOError(f"文件传输中断，仅收到 {len(data)}/{total_size} 字节")
            return {
                "ok": True,
                "remote_path": src,
                "size": len(data),
                "bytes": data,
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception as exc:
            return _format_device_error(exc, "read_file_bytes")
        finally:
            if handle is not None and afc is not None:
                try:
                    await _maybe_await(afc.fclose(handle))
                except Exception:
                    pass
            if afc is not None:
                await _close_quietly(afc)
            if lockdown is not None:
                await _close_quietly(lockdown)

    try:
        return await asyncio.wait_for(_impl(), timeout=timeout)
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "action": "read_file_bytes",
            "error": f"timed out after {timeout}s",
            "error_type": "TimeoutError",
        }


def read_file_bytes(
    remote_path: str,
    serial: Optional[str] = None,
    max_bytes: int = 25 * 1024 * 1024,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Sync wrapper for `async_read_file_bytes`."""
    return _run_coro(
        async_read_file_bytes(
            remote_path=remote_path,
            serial=serial,
            max_bytes=max_bytes,
            timeout=timeout,
        )
    )


async def async_pull_file(
    remote_path: str,
    local_path: str,
    serial: Optional[str] = None,
    timeout: float = 60.0,
    chunk_size: int = 1024 * 1024,
) -> dict[str, Any]:
    """Pull a single file from the iPhone via read-only AfcService (streaming chunks when available)."""
    t0 = time.perf_counter()
    mods, err = _import_pmd3()
    if err:
        return err

    src, path_err = _normalize_afc_path(remote_path)
    if path_err or src is None:
        return path_err or {"ok": False, "error": "invalid AFC path"}
    dst = Path(os.path.expanduser(local_path)).resolve()

    async def _impl() -> dict[str, Any]:
        lockdown = None
        afc = None
        handle = None
        tmp_path: Optional[Path] = None
        try:
            lockdown = await _open_lockdown(mods, serial=serial)
            afc = mods["AfcService"](lockdown)
            if hasattr(afc, "connect"):
                await _maybe_await(afc.connect())

            resolved = src
            if hasattr(afc, "resolve_path"):
                try:
                    resolved = await _maybe_await(afc.resolve_path(src))
                except Exception:
                    resolved = src

            st = await _maybe_await(afc.stat(resolved))
            if st.get("st_ifmt") == "S_IFDIR":
                return {
                    "ok": False,
                    "action": "pull_file",
                    "error": f"remote path is a directory: {src}",
                    "error_type": "IsADirectoryError",
                }

            dst.parent.mkdir(parents=True, exist_ok=True)
            total_size = int(st.get("st_size") or 0)
            streamed = False
            written = 0

            if st.get("st_size") is not None and all(hasattr(afc, m) for m in ("fopen", "fread", "fclose")):
                fd, tmp_name = tempfile.mkstemp(prefix=".ia_pull_", dir=str(dst.parent))
                tmp_path = Path(tmp_name)
                try:
                    handle = await _maybe_await(afc.fopen(resolved, "r"))
                    if not handle:
                        raise RuntimeError(f"failed to open remote file: {resolved}")
                    with os.fdopen(fd, "wb") as fp:
                        fd = -1
                        remaining = total_size
                        while remaining > 0:
                            to_read = min(chunk_size, remaining)
                            chunk = await _maybe_await(afc.fread(handle, to_read))
                            if not chunk:
                                break
                            fp.write(chunk)
                            written += len(chunk)
                            remaining -= len(chunk)
                    if written != total_size:
                        raise IOError(f"文件传输中断，仅收到 {written}/{total_size} 字节")
                    os.replace(tmp_path, dst)
                    tmp_path = None
                    streamed = True
                finally:
                    if fd >= 0:
                        os.close(fd)
                    if handle is not None:
                        try:
                            await _maybe_await(afc.fclose(handle))
                        except Exception:
                            pass
                        handle = None
                    if tmp_path is not None and tmp_path.exists():
                        try:
                            tmp_path.unlink()
                        except Exception:
                            pass
            else:
                data = await _maybe_await(afc.get_file_contents(resolved))
                if st.get("st_size") is not None and len(data) != total_size:
                    raise IOError(f"文件传输中断，仅收到 {len(data)}/{total_size} 字节")
                fd, tmp_name = tempfile.mkstemp(prefix=".ia_pull_", dir=str(dst.parent))
                try:
                    with os.fdopen(fd, "wb") as fp:
                        fp.write(data)
                    os.replace(tmp_name, dst)
                finally:
                    Path(tmp_name).unlink(missing_ok=True)
                written = len(data)

            return {
                "ok": True,
                "remote_path": src,
                "local_path": str(dst),
                "bytes": written,
                "streamed": streamed,
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception as exc:
            return _format_device_error(exc, "pull_file")
        finally:
            if handle is not None and afc is not None:
                try:
                    await _maybe_await(afc.fclose(handle))
                except Exception:
                    pass
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
            if afc is not None:
                await _close_quietly(afc)
            if lockdown is not None:
                await _close_quietly(lockdown)

    try:
        return await asyncio.wait_for(_impl(), timeout=timeout)
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "action": "pull_file",
            "error": f"timed out after {timeout}s",
            "error_type": "TimeoutError",
        }


def pull_file(
    remote_path: str,
    local_path: str,
    serial: Optional[str] = None,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Sync wrapper for `async_pull_file`."""
    return _run_coro(
        async_pull_file(
            remote_path=remote_path,
            local_path=local_path,
            serial=serial,
            timeout=timeout,
        )
    )


async def async_list_installed_apps(
    query: Optional[str] = None,
    app_type: str = "Any",
    serial: Optional[str] = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """List installed iOS apps via InstallationProxyService (read-only, no WDA)."""
    t0 = time.perf_counter()
    mods, err = _import_pmd3()
    if err:
        return err

    needle = query.strip().lower() if query else None

    async def _impl() -> dict[str, Any]:
        lockdown = None
        proxy = None
        try:
            lockdown = await _open_lockdown(mods, serial=serial)
            proxy = mods["InstallationProxyService"](lockdown)
            if hasattr(proxy, "connect"):
                await _maybe_await(proxy.connect())
            raw_apps = await _maybe_await(
                proxy.get_apps(application_type=app_type, calculate_sizes=False)
            )
            apps: list[dict[str, Any]] = []
            for bundle_id, meta in sorted(raw_apps.items()):
                display_name = (
                    meta.get("CFBundleDisplayName")
                    or meta.get("CFBundleName")
                    or bundle_id
                )
                version = meta.get("CFBundleShortVersionString") or meta.get("CFBundleVersion")
                atype = meta.get("ApplicationType")
                if needle:
                    hay = f"{bundle_id} {display_name} {meta.get('CFBundleName', '')}".lower()
                    if needle not in hay:
                        continue
                apps.append(
                    {
                        "bundle_id": bundle_id,
                        "name": display_name,
                        "version": version,
                        "type": atype,
                    }
                )
            return {
                "ok": True,
                "count": len(apps),
                "app_type": app_type,
                "query": query,
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "apps": apps,
            }
        except Exception as exc:
            return _format_device_error(exc, "list_installed_apps")
        finally:
            if proxy is not None:
                await _close_quietly(proxy)
            if lockdown is not None:
                await _close_quietly(lockdown)

    try:
        return await asyncio.wait_for(_impl(), timeout=timeout)
    except asyncio.TimeoutError:
        return {
            "ok": False,
            "action": "list_installed_apps",
            "error": f"timed out after {timeout}s",
            "error_type": "TimeoutError",
        }


def list_installed_apps(
    query: Optional[str] = None,
    app_type: str = "Any",
    serial: Optional[str] = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Sync wrapper for `async_list_installed_apps`."""
    return _run_coro(
        async_list_installed_apps(
            query=query,
            app_type=app_type,
            serial=serial,
            timeout=timeout,
        )
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _emit(data: Any) -> int:
    print(json.dumps(data, ensure_ascii=False, indent=2))
    if isinstance(data, dict) and data.get("ok") is False:
        return 1
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="os_bridge",
        description="L0 Headless OS & App-Protocol bridge for iphone-agent",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_res = sub.add_parser("resolve", help="Resolve a shorthand or deep-link spec")
    p_res.add_argument("spec", help='e.g. "高德导航 虹桥站", "付款码", "shortcut 打卡 ok"')

    p_do = sub.add_parser("intent", help="Resolve a natural-language Chinese/English intent")
    p_do.add_argument("text", help='e.g. "导航去虹桥站", "淘宝搜降噪耳机", "查看电量"')

    p_list = sub.add_parser("list", help="List registered deep links")
    p_list.add_argument("--category", default=None, help="Filter by category")

    p_sc = sub.add_parser("shortcut", help="Build a Shortcuts run URL")
    p_sc.add_argument("name", help="Shortcut name")
    p_sc.add_argument("text", nargs="?", default=None, help="Optional text input")

    p_info = sub.add_parser("info", help="Read device info, battery, and storage (no WDA)")
    p_info.add_argument("--serial", default=None, help="Optional device UDID")
    p_info.add_argument("--fast", action="store_true", help="Lockdown-only fast path (~60ms, skip Diagnostics/AFC)")

    p_files = sub.add_parser("files", help="List device files via read-only AFC")
    p_files.add_argument("path", nargs="?", default="/DCIM", help="Remote AFC path")
    p_files.add_argument("--recursive", action="store_true", help="Recurse into subdirectories")
    p_files.add_argument("--max", dest="max_entries", type=int, default=200, help="Max entries")
    p_files.add_argument("--serial", default=None, help="Optional device UDID")

    p_pull = sub.add_parser("pull", help="Pull a single file via read-only AFC")
    p_pull.add_argument("remote_path", help="Remote AFC file path")
    p_pull.add_argument("local_path", help="Local destination path")
    p_pull.add_argument("--serial", default=None, help="Optional device UDID")

    p_apps = sub.add_parser("apps", help="List installed apps via InstallationProxy")
    p_apps.add_argument("query", nargs="?", default=None, help="Optional filter substring")
    p_apps.add_argument("--type", dest="app_type", default="Any", help="Any|User|System")
    p_apps.add_argument("--serial", default=None, help="Optional device UDID")

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.cmd == "resolve":
        return _emit(resolve_go(args.spec))
    if args.cmd == "intent":
        return _emit(resolve_natural_intent(args.text))
    if args.cmd == "list":
        return _emit({"ok": True, "items": list_deeplinks(category=args.category)})
    if args.cmd == "shortcut":
        try:
            url = shortcut_url(args.name, text=args.text)
            return _emit({"ok": True, "kind": "shortcut", "name": args.name, "url": url})
        except ValueError as exc:
            return _emit({"ok": False, "error": str(exc)})
    if args.cmd == "info":
        return _emit(device_info(serial=args.serial, fast=args.fast))
    if args.cmd == "files":
        return _emit(
            list_files(
                path=args.path,
                serial=args.serial,
                recursive=args.recursive,
                max_entries=args.max_entries,
            )
        )
    if args.cmd == "pull":
        return _emit(pull_file(args.remote_path, args.local_path, serial=args.serial))
    if args.cmd == "apps":
        return _emit(
            list_installed_apps(
                query=args.query,
                app_type=args.app_type,
                serial=args.serial,
            )
        )
    parser.error(f"unknown command: {args.cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
