"""Lazy clients for three fixed read-only MCP providers. No token passthrough."""

from __future__ import annotations

import http.client
import json
import os
import queue
import re
import ssl
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from common import (
    MCP_VERSIONS,
    BridgeError,
    child_env,
    clean,
    executable,
    load_json,
    spawn,
    terminate,
)
from sandbox import checked

MAX_RESPONSE = 512 * 1024
DEEPWIKI_HOST = "mcp.deepwiki.com"
# Keep the public catalogue stable even when a provider is offline or adds new tools.
ROUTES = {
    "web_exa_search": ("web-research", ("exa_search",)),
    "web_tavily_search": ("web-research", ("tavily_search",)),
    "web_openalex_search": ("web-research", ("openalex_search",)),
    "context7_resolve": ("context7", ("resolve-library-id", "resolve_library_id")),
    "context7_query": ("context7", ("query-docs", "query_docs")),
    "deepwiki_structure": ("deepwiki", ("read_wiki_structure",)),
    "deepwiki_ask": ("deepwiki", ("ask_wiki_question", "ask_question")),
}


class Deadline:
    def __init__(self, duration=18):
        self.until = time.monotonic() + duration

    def remaining(self):
        value = self.until - time.monotonic()
        if value <= 0:
            raise TimeoutError
        return value


def message_for(method, params, request_id=None):
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    if request_id is not None:
        message["id"] = request_id
    return json.dumps(message, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def response_for(raw, request_id):
    data = load_json(raw.decode("utf-8"))
    if not isinstance(data, dict) or data.get("jsonrpc") != "2.0" or "method" in data and "id" in data:
        raise ValueError("invalid or unsolicited provider RPC")
    if type(data.get("id")) is not int or data["id"] != request_id:
        return None
    if "error" in data or not isinstance(data.get("result"), dict):
        raise ValueError("provider RPC failed")
    return data["result"]


class Stdio:
    def __init__(self, process, deadline):
        self.process = process
        self.deadline = deadline
        self.messages = queue.Queue(maxsize=32)
        self.stopped = threading.Event()
        self.close_lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        with self.process.stdout as stdout:
            try:
                while not self.stopped.is_set():
                    line = stdout.readline(MAX_RESPONSE + 1)
                    if not line or len(line) > MAX_RESPONSE:
                        self.messages.put_nowait(None)
                        return
                    self.messages.put_nowait(line)
            except (OSError, queue.Full):
                return

    def send(self, method, params, request_id=None):
        done = queue.Queue(maxsize=1)

        def write():
            try:
                self.process.stdin.write(message_for(method, params, request_id) + b"\n")
                self.process.stdin.flush()
                done.put_nowait(True)
            except (OSError, ValueError):
                done.put_nowait(False)

        threading.Thread(target=write, daemon=True).start()
        if not done.get(timeout=self.deadline.remaining()):
            raise OSError("provider stopped accepting requests")
        if request_id is None:
            return None
        while True:
            message = self.messages.get(timeout=self.deadline.remaining())
            if message is None:
                raise ValueError("provider closed its stream or exceeded the response limit")
            result = response_for(message, request_id)
            if result is not None:
                return result

    def close(self):
        with self.close_lock:
            if self.stopped.is_set():
                return
            self.stopped.set()
            terminate(self.process)
            self.process.stdin.close()
            self.reader.join(timeout=1)


class StreamHTTP:
    def __init__(self, deadline, connect=http.client.HTTPSConnection):
        self.deadline = deadline
        self.connect = connect
        self.session = None
        self.version = MCP_VERSIONS[0]

    def send(self, method, params, request_id=None):
        conn = self.connect(DEEPWIKI_HOST, timeout=self.deadline.remaining(), context=ssl.create_default_context())
        try:
            headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                       "MCP-Protocol-Version": self.version, "Connection": "close"}
            if self.session:
                headers["Mcp-Session-Id"] = self.session
            conn.request("POST", "/mcp", message_for(method, params, request_id), headers)
            transport = conn.sock
            response = conn.getresponse()
            with response:
                session = response.getheader("Mcp-Session-Id")
                if (session is not None and (not re.fullmatch(r"[!-~]{1,256}", session)
                        or self.session is not None and session != self.session)):
                    raise ValueError("invalid provider session")
                self.session = session or self.session
                if request_id is None and response.status in (200, 202, 204):
                    return None
                if response.status != 200:
                    raise ValueError("unexpected provider HTTP status")
                content_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type not in {"application/json", "text/event-stream"}:
                    raise ValueError("unexpected provider content type")
                total, pending, event = 0, bytearray(), []
                while total < MAX_RESPONSE:
                    remaining = self.deadline.remaining()
                    if transport is not None:
                        transport.settimeout(remaining)
                    data = response.read1(min(8192, MAX_RESPONSE - total))
                    if not data:
                        if content_type == "application/json":
                            result = response_for(bytes(pending), request_id)
                            if result is not None:
                                return result
                        break
                    total += len(data)
                    pending.extend(data)
                    if content_type == "text/event-stream":
                        while (end := pending.find(b"\n")) >= 0:
                            line = bytes(pending[:end]).rstrip(b"\r")
                            del pending[:end + 1]
                            if line.startswith(b"data:"):
                                event.append(line[5:].removeprefix(b" "))
                            elif not line and event:
                                if raw := b"\n".join(event).strip():
                                    result = response_for(raw, request_id)
                                    if result is not None:
                                        return result
                                event.clear()
                raise ValueError("provider response ended without a bounded result")
        finally:
            conn.close()


class Downstream:
    def __init__(self, home: Path, protected_from: tuple[Path, ...], *, timeout=18):
        self.home = home
        self.roots = protected_from
        self.env = child_env(home, protected_from)
        self.node = executable("node", self.env, protected_from)
        self.timeout = timeout
        self.slots = {name: threading.BoundedSemaphore(2) for name, _ in ROUTES.values()}
        self._lock = threading.Lock()
        self._active_stdio: set[Stdio] = set()
        self._closing = False

    def close(self):
        with self._lock:
            self._closing = True
            active = tuple(self._active_stdio)
        for transport in active:
            transport.close()

    @contextmanager
    def transport(self, provider, deadline):
        if provider == "deepwiki":
            yield StreamHTTP(deadline)
            return
        env = self.env.copy()
        if provider == "web-research":
            directory = self.home / ".local/share/agent-harness-starter/web-research-mcp"
            venv = directory / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
            entry = directory / "server.py"
            env["WEB_RESEARCH_CONFIG"] = str(self.home / ".config/web-research-mcp/keys.json")
            env["WEB_RESEARCH_STATE_DIR"] = str(directory.parent / "research-cache")
            # POSIX venv Python is normally a link; trust the installed path, not a workspace interpreter.
            argv = (venv, "-I", "-B", "-X", "utf8", entry)
        elif provider == "context7":
            directory = self.home / ".local/share/agent-harness-starter/npm/context7"
            entry = directory / "node_modules/@upstash/context7-mcp/dist/index.js"
            argv = (self.node, entry)
            if api_key := os.environ.get("CONTEXT7_API_KEY"):
                env["CONTEXT7_API_KEY"] = api_key
        else:
            raise ValueError("unknown provider")
        if argv[0] is None:
            raise FileNotFoundError
        checked(entry)
        real_program = Path(argv[0]).resolve(strict=True)
        if any(path.is_relative_to(root) for path in (real_program, entry) for root in self.roots):
            raise BridgeError("Downstream dependencies cannot be loaded from a writable workspace.")
        with self._lock:
            if self._closing:
                raise BridgeError("The downstream bridge is stopping.")
            # The Windows supervisor joins a kill-on-close Job before starting the provider.
            process = spawn(argv, cwd=directory, env=env, stdin=subprocess.PIPE)
            try:
                stdio = Stdio(process, deadline)
            except BaseException:
                terminate(process)
                raise
            self._active_stdio.add(stdio)
        try:
            yield stdio
        finally:
            try:
                stdio.close()
            finally:
                with self._lock:
                    self._active_stdio.discard(stdio)

    def call(self, alias: str, arguments: dict):
        provider, names = ROUTES[alias]
        if clean(arguments) != arguments:
            raise BridgeError("Remove credentials from the downstream query before retrying.")
        slot = self.slots[provider]
        if not slot.acquire(blocking=False):
            raise BridgeError(f"{provider} is busy; retry shortly.")
        try:
            with self.transport(provider, Deadline(self.timeout)) as transport:
                init = transport.send("initialize", {"protocolVersion": MCP_VERSIONS[0], "capabilities": {},
                                      "clientInfo": {"name": "gemini-bridge-mcp", "version": "1.0.0"}}, 1)
                version = init.get("protocolVersion")
                if version not in MCP_VERSIONS:
                    raise ValueError("unsupported provider protocol version")
                if isinstance(transport, StreamHTTP):
                    transport.version = version
                transport.send("notifications/initialized", {})
                cursor = None
                tool = None
                for request_id in range(2, 6):
                    catalog = transport.send("tools/list", {"cursor": cursor} if cursor else {}, request_id)
                    tools = catalog.get("tools")
                    if not isinstance(tools, list):
                        raise TypeError("invalid provider catalogue")
                    tool = next((item for name in names for item in tools
                                 if isinstance(item, dict) and item.get("name") == name), None)
                    cursor = catalog.get("nextCursor")
                    if tool or not isinstance(cursor, str) or not cursor:
                        break
                if not tool or (tool.get("annotations") or {}).get("readOnlyHint") is False:
                    raise ValueError("allowlisted read-only tool missing")
                reply = transport.send("tools/call", {"name": tool["name"], "arguments": arguments}, 6)
                if reply.get("isError"):
                    raise BridgeError(f"{provider} rejected the query; check arguments and local provider setup.")
                parts = [item["text"] for item in reply.get("content", [])
                         if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)]
                if not parts:
                    raise ValueError("provider did not return text")
                return {"provider": provider, "text": "\n".join(parts)}
        except (TimeoutError, queue.Empty, subprocess.TimeoutExpired):
            raise BridgeError(f"{provider} timed out; retry or use another source.") from None
        except (OSError, ValueError, AttributeError, TypeError, RecursionError, http.client.HTTPException):
            raise BridgeError(f"{provider} is unavailable or returned an invalid response; check its local setup.") from None
        finally:
            slot.release()
