"""Local web research, Exa semantic search, URL extraction, and OpenAlex MCP server."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import ipaddress
import json
import logging
import math
import os
import re
import socket
import stat
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import anyio
import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


TAVILY_BASE_URL = "https://api.tavily.com"
EXA_BASE_URL = "https://api.exa.ai"
OPENALEX_BASE_URL = "https://api.openalex.org"
JINA_READER_PREFIX = "https://r.jina.ai/"
USER_AGENT = "web-research-mcp/2.0 (local-agent-tool)"
TOTAL_CALL_BUDGET_SEC = 48.0
NETWORK_BUDGET_SEC = 45.0
DEADLINE_MESSAGE = "deadline_exceeded (45s budget)"
EXTRACTION_PREVIEW_CHARS = 24_000
PAGE_CACHE_TTL_SEC = 24 * 3600
PAGE_CACHE_MAX_ENTRIES = 80
PAGE_CACHE_ID = re.compile(r"^[a-f0-9]{12,32}$")

COOLDOWN_SECONDS: dict[int, int] = {
    402: 6 * 3600,
    429: 60,
    432: 6 * 3600,
    433: 6 * 3600,
    401: 24 * 3600,
    403: 24 * 3600,
}

READ_ONLY_EXTERNAL = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)

READ_ONLY_LOCAL = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


class Deadline:
    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def remaining(self, min_floor: float = 0.5, cap: float | None = None) -> float:
        """Return a positive timeout with an optional floor, or zero after expiry."""
        left = self._end - time.monotonic()
        if left <= 0:
            return 0.0
        timeout = max(left, min_floor)
        return min(timeout, cap) if cap is not None else timeout

    def expired(self) -> bool:
        return time.monotonic() >= self._end


class DeadlineExceeded(ToolError):
    def __init__(self) -> None:
        super().__init__(DEADLINE_MESSAGE)


@asynccontextmanager
async def _request_timeout(deadline: Deadline, cap: float) -> AsyncIterator[None]:
    # Do not let an inactivity timeout (or the minimum timeout floor) extend the call.
    remaining = deadline.remaining(min_floor=0.0)
    if remaining <= 0:
        raise DeadlineExceeded()
    try:
        async with asyncio.timeout(min(remaining, cap)):
            yield
    except TimeoutError:
        if remaining <= cap or deadline.expired():
            raise DeadlineExceeded() from None
        raise httpx.TimeoutException("Request timed out") from None


@dataclass(frozen=True)
class Settings:
    """Resolved runtime credentials and state paths."""

    tavily_keys: tuple[str, ...]
    exa_keys: tuple[str, ...]
    openalex_api_key: str
    openalex_mailto: str
    state_dir: Path


def _default_config_path() -> Path:
    override = os.environ.get("WEB_RESEARCH_CONFIG", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".config" / "web-research-mcp" / "keys.json"


def _default_state_dir() -> Path:
    if override := os.environ.get("WEB_RESEARCH_STATE_DIR"):
        return Path(override)
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
    else:
        xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
        base = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    return base / "web-research-mcp"


def _dedupe_nonempty(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in items:
        item = raw.strip()
        if item and item not in seen and "REPLACE" not in item.upper():
            seen.add(item)
            result.append(item)
    return tuple(result)


def _configured_keys(cfg_list: Any) -> tuple[str, ...]:
    if not isinstance(cfg_list, list):
        return ()
    return _dedupe_nonempty([k for k in cfg_list if isinstance(k, str)])[:4]


def load_settings() -> Settings:
    """Load only this machine's optional key file, which is not part of the package."""
    cfg: dict[str, Any] = {}
    with suppress(OSError, ValueError):
        obj = json.loads(_default_config_path().read_text(encoding="utf-8-sig"))
        if isinstance(obj, dict):
            cfg = obj
    oa = cfg.get("openalex_api_key", "")
    return Settings(tavily_keys=_configured_keys(cfg.get("tavily_keys")),
                    exa_keys=_configured_keys(cfg.get("exa_keys")),
                    openalex_api_key=oa.strip() if isinstance(oa, str) and "REPLACE" not in oa.upper() else "",
                    openalex_mailto="", state_dir=_default_state_dir())


def mask_key(key: str) -> str:
    """Use a diagnostic label without including any part of the key."""
    return "[redacted]"


def _redact_credentials(text: str, settings: Settings) -> str:
    keys = (*settings.exa_keys, *settings.tavily_keys, settings.openalex_api_key)
    secrets = {key for key in keys if key}
    if not secrets:
        return text
    pattern = "|".join(re.escape(secret) for secret in sorted(secrets, key=len, reverse=True))
    return re.sub(pattern, "[redacted]", text)


def key_fingerprint(key: str) -> str:
    """Return a short non-reversible fingerprint so raw keys never hit state files."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


@asynccontextmanager
async def _state_lock(state_path: Path, deadline: Deadline) -> AsyncIterator[None]:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_path.with_suffix(".lock")
    lock_deadline = Deadline(deadline.remaining(min_floor=0.0, cap=2.0))
    acquired = False

    while not acquired:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            acquired = True
        except FileExistsError:
            with suppress(OSError):
                if time.time() - lock_path.stat().st_mtime > 5.0:
                    lock_path.unlink(missing_ok=True)
                    continue
            remaining = lock_deadline.remaining(min_floor=0.0, cap=0.02)
            if not remaining:
                break
            await asyncio.sleep(remaining)

    try:
        yield
    finally:
        if acquired:
            with suppress(OSError):
                lock_path.unlink(missing_ok=True)


TAVILY_QUOTA_TTL_SEC = 30 * 60
TAVILY_QUOTA_REFRESH_TIMEOUT_SEC = 4.0
NEAR_EXHAUSTED_RATIO = 0.95


def _current_month_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def _read_state(state_path: Path) -> dict[str, Any]:
    month = _current_month_utc()
    default = {
        "month": month,
        "next_index": 0,
        "cooldowns": {},
        "reasons": {},
        "calls": {},
        "last_used": {},
        "quota_hints": {},
        "quota_refreshed_at": 0.0,
    }
    if not state_path.is_file():
        return default
    with suppress(OSError, json.JSONDecodeError, TypeError, ValueError):
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            stored_month = str(data.get("month") or month)
            same_month = stored_month == month
            raw_calls = data.get("calls") if same_month and isinstance(data.get("calls"), dict) else {}
            raw_last = data.get("last_used") if isinstance(data.get("last_used"), dict) else {}
            raw_hints = data.get("quota_hints") if same_month and isinstance(data.get("quota_hints"), dict) else {}
            calls: dict[str, int] = {}
            for fp, val in raw_calls.items():
                with suppress(TypeError, ValueError):
                    calls[str(fp)] = max(0, int(val))
            last_used: dict[str, float] = {}
            for fp, val in raw_last.items():
                with suppress(TypeError, ValueError):
                    last_used[str(fp)] = float(val)
            quota_hints: dict[str, dict[str, Any]] = {}
            for fp, info in raw_hints.items():
                if not isinstance(info, dict):
                    continue
                with suppress(TypeError, ValueError):
                    quota_hints[str(fp)] = {
                        "used": max(0, int(info.get("used", 0))),
                        "limit": max(0, int(info.get("limit", 0))),
                        "local_delta": max(0, int(info.get("local_delta", 0))),
                        "updated_at": float(info.get("updated_at", 0.0)),
                    }
            return {
                "month": month,
                "next_index": int(data.get("next_index", 0)),
                "cooldowns": dict(data.get("cooldowns", {})),
                "reasons": dict(data.get("reasons", {})),
                "calls": calls,
                "last_used": last_used,
                "quota_hints": quota_hints,
                "quota_refreshed_at": float(data.get("quota_refreshed_at", 0.0)) if same_month else 0.0,
            }
    return default


def _write_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_name(f"{state_path.name}.{os.getpid()}.tmp")
    tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp_path, state_path)


class KeyPool:
    """Cross-process quota-aware balanced key scheduler with LRU tie-breaking and error cooldowns."""

    def __init__(self, keys: tuple[str, ...], state_path: Path) -> None:
        self.keys = keys
        self.state_path = state_path

    def _effective_ratio(self, fp: str, quota_hints: dict[str, dict[str, Any]]) -> float | None:
        hint = quota_hints.get(fp)
        if not hint:
            return None
        limit = int(hint.get("limit", 0))
        if limit <= 0:
            return None
        used = int(hint.get("used", 0)) + int(hint.get("local_delta", 0))
        return used / limit

    async def ordered_candidates(self, deadline: Deadline) -> list[str]:
        """Return candidate keys ordered to equalize quota usage across the whole pool."""
        n = len(self.keys)
        if n == 0:
            return []

        now = time.time()
        async with _state_lock(self.state_path, deadline):
            state = _read_state(self.state_path)
            cooldowns: dict[str, float] = {
                fp: float(ts) for fp, ts in state["cooldowns"].items() if float(ts) > now
            }
            reasons: dict[str, str] = {
                fp: str(msg) for fp, msg in state["reasons"].items() if fp in cooldowns
            }
            calls: dict[str, int] = dict(state["calls"])
            last_used: dict[str, float] = dict(state["last_used"])
            quota_hints: dict[str, dict[str, Any]] = dict(state["quota_hints"])

            start = state["next_index"] % n
            rotated = [self.keys[(start + offset) % n] for offset in range(n)]
            rr_rank = {k: idx for idx, k in enumerate(rotated)}
            active = [k for k in rotated if cooldowns.get(key_fingerprint(k), 0.0) <= now]

            has_quota_hints = any(self._effective_ratio(key_fingerprint(k), quota_hints) is not None for k in active)

            def _balance_key(key: str) -> tuple[int, float, int, float, int]:
                fp = key_fingerprint(key)
                ratio = self._effective_ratio(fp, quota_hints)
                if has_quota_hints and ratio is not None:
                    tier = 1 if ratio >= NEAR_EXHAUSTED_RATIO else 0
                    # Sort strictly by lowest real usage ratio (1% buckets -> exact ratio), then least-recently-used.
                    return (tier, round(ratio, 4), calls.get(fp, 0), last_used.get(fp, 0.0), rr_rank[key])
                return (0, 0.0, calls.get(fp, 0), last_used.get(fp, 0.0), rr_rank[key])

            ordered_active = sorted(active, key=_balance_key)
            if ordered_active:
                # Reserve in-flight slot immediately so concurrent callers spread evenly across keys.
                chosen_fp = key_fingerprint(ordered_active[0])
                last_used[chosen_fp] = now
                calls[chosen_fp] = calls.get(chosen_fp, 0) + 1
                if chosen_fp in quota_hints:
                    quota_hints[chosen_fp]["local_delta"] = int(quota_hints[chosen_fp].get("local_delta", 0)) + 1

            state["next_index"] = (start + 1) % n
            state["cooldowns"] = cooldowns
            state["reasons"] = reasons
            state["calls"] = calls
            state["last_used"] = last_used
            state["quota_hints"] = quota_hints
            _write_state(self.state_path, state)

        if ordered_active:
            return ordered_active

        cooling_sorted = sorted(rotated, key=lambda k: cooldowns.get(key_fingerprint(k), 0.0))
        return cooling_sorted[:1] if cooling_sorted else []

    async def record_usage(
        self, key: str, weight: int, deadline: Deadline, *, reserved_key: str | None = None
    ) -> None:
        fp = key_fingerprint(key)
        inc = max(1, int(weight))
        delta = (inc - 1) if (reserved_key == key) else inc
        now = time.time()
        async with _state_lock(self.state_path, deadline):
            state = _read_state(self.state_path)
            if delta != 0:
                state["calls"][fp] = max(0, int(state["calls"].get(fp, 0)) + delta)
                if fp in state["quota_hints"]:
                    state["quota_hints"][fp]["local_delta"] = max(
                        0, int(state["quota_hints"][fp].get("local_delta", 0)) + delta
                    )
            if reserved_key and reserved_key != key:
                rfp = key_fingerprint(reserved_key)
                state["calls"][rfp] = max(0, int(state["calls"].get(rfp, 0)) - 1)
                if rfp in state["quota_hints"]:
                    state["quota_hints"][rfp]["local_delta"] = max(
                        0, int(state["quota_hints"][rfp].get("local_delta", 0)) - 1
                    )
            state["last_used"][fp] = now
            state["cooldowns"].pop(fp, None)
            state["reasons"].pop(fp, None)
            _write_state(self.state_path, state)

    async def release_reservation(self, key: str, deadline: Deadline) -> None:
        fp = key_fingerprint(key)
        async with _state_lock(self.state_path, deadline):
            state = _read_state(self.state_path)
            state["calls"][fp] = max(0, int(state["calls"].get(fp, 0)) - 1)
            if fp in state["quota_hints"]:
                state["quota_hints"][fp]["local_delta"] = max(
                    0, int(state["quota_hints"][fp].get("local_delta", 0)) - 1
                )
            _write_state(self.state_path, state)

    async def update_quota_hints(self, updates: dict[str, tuple[int, int]], deadline: Deadline) -> None:
        if not updates:
            return
        now = time.time()
        async with _state_lock(self.state_path, deadline):
            state = _read_state(self.state_path)
            for key, (used, limit) in updates.items():
                fp = key_fingerprint(key)
                state["quota_hints"][fp] = {
                    "used": max(0, int(used)),
                    "limit": max(0, int(limit)),
                    "local_delta": 0,
                    "updated_at": now,
                }
            state["quota_refreshed_at"] = now
            _write_state(self.state_path, state)

    async def needs_quota_refresh(self, ttl_sec: float = TAVILY_QUOTA_TTL_SEC) -> bool:
        if len(self.keys) <= 1:
            return False
        state = _read_state(self.state_path)
        now = time.time()
        if now - float(state.get("quota_refreshed_at", 0.0)) >= ttl_sec:
            return True
        hints = state.get("quota_hints") or {}
        return any(key_fingerprint(k) not in hints for k in self.keys)

    async def mark_cooldown(self, key: str, seconds: int, reason: str, deadline: Deadline) -> None:
        fp = key_fingerprint(key)
        until = time.time() + max(1, seconds)
        async with _state_lock(self.state_path, deadline):
            state = _read_state(self.state_path)
            state["cooldowns"][fp] = until
            state["reasons"][fp] = reason
            _write_state(self.state_path, state)

    async def clear_cooldown(self, key: str, deadline: Deadline) -> None:
        fp = key_fingerprint(key)
        async with _state_lock(self.state_path, deadline):
            state = _read_state(self.state_path)
            changed = fp in state["cooldowns"] or fp in state["reasons"]
            state["cooldowns"].pop(fp, None)
            state["reasons"].pop(fp, None)
            if changed:
                _write_state(self.state_path, state)


def truncate_text(text: str, max_chars: int) -> str:
    """Normalize blank lines and clip long text cleanly without blowing context budgets."""
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    if max_chars > 0 and len(cleaned) > max_chars:
        return f"{cleaned[:max_chars].rstrip()}\n...[truncated at {max_chars} chars]"
    return cleaned


def _extract_error_detail(resp: httpx.Response) -> str:
    with suppress(ValueError, TypeError):
        body = resp.json()
        if isinstance(body, dict):
            msg = body.get("detail") or body.get("error") or body.get("message")
            if isinstance(msg, dict):
                msg = msg.get("error") or str(msg)
            if msg:
                return str(msg)[:160]
    return (resp.text or resp.reason_phrase or "unknown error")[:160].strip()


_BG_QUOTA_TASKS: set[asyncio.Task[Any]] = set()
_TAVILY_REFRESH_INFLIGHT = False


async def _probe_tavily_usage(
    keys: tuple[str, ...], deadline: Deadline, cap: float = TAVILY_QUOTA_REFRESH_TIMEOUT_SEC
) -> tuple[dict[str, tuple[int, int]], list[str]]:
    """Query Tavily GET /usage (0 credits) across configured keys within deadline."""
    remaining = deadline.remaining(min_floor=0.0, cap=cap)
    if remaining <= 0 or not keys:
        return {}, (["deadline_exceeded"] if remaining <= 0 and keys else [])

    # Keep per-request httpx timeout slightly below the outer budget so one slow key
    # fails locally instead of cancelling completed results from healthy keys.
    client_timeout = max(0.2, remaining - 0.5) if remaining > 0.7 else remaining
    updates: dict[str, tuple[int, int]] = {}
    errors: list[str] = []

    async def _probe_one(client: httpx.AsyncClient, idx: int, key: str) -> None:
        try:
            resp = await client.get(f"{TAVILY_BASE_URL}/usage", headers={"Authorization": f"Bearer {key}"})
        except (httpx.HTTPError, TimeoutError) as exc:
            errors.append(f"#{idx}:{type(exc).__name__}")
            return
        if resp.status_code != 200:
            errors.append(f"#{idx}:HTTP {resp.status_code}")
            return
        try:
            data = resp.json()
            acct = data.get("account") or {}
            used = acct.get("plan_usage")
            limit = acct.get("plan_limit")
        except (ValueError, TypeError, AttributeError):
            errors.append(f"#{idx}:invalid JSON")
            return
        if isinstance(used, int) and not isinstance(used, bool) and isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
            updates[key] = (used, limit)
            return
        errors.append(f"#{idx}:missing quota fields")

    try:
        async with (
            asyncio.timeout(remaining),
            httpx.AsyncClient(timeout=client_timeout, headers={"User-Agent": USER_AGENT}) as client,
        ):
            results = await asyncio.gather(*(_probe_one(client, i, k) for i, k in enumerate(keys, start=1)), return_exceptions=True)
            for idx, res in enumerate(results, start=1):
                if isinstance(res, BaseException):
                    errors.append(f"#{idx}:{type(res).__name__}")
    except (TimeoutError, OSError, httpx.HTTPError) as exc:
        errors.append(type(exc).__name__)
    return updates, errors


async def _refresh_tavily_quota_bg(pool: KeyPool) -> None:
    """Background stale-while-revalidate refresh of Tavily /usage (0 credits, 0ms latency on search)."""
    global _TAVILY_REFRESH_INFLIGHT
    try:
        updates, _ = await _probe_tavily_usage(pool.keys, Deadline(TAVILY_QUOTA_REFRESH_TIMEOUT_SEC))
        if updates:
            with suppress(OSError):
                await pool.update_quota_hints(updates, Deadline(3.0))
    finally:
        _TAVILY_REFRESH_INFLIGHT = False


async def _maybe_refresh_tavily_quota(pool: KeyPool, deadline: Deadline) -> None:
    """Schedule non-blocking background /usage sync when stale so the current search pays 0ms wait."""
    global _TAVILY_REFRESH_INFLIGHT
    if _TAVILY_REFRESH_INFLIGHT or deadline.expired() or not await pool.needs_quota_refresh():
        return
    _TAVILY_REFRESH_INFLIGHT = True
    task = asyncio.create_task(_refresh_tavily_quota_bg(pool))
    _BG_QUOTA_TASKS.add(task)
    task.add_done_callback(_BG_QUOTA_TASKS.discard)


async def _rotating_post(
    provider: str,
    base_url: str,
    endpoint: str,
    keys: tuple[str, ...],
    state_path: Path,
    auth_header_fn,
    payload: dict[str, Any],
    *,
    deadline: Deadline,
    timeout_sec: float = 35.0,
    usage_weight: int = 1,
    refresh_tavily_quota: bool = False,
) -> dict[str, Any]:
    if deadline.expired():
        raise DeadlineExceeded()
    if not keys:
        raise ToolError(f"No {provider} API keys configured in the local keys.json.")

    pool = KeyPool(keys, state_path)
    if refresh_tavily_quota:
        with suppress(OSError):
            await _maybe_refresh_tavily_quota(pool, deadline)
    reserved_key: str | None = None
    try:
        candidates = await pool.ordered_candidates(deadline)
        if candidates:
            reserved_key = candidates[0]
    except OSError:
        candidates = list(keys)
    errors: list[str] = []

    async with httpx.AsyncClient(timeout=timeout_sec, headers={"User-Agent": USER_AGENT}) as client:
        for attempt, key in enumerate(candidates, start=1):
            headers = {"Content-Type": "application/json", **auth_header_fn(key)}
            try:
                async with _request_timeout(deadline, timeout_sec):
                    resp = await client.post(f"{base_url}{endpoint}", json=payload, headers=headers)
            except httpx.HTTPError as exc:
                errors.append(f"attempt {attempt}: network error ({type(exc).__name__})")
                continue

            if resp.status_code == 200:
                body = resp.json()
                actual_weight = usage_weight
                if provider == "Tavily" and endpoint == "/extract":
                    ok_count = len(body.get("results") or [])
                    per_five = 2 if str(payload.get("extract_depth") or "basic").lower() == "advanced" else 1
                    actual_weight = ((ok_count + 4) // 5) * per_five if ok_count > 0 else 0
                if not deadline.expired():
                    with suppress(OSError):
                        if actual_weight > 0:
                            await pool.record_usage(key, actual_weight, deadline, reserved_key=reserved_key)
                        elif reserved_key:
                            await pool.release_reservation(reserved_key, deadline)
                return body

            cooldown = COOLDOWN_SECONDS.get(resp.status_code)
            if cooldown is not None or resp.status_code >= 500:
                reason = f"HTTP {resp.status_code}"
                if not deadline.expired():
                    with suppress(OSError):
                        await pool.mark_cooldown(key, cooldown or 30, reason, deadline)
                errors.append(f"attempt {attempt}: {reason}")
                continue

            if reserved_key and not deadline.expired():
                with suppress(OSError):
                    await pool.release_reservation(reserved_key, deadline)
            raise ToolError(f"{provider} {endpoint} rejected request: HTTP {resp.status_code}")

    if reserved_key and not deadline.expired():
        with suppress(OSError):
            await pool.release_reservation(reserved_key, deadline)
    if deadline.expired():
        raise DeadlineExceeded()
    raise ToolError(f"All {provider} keys failed for {endpoint}: {'; '.join(errors)}")


async def _tavily_post(
    endpoint: str, payload: dict[str, Any], settings: Settings, *, deadline: Deadline, timeout_sec: float = 35.0
) -> dict[str, Any]:
    depth = str(payload.get("search_depth") or payload.get("extract_depth") or "basic").lower()
    weight = 2 if depth == "advanced" else 1
    return await _rotating_post(
        provider="Tavily",
        base_url=TAVILY_BASE_URL,
        endpoint=endpoint,
        keys=settings.tavily_keys,
        state_path=settings.state_dir / "tavily_rotation_state.json",
        auth_header_fn=lambda k: {"Authorization": f"Bearer {k}"},
        payload=payload,
        deadline=deadline,
        timeout_sec=timeout_sec,
        usage_weight=weight,
        refresh_tavily_quota=True,
    )


async def _exa_post(
    endpoint: str, payload: dict[str, Any], settings: Settings, *, deadline: Deadline, timeout_sec: float = 40.0
) -> dict[str, Any]:
    return await _rotating_post(
        provider="Exa",
        base_url=EXA_BASE_URL,
        endpoint=endpoint,
        keys=settings.exa_keys,
        state_path=settings.state_dir / "exa_rotation_state.json",
        auth_header_fn=lambda k: {"x-api-key": k},
        payload=payload,
        deadline=deadline,
        timeout_sec=timeout_sec,
        usage_weight=1,
    )


def _jina_global_ip(host: str) -> bool:
    ip = ipaddress.ip_address(host)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv6Address) and (ip.is_site_local or ip.sixtofour is not None or ip.teredo is not None):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved)


def _jina_url_parts(url: str) -> tuple[str, str, int, bool]:
    if not url or len(url) > 8192 or "\\" in url or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise ValueError("Invalid URL")
    parts = urlsplit(url)
    # Reject the whole query, not just known parameter names, to avoid forwarding SAMLResponse or other tokens.
    if parts.query:
        raise ValueError("Query strings are not forwarded")
    if (parts.scheme not in {"http", "https"} or not parts.hostname or
            parts.username is not None or parts.password is not None or "%" in parts.netloc):
        raise ValueError("Invalid authority")
    port = parts.port
    if port == 0:
        raise ValueError("Invalid port")
    host = parts.hostname.encode("idna").decode("ascii").lower().removesuffix(".")
    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    if literal:
        if not _jina_global_ip(host):
            raise ValueError("Non-public address")
    elif ("." not in host or host.endswith((".local", ".localhost", ".internal", ".lan", ".home.arpa", ".onion"))
          or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s) for s in host.split("."))
          or re.fullmatch(r"(?:\d+|0x[0-9a-f]+)(?:\.(?:\d+|0x[0-9a-f]+))*", host)):
        raise ValueError("Non-public or ambiguous hostname")

    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    return parts._replace(netloc=authority, fragment="").geturl(), host, port or (443 if parts.scheme == "https" else 80), literal


async def _jina_read_fallback(
    url: str, *, deadline: Deadline, timeout_sec: float = 25.0
) -> tuple[str | None, str | None]:
    """Send an approved public URL to Jina Reader only after an explicit local opt-in."""
    if os.environ.get("WEB_RESEARCH_ALLOW_JINA_FALLBACK") != "1":
        return None, "Jina Reader fallback is disabled"
    try:
        clean, host, port, literal = _jina_url_parts(url)
        async with _request_timeout(deadline, timeout_sec):
            if not literal:
                addresses = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
                if not addresses or any(not _jina_global_ip(info[4][0]) for info in addresses):
                    return None, "Jina Reader blocked a non-public URL"
            async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=False) as client:
                response = await client.get(JINA_READER_PREFIX + clean,
                                            headers={"User-Agent": USER_AGENT, "Accept": "text/markdown, text/plain;q=0.9"})
    except (OSError, ValueError):
        return None, "Jina Reader blocked an unsafe or unresolved URL"
    except httpx.HTTPError as exc:
        return None, f"Jina Reader network error ({type(exc).__name__})"
    if response.status_code != 200:
        return None, f"Jina Reader HTTP {response.status_code}"
    return (response.text, None) if response.text.strip() else (None, "Jina Reader returned empty body")


async def _openalex_get(
    path: str, settings: Settings, *, deadline: Deadline, params: dict[str, Any] | None = None, timeout_sec: float = 20.0
) -> dict[str, Any]:
    query_params = dict(params or {})
    if settings.openalex_api_key:
        query_params["api_key"] = settings.openalex_api_key
    if settings.openalex_mailto:
        query_params["mailto"] = settings.openalex_mailto

    try:
        async with (
            _request_timeout(deadline, timeout_sec),
            httpx.AsyncClient(timeout=timeout_sec, headers={"User-Agent": USER_AGENT}) as client,
        ):
            resp = await client.get(f"{OPENALEX_BASE_URL}{path}", params=query_params)
    except httpx.HTTPError as exc:
        raise ToolError(f"OpenAlex network error ({type(exc).__name__})") from None

    if resp.status_code != 200:
        raise ToolError(f"OpenAlex request failed: HTTP {resp.status_code}")
    return resp.json()


@dataclass(frozen=True)
class ExtractedPage:
    url: str
    title: str
    provider: str
    representation: Literal["highlights", "text", "raw_content", "markdown"]
    fetched_at: str
    content: str


def _cache_page(cache_dir: Path, page: ExtractedPage, deadline: Deadline) -> Path | None:
    cache_id = hashlib.sha256(
        f"{page.provider}\0{page.representation}\0{page.url}\0{page.content}".encode()
    ).hexdigest()[:16]
    path = cache_dir / f"{cache_id}.json"
    tmp_path = None
    try:
        if deadline.expired() or cache_dir.is_symlink():
            return None
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            mode = cache_dir.stat().st_mode & 0o777
            if mode & 0o700 != 0o700:
                return None
            if mode != 0o700:
                cache_dir.chmod(0o700)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=cache_dir, delete=False) as tmp:
            tmp_path = Path(tmp.name)
            if os.name == "posix":
                os.fchmod(tmp.fileno(), 0o600)
            json.dump(
                {**asdict(page), "cache_id": cache_id, "total_chars": len(page.content)},
                tmp,
                ensure_ascii=False,
            )
        if deadline.expired():
            return None
        os.replace(tmp_path, path)
        return path
    except OSError:
        return None
    finally:
        if tmp_path is not None:
            with suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def _prune_page_cache(cache_dir: Path) -> None:
    cutoff = time.time() - PAGE_CACHE_TTL_SEC
    entries: list[tuple[float, Path]] = []
    with suppress(OSError):
        for path in cache_dir.glob("*.json"):
            if PAGE_CACHE_ID.fullmatch(path.stem) and not path.is_symlink():
                with suppress(OSError):
                    entries.append((path.stat().st_mtime, path))
    for index, (mtime, path) in enumerate(sorted(entries, reverse=True)):
        if index >= PAGE_CACHE_MAX_ENTRIES or mtime < cutoff:
            with suppress(OSError):
                path.unlink(missing_ok=True)


async def _render_extracted_pages(
    pages: list[ExtractedPage], max_chars_per_url: int, settings: Settings, deadline: Deadline
) -> list[str]:
    size_limit = max_chars_per_url if max_chars_per_url > 0 else EXTRACTION_PREVIEW_CHARS
    sizes = [len(page.content) for page in pages]
    batch_overflow = sum(sizes) > EXTRACTION_PREVIEW_CHARS
    cache_dir = (settings.state_dir / "page_cache").absolute()
    cache_paths: dict[int, Path] = {}
    try:
        async with asyncio.timeout(deadline.remaining(min_floor=0.0)):
            for index, page in enumerate(pages):
                if batch_overflow or sizes[index] > size_limit:
                    if deadline.expired():
                        break
                    path = await anyio.to_thread.run_sync(_cache_page, cache_dir, page, deadline, abandon_on_cancel=True)
                    if path is not None:
                        cache_paths[index] = path
            if cache_paths and not deadline.expired():
                await anyio.to_thread.run_sync(_prune_page_cache, cache_dir, abandon_on_cancel=True)
    except TimeoutError:
        pass  # Return the previews and any cache paths confirmed before the deadline.

    caps = [min(size, size_limit) for size in sizes]
    if sum(caps) > EXTRACTION_PREVIEW_CHARS:
        remaining = EXTRACTION_PREVIEW_CHARS
        for count, index in enumerate(sorted(range(len(caps)), key=caps.__getitem__)):
            caps[index] = min(caps[index], remaining // (len(caps) - count))
            remaining -= caps[index]

    lines: list[str] = []
    for index, page in enumerate(pages):
        label = f"[{index + 1}]" if page.provider != "r.jina.ai" else "[fallback: r.jina.ai]"
        title = f"{page.title} ({page.url})" if page.title else page.url
        snippet = page.content[: caps[index]] if deadline.expired() else truncate_text(page.content, caps[index])
        lines.append(f"\n## {label} {title}\n{snippet}")
        path = cache_paths.get(index)
        if path is not None:
            cache_id = path.stem
            lines.append(
                f'[Restorable full text saved: cache_id="{cache_id}", representation={page.representation}, '
                f'total_chars={sizes[index]}, path="{path}" — '
                f'call read_cached(cache_id="{cache_id}", offset=0, limit=8000) to read more]'
            )
        elif batch_overflow or sizes[index] > size_limit:
            lines.append(f"[Full text not saved: recoverable=false, representation={page.representation}, total_chars={sizes[index]}]")
    return lines


async def _extract_pages(
    provider: Literal["Exa", "Tavily"],
    urls: list[str],
    payload: dict[str, Any],
    heading: str,
    max_chars_per_url: int,
    fallback_jina: bool,
    deadline: Deadline,
    total_deadline: Deadline,
) -> str:
    settings = load_settings()
    pages: list[ExtractedPage] = []
    succeeded: set[str] = set()
    failures: dict[str, str] = {}
    lines: list[str] = []
    try:
        if provider == "Exa":
            data = await _exa_post("/contents", payload, settings, deadline=deadline, timeout_sec=45.0)
        else:
            data = await _tavily_post("/extract", payload, settings, deadline=deadline, timeout_sec=45.0)
    except ToolError as exc:
        lines.append(f"{provider} extraction unavailable ({exc}).")
        failures.update(dict.fromkeys(urls, str(exc)))
    else:
        fetched_at = _utc_now_iso()
        lines.append(f"{heading}, fetched_at=`{fetched_at}`):")
        for item in data.get("results") or []:
            uid = str(item.get("id") or "").strip()
            url = str(item.get("url") or uid).strip()
            title = str(item.get("title") or "").strip()
            representation: Literal["highlights", "text", "raw_content", "markdown"]
            if provider == "Exa" and payload.get("highlights"):
                highlights = item.get("highlights") or []
                body = "\n".join(map(str, highlights)) if isinstance(highlights, list) else str(highlights)
                representation = "highlights"
            elif provider == "Tavily":
                body = str(item.get("raw_content") or "")
                representation = "raw_content"
                if not body.strip():
                    body = str(item.get("content") or "")
                    representation = "text"
            else:
                body = str(item.get("text") or "")
                representation = "text"
            if body.strip():
                succeeded.update((uid, url))
                pages.append(ExtractedPage(url, title, provider.lower(), representation, fetched_at, body))
            elif url:
                failures[url] = "empty content"

        for item in data.get("statuses" if provider == "Exa" else "failed_results") or []:
            if not isinstance(item, dict) or (provider == "Exa" and item.get("status") == "success"):
                continue
            error = item.get("error")
            reason = str((error.get("tag") if isinstance(error, dict) else error) or "failed")
            for field in ("id", "url"):
                if item.get(field):
                    failures[str(item[field])] = reason

    still_failed: list[str] = []
    for index, url in enumerate(dict.fromkeys(urls), 1):
        if url in succeeded:
            continue
        reason = failures.get(url, "failed")
        if deadline.expired() or reason == DEADLINE_MESSAGE:
            reason = DEADLINE_MESSAGE
        elif fallback_jina:
            try:
                markdown, error = await _jina_read_fallback(url, deadline=deadline)
            except DeadlineExceeded:
                reason = DEADLINE_MESSAGE
            else:
                if markdown:
                    pages.append(ExtractedPage(url, "", "r.jina.ai", "markdown", _utc_now_iso(), markdown))
                    continue
                reason = f"{provider.lower()}={reason}; {error}"
        still_failed.append(_redact_credentials(f"- URL #{index}: {reason}", settings))

    # Only store the provider's document fields, never request metadata or credentials.
    # Enforce total_deadline across redaction + cache write so the 48s budget covers post-processing.
    redact_cap = max_chars_per_url if max_chars_per_url > 0 else EXTRACTION_PREVIEW_CHARS

    def _redact_all_pages() -> list[ExtractedPage]:
        return [
            replace(
                page,
                url=_redact_credentials(page.url, settings),
                title=_redact_credentials(page.title, settings),
                content=_redact_credentials(page.content, settings),
            )
            for page in pages
        ]

    try:
        async with asyncio.timeout(total_deadline.remaining(min_floor=0.0)):
            pages = await anyio.to_thread.run_sync(_redact_all_pages, abandon_on_cancel=True)
    except TimeoutError:
        pages = [
            replace(
                page,
                url=_redact_credentials(page.url, settings),
                title=_redact_credentials(page.title, settings),
                content=_redact_credentials(page.content[:redact_cap], settings),
            )
            for page in pages
        ]
    lines.extend(await _render_extracted_pages(pages, max_chars_per_url, settings, total_deadline))
    if still_failed:
        lines.append("\n### Failed URLs")
        lines.extend(still_failed)
    return "\n".join(lines)


def reconstruct_abstract(aii: dict[str, list[int]] | None) -> str:
    """Reconstruct readable abstract prose from OpenAlex's inverted index map."""
    if not aii:
        return ""
    tokens: list[tuple[int, str]] = []
    for word, positions in aii.items():
        for pos in positions:
            tokens.append((pos, word))
    tokens.sort(key=lambda pair: pair[0])
    return " ".join(word for _, word in tokens)


def _extract_authors(work: dict[str, Any], max_names: int = 3) -> str:
    names: list[str] = []
    for entry in work.get("authorships") or []:
        author = entry.get("author") or {}
        name = (author.get("display_name") or "").strip()
        if name:
            names.append(name)
    if not names:
        return "Unknown authors"
    if len(names) <= max_names:
        return ", ".join(names)
    return f"{', '.join(names[:max_names])}, et al."


def _extract_venue(work: dict[str, Any]) -> str:
    primary = work.get("primary_location") or {}
    source = primary.get("source") or {}
    return (source.get("display_name") or "").strip() or "Unknown venue"


def _extract_oa_url(work: dict[str, Any]) -> str:
    primary = work.get("primary_location") or {}
    oa = work.get("open_access") or {}
    return (primary.get("pdf_url") or oa.get("oa_url") or "").strip()


def format_bibtex(work: dict[str, Any]) -> str:
    """Build a compact, deterministic BibTeX entry from OpenAlex work metadata."""
    authorships = work.get("authorships") or []
    authors = [
        (a.get("author") or {}).get("display_name", "").strip()
        for a in authorships
        if (a.get("author") or {}).get("display_name")
    ]
    first_last = re.sub(r"[^A-Za-z0-9]", "", (authors[0].split()[-1] if authors else "unknown")) or "unknown"
    year = str(work.get("publication_year") or "nd")
    title = (work.get("display_name") or "").strip()
    title_word = re.sub(r"[^A-Za-z0-9]", "", (title.split()[0] if title else "work")) or "work"
    cite_key = f"{first_last.lower()}{year}{title_word.lower()}"

    work_type = (work.get("type") or "").lower()
    entry_type = "inproceedings" if "proceedings" in work_type else "article"
    venue_field = "booktitle" if entry_type == "inproceedings" else "journal"
    venue = _extract_venue(work)

    doi = (work.get("doi") or "").replace("https://doi.org/", "").strip()
    biblio = work.get("biblio") or {}
    lines = [
        f"@{entry_type}{{{cite_key},",
        f"  title = {{{title}}},",
        f"  author = {{{' and '.join(authors) if authors else 'Unknown'}}},",
        f"  year = {{{year}}},",
    ]
    if venue != "Unknown venue":
        lines.append(f"  {venue_field} = {{{venue}}},")
    if biblio.get("volume"):
        lines.append(f"  volume = {{{biblio['volume']}}},")
    if biblio.get("issue"):
        lines.append(f"  number = {{{biblio['issue']}}},")
    first_page, last_page = biblio.get("first_page"), biblio.get("last_page")
    if first_page and last_page:
        lines.append(f"  pages = {{{first_page}--{last_page}}},")
    elif first_page:
        lines.append(f"  pages = {{{first_page}}},")
    if doi:
        lines.append(f"  doi = {{{doi}}},")
    lines.append("}")
    return "\n".join(lines)


mcp = MCPServer(
    "web-research",
    instructions=(
        "Use OpenAlex for public scholarly queries. For a public URL, use exa_contents or "
        "tavily_extract. Jina Reader fallback is disabled unless explicitly enabled locally. Use Exa or Tavily "
        "search only if configured and the task needs a fresh web search. Keep queries focused, "
        "reuse read_cached when possible, and never send private paths, credentials or non-public content."
    ),
)


@mcp.tool(annotations=READ_ONLY_EXTERNAL)
async def exa_search(
    query: str,
    num_results: int = 8,
    search_type: Literal["auto", "fast", "instant", "deep-lite", "deep", "deep-reasoning"] = "auto",
    content_mode: Literal["highlights", "text"] = "highlights",
    objective: str | None = None,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    start_published_date: str | None = None,
    end_published_date: str | None = None,
    max_chars_per_result: int = 1200,
) -> str:
    """Preferred neural/semantic web search via Exa (4 quota-balanced monthly keys, auto-failover to Tavily). Call proactively for GitHub repos, technical docs, papers, blogs, and primary sources."""
    max_chars_per_result = max(200, min(max_chars_per_result, 4000))
    deadline = Deadline(NETWORK_BUDGET_SEC)
    clean_query = query.strip()
    if not clean_query:
        return "Error: query must not be empty."

    contents_opt: dict[str, Any] = {"highlights": True} if content_mode == "highlights" else {"text": True}
    payload: dict[str, Any] = {
        "query": clean_query,
        "type": search_type,
        "numResults": max(1, min(int(num_results), 20)),
        "contents": contents_opt,
    }
    if objective and objective.strip():
        payload["objective"] = objective.strip()
    if include_domains:
        payload["includeDomains"] = include_domains
    if exclude_domains:
        payload["excludeDomains"] = exclude_domains
    if start_published_date:
        payload["startPublishedDate"] = start_published_date.strip()
    if end_published_date:
        payload["endPublishedDate"] = end_published_date.strip()

    settings = load_settings()
    primary_timeout = 32.0 if settings.tavily_keys else (50.0 if search_type.startswith("deep") else 35.0)
    try:
        data = await _exa_post("/search", payload, settings, deadline=deadline, timeout_sec=primary_timeout)
    except ToolError as exc:
        if settings.tavily_keys and deadline.remaining(min_floor=0.0) >= 6.0 and not isinstance(exc, DeadlineExceeded):
            fallback_payload: dict[str, Any] = {
                "query": clean_query,
                "max_results": max(1, min(int(num_results), 10)),
                "search_depth": "advanced" if search_type.startswith("deep") else "basic",
                "topic": "general",
                "include_answer": False,
                "include_raw_content": False,
                "include_images": False,
            }
            if include_domains:
                fallback_payload["include_domains"] = include_domains
            if exclude_domains:
                fallback_payload["exclude_domains"] = exclude_domains
            if start_published_date:
                fallback_payload["start_date"] = start_published_date.strip()[:10]
            if end_published_date:
                fallback_payload["end_date"] = end_published_date.strip()[:10]
            try:
                fb_data = await _tavily_post("/search", fallback_payload, settings, deadline=deadline)
            except ToolError:
                raise exc from None
            fb_lines = [
                f"Exa Query: `{clean_query}` (auto-fallback=`tavily`, reason=`{exc}`, fetched_at=`{_utc_now_iso()}`)"
            ]
            for idx, item in enumerate(fb_data.get("results") or [], start=1):
                title = (item.get("title") or "Untitled").strip()
                url = (item.get("url") or "").strip()
                safe_content = _redact_credentials(str(item.get("content") or ""), settings)
                fb_lines.append(f"\n### [{idx}] {title}\nURL: {url}\n{truncate_text(safe_content, max_chars_per_result)}")
            return _redact_credentials("\n".join(fb_lines), settings)
        raise
    results = data.get("results") or []
    lines = [
        f"Exa Query: `{clean_query}` (type=`{search_type}`, mode=`{content_mode}`, fetched_at=`{_utc_now_iso()}`)"
    ]
    if not results:
        lines.append("\nNo results returned.")
        return _redact_credentials("\n".join(lines), settings)

    for idx, item in enumerate(results, start=1):
        title = (item.get("title") or "Untitled").strip()
        url = (item.get("url") or "").strip()
        meta_parts: list[str] = []
        if item.get("publishedDate"):
            meta_parts.append(f"date={str(item['publishedDate'])[:10]}")
        if item.get("author"):
            meta_parts.append(f"author={str(item['author']).strip()[:50]}")
        meta_suffix = f" | {' | '.join(meta_parts)}" if meta_parts else ""

        if content_mode == "text":
            body = str(item.get("text") or "")
        else:
            hls = item.get("highlights") or []
            body = "\n".join(str(h).strip() for h in hls if str(h).strip()) if isinstance(hls, list) else str(hls)
            if not body:
                body = str(item.get("text") or "")
        safe_body = _redact_credentials(body, settings)
        lines.append(f"\n### [{idx}] {title}\nURL: {url}{meta_suffix}\n{truncate_text(safe_body, max_chars_per_result)}")
    return _redact_credentials("\n".join(lines), settings)


@mcp.tool(annotations=READ_ONLY_EXTERNAL)
async def exa_contents(
    urls: list[str] | str,
    content_mode: Literal["text", "highlights"] = "text",
    max_age_hours: int | None = None,
    max_chars_per_url: int = 6000,
    fallback_jina: bool = True,
) -> str:
    """Extract Exa text or highlights, with r.jina.ai fallback. Use read_cached to recover clipped content."""
    deadline = Deadline(NETWORK_BUDGET_SEC)
    total_deadline = Deadline(TOTAL_CALL_BUDGET_SEC)
    raw_list = [urls] if isinstance(urls, str) else list(urls)
    clean_urls = [u.strip() for u in raw_list if isinstance(u, str) and u.strip()][:10]
    if not clean_urls:
        return "Error: pass at least one valid URL."

    payload: dict[str, Any] = {"urls": clean_urls}
    if content_mode == "highlights":
        payload["highlights"] = True
    else:
        payload["text"] = True
    if max_age_hours is not None:
        payload["maxAgeHours"] = int(max_age_hours)

    return await _extract_pages(
        "Exa", clean_urls, payload, f"Exa Contents for {len(clean_urls)} URL(s) (mode=`{content_mode}`",
        max_chars_per_url, fallback_jina, deadline, total_deadline,
    )


@mcp.tool(annotations=READ_ONLY_EXTERNAL)
async def tavily_search(
    query: str,
    max_results: int = 5,
    search_depth: Literal["basic", "advanced"] = "basic",
    topic: Literal["general", "news", "finance"] = "general",
    days: int | None = None,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    include_answer: bool = False,
    max_chars_per_result: int = 900,
) -> str:
    """Preferred fast real-time web/news/finance search via Tavily (4 quota-balanced monthly keys, auto-failover to Exa). Call proactively for live facts, releases, and quick lookups."""
    max_chars_per_result = max(200, min(max_chars_per_result, 4000))
    deadline = Deadline(NETWORK_BUDGET_SEC)
    payload: dict[str, Any] = {
        "query": query.strip(),
        "max_results": max(1, min(int(max_results), 10)),
        "search_depth": search_depth,
        "topic": topic,
        "include_answer": include_answer,
        "include_raw_content": False,
        "include_images": False,
    }
    if days is not None and topic == "news":
        payload["days"] = max(1, int(days))
    if include_domains:
        payload["include_domains"] = include_domains
    if exclude_domains:
        payload["exclude_domains"] = exclude_domains

    settings = load_settings()
    primary_timeout = 30.0 if settings.exa_keys else 35.0
    try:
        data = await _tavily_post("/search", payload, settings, deadline=deadline, timeout_sec=primary_timeout)
    except ToolError as exc:
        if settings.exa_keys and deadline.remaining(min_floor=0.0) >= 6.0 and not isinstance(exc, DeadlineExceeded):
            fb_payload: dict[str, Any] = {
                "query": query.strip(),
                "type": "deep" if search_depth == "advanced" else "auto",
                "numResults": max(1, min(int(max_results), 10)),
                "contents": {"highlights": True},
            }
            if include_domains:
                fb_payload["includeDomains"] = include_domains
            if exclude_domains:
                fb_payload["excludeDomains"] = exclude_domains
            if topic == "news":
                fb_payload["category"] = "news"
                if days is not None:
                    start_dt = datetime.fromtimestamp(time.time() - max(1, int(days)) * 86400, UTC)
                    fb_payload["startPublishedDate"] = start_dt.strftime("%Y-%m-%d")
            try:
                fb_data = await _exa_post("/search", fb_payload, settings, deadline=deadline)
            except ToolError:
                raise exc from None
            fb_lines = [
                f"Query: `{query.strip()}` (provider=`tavily`, auto-fallback=`exa`, reason=`{exc}`, fetched_at=`{_utc_now_iso()}`)"
            ]
            for idx, item in enumerate(fb_data.get("results") or [], start=1):
                title = (item.get("title") or "Untitled").strip()
                url = (item.get("url") or "").strip()
                hls = item.get("highlights") or []
                body = "\n".join(str(h).strip() for h in hls if str(h).strip()) if isinstance(hls, list) else str(hls)
                safe_body = _redact_credentials(body or str(item.get("text") or ""), settings)
                fb_lines.append(f"\n### [{idx}] {title}\nURL: {url}\n{truncate_text(safe_body, max_chars_per_result)}")
            return _redact_credentials("\n".join(fb_lines), settings)
        raise
    lines = [
        f"Query: `{query.strip()}` (provider=`tavily`, depth=`{search_depth}`, fetched_at=`{_utc_now_iso()}`)"
    ]
    if include_answer and data.get("answer"):
        safe_ans = _redact_credentials(str(data["answer"]), settings)
        lines.append(f"\n**Summary**: {truncate_text(safe_ans, 1200)}")

    results = data.get("results") or []
    if not results:
        lines.append("\nNo results returned.")
        return _redact_credentials("\n".join(lines), settings)

    for idx, item in enumerate(results, start=1):
        title = (item.get("title") or "Untitled").strip()
        url = (item.get("url") or "").strip()
        score = item.get("score")
        score_str = f" | score={score:.2f}" if isinstance(score, (int, float)) else ""
        safe_content = _redact_credentials(str(item.get("content") or ""), settings)
        snippet = truncate_text(safe_content, max_chars_per_result)
        lines.append(f"\n### [{idx}] {title}\nURL: {url}{score_str}\n{snippet}")
    return _redact_credentials("\n".join(lines), settings)


@mcp.tool(annotations=READ_ONLY_EXTERNAL)
async def tavily_extract(
    urls: list[str] | str,
    extract_depth: Literal["basic", "advanced"] = "basic",
    max_chars_per_url: int = 5000,
    fallback_jina: bool = True,
) -> str:
    """Extract Markdown from up to 10 URLs via Tavily, with r.jina.ai fallback. Use read_cached to recover clipped content."""
    deadline = Deadline(NETWORK_BUDGET_SEC)
    total_deadline = Deadline(TOTAL_CALL_BUDGET_SEC)
    raw_list = [urls] if isinstance(urls, str) else list(urls)
    clean_urls = [u.strip() for u in raw_list if isinstance(u, str) and u.strip()][:10]
    if not clean_urls:
        return "Error: pass at least one valid URL."

    payload = {"urls": clean_urls, "extract_depth": extract_depth, "format": "markdown", "include_images": False}
    return await _extract_pages(
        "Tavily", clean_urls, payload, f"Extracted {len(clean_urls)} URL(s) (provider=`tavily`, depth=`{extract_depth}`",
        max_chars_per_url, fallback_jina, deadline, total_deadline,
    )


@mcp.tool(annotations=READ_ONLY_LOCAL)
def read_cached(cache_id: str, offset: int = 0, limit: int = 8000) -> str:
    """Read a page saved by exa_contents or tavily_extract. Offsets and limits count Unicode characters."""
    if not PAGE_CACHE_ID.fullmatch(cache_id):
        return "Error: cache_id must be 12–32 lowercase hexadecimal characters."
    if offset < 0 or not 1 <= limit <= 32_000:
        return "Error: offset must be >= 0 and limit must be in [1, 32000]."
    cache_dir = load_settings().state_dir / "page_cache"
    path = cache_dir / f"{cache_id}.json"
    try:
        if cache_dir.is_symlink() or path.is_symlink() or time.time() - path.stat().st_mtime > PAGE_CACHE_TTL_SEC:
            return "Error: cached page not found or expired."
        record = json.loads(path.read_text(encoding="utf-8"))
        content = record["content"]
        if not isinstance(content, str) or record["cache_id"] != cache_id:
            return "Error: invalid cached page."
        chunk = content[offset : offset + limit]
        next_offset = offset + len(chunk)
        metadata = {
            "url": record["url"],
            "representation": record["representation"],
            "offset": offset,
            "next_offset": next_offset,
            "total_chars": len(content),
            "has_more": next_offset < len(content),
        }
    except OSError:
        return "Error: cached page not found or unreadable."
    except (ValueError, TypeError, KeyError):
        return "Error: invalid cached page."
    return f"{json.dumps(metadata, ensure_ascii=False)}\n{chunk}"


@mcp.tool(annotations=READ_ONLY_EXTERNAL)
async def openalex_search(
    query: str,
    year_from: int | None = None,
    year_to: int | None = None,
    sort: Literal[
        "relevance_score:desc",
        "cited_by_count:desc",
        "publication_date:desc",
        "publication_year:desc",
    ] = "relevance_score:desc",
    limit: int = 8,
    include_abstract: bool = True,
    max_abstract_chars: int = 700,
) -> str:
    """Search OpenAlex scholarly works returning compact metadata, DOI, OA PDF links, and abstracts."""
    deadline = Deadline(NETWORK_BUDGET_SEC)
    clean_query = query.strip()
    per_page = max(1, min(int(limit), 20))
    params: dict[str, Any] = {
        "per-page": per_page,
        "select": (
            "id,doi,display_name,publication_year,cited_by_count,"
            "primary_location,authorships,open_access,abstract_inverted_index"
        ),
    }
    if clean_query:
        params["search"] = clean_query
        params["sort"] = sort
    else:
        params["sort"] = "cited_by_count:desc" if sort == "relevance_score:desc" else sort

    if year_from is not None and year_to is not None:
        yr_filter = f"{year_from}" if year_from == year_to else f"{year_from}-{year_to}"
        params["filter"] = f"publication_year:{yr_filter}"
    elif year_from is not None:
        params["filter"] = f"publication_year:>{year_from - 1}"
    elif year_to is not None:
        params["filter"] = f"publication_year:<{year_to + 1}"

    settings = load_settings()
    data = await _openalex_get("/works", settings, params=params, deadline=deadline)
    meta = data.get("meta") or {}
    results = data.get("results") or []
    lines = [f"OpenAlex hits: {meta.get('count', len(results))} total (showing {len(results)})"]

    for idx, work in enumerate(results, start=1):
        title = (work.get("display_name") or "Untitled").strip()
        year = work.get("publication_year") or "n.d."
        cited = work.get("cited_by_count", 0)
        venue = _extract_venue(work)
        authors = _extract_authors(work)
        doi = (work.get("doi") or "").strip()
        work_id = (work.get("id") or "").replace("https://openalex.org/", "")
        oa_url = _extract_oa_url(work)

        meta_parts = [f"Year: {year}", f"Cited: {cited}", f"Venue: {venue}", f"ID: {work_id}"]
        if doi:
            meta_parts.append(f"DOI: {doi}")
        if oa_url:
            meta_parts.append(f"OA: {oa_url}")

        block = f"\n### [{idx}] {title}\nAuthors: {authors}\n" + " | ".join(meta_parts)
        if include_abstract:
            abstract = reconstruct_abstract(work.get("abstract_inverted_index"))
            if abstract:
                block += f"\nAbstract: {truncate_text(abstract, max_abstract_chars)}"
        lines.append(block)
    return _redact_credentials("\n".join(lines), settings)


@mcp.tool(annotations=READ_ONLY_EXTERNAL)
async def openalex_work(
    identifier: str,
    include_abstract: bool = True,
    max_abstract_chars: int = 2500,
) -> str:
    """Fetch exact OpenAlex work details and BibTeX by DOI (`10.xxxx/...` or URL) or OpenAlex ID (`W...`)."""
    deadline = Deadline(NETWORK_BUDGET_SEC)
    ident = identifier.strip()
    if not ident:
        return "Error: identifier must not be empty."
    if ident.lower().startswith("doi:"):
        ident = ident[4:].strip()
    if ident.startswith("10."):
        ident = f"https://doi.org/{ident}"
    elif ident.startswith("https://openalex.org/"):
        ident = ident.removeprefix("https://openalex.org/")

    settings = load_settings()
    work = await _openalex_get(
        f"/works/{ident}",
        settings,
        deadline=deadline,
        params={
            "select": (
                "id,doi,display_name,publication_year,cited_by_count,type,"
                "primary_location,biblio,authorships,open_access,"
                "abstract_inverted_index,referenced_works_count"
            )
        },
    )

    title = (work.get("display_name") or "Untitled").strip()
    lines = [
        f"## {title}",
        f"- **Authors**: {_extract_authors(work, max_names=8)}",
        f"- **Year / Type**: {work.get('publication_year', 'n.d.')} / {work.get('type', 'unknown')}",
        f"- **Venue**: {_extract_venue(work)}",
        f"- **Citations / Refs**: {work.get('cited_by_count', 0)} / {work.get('referenced_works_count', 0)}",
        f"- **OpenAlex ID**: {work.get('id', '')}",
    ]
    if work.get("doi"):
        lines.append(f"- **DOI**: {work['doi']}")
    oa_url = _extract_oa_url(work)
    if oa_url:
        lines.append(f"- **OA / PDF**: {oa_url}")

    if include_abstract:
        abstract = reconstruct_abstract(work.get("abstract_inverted_index"))
        if abstract:
            lines.append(f"\n### Abstract\n{truncate_text(abstract, max_abstract_chars)}")

    lines.append(f"\n### BibTeX\n```bibtex\n{format_bibtex(work)}\n```")
    return _redact_credentials("\n".join(lines), settings)


def _format_cooldown_status(fp: str, state: dict[str, Any], now: float) -> str:
    raw_until = state.get("cooldowns", {}).get(fp, 0.0)
    try:
        until = float(raw_until)
    except (TypeError, ValueError):
        until = 0.0
    if math.isfinite(until) and until > now:
        remaining = max(1, int(round(until - now)))
        reason = str(state.get("reasons", {}).get(fp) or "cooldown")
        return f"cooldown remaining_sec={remaining} reason={reason}"
    return "active"


def _scan_page_cache_stats(cache_dir: Path, now: float) -> tuple[int, int]:
    valid_count = 0
    total_bytes = 0
    try:
        if not cache_dir.is_dir() or cache_dir.is_symlink():
            return 0, 0
        for path in cache_dir.glob("*.json"):
            if not PAGE_CACHE_ID.fullmatch(path.stem) or path.is_symlink():
                continue
            try:
                st = path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if now - st.st_mtime <= PAGE_CACHE_TTL_SEC:
                valid_count += 1
                total_bytes += st.st_size
    except OSError:
        return 0, 0
    return valid_count, total_bytes


@mcp.tool(annotations=READ_ONLY_EXTERNAL)
async def research_status(refresh_tavily: bool = False) -> str:
    """Inspect local key pool usage, cooldowns, Tavily quota hints, OpenAlex mode, and page_cache at zero credit cost."""
    deadline = Deadline(15.0)
    settings = load_settings()
    tavily_state_path = settings.state_dir / "tavily_rotation_state.json"
    exa_state_path = settings.state_dir / "exa_rotation_state.json"
    tavily_state = _read_state(tavily_state_path)
    exa_state = _read_state(exa_state_path)

    refresh_parts: list[str] = []
    if refresh_tavily and settings.tavily_keys:
        updates, probe_errors = await _probe_tavily_usage(settings.tavily_keys, deadline, cap=6.0)
        if updates:
            try:
                await KeyPool(settings.tavily_keys, tavily_state_path).update_quota_hints(updates, Deadline(3.0))
                tavily_state = _read_state(tavily_state_path)
            except OSError as exc:
                probe_errors.append(type(exc).__name__)
            else:
                refresh_parts.append(f"refreshed={len(updates)}/{len(settings.tavily_keys)}")
        if probe_errors:
            refresh_parts.append(f"refresh_error={'; '.join(probe_errors)}")
    refresh_note = "; ".join(refresh_parts)

    now = time.time()
    lines = [f"Web Research MCP Status (fetched_at=`{_utc_now_iso()}`, refresh_tavily={refresh_tavily})"]
    if refresh_note:
        lines.append(f"- {refresh_note}")

    lines.append(f"\n### Tavily Pool (keys={len(settings.tavily_keys)}, month={tavily_state['month']})")
    if not settings.tavily_keys:
        lines.append("- none configured")
    for idx, key in enumerate(settings.tavily_keys, start=1):
        fp = key_fingerprint(key)
        calls = int(tavily_state["calls"].get(fp, 0))
        hint = tavily_state["quota_hints"].get(fp)
        if isinstance(hint, dict) and int(hint.get("limit", 0)) > 0:
            used = int(hint.get("used", 0))
            delta = int(hint.get("local_delta", 0))
            limit = int(hint["limit"])
            effective = used + delta
            pct = 100.0 * effective / limit
            quota_str = f"{effective}/{limit} ({pct:.1f}%, local_delta={delta})"
        else:
            quota_str = "unknown"
        status_str = _format_cooldown_status(fp, tavily_state, now)
        lines.append(f"- #{idx} fp={fp[:8]}: quota={quota_str} | local_calls={calls} | {status_str}")

    lines.append(f"\n### Exa Pool (keys={len(settings.exa_keys)}, month={exa_state['month']})")
    if not settings.exa_keys:
        lines.append("- none configured")
    for idx, key in enumerate(settings.exa_keys, start=1):
        fp = key_fingerprint(key)
        calls = int(exa_state["calls"].get(fp, 0))
        status_str = _format_cooldown_status(fp, exa_state, now)
        lines.append(f"- #{idx} fp={fp[:8]}: local_calls={calls} | {status_str}")

    oa_key_status = "configured" if settings.openalex_api_key else "keyless"
    oa_mailto_status = "yes" if settings.openalex_mailto else "no"
    lines.append(f"\n### OpenAlex\n- api_key={oa_key_status} | mailto={oa_mailto_status}")

    valid_cache, total_bytes = _scan_page_cache_stats(settings.state_dir / "page_cache", now)
    ttl_hours = int(PAGE_CACHE_TTL_SEC // 3600)
    lines.append(
        f"\n### Page Cache\n"
        f"- valid_entries={valid_cache} | total_size={total_bytes / 1024.0:.1f} KB ({total_bytes} B) | "
        f"ttl={ttl_hours}h | max_entries={PAGE_CACHE_MAX_ENTRIES}"
    )

    out = _redact_credentials("\n".join(lines), settings)
    if settings.openalex_mailto:
        out = out.replace(settings.openalex_mailto, "[redacted]")
    return out


def check_usage(test_exa: bool = False) -> int:
    """CLI diagnostic: verify Tavily keys (0 credits), sync quota hints for balanced routing, check Exa & OpenAlex."""
    settings = load_settings()
    tavily_state_path = settings.state_dir / "tavily_rotation_state.json"
    exa_state_path = settings.state_dir / "exa_rotation_state.json"
    tavily_state = _read_state(tavily_state_path)
    exa_state = _read_state(exa_state_path)

    print(f"Tavily keys configured: {len(settings.tavily_keys)} (month={tavily_state['month']}, scheduler=quota-balanced)")
    all_ok = True
    tavily_updates: dict[str, tuple[int, int]] = {}

    with httpx.Client(timeout=15.0, headers={"User-Agent": USER_AGENT}) as client:
        for idx, key in enumerate(settings.tavily_keys, start=1):
            label = mask_key(key)
            fp = key_fingerprint(key)
            local_calls = tavily_state["calls"].get(fp, 0)
            try:
                resp = client.get(f"{TAVILY_BASE_URL}/usage", headers={"Authorization": f"Bearer {key}"})
                if resp.status_code == 200:
                    data = resp.json()
                    acct = data.get("account") or {}
                    key_info = data.get("key") or {}
                    used = acct.get("plan_usage")
                    limit = acct.get("plan_limit")
                    if isinstance(used, int) and isinstance(limit, int) and limit > 0:
                        tavily_updates[key] = (used, limit)
                    print(
                        f"  [OK] Key #{idx} ({label}): "

                        f"account_usage={used if used is not None else '?'}/{limit if limit is not None else '?'} "
                        f"key_usage={key_info.get('usage', '?')}/{key_info.get('limit', '?')} "
                        f"local_month_credits={local_calls}"
                    )
                else:
                    all_ok = False
                    print(f"  [ERR] Key #{idx} ({label}): HTTP {resp.status_code}")
            except httpx.HTTPError as exc:
                all_ok = False
                print(f"  [ERR] Key #{idx}: {type(exc).__name__}")

    if tavily_updates:
        pool = KeyPool(settings.tavily_keys, tavily_state_path)
        with suppress(OSError):
            asyncio.run(pool.update_quota_hints(tavily_updates, Deadline(5.0)))
            best_key = min(
                tavily_updates.items(),
                key=lambda item: (item[1][0] / item[1][1] if item[1][1] > 0 else 1.0),
            )[0]
            print(f"  [NEXT] Next Tavily priority key: {mask_key(best_key)} (lowest usage ratio)")

    print(f"Exa keys configured: {len(settings.exa_keys)} (month={exa_state['month']}, scheduler=least-used+LRU)")
    for idx, key in enumerate(settings.exa_keys, start=1):
        fp = key_fingerprint(key)
        local_calls = exa_state["calls"].get(fp, 0)
        print(f"  [KEY] Exa #{idx} ({mask_key(key)}): local_month_calls={local_calls}")
    if test_exa:
        if not settings.exa_keys:
            all_ok = False
            print("  [ERR] No Exa keys configured.")
        else:
            try:
                asyncio.run(_exa_post(
                    "/search", {"query": "OpenAlex scholarly API", "type": "fast", "numResults": 1},
                    settings, deadline=Deadline(NETWORK_BUDGET_SEC),
                ))
                print("  [OK] Exa live search")
            except ToolError as exc:
                all_ok = False
                print(f"  [ERR] Exa live search: {exc}")

    try:
        oa_mode = "API key" if settings.openalex_api_key else "anonymous"
        data = asyncio.run(_openalex_get(
            "/works", settings, deadline=Deadline(NETWORK_BUDGET_SEC),
            params={"search": "photonics", "per-page": 1, "select": "id,display_name"},
        ))
        meta = data.get("meta") or {}
        print(
            f"[OK] OpenAlex ({oa_mode}) "
            f"cost_usd={meta.get('cost_usd', 'n/a')}"
        )
    except ToolError as exc:
        all_ok = False
        print(f"[ERR] OpenAlex: {exc}")

    return 0 if all_ok else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Web Research MCP Server")
    parser.add_argument("--check-usage", action="store_true", help="Check Tavily key usage, Exa keys, and OpenAlex connectivity.")
    parser.add_argument("--test-exa", action="store_true", help="Also run 1 live fast Exa search query during --check-usage.")
    args = parser.parse_args()
    if args.check_usage:
        sys.exit(check_usage(test_exa=args.test_exa))
    mcp.run(transport="stdio")


if __name__ == "__main__":
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    main()
