#!/usr/bin/env python3
"""PreInvocation Context Guardian hook for Antigravity (CLI, App, IDE).

Monitors the current session's transcript.jsonl tail (bounded 512 KB read) and emits
a zero-model-token plain systemMessage reminder when effective input tokens
(input_tokens + cache_read_tokens) cross 430K (Yellow) or 475K (Red) for 512K-window
sessions, while suppressing reminders whenever the most recent step is an unresolved error.

Note: metadata is intentionally omitted to avoid Antigravity LS ScrubInternalFields
protobuf map panic ("type mismatch: cannot convert string to message").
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
    "yellow_tokens": 430_000,
    "red_tokens": 475_000,
    "uncached_tokens": 0,
}

TAIL_BYTES = 512 * 1024
MIN_PEAK_FOR_COMPACT_DROP = 40_000
COMPACT_DROP_RATIO = 0.55
MAX_CONVERSATIONS = 60


def load_thresholds(home_dir: Path) -> dict[str, int]:
    cfg = dict(DEFAULT_CONFIG)
    cfg_path = home_dir / ".config" / "agent-harness-starter" / "context-guardian.json"
    if not cfg_path.is_file():
        return cfg
    with suppress(OSError, json.JSONDecodeError, TypeError, ValueError):
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k in ("yellow_tokens", "red_tokens"):
                val = data.get(k)
                if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                    cfg[k] = val
            uncached = data.get("uncached_tokens")
            if isinstance(uncached, int) and not isinstance(uncached, bool) and uncached >= 0:
                cfg["uncached_tokens"] = uncached
    cfg["red_tokens"] = max(cfg["red_tokens"], cfg["yellow_tokens"])
    return cfg


def resolve_transcript(payload: dict, home_dir: Path) -> Path | None:
    raw_path = payload.get("transcriptPath")
    if isinstance(raw_path, str) and raw_path.strip():
        candidate = Path(raw_path.strip()).expanduser()
        if candidate.is_file():
            return candidate
    conv_id = payload.get("conversationId")
    if isinstance(conv_id, str) and conv_id.strip():
        cid = conv_id.strip()
        for product in ("antigravity", "antigravity-cli", "antigravity-ide"):
            candidate = (
                home_dir
                / ".gemini"
                / product
                / "brain"
                / cid
                / ".system_generated"
                / "logs"
                / "transcript.jsonl"
            )
            if candidate.is_file():
                return candidate
    return None


def _is_error_entry(entry: dict) -> bool:
    etype = str(entry.get("type") or "")
    status = str(entry.get("status") or "")
    if etype == "ERROR_MESSAGE" or status == "ERROR":
        return True
    err = entry.get("error")
    if isinstance(err, str) and err.strip():
        return True
    if isinstance(err, dict) and err:
        return True
    exit_code = entry.get("exit_code")
    return isinstance(exit_code, int) and exit_code != 0


def _extract_tokens(entry: dict) -> tuple[int, int] | None:
    inp = entry.get("input_tokens")
    cache = entry.get("cache_read_tokens")
    inp = inp if type(inp) is int else 0
    total = inp + (cache if type(cache) is int else 0)
    return (total, max(0, inp)) if total > 0 else None


def inspect_transcript(transcript_path: Path, previous=None) -> dict:
    """Resume at the last complete line; never read more than 512 KiB per invocation."""
    previous = previous or {}
    size = transcript_path.stat().st_size
    offset = previous.get("offset", 0)
    if size < offset:
        previous, offset = {}, 0
    start = max(offset, size - TAIL_BYTES)
    with transcript_path.open("rb") as fh:
        fh.seek(start)
        data = fh.read(size - start)
    if start > offset:  # The first line might be partial.
        cut = data.find(b"\n") + 1
        if not cut:
            return {**previous, "offset": offset, "in_error_state": previous.get("in_error_state", False),
                    "latest_tokens": previous.get("latest_tokens", 0), "boundary_id": previous.get("boundary_id")}
        data, start = data[cut:], start + cut
    boundary = previous.get("boundary_id")
    latest = previous.get("latest_tokens", 0)
    peak = previous.get("peak", 0)
    uncached = previous.get("uncached", 0)
    error = previous.get("in_error_state", False)
    for line in data.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break
        pos, start = start, start + len(line)
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(row, dict):
            continue
        typ, source, status = row.get("type"), row.get("source"), row.get("status")
        compact = False
        if typ == "USER_INPUT" or source == "USER_EXPLICIT":
            request = str(row.get("content", "")).split("<USER_REQUEST>", 1)[-1].lstrip()
            compact = bool(re.match(r"^/compact(?:\s|$)", request))
        if typ == "CHECKPOINT" or compact:
            boundary = f"{pos}:{'COMPACT' if compact else 'CHECKPOINT'}"
            latest = peak = uncached = 0
            error = not compact and _is_error_entry(row)
            # A checkpoint's summary usage belongs to the pre-compaction context.
            continue
        if _is_error_entry(row):
            error = True
        elif (typ == "PLANNER_RESPONSE" or source == "MODEL") and status in ("DONE", "", None):
            usage = _extract_tokens(row)
            if usage is not None:
                tok, input_tokens = usage
                if peak >= MIN_PEAK_FOR_COMPACT_DROP and tok <= int(peak * COMPACT_DROP_RATIO):
                    boundary, peak, uncached = f"{pos}:DROP", 0, 0
                latest, peak = tok, max(peak, tok)
                uncached += input_tokens
            if usage is not None or status == "DONE":
                error = False
        elif status == "DONE" and typ in ("RUN_COMMAND", "VIEW_FILE", "EDIT_FILE", "WRITE_FILE"):
            error = False
    return {"boundary_id": boundary, "latest_tokens": latest, "peak": peak, "uncached": uncached,
            "in_error_state": error, "offset": start}


def _state_file(home_dir: Path) -> Path:
    return home_dir / ".local/share/agent-harness-starter/hook-state/context-guardian-state.json"


def _load_state(path: Path) -> dict:
    if not path.is_file():
        return {}
    with suppress(OSError, json.JSONDecodeError):
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    return {}


def _save_state_atomic(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        with suppress(OSError):
            os.chmod(path.parent, 0o700)
    items = sorted(
        state.items(),
        key=lambda kv: float(kv[1].get("updated_at", 0)) if isinstance(kv[1], dict) else 0.0,
        reverse=True,
    )[:MAX_CONVERSATIONS]
    trimmed = dict(items)
    fd, tmp_name = tempfile.mkstemp(prefix=".cg-state-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(trimmed, ensure_ascii=False, indent=2) + "\n")
        if sys.platform != "win32":
            with suppress(OSError):
                os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except OSError:
        with suppress(OSError):
            os.unlink(tmp_name)


def evaluate_guardian(payload: dict, *, home_dir: Path | None = None, state_path: Path | None = None) -> dict:
    """Evaluate a PreInvocation hook payload and return the stdout JSON dict."""
    home = (home_dir or Path.home()).expanduser()
    thresholds = load_thresholds(home)
    transcript = resolve_transcript(payload, home)
    if transcript is None or not transcript.is_file():
        return {}

    conv_id = str(payload.get("conversationId") or transcript.parent.parent.parent.name)
    st_path = state_path or _state_file(home)
    state = _load_state(st_path)
    rec = state.get(conv_id, {})
    metrics = inspect_transcript(transcript, rec)
    if rec.get("offset") == metrics["offset"]:
        return {}
    fresh_cycle = metrics["boundary_id"] != rec.get("boundary_id") or metrics["offset"] < rec.get("offset", 0)
    sent = set() if fresh_cycle else set(rec.get("sent", ()))
    tokens = metrics["latest_tokens"]
    crossed = {label for limit, label in (
        (thresholds["yellow_tokens"], "黄线"),
        (thresholds["red_tokens"], "红线"),
    ) if tokens >= limit}
    uncached_limit = thresholds.get("uncached_tokens", 0)
    if uncached_limit > 0 and metrics.get("uncached", 0) >= uncached_limit:
        crossed.add("本周期累计未缓存输入")
    new = crossed - sent if not metrics["in_error_state"] else set()
    state[conv_id] = {**metrics, "sent": sorted(sent | new), "updated_at": time.time()}
    _save_state_atomic(st_path, state)
    if not new:
        return {}
    zone_label = next(label for label in ("红线", "黄线", "本周期累计未缓存输入") if label in new)
    msg = (
        f"⚠️ **Context Guardian [{zone_label}]**：最近有效输入 {tokens:,} tokens"
        f"（阈值 {thresholds['yellow_tokens'] // 1000}K/{thresholds['red_tokens'] // 1000}K），"
        f"本周期已观测未缓存输入 {metrics.get('uncached', 0):,} tokens。"
        "请在当前步骤结束后，将目标、关键决策和下一步写入项目 TASK_STATE.md，再执行 `/compact`。"
    )
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": msg,
                }
            }
        ]
    }


def main() -> int:
    try:
        raw_bytes = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read().encode("utf-8", errors="replace")
        raw = raw_bytes.decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            print("{}")
            return 0
        home = Path(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == "--home" else None
        out = evaluate_guardian(payload, home_dir=home)
        print(json.dumps(out, ensure_ascii=True))
    except Exception:  # noqa: BLE001
        print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
