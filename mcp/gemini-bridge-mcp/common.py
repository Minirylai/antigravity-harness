"""Small, shared limits and output boundaries for the bridge."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path

MCP_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
REPLY_CHARS = 48_000


class BridgeError(Exception):
    """An error whose message is safe to send to the client."""


def load_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError("non-JSON constant")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant)


PRIVATE_FIELD = re.compile(
    r"(?:^|[_-])(?:api[-_]?keys?|keys?|(?:access|refresh|id|auth|session|bearer)[-_]?tokens?"
    r"|tokens?|(?:client|approval|aws[-_]?secret[-_]?access)[-_]?secrets?|secrets?"
    r"|private[-_]?keys?|pass(?:word|phrase|wd)|pwd|credentials?|authorization|cookies?|pin)$", re.IGNORECASE
)
PEM = re.compile(r"-----BEGIN [^\r\n-]*PRIVATE" r" KEY(?: BLOCK)?-----.*?(?:-----END [^\r\n-]*PRIVATE" r" KEY(?: BLOCK)?-----|\Z)", re.DOTALL)
AUTH = re.compile(r"\b(Bearer|Basic)[ \t]+[A-Za-z0-9+/_.~=-]{8,}", re.IGNORECASE)
URI_SCHEME = re.compile(r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]*://")
URI_AUTHORITY_STOP = re.compile(r"[\s\"`<>\\{}/?#]")
ASSIGNMENT = re.compile(
    r"(?<![\w-])(?P<name>[\w-]{0,80}(?:api[-_]?key|access[-_]?key|access[-_]?token|refresh[-_]?token|auth[-_]?key|auth[-_]?token|"
    r"session[-_]?token|id[-_]?token|token|private[-_]?key|client[-_]?secret|secret|password|passwd|"
    r"pwd|passphrase|credentials|authorization|set-cookie|cookie|pin))"
    r"(?:[\"'`]?[ \t]*[:=][ \t]*)(?P<value>\"[^\"\r\n]*\"|'[^'\r\n]*'|`[^`\r\n]*`|\{(?:[^}\r\n]|}})*}|[^\s,;\"'`\]}]+)",
    re.IGNORECASE,
)
TOKEN = re.compile(
    r"\b(?:gb_(?:at|rt|cs|code|pending)_[A-Za-z0-9_-]+|(?:sk[-_]|cpa-|tv" r"ly-|ctx7s" r"k-|cfut_|hk_|hf_|"
    r"gh[pousr]_|github_" r"pat_|glpat-|ya29\.|xox[baprs]-|shpat_|gsk_|exa-|xai-|dop_v1_|sbp_)[A-Za-z0-9_.-]{10,}|"
    r"AIza[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[A-Z0-9]{16}|AGE-SECRET" r"-KEY-1[A-Z0-9]+|"
    r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b"
)


def _redact_uri_userinfo(text: str, *, truncated=False) -> str:
    matches = list(URI_SCHEME.finditer(text))
    if not matches:
        return text
    parts = []
    cursor = 0
    for idx, match in enumerate(matches):
        auth_start = match.end()
        limit = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        stop = URI_AUTHORITY_STOP.search(text, auth_start, limit)
        auth_end = stop.start() if stop else limit
        if truncated and stop is None and limit == len(text):
            # The unseen suffix may contain @. Do not expose any part of the open URI.
            parts.extend((text[cursor:match.start()], "[REDACTED]"))
            cursor = auth_end
            continue
        userinfo, marker, _ = text[auth_start:auth_end].rpartition("@")
        if userinfo and marker:
            parts.append(text[cursor:auth_start])
            parts.append("[REDACTED]")
            cursor = auth_start + len(userinfo)
    if cursor == 0:
        return text
    parts.append(text[cursor:])
    return "".join(parts)


def redact(text: str, *, preserve_lines=False, truncated=False) -> str:
    text = PEM.sub(lambda m: "[REDACTED PRIVATE KEY]" + ("\n" * m[0].count("\n") if preserve_lines else ""), text)
    text = _redact_uri_userinfo(text, truncated=truncated)
    text = AUTH.sub(lambda m: m[1] + " [REDACTED]", text)
    text = ASSIGNMENT.sub(lambda m: m["name"] + "=[REDACTED]", text)
    return TOKEN.sub("[REDACTED]", text)


def clean(value, hide: str = ""):
    if isinstance(value, str):
        return redact(value.replace(hide, "[REDACTED]") if hide else value)
    if isinstance(value, list):
        return [clean(item, hide) for item in value]
    if isinstance(value, dict):
        return {clean(key, hide): "[REDACTED]" if PRIVATE_FIELD.search(key) else clean(item, hide)
                for key, item in value.items()}
    return value


def child_env(home: Path, untrusted: tuple[Path, ...] = ()) -> dict[str, str]:
    # Do not propagate Python/Node loaders, Git overrides, tunnel credentials, or approval secrets.
    keys = {"systemroot", "windir", "systemdrive", "localappdata", "appdata", "tmp", "temp", "tmpdir",
            "programfiles", "programfiles(x86)", "programdata", "xdg_cache_home"}
    env = {key: val for key, val in os.environ.items() if key.lower() in keys}
    env.update(HOME=str(home), USERPROFILE=str(home))
    entries = []
    for item in os.get_exec_path():
        path = Path(item)
        if path.is_absolute() and not any(path.resolve().is_relative_to(root) for root in untrusted):
            entries.append(str(path))
    env["PATH"] = os.pathsep.join(entries)
    return env


def executable(name: str, env: dict[str, str], untrusted: tuple[Path, ...] = ()) -> Path | None:
    # Python 3.12 shutil.which may otherwise prepend the Windows current directory.
    name = name + ".exe" if os.name == "nt" else name
    for directory in env["PATH"].split(os.pathsep):
        if not directory:
            continue
        path = Path(directory, name)
        try:
            real = path.resolve(strict=True)
            if real.is_file() and os.access(real, os.X_OK) and not any(real.is_relative_to(root) for root in untrusted):
                return real
        except OSError:
            continue
    return None


def spawn(argv, *, cwd: Path, env: dict[str, str], stdin=subprocess.DEVNULL):
    if os.name == "nt":
        argv = (sys.executable, "-I", "-B", Path(__file__).resolve(), *argv)
    return subprocess.Popen(
        [str(arg) for arg in argv], cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, shell=False,
        start_new_session=os.name != "nt", creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def terminate(process):
    if os.name == "nt":
        if process.poll() is None:
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=2)


def capture(argv, *, cwd: Path, env: dict[str, str], timeout=10, cap=256_000):
    """Bound bytes and wall time before decoding, without shell or temporary output files."""
    try:
        process = spawn(argv, cwd=cwd, env=env)
    except OSError:
        raise BridgeError("Local helper could not start.") from None
    chunks = bytearray()
    overflow = False

    def drain():
        nonlocal overflow
        with process.stdout:
            while chunk := process.stdout.read1(min(cap + 1 - len(chunks), 65_536)):
                chunks.extend(chunk)
                if len(chunks) > cap:
                    overflow = True
                    return

    worker = threading.Thread(target=drain, daemon=True)
    worker.start()
    try:
        worker.join(timeout)
        if worker.is_alive():
            raise BridgeError("Local helper timed out.")
        if overflow:
            raise BridgeError("Local helper output exceeds its limit; narrow the request.")
        return process.wait(timeout=1), bytes(chunks)
    except subprocess.TimeoutExpired:
        raise BridgeError("Local helper timed out.") from None
    finally:
        if process.poll() is None or worker.is_alive():
            terminate(process)


def windows_helper(argv):
    """Join a kill-on-close Job before the provider or helper can spawn any children."""
    import ctypes as c
    from ctypes import wintypes as w

    class Limits(c.Structure):
        _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                    ("min_ws", c.c_size_t), ("max_ws", c.c_size_t), ("active", w.DWORD),
                    ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]

    class ExtendedLimits(c.Structure):
        _fields_ = [("basic", Limits), ("io", c.c_uint64 * 6), ("memory", c.c_size_t * 4)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (c.c_void_p, w.LPCWSTR)
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = (w.HANDLE, c.c_int, c.c_void_p, w.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (w.HANDLE, w.HANDLE)
    job = kernel.CreateJobObjectW(None, None)  # Non-inheritable; process exit closes it.
    info = ExtendedLimits()
    info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not job or not kernel.SetInformationJobObject(job, 9, c.byref(info), c.sizeof(info))
            or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())):
        return 125
    # Do not close job explicitly: it contains this supervisor as well.
    try:
        # Pass the inherited descriptors explicitly: stdout is the MCP transport,
        # and none of the supervisor's diagnostics may be written to that pipe.
        return subprocess.call(argv, shell=False, stdin=0, stdout=1, stderr=2, creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError:
        return 125


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) < 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(125)
    raise SystemExit(windows_helper(sys.argv[1:]))
