#!/usr/bin/env python3
"""Stop-hook transient-error auto-resume guardian for Antigravity (CLI, App, IDE).

Resumes execution automatically (bounded by max_retries within a sliding window)
only when the execution loop stops with terminationReason == "ERROR" AND the
error matches a strict transient transport/server whitelist while excluding all
fatal, cancellation, quota/429, auth, and 400 validation errors.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path

DEFAULT_CONFIG = {
    "enabled": True,
    "max_retries": 2,
    "window_secs": 300,
    "backoff_secs": [2.0, 5.0],
}

MAX_CONVERSATIONS = 60

_FATAL_ERR_RE = re.compile(
    r"user_canceled|context canceled|context cancelled|canceled by user|cancelled by user|"
    r"resource_exhausted|quota exceeded|rate limit exceeded|usage_limit_exceeded|"
    r"hit your usage limit|\b429\b|too many requests|"
    r"permission_denied|unauthenticated|\b401\b|\b403\b|"
    r"failed_precondition|user location is not supported|invalid_argument|\b400\b|"
    r"context_length_exceeded|context_length|context length|token_limit|token limit|"
    r"billing|payment_required",
    re.IGNORECASE,
)

_TRANSIENT_ERR_RE = re.compile(
    r"\bnot_found\b|\bnotfound\b|http(?:/[0-9.]+)?\s*(?:status\s*)?404\b|"
    r"(?<![A-Za-z0-9_])['\"]?(?:status|code)['\"]?\s*[:=(]?\s*404\b|requested entity was not found|"
    r"unexpected eof|stream reading error|\beof\b|connection reset|reset by peer|"
    r"broken pipe|connection aborted|tls handshake timeout|transport error|"
    r"http(?:/[0-9.]+)?\s*(?:status\s*)?50[0234]\b|"
    r"(?<![A-Za-z0-9_])['\"]?(?:status|code)['\"]?\s*[:=(]?\s*50[0234]\b|"
    r"\b500\s+internal\s+server\s+error\b|\binternal\b.*\b500\b|"
    r"\b502\s+bad\s+gateway\b|\b503\s+service\s+unavailable\b|\b504\s+gateway\s+timeout\b|"
    r"\bunavailable\b|\bdeadline_exceeded\b|bad gateway",
    re.IGNORECASE,
)


def _is_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_num(val: object) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def load_config(home_dir: Path) -> dict:
    cfg = {
        "enabled": DEFAULT_CONFIG["enabled"],
        "max_retries": DEFAULT_CONFIG["max_retries"],
        "window_secs": DEFAULT_CONFIG["window_secs"],
        "backoff_secs": list(DEFAULT_CONFIG["backoff_secs"]),
    }
    cfg_path = home_dir / ".config" / "agent-harness-starter" / "transient-error-resume.json"
    if not cfg_path.is_file():
        return cfg
    with suppress(OSError, json.JSONDecodeError, TypeError, ValueError):
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            if isinstance(data.get("enabled"), bool):
                cfg["enabled"] = data["enabled"]
            if _is_int(data.get("max_retries")):
                cfg["max_retries"] = max(0, min(5, int(data["max_retries"])))
            if _is_num(data.get("window_secs")) and float(data["window_secs"]) > 0:
                cfg["window_secs"] = float(data["window_secs"])
            raw_backoff = data.get("backoff_secs")
            if isinstance(raw_backoff, list) and raw_backoff:
                parsed_backoff = [max(0.0, min(5.0, float(x))) for x in raw_backoff if _is_num(x)]
                if parsed_backoff:
                    cfg["backoff_secs"] = parsed_backoff
    return cfg


def _state_file(home_dir: Path) -> Path:
    return home_dir / ".local/share/agent-harness-starter/hook-state/transient-resume-state.json"


def _load_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    with suppress(OSError, ValueError):
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    return {}


def _save_state_atomic(path: Path, state: dict) -> bool:
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            with suppress(OSError):
                os.chmod(path.parent, 0o700)
        items = sorted(
            state.items(),
            key=lambda kv: float(kv[1]["updated_at"])
            if isinstance(kv[1], dict) and _is_num(kv[1].get("updated_at"))
            else 0.0,
            reverse=True,
        )[:MAX_CONVERSATIONS]
        trimmed = dict(items)
        fd, tmp_name = tempfile.mkstemp(prefix=".tr-state-", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(trimmed, ensure_ascii=False, indent=2) + "\n")
        if sys.platform != "win32":
            with suppress(OSError):
                os.chmod(tmp_name, 0o600)
        attempts = 5 if sys.platform == "win32" else 1
        for attempt in range(attempts):
            try:
                os.replace(tmp_name, path)
                return True
            except PermissionError:
                if attempt + 1 >= attempts:
                    raise
                time.sleep(0.02 * (attempt + 1))
    except OSError:
        if tmp_name:
            with suppress(OSError):
                os.unlink(tmp_name)
        return False
    return False


def is_retryable_transient_error(err_text: str) -> bool:
    text = (err_text or "").strip()
    if not text:
        return False
    if _FATAL_ERR_RE.search(text):
        return False
    return bool(_TRANSIENT_ERR_RE.search(text))


def evaluate_stop_hook(
    payload: dict,
    *,
    home_dir: Path | None = None,
    state_path: Path | None = None,
    sleep_fn=time.sleep,
    now: float | None = None,
) -> dict:
    """Evaluate a Stop hook payload and return {} or {"decision": "continue", "reason": ...}."""
    home = (home_dir or Path.home()).expanduser()
    st_path = state_path or _state_file(home)
    conv_id = str(payload.get("conversationId") or "default").strip() or "default"
    term_reason = str(payload.get("terminationReason") or "").strip().upper()

    if term_reason != "ERROR":
        state = _load_state(st_path)
        if conv_id in state:
            state.pop(conv_id, None)
            _save_state_atomic(st_path, state)
        return {}

    err_text = str(payload.get("error") or "").strip()
    if not is_retryable_transient_error(err_text):
        return {}

    cfg = load_config(home)
    max_retries = int(cfg["max_retries"])
    if not cfg["enabled"] or max_retries <= 0:
        return {}

    now_ts = time.time() if now is None else float(now)
    window_secs = float(cfg["window_secs"])
    backoff_secs = list(cfg["backoff_secs"])

    state = _load_state(st_path)
    rec = state.get(conv_id) if isinstance(state.get(conv_id), dict) else {}
    raw_ts = rec.get("retry_timestamps") if isinstance(rec.get("retry_timestamps"), list) else []
    recent = [float(t) for t in raw_ts if _is_num(t) and 0.0 <= (now_ts - float(t)) <= window_secs]

    if len(recent) >= max_retries:
        if len(recent) != len(raw_ts):
            state[conv_id] = {"retry_timestamps": recent, "updated_at": now_ts}
            _save_state_atomic(st_path, state)
        return {}

    attempt = len(recent) + 1
    delay = backoff_secs[min(attempt - 1, len(backoff_secs) - 1)] if backoff_secs else 0.0
    recent.append(now_ts)
    state[conv_id] = {"retry_timestamps": recent, "updated_at": now_ts}
    if not _save_state_atomic(st_path, state):
        return {}

    if delay > 0 and callable(sleep_fn):
        sleep_fn(delay)

    return {
        "decision": "continue",
        "reason": (
            f"上一轮因瞬时传输或服务端错误中断（自动恢复第 {attempt}/{max_retries} 次），"
            "请从上一步已完成的结果继续执行未完成的任务，不要重复已成功的步骤。"
        ),
    }


def main() -> int:
    try:
        raw_bytes = (
            sys.stdin.buffer.read()
            if hasattr(sys.stdin, "buffer")
            else sys.stdin.read().encode("utf-8", errors="replace")
        )
        raw = raw_bytes.decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            print("{}")
            return 0
        home = Path(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == "--home" else None
        out = evaluate_stop_hook(payload, home_dir=home)
        print(json.dumps(out, ensure_ascii=True))
    except Exception:  # noqa: BLE001
        print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
