#!/usr/bin/env python3
"""
iphone-agent L1 Trace-to-Skill Compiler & Deterministic Self-Healing Skill Runner.

Pure Python 3.9+ stdlib (zero external dependencies) so both `/usr/bin/python3`
and MCP/CLI wrappers can import it with sub-millisecond cold start.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = PROJECT_ROOT / "skills"
TRACES_DIR = PROJECT_ROOT / ".scratch" / "traces"

SUPPORTED_OPS = frozenset({
    "deeplink",
    "shortcut",
    "open",
    "url",
    "tap",
    "tap_text",
    "ocr_tap",
    "swipe",
    "scroll",
    "type",
    "key",
    "wait",
    "wait_text",
    "sleep",
    "assert_text",
})

# Consecutive steps using these ops (with no anchors/retries/optional flags)
# can be sent in a single on-device WDA /fast/batch request.
WDA_BATCH_OPS = frozenset({
    "tap",
    "tap_text",
    "swipe",
    "scroll",
    "type",
    "url",
    "key",
    "wait",
    "sleep",
})

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_PLACEHOLDER_RE = re.compile(r"\{\{|\}\}|\{([A-Za-z_][A-Za-z0-9_]*)(\|url)?\}")
_SLEEP_OPS = frozenset({"sleep"})
_WAIT_TEXT_OPS = frozenset({"wait_text", "wait"})


class SkillError(Exception):
    """Base error for skill validation, loading, rendering, or compilation."""


class SkillValidationError(SkillError, ValueError):
    """Raised when a skill definition fails schema validation."""


class SkillParamError(SkillError, ValueError):
    """Raised when required template parameters are missing or invalid."""


def _now_ms() -> float:
    return time.monotonic() * 1000.0


def _round_ms(ms: float) -> float:
    return round(max(0.0, ms), 1)


def _normalize_skill_name(name: str) -> str:
    if name.endswith(".json"):
        return name[:-5]
    return name


def _resolve_dir(skills_dir: Optional[Union[Path, str]]) -> Path:
    return Path(skills_dir) if skills_dir is not None else SKILLS_DIR


def _as_str_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v is not None and str(v) != ""]
    return [str(value)]


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Template rendering
# ---------------------------------------------------------------------------

def resolve_params(
    params: Optional[Dict[str, Any]],
    param_specs: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Validate required parameters and apply defaults from skill param specs."""
    provided = dict(params or {})
    specs = param_specs if isinstance(param_specs, dict) else {}
    resolved: Dict[str, Any] = dict(provided)
    missing: List[str] = []

    for key, spec in specs.items():
        val = resolved.get(key)
        is_empty = val is None or (isinstance(val, str) and val == "")
        if isinstance(spec, dict):
            required = bool(spec.get("required", False))
            has_default = "default" in spec and spec["default"] is not None
            if is_empty:
                if has_default:
                    resolved[key] = spec["default"]
                elif required:
                    missing.append(key)
        elif spec is True and is_empty:
            missing.append(key)

    if missing:
        joined = ", ".join(missing)
        raise SkillParamError(f"Missing required parameter(s): {joined}")
    return resolved


def _render_string(template: str, params: Dict[str, Any]) -> str:
    missing: List[str] = []

    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        if token == "{{":
            return "{"
        if token == "}}":
            return "}"
        key = match.group(1)
        modifier = match.group(2)
        if key not in params or params[key] is None:
            if key not in missing:
                missing.append(key)
            return token
        raw = str(params[key])
        if modifier == "|url":
            return urllib.parse.quote(raw, safe="")
        return raw

    rendered = _PLACEHOLDER_RE.sub(_replace, template)
    if missing:
        joined = ", ".join(missing)
        raise SkillParamError(f"Missing template parameter(s) in {template!r}: {joined}")
    return rendered


def render_params(
    obj: Any,
    params: Optional[Dict[str, Any]] = None,
    param_specs: Optional[Dict[str, Any]] = None,
) -> Any:
    """
    Safely substitute `{param}` and URL-encoded `{param|url}` placeholders
    recursively across strings, lists, tuples, and dicts.

    Non-string scalars (int, float, bool, None) are preserved untouched.
    Escaped literal braces `{{` and `}}` render as `{` and `}`.
    Raises SkillParamError when any required or referenced param is missing.
    """
    resolved = resolve_params(params, param_specs)

    def _walk(value: Any) -> Any:
        if isinstance(value, str):
            return _render_string(value, resolved)
        if isinstance(value, dict):
            return {k: _walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_walk(v) for v in value]
        if isinstance(value, tuple):
            return tuple(_walk(v) for v in value)
        return value

    return _walk(obj)


# ---------------------------------------------------------------------------
# Validation & Registry
# ---------------------------------------------------------------------------

def validate_skill(skill: Any) -> List[str]:
    """Validate a skill dict and return a list of human-readable error strings."""
    errors: List[str] = []
    if not isinstance(skill, dict):
        return ["Skill must be a JSON object"]

    name = skill.get("name")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        errors.append("Field 'name' must match ^[A-Za-z0-9][A-Za-z0-9_-]*$")

    desc = skill.get("description")
    if desc is not None and not isinstance(desc, str):
        errors.append("Field 'description' must be a string")

    params = skill.get("params")
    if params is not None:
        if not isinstance(params, dict):
            errors.append("Field 'params' must be an object")
        else:
            for pname, pspec in params.items():
                if not isinstance(pname, str) or not pname:
                    errors.append("Param names must be non-empty strings")
                elif not isinstance(pspec, dict):
                    errors.append(f"Param '{pname}' spec must be an object")

    steps = skill.get("steps")
    if not isinstance(steps, list) or len(steps) == 0:
        errors.append("Field 'steps' must be a non-empty list")
    else:
        for idx, step in enumerate(steps):
            if not isinstance(step, dict):
                errors.append(f"Step {idx} must be an object")
                continue
            op = step.get("op")
            if not isinstance(op, str) or op not in SUPPORTED_OPS:
                errors.append(
                    f"Step {idx} has unsupported op {op!r} "
                    f"(expected one of {sorted(SUPPORTED_OPS)})"
                )
                continue
            if "retries" in step:
                retries = step["retries"]
                if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
                    errors.append(f"Step {idx} 'retries' must be a non-negative integer")
            if "optional" in step and not isinstance(step["optional"], bool):
                errors.append(f"Step {idx} 'optional' must be a boolean")
            if "wait_ms" in step:
                w = step["wait_ms"]
                if isinstance(w, bool) or not isinstance(w, (int, float)) or w < 0:
                    errors.append(f"Step {idx} 'wait_ms' must be a non-negative number")
            if op == "deeplink" and not step.get("target"):
                errors.append(f"Step {idx} ('deeplink') requires 'target'")
            if op == "shortcut" and not step.get("name") and not step.get("target"):
                errors.append(f"Step {idx} ('shortcut') requires 'name' or 'target'")
            if op == "open" and not any(step.get(k) for k in ("app", "bundleId", "target")):
                errors.append(f"Step {idx} ('open') requires 'app', 'bundleId', or 'target'")
            if op == "url" and not step.get("url"):
                errors.append(f"Step {idx} ('url') requires 'url'")
            if op == "tap" and ("x" not in step or "y" not in step):
                errors.append(f"Step {idx} ('tap') requires 'x' and 'y'")
            if op in ("tap_text", "ocr_tap") and not step.get("text"):
                errors.append(f"Step {idx} ({op!r}) requires 'text'")
            if op == "swipe" and not step.get("points") and not all(
                k in step for k in ("x1", "y1", "x2", "y2")
            ):
                errors.append(f"Step {idx} ('swipe') requires 'x1','y1','x2','y2' or 'points'")
            if op == "type" and "text" not in step:
                errors.append(f"Step {idx} ('type') requires 'text'")
            if op in _WAIT_TEXT_OPS and not step.get("text") and not step.get("expect"):
                errors.append(f"Step {idx} ({op!r}) requires 'text' or 'expect'")
            if op == "assert_text" and not any(
                step.get(k) for k in ("text", "expect", "not_text", "expect_not")
            ):
                errors.append(
                    f"Step {idx} ('assert_text') requires 'text', 'expect', 'not_text', or 'expect_not'"
                )
            if op == "sleep":
                ms = step.get("ms")
                if isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms < 0:
                    errors.append(f"Step {idx} ('sleep') requires non-negative numeric 'ms'")

    anchors = skill.get("anchors")
    if anchors is not None:
        if not isinstance(anchors, dict):
            errors.append("Field 'anchors' must be an object")
        else:
            for key in ("start_expect", "end_expect", "end_expect_not"):
                val = anchors.get(key)
                if val is not None and not isinstance(val, (str, list)):
                    errors.append(f"anchors.{key} must be a string or list of strings")

    return errors


def list_skills(skills_dir: Optional[Union[Path, str]] = None) -> List[Dict[str, Any]]:
    """List all skills stored under `skills_dir` with summary metadata."""
    directory = _resolve_dir(skills_dir)
    if not directory.exists():
        return []
    summaries: List[Dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            errors = validate_skill(data)
            summaries.append({
                "name": data.get("name", path.stem),
                "description": data.get("description", ""),
                "params": data.get("params", {}),
                "step_count": len(data.get("steps", [])) if isinstance(data.get("steps"), list) else 0,
                "anchors": data.get("anchors", {}),
                "path": str(path),
                "valid": len(errors) == 0,
                "errors": errors,
            })
        except Exception as exc:
            summaries.append({
                "name": path.stem,
                "description": "",
                "params": {},
                "step_count": 0,
                "anchors": {},
                "path": str(path),
                "valid": False,
                "errors": [f"Failed to parse JSON: {exc}"],
            })
    return summaries


def load_skill(
    name: str,
    skills_dir: Optional[Union[Path, str]] = None,
    *,
    validate: bool = True,
) -> Dict[str, Any]:
    """Load and optionally validate `skills/<name>.json`."""
    directory = _resolve_dir(skills_dir)
    skill_name = _normalize_skill_name(name)
    if not _NAME_RE.fullmatch(skill_name):
        raise SkillValidationError(f"Invalid skill name: {name!r}")
    path = directory / f"{skill_name}.json"
    if not path.exists():
        raise FileNotFoundError(f"Skill not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if validate:
        errors = validate_skill(data)
        if errors:
            raise SkillValidationError(f"Invalid skill '{skill_name}': {'; '.join(errors)}")
    return data


def save_skill(
    skill: Dict[str, Any],
    skills_dir: Optional[Union[Path, str]] = None,
    *,
    overwrite: bool = True,
) -> Path:
    """Validate and atomically save a skill JSON file to `skills/<name>.json`."""
    errors = validate_skill(skill)
    if errors:
        raise SkillValidationError(f"Cannot save invalid skill: {'; '.join(errors)}")
    directory = _resolve_dir(skills_dir)
    path = directory / f"{skill['name']}.json"
    if path.exists() and not overwrite:
        raise FileExistsError(f"Skill already exists: {path}")
    _atomic_write_json(path, skill)
    return path


def delete_skill(name: str, skills_dir: Optional[Union[Path, str]] = None) -> bool:
    """Delete `skills/<name>.json`. Returns True if deleted, False if absent."""
    directory = _resolve_dir(skills_dir)
    skill_name = _normalize_skill_name(name)
    if not _NAME_RE.fullmatch(skill_name):
        raise SkillValidationError(f"Invalid skill name: {name!r}")
    path = directory / f"{skill_name}.json"
    if not path.exists():
        return False
    path.unlink()
    return True


# ---------------------------------------------------------------------------
# Trace Recorder & Compiler
# ---------------------------------------------------------------------------

def load_trace(path: Union[Path, str]) -> List[Dict[str, Any]]:
    """Read a JSONL trace file into a list of event dicts."""
    p = Path(path)
    events: List[Dict[str, Any]] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw:
            continue
        events.append(json.loads(raw))
    return events


class SkillRecorder:
    """Appends timestamped phone action traces to `.scratch/traces/<session>.jsonl`."""

    def __init__(
        self,
        session: Optional[str] = None,
        traces_dir: Optional[Union[Path, str]] = None,
    ) -> None:
        raw_session = session if session is not None else f"trace-{time.strftime('%Y%m%d-%H%M%S')}"
        self.session = _normalize_skill_name(str(raw_session))
        if not _NAME_RE.fullmatch(self.session):
            raise SkillValidationError(f"Invalid recorder session name: {raw_session!r}")
        self.traces_dir = (Path(traces_dir) if traces_dir is not None else TRACES_DIR).resolve()
        candidate = (self.traces_dir / f"{self.session}.jsonl").resolve()
        if candidate.parent != self.traces_dir:
            raise SkillValidationError(f"Recorder session escapes traces_dir: {raw_session!r}")
        self.path = candidate

    def record(
        self,
        action: Union[str, Dict[str, Any]],
        params: Optional[Dict[str, Any]] = None,
        *,
        ok: bool = True,
        observed: Optional[str] = None,
        expect: Optional[Union[str, List[str]]] = None,
        error: Optional[str] = None,
        ms: Optional[float] = None,
        timestamp: Optional[float] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Append a single trace event to the JSONL file and return it."""
        if isinstance(action, dict):
            op = str(action.get("op") or action.get("action") or "")
            step_params = {
                k: v for k, v in action.items() if k not in ("op", "action")
            }
            if params:
                step_params.update(params)
        else:
            op = str(action)
            step_params = dict(params or {})

        event: Dict[str, Any] = {
            "ts": round(timestamp if timestamp is not None else time.time(), 3),
            "action": op,
            "params": step_params,
            "ok": bool(ok),
        }
        if observed is not None:
            event["observed"] = observed
        if expect is not None:
            event["expect"] = _as_str_list(expect)
        if error is not None:
            event["error"] = error
        if ms is not None:
            event["ms"] = _round_ms(ms)
        if extra:
            event.update(extra)

        self.traces_dir.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def events(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        return load_trace(self.path)


def _extract_anchor_from_observed(
    observed: str,
    param_values: Dict[str, str],
) -> Optional[str]:
    text = observed.strip()
    if not text:
        return None
    # Prefer an anchor matching a parameterized value so compiled skills stay dynamic.
    for _, val in sorted(param_values.items(), key=lambda kv: len(kv[1]), reverse=True):
        if val and val in text:
            return val
    # Otherwise pick the first clean non-empty line, capped for stability.
    for line in text.splitlines():
        candidate = line.strip()
        if candidate:
            return candidate[:40]
    return None


def _parameterize_string(text: str, ordered_params: Sequence[Tuple[str, str]]) -> str:
    result = text
    for pname, raw_val in ordered_params:
        if not raw_val:
            continue
        encoded_val = urllib.parse.quote(raw_val, safe="")
        # Replace exact raw value first; only substitute percent-encoded form when distinct.
        if raw_val in result:
            result = result.replace(raw_val, "{" + pname + "}")
        elif encoded_val != raw_val and encoded_val in result:
            result = result.replace(encoded_val, "{" + pname + "|url}")
    return result


def _parameterize_obj(obj: Any, ordered_params: Sequence[Tuple[str, str]]) -> Any:
    if isinstance(obj, str):
        return _parameterize_string(obj, ordered_params)
    if isinstance(obj, dict):
        return {k: _parameterize_obj(v, ordered_params) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_parameterize_obj(v, ordered_params) for v in obj]
    return obj


def _event_to_step(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    op = event.get("op") or event.get("action")
    if not isinstance(op, str) or op not in SUPPORTED_OPS:
        return None
    raw_params = event.get("params")
    step: Dict[str, Any] = {"op": op}
    if isinstance(raw_params, dict):
        for k, v in raw_params.items():
            if k != "op":
                step[k] = v
    # Also accept flat step dicts recorded directly.
    reserved = {"ts", "timestamp", "action", "params", "ok", "observed", "error", "ms", "op"}
    for k, v in event.items():
        if k not in reserved and k not in step:
            step[k] = v
    return step


def compile_trace(
    trace_events: Union[Sequence[Dict[str, Any]], Path, str],
    name: str,
    description: str,
    param_values: Optional[Dict[str, str]] = None,
    *,
    save: bool = True,
    skills_dir: Optional[Union[Path, str]] = None,
    end_expect: Optional[Union[str, Sequence[str]]] = None,
    max_sleep_ms: float = 5000.0,
) -> Dict[str, Any]:
    """
    Compile recorded trace events into a clean, reusable skill JSON definition:
    - Drops failed retry attempts (`ok: False`)
    - Collapses consecutive `sleep` steps (summing `ms`, capped at `max_sleep_ms`)
    - Deduplicates consecutive identical `wait_text`/`wait` steps
    - Parameterizes values listed in `param_values` (e.g. {"query": "瑞幸"} -> "{query}")
    - Attaches post-step `expect` anchors from observed screen text
    - Saves to `skills/<name>.json` when `save=True`
    """
    events = load_trace(trace_events) if isinstance(trace_events, (str, Path)) else list(trace_events)
    pvals = {str(k): str(v) for k, v in (param_values or {}).items() if v is not None}
    ordered_params = sorted(pvals.items(), key=lambda kv: len(kv[1]), reverse=True)

    steps: List[Dict[str, Any]] = []
    last_anchor: Optional[str] = None

    for event in events:
        if not isinstance(event, dict):
            continue
        # Drop failed retry steps.
        if event.get("ok") is False:
            continue

        step = _event_to_step(event)
        if step is None:
            continue

        op = step["op"]

        # Normalize and collapse consecutive sleep steps.
        if op in _SLEEP_OPS:
            ms_val = float(step.get("ms", 0) or 0)
            if ms_val <= 0:
                continue
            if steps and steps[-1]["op"] == "sleep":
                combined = min(max_sleep_ms, float(steps[-1]["ms"]) + ms_val)
                steps[-1]["ms"] = int(combined) if combined.is_integer() else round(combined, 1)
            else:
                capped = min(max_sleep_ms, ms_val)
                step["ms"] = int(capped) if capped.is_integer() else round(capped, 1)
                steps.append(step)
            continue

        # Collapse consecutive identical wait_text/wait steps.
        if (
            op in _WAIT_TEXT_OPS
            and steps
            and steps[-1]["op"] == op
            and steps[-1] == step
        ):
            continue

        # Attach post-step expect anchor from explicit expect or observed screen text.
        explicit_expect = _as_str_list(event.get("expect"))
        if explicit_expect:
            step["expect"] = explicit_expect
            last_anchor = explicit_expect[0]
        elif op not in _WAIT_TEXT_OPS and op != "assert_text":
            observed = event.get("observed")
            if isinstance(observed, str) and observed.strip():
                anchor = _extract_anchor_from_observed(observed, pvals)
                if anchor:
                    step["expect"] = [anchor]
                    last_anchor = anchor
        elif op in _WAIT_TEXT_OPS and step.get("text"):
            last_anchor = "" if step.get("gone") else str(step["text"])

        steps.append(step)

    if not steps:
        raise SkillValidationError("Cannot compile trace: no successful supported steps found")

    # Parameterize step payloads and anchors.
    param_steps = _parameterize_obj(steps, ordered_params)
    param_specs: Dict[str, Dict[str, Any]] = {
        pname: {
            "required": True,
            "description": f"Parameter '{pname}'",
            "example": raw_val,
        }
        for pname, raw_val in pvals.items()
    }

    if end_expect is not None:
        final_anchors = _parameterize_obj(_as_str_list(end_expect), ordered_params)
    elif last_anchor:
        final_anchors = _parameterize_obj([last_anchor], ordered_params)
    else:
        final_anchors = []

    skill: Dict[str, Any] = {
        "name": _normalize_skill_name(name),
        "description": description,
        "params": param_specs,
        "steps": param_steps,
        "anchors": {"end_expect": final_anchors},
        "source": "compiled_trace",
    }

    errors = validate_skill(skill)
    if errors:
        raise SkillValidationError(f"Compiled skill failed validation: {'; '.join(errors)}")

    if save:
        save_skill(skill, skills_dir=skills_dir)

    return skill


# ---------------------------------------------------------------------------
# Deterministic Self-Healing Runner
# ---------------------------------------------------------------------------

def _text_matches(needle: str, haystack: str, *, case_sensitive: bool = False) -> bool:
    if case_sensitive:
        return needle in haystack
    return needle.lower() in haystack.lower()


def _is_batch_eligible(step: Dict[str, Any]) -> bool:
    op = step.get("op", "")
    if op not in WDA_BATCH_OPS:
        return False
    if step.get("optional") or step.get("replace") or step.get("points") or step.get("gesture"):
        return False
    if int(step.get("retries", 0) or 0) > 0:
        return False
    if step.get("expect") or step.get("expect_not"):
        return False
    return True


def _strip_meta_keys(step: Dict[str, Any]) -> Dict[str, Any]:
    return {
        k: v
        for k, v in step.items()
        if k not in ("expect", "expect_not", "optional", "retries", "case_sensitive", "via")
    }


def _check_anchors(
    observed: str,
    expect: List[str],
    expect_not: List[str],
    *,
    case_sensitive: bool = False,
) -> Optional[str]:
    for needle in expect:
        if not _text_matches(needle, observed, case_sensitive=case_sensitive):
            return f"Anchor mismatch: expected text {needle!r} not found"
    for forbidden in expect_not:
        if _text_matches(forbidden, observed, case_sensitive=case_sensitive):
            return f"Anchor mismatch: forbidden text {forbidden!r} was present"
    return None


class SkillRunner:
    """
    Executes compiled skills deterministically with zero LLM calls.

    Pluggable backend callbacks:
    - `executor(step_dict) -> dict`: runs a single step and returns `{"ok": bool, ...}`.
    - `observer(mode="auto") -> str`: returns current visible text (OCR or UI tree).
    - `batch_executor(steps_list) -> dict`: optional callback to run consecutive
      on-device WDA-compatible steps in one `/fast/batch` round-trip.
    """

    def __init__(
        self,
        executor: Callable[[Dict[str, Any]], Dict[str, Any]],
        observer: Optional[Callable[..., str]] = None,
        batch_executor: Optional[Callable[[List[Dict[str, Any]]], Dict[str, Any]]] = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        default_wait_timeout: float = 5.0,
        poll_interval: float = 0.2,
        skills_dir: Optional[Union[Path, str]] = None,
    ) -> None:
        self.executor = executor
        self.observer = observer
        self.batch_executor = batch_executor
        self.sleep_fn = sleep_fn
        self.default_wait_timeout = default_wait_timeout
        self.poll_interval = poll_interval
        self.skills_dir = skills_dir

    def _observe(self, mode: str = "auto") -> str:
        if self.observer is None:
            return ""
        try:
            res = self.observer(mode=mode)
        except TypeError:
            res = self.observer(mode)
        return res if isinstance(res, str) else str(res)

    def _build_failure(
        self,
        skill_name: str,
        completed_steps: List[Dict[str, Any]],
        failed_index: int,
        failed_step: Dict[str, Any],
        error: str,
        t0_ms: float,
        screen_snapshot: Optional[str] = None,
        via: str = "auto",
    ) -> Dict[str, Any]:
        snapshot = screen_snapshot
        if snapshot is None and self.observer is not None:
            try:
                snapshot = self._observe(via)
            except Exception as exc:
                snapshot = f"<observer error: {exc}>"
        return {
            "ok": False,
            "skill": skill_name,
            "completed_steps": completed_steps,
            "failed_step_index": failed_index,
            "failed_step": failed_step,
            "error": error,
            "screen_snapshot": snapshot or "",
            "recoverable": True,
            "ms": _round_ms(_now_ms() - t0_ms),
        }

    def _exec_wait_text(self, step: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        target_text = _as_str_list(step.get("text") or step.get("expect"))
        timeout = float(step.get("timeout", self.default_wait_timeout))
        via = str(step.get("via", "auto"))
        case_sensitive = bool(step.get("case_sensitive", False))

        if self.observer is None:
            res = self.executor(step)
            if not isinstance(res, dict):
                res = {"ok": bool(res)}
            return res, ""

        deadline = time.monotonic() + max(0.0, timeout)
        last_seen = ""
        while True:
            last_seen = self._observe(via)
            def matches(text: str) -> bool:
                if not step.get("exact"):
                    return _text_matches(text, last_seen, case_sensitive=case_sensitive)
                normalize = lambda s: s.strip() if case_sensitive else s.strip().casefold()
                return any(normalize(line) == normalize(text) for line in last_seen.splitlines())

            missing = [t for t in target_text if matches(t) == bool(step.get("gone"))]
            if not missing:
                return {"ok": True, "matched": target_text, "via": via}, last_seen
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "ok": False,
                    "error": f"Timed out after {timeout:.1f}s waiting for text: {missing}",
                    "via": via,
                }, last_seen
            self.sleep_fn(min(self.poll_interval, remaining))

    def _exec_assert_text(self, step: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
        expect = _as_str_list(step.get("text")) + _as_str_list(step.get("expect"))
        expect_not = _as_str_list(step.get("not_text")) + _as_str_list(step.get("expect_not"))
        via = str(step.get("via", "auto"))
        case_sensitive = bool(step.get("case_sensitive", False))

        if self.observer is None:
            res = self.executor(step)
            if not isinstance(res, dict):
                res = {"ok": bool(res)}
            return res, ""

        observed = self._observe(via)
        mismatch = _check_anchors(observed, expect, expect_not, case_sensitive=case_sensitive)
        if mismatch:
            return {"ok": False, "error": mismatch, "via": via}, observed
        return {"ok": True, "expect": expect, "expect_not": expect_not, "via": via}, observed

    def _exec_single_step(self, step: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], Optional[str], str]:
        op = step["op"]
        via = str(step.get("via", "auto"))
        expect = _as_str_list(step.get("expect"))
        expect_not = _as_str_list(step.get("expect_not"))
        case_sensitive = bool(step.get("case_sensitive", False))
        snapshot: Optional[str] = None

        if op == "sleep":
            ms = float(step.get("ms", 0) or 0)
            if ms > 0:
                self.sleep_fn(ms / 1000.0)
            res: Dict[str, Any] = {"ok": True, "op": "sleep", "ms": ms}
            return True, res, snapshot, ""

        if op in _WAIT_TEXT_OPS:
            res, snapshot = self._exec_wait_text(step)
            if not res.get("ok"):
                return False, res, snapshot, str(res.get("error") or f"{op} failed")
            if expect_not and self.observer is not None:
                obs = snapshot if snapshot is not None else self._observe(via)
                snapshot = obs
                mismatch = _check_anchors(obs, [], expect_not, case_sensitive=case_sensitive)
                if mismatch:
                    return False, res, snapshot, mismatch
            return True, res, snapshot, ""

        if op == "assert_text":
            res, snapshot = self._exec_assert_text(step)
            if not res.get("ok"):
                return False, res, snapshot, str(res.get("error") or "assert_text failed")
            return True, res, snapshot, ""

        # Delegate action step to backend executor.
        raw_res = self.executor(step)
        res = raw_res if isinstance(raw_res, dict) else {"ok": bool(raw_res)}
        if not res.get("ok", False):
            return False, res, snapshot, str(res.get("error") or f"Step '{op}' failed")

        wait_ms = float(step.get("wait_ms", 0) or 0)
        if wait_ms > 0:
            self.sleep_fn(wait_ms / 1000.0)

        if (expect or expect_not) and self.observer is not None:
            snapshot = self._observe(via)
            mismatch = _check_anchors(snapshot, expect, expect_not, case_sensitive=case_sensitive)
            if mismatch:
                return False, res, snapshot, mismatch

        return True, res, snapshot, ""

    def run(
        self,
        skill: Union[Dict[str, Any], str],
        params: Optional[Dict[str, Any]] = None,
        *,
        start_step: int = 0,
    ) -> Dict[str, Any]:
        """Run a skill (dict or registry name) deterministically."""
        t0 = _now_ms()
        skill_def = load_skill(skill, skills_dir=self.skills_dir) if isinstance(skill, str) else skill
        errors = validate_skill(skill_def)
        if errors:
            raise SkillValidationError(f"Invalid skill: {'; '.join(errors)}")

        name = skill_def["name"]
        param_specs = skill_def.get("params") or {}
        resolved = resolve_params(params, param_specs)
        rendered_steps: List[Dict[str, Any]] = render_params(skill_def["steps"], resolved)
        rendered_anchors: Dict[str, Any] = render_params(skill_def.get("anchors") or {}, resolved)

        if start_step < 0 or start_step > len(rendered_steps):
            raise ValueError(f"start_step {start_step} out of range (0..{len(rendered_steps)})")

        completed: List[Dict[str, Any]] = []
        batched_groups = 0
        i = start_step
        n = len(rendered_steps)

        start = _as_str_list(rendered_anchors.get("start_expect"))
        if start and i == 0:
            screen = self._observe()
            mismatch = _check_anchors(screen, start, [])
            if mismatch:
                return self._build_failure(name, completed, 0, rendered_steps[0],
                                           "起始界面不符，未执行动作。" + mismatch, t0, screen)
        while i < n:
            step = rendered_steps[i]

            # Group consecutive on-device WDA-compatible steps when batch_executor is available.
            if self.batch_executor is not None and _is_batch_eligible(step):
                j = i + 1
                while j < n and _is_batch_eligible(rendered_steps[j]):
                    j += 1
                if j - i >= 2:
                    group_steps = rendered_steps[i:j]
                    payload = [_strip_meta_keys(s) for s in group_steps]
                    batch_t0 = _now_ms()
                    try:
                        batch_res = self.batch_executor(payload)
                    except Exception as exc:
                        return self._build_failure(
                            name, completed, i, step, f"Batch executor error: {exc}", t0
                        )
                    batch_res = batch_res if isinstance(batch_res, dict) else {"ok": bool(batch_res)}
                    batched_groups += 1
                    per_results = batch_res.get("results")
                    batch_ok = bool(batch_res.get("ok", False))

                    if batch_ok and (not isinstance(per_results, list) or all(
                        isinstance(r, dict) and r.get("ok", False) for r in per_results
                    )):
                        group_ms = _round_ms(_now_ms() - batch_t0)
                        for offset, gstep in enumerate(group_steps):
                            entry_res = (
                                per_results[offset]
                                if isinstance(per_results, list) and offset < len(per_results)
                                else {"ok": True}
                            )
                            completed.append({
                                "index": i + offset,
                                "op": gstep["op"],
                                "step": gstep,
                                "result": entry_res,
                                "ms": entry_res.get("ms", group_ms) if isinstance(entry_res, dict) else group_ms,
                                "batched": True,
                            })
                        i = j
                        continue

                    # Locate the first failing step inside the batch so AI resumes cleanly there.
                    fail_offset = 0
                    fail_err = str(batch_res.get("error") or "Batch execution failed")
                    if (
                        "failed_index" in batch_res
                        and isinstance(batch_res["failed_index"], int)
                        and not isinstance(batch_res["failed_index"], bool)
                    ):
                        fail_offset = max(0, min(batch_res["failed_index"], len(group_steps) - 1))
                    elif isinstance(per_results, list):
                        for offset, r in enumerate(per_results):
                            if not isinstance(r, dict) or not r.get("ok", False):
                                fail_offset = offset
                                if isinstance(r, dict) and r.get("error"):
                                    fail_err = str(r["error"])
                                break
                    for offset in range(fail_offset):
                        gstep = group_steps[offset]
                        entry_res = (
                            per_results[offset]
                            if isinstance(per_results, list) and offset < len(per_results)
                            else {"ok": True}
                        )
                        completed.append({
                            "index": i + offset,
                            "op": gstep["op"],
                            "step": gstep,
                            "result": entry_res,
                            "ms": entry_res.get("ms", 0.0) if isinstance(entry_res, dict) else 0.0,
                            "batched": True,
                        })
                    failed_idx = i + fail_offset
                    return self._build_failure(
                        name, completed, failed_idx, rendered_steps[failed_idx], fail_err, t0
                    )

            # Single-step execution with optional retries and anchor verification.
            retries = int(step.get("retries", 0) or 0)
            optional = bool(step.get("optional", False))
            via = str(step.get("via", "auto"))
            step_t0 = _now_ms()
            last_err = ""
            last_res: Dict[str, Any] = {}
            last_snapshot: Optional[str] = None
            ok = False

            for attempt in range(retries + 1):
                try:
                    ok, last_res, last_snapshot, last_err = self._exec_single_step(step)
                except Exception as exc:
                    ok = False
                    last_res = {"ok": False, "error": str(exc), "uncertain": True}
                    last_err = f"Executor error: {exc}"
                # A submitted action must not run again just because its postcondition failed.
                if ok or last_res.get("uncertain") or last_res.get("ok") or last_res.get("code") == "stopped":
                    break
                if attempt < retries:
                    self.sleep_fn(self.poll_interval)

            step_ms = _round_ms(_now_ms() - step_t0)
            if ok:
                completed.append({
                    "index": i,
                    "op": step["op"],
                    "step": step,
                    "result": last_res,
                    "ms": step_ms,
                    "batched": False,
                })
            elif optional and not last_res.get("uncertain") and last_res.get("code") != "stopped":
                completed.append({
                    "index": i,
                    "op": step["op"],
                    "step": step,
                    "result": last_res,
                    "ms": step_ms,
                    "batched": False,
                    "skipped": True,
                    "error": last_err,
                })
            else:
                return self._build_failure(
                    name,
                    completed,
                    i,
                    step,
                    last_err,
                    t0,
                    screen_snapshot=last_snapshot,
                    via=via,
                )

            i += 1

        # Verify end anchors if observer is available.
        end_expect = _as_str_list(rendered_anchors.get("end_expect"))
        end_expect_not = _as_str_list(rendered_anchors.get("end_expect_not"))
        if (end_expect or end_expect_not) and self.observer is not None:
            obs = self._observe("auto")
            mismatch = _check_anchors(obs, end_expect, end_expect_not)
            if mismatch:
                synth_step: Dict[str, Any] = {"op": "assert_text"}
                if end_expect:
                    synth_step["expect"] = end_expect
                if end_expect_not:
                    synth_step["expect_not"] = end_expect_not
                return self._build_failure(
                    name,
                    completed,
                    n,
                    synth_step,
                    f"End {mismatch}",
                    t0,
                    screen_snapshot=obs,
                )

        return {
            "ok": True,
            "skill": name,
            "params": resolved,
            "completed_steps": completed,
            "batched_groups": batched_groups,
            "ms": _round_ms(_now_ms() - t0),
        }

    def resume(
        self,
        failure_result: Dict[str, Any],
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Resume execution from `failure_result['failed_step_index']`."""
        return self.run(
            failure_result["skill"],
            params=params,
            start_step=int(failure_result["failed_step_index"]),
        )


# ---------------------------------------------------------------------------
# Self-test & CLI
# ---------------------------------------------------------------------------

def _run_self_test() -> None:
    import tempfile

    # 1. Validate all built-in starter skills on disk.
    skills = list_skills()
    names = {s["name"] for s in skills}
    expected_starters = {
        "alipay_paycode",
        "alipay_scan",
        "wechat_scan",
        "taobao_search",
        "xhs_search",
        "bilibili_search",
        "amap_nav",
    }
    assert expected_starters.issubset(names), f"Missing starter skills: {expected_starters - names}"
    for s in skills:
        assert s["valid"], f"Starter skill invalid: {s['name']} -> {s['errors']}"

    # 2. Required param validation & {param|url} substitution.
    tb = load_skill("taobao_search")
    try:
        render_params(tb["steps"], {}, tb.get("params"))
        raise AssertionError("Expected SkillParamError for missing required param 'query'")
    except SkillParamError as exc:
        assert "query" in str(exc)

    rendered = render_params(
        {"url": "https://s.example.com?q={query|url}&raw={query}&esc={{ok}}", "n": 42, "b": True},
        {"query": "瑞幸 咖啡"},
        {"query": {"required": True}},
    )
    assert rendered["url"] == "https://s.example.com?q=%E7%91%9E%E5%B9%B8%20%E5%92%96%E5%95%A1&raw=瑞幸 咖啡&esc={ok}"
    assert rendered["n"] == 42 and rendered["b"] is True

    # Default parameter application.
    with_default = render_params(
        {"q": "{query}"},
        {},
        {"query": {"required": False, "default": "拿铁"}},
    )
    assert with_default == {"q": "拿铁"}

    # 3. SkillRecorder -> compile_trace round-trip.
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        rec = SkillRecorder(session="test_order", traces_dir=tmp_path / "traces")
        rec.record("deeplink", {"target": "taobao:search", "query": "瑞幸"}, ok=True, observed="淘宝搜索")
        rec.record("sleep", {"ms": 300}, ok=True)
        rec.record("sleep", {"ms": 500}, ok=True)
        rec.record("tap_text", {"text": "错误按钮"}, ok=False, error="not found")
        rec.record("tap_text", {"text": "瑞幸生椰拿铁"}, ok=True, observed="瑞幸生椰拿铁 19.9元")
        rec.record("wait_text", {"text": "加入购物车"}, ok=True)
        rec.record("wait_text", {"text": "加入购物车"}, ok=True)

        compiled = compile_trace(
            rec.path,
            name="luckin_demo",
            description="Compiled demo skill",
            param_values={"query": "瑞幸"},
            save=True,
            skills_dir=tmp_path / "skills",
        )
        assert compiled["name"] == "luckin_demo"
        assert compiled["params"]["query"]["required"] is True
        # Failed step dropped, two sleeps collapsed to 800ms, duplicate wait_text collapsed.
        ops = [st["op"] for st in compiled["steps"]]
        assert ops == ["deeplink", "sleep", "tap_text", "wait_text"], f"Unexpected ops: {ops}"
        assert compiled["steps"][0]["query"] == "{query}"
        assert compiled["steps"][1]["ms"] == 800
        assert compiled["steps"][2]["expect"] == ["{query}"]
        assert compiled["anchors"]["end_expect"] == ["加入购物车"]

        loaded = load_skill("luckin_demo", skills_dir=tmp_path / "skills")
        assert loaded == compiled
        assert delete_skill("luckin_demo", skills_dir=tmp_path / "skills") is True
        assert delete_skill("luckin_demo", skills_dir=tmp_path / "skills") is False

    # 4. SkillRunner happy path (with optional wait_text & end_expect).
    executed: List[Dict[str, Any]] = []
    runner = SkillRunner(
        executor=lambda step: (executed.append(step) or {"ok": True}),
        observer=lambda mode="auto": "搜索结果：瑞幸咖啡",
        sleep_fn=lambda _: None,
    )
    res = runner.run("taobao_search", {"query": "瑞幸"})
    assert res["ok"] is True
    assert res["skill"] == "taobao_search"
    assert len(res["completed_steps"]) == 2
    assert executed[0]["query"] == "瑞幸"

    # 5. SkillRunner batch grouping.
    batch_calls: List[List[Dict[str, Any]]] = []
    single_calls: List[Dict[str, Any]] = []
    batch_skill = {
        "name": "batch_demo",
        "description": "Batch test",
        "steps": [
            {"op": "tap", "x": 100, "y": 200},
            {"op": "type", "text": "hello"},
            {"op": "sleep", "ms": 100},
            {"op": "tap_text", "text": "提交", "expect": ["成功"]},
            {"op": "key", "button": "home"},
        ],
    }
    b_runner = SkillRunner(
        executor=lambda step: (single_calls.append(step) or {"ok": True}),
        observer=lambda mode="auto": "操作成功",
        batch_executor=lambda steps: (
            batch_calls.append(steps) or {"ok": True, "results": [{"ok": True, "ms": 5.0} for _ in steps]}
        ),
        sleep_fn=lambda _: None,
    )
    bres = b_runner.run(batch_skill)
    assert bres["ok"] is True
    assert bres["batched_groups"] == 1
    assert len(batch_calls) == 1 and [s["op"] for s in batch_calls[0]] == ["tap", "type", "sleep"]
    assert [s["op"] for s in single_calls] == ["tap_text", "key"]

    # 6. Batch partial failure reports exact failed_step_index.
    bf_runner = SkillRunner(
        executor=lambda step: {"ok": True},
        observer=lambda mode="auto": "当前页面",
        batch_executor=lambda steps: {
            "ok": False,
            "results": [{"ok": True, "ms": 3.0}, {"ok": False, "error": "type blocked"}],
        },
        sleep_fn=lambda _: None,
    )
    bf_res = bf_runner.run(batch_skill)
    assert bf_res["ok"] is False
    assert bf_res["failed_step_index"] == 1
    assert bf_res["failed_step"]["op"] == "type"
    assert len(bf_res["completed_steps"]) == 1
    assert bf_res["recoverable"] is True
    assert bf_res["screen_snapshot"] == "当前页面"

    # 7. Anchor-mismatch self-healing return contract.
    heal_skill = {
        "name": "heal_demo",
        "description": "Self-healing test",
        "steps": [
            {"op": "deeplink", "target": "taobao:search", "query": "耳机"},
            {"op": "tap_text", "text": "筛选", "expect": ["价格区间"]},
            {"op": "tap_text", "text": "确定"},
        ],
    }
    h_runner = SkillRunner(
        executor=lambda step: {"ok": True},
        observer=lambda mode="auto": "登录页面：请输入手机号",
        sleep_fn=lambda _: None,
    )
    h_res = h_runner.run(heal_skill)
    assert h_res["ok"] is False
    assert h_res["skill"] == "heal_demo"
    assert len(h_res["completed_steps"]) == 1
    assert h_res["failed_step_index"] == 1
    assert h_res["failed_step"]["op"] == "tap_text"
    assert "价格区间" in h_res["error"]
    assert h_res["screen_snapshot"] == "登录页面：请输入手机号"
    assert h_res["recoverable"] is True
    assert isinstance(h_res["ms"], (int, float))

    # 8. Optional step failure continues cleanly, retries succeed on 2nd attempt.
    attempts = {"count": 0}

    def flaky_exec(step: Dict[str, Any]) -> Dict[str, Any]:
        if step.get("op") == "tap_text" and step.get("text") == "重试按钮":
            attempts["count"] += 1
            return {"ok": attempts["count"] >= 2, "error": "transient"}
        return {"ok": False, "error": "popup absent"}

    r_runner = SkillRunner(
        executor=flaky_exec,
        observer=lambda mode="auto": "ok",
        sleep_fn=lambda _: None,
    )
    r_res = r_runner.run({
        "name": "retry_opt_demo",
        "description": "Retry and optional demo",
        "steps": [
            {"op": "tap_text", "text": "关闭弹窗", "optional": True},
            {"op": "tap_text", "text": "重试按钮", "retries": 1},
        ],
    })
    assert r_res["ok"] is True
    assert r_res["completed_steps"][0].get("skipped") is True
    assert attempts["count"] == 2

    # 9. Security & edge-case checks (trailing newline, path traversal, bool failed_index).
    assert validate_skill({"name": "foo\n", "steps": [{"op": "sleep", "ms": 10}]}) != []
    for bad_session in ("../escaped", "a/b", "foo\n", ""):
        try:
            SkillRecorder(session=bad_session)
            raise AssertionError(f"Expected SkillValidationError for session={bad_session!r}")
        except SkillValidationError:
            pass
    bool_batch_runner = SkillRunner(
        executor=lambda step: {"ok": True},
        batch_executor=lambda steps: {
            "ok": False,
            "failed_index": True,
            "results": [{"ok": False, "error": "first failed"}, {"ok": False, "error": "second"}],
        },
        sleep_fn=lambda _: None,
    )
    bb_res = bool_batch_runner.run({
        "name": "bool_idx_demo",
        "steps": [{"op": "tap", "x": 1, "y": 2}, {"op": "tap", "x": 3, "y": 4}],
    })
    assert bb_res["ok"] is False and bb_res["failed_step_index"] == 0
    ee_skill = compile_trace(
        [{"action": "sleep", "params": {"ms": 10}, "ok": True}],
        "end_expect_str_demo",
        "end_expect string guard",
        save=False,
        end_expect="成功",
    )
    assert ee_skill["anchors"]["end_expect"] == ["成功"]

    print(
        json.dumps(
            {
                "ok": True,
                "starter_skills_validated": sorted(expected_starters),
                "checks_passed": 9,
            },
            ensure_ascii=False,
        )
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="iphone-agent L1 Skill Registry & Runner CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List available skills")
    p_show = sub.add_parser("show", help="Print a skill JSON definition")
    p_show.add_argument("name", help="Skill name")

    p_val = sub.add_parser("validate", help="Validate one or all skills")
    p_val.add_argument("name", nargs="?", help="Optional skill name")

    sub.add_parser("self-test", help="Run built-in assert-based self-test")

    args = parser.parse_args(argv)

    if args.cmd == "list":
        print(json.dumps(list_skills(), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "show":
        try:
            print(json.dumps(load_skill(args.name), ensure_ascii=False, indent=2))
            return 0
        except (SkillError, FileNotFoundError, json.JSONDecodeError) as exc:
            print(json.dumps({"ok": False, "name": args.name, "error": str(exc)}, ensure_ascii=False))
            return 1
    if args.cmd == "validate":
        if args.name:
            try:
                data = load_skill(args.name, validate=False)
            except (SkillError, FileNotFoundError, json.JSONDecodeError) as exc:
                print(json.dumps({"ok": False, "name": args.name, "errors": [str(exc)]}, ensure_ascii=False))
                return 1
            errs = validate_skill(data)
            ok = len(errs) == 0
            print(json.dumps({"ok": ok, "name": args.name, "errors": errs}, ensure_ascii=False))
            return 0 if ok else 1
        items = list_skills()
        all_ok = all(s["valid"] for s in items)
        print(json.dumps({"ok": all_ok, "count": len(items), "skills": items}, ensure_ascii=False, indent=2))
        return 0 if all_ok else 1
    if args.cmd == "self-test":
        _run_self_test()
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
