#!/usr/bin/env python3
"""Run the local Gemini Bridge MCP or check its configuration."""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
SERVICE = REPO / "mcp/gemini-bridge-mcp"
sys.path.insert(0, str(SERVICE))

from bridge_tools import BridgeTools
from common import BridgeError
from oauth import REFRESH_POLICIES, RedirectPolicy
from sandbox import Sandbox, parts_for
from server import LOOPBACK, SERVER_NAME, Bridge

APPROVAL_ENV = "GEMINI_BRIDGE_APPROVAL_SECRET"


def public_origin(raw):
    if raw is None:
        return None
    try:
        url = urlsplit(raw)
        host, port = url.hostname, url.port
        if (not re.fullmatch(r"[!-~]+", raw) or any(c in raw for c in "\\?#@") or url.scheme != "https"
                or not host or url.path not in ("", "/", "/mcp") or port == 0
                or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", host)
                or len(host) > 253 or host.endswith((".localhost", ".local"))):
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError
        if url.netloc.lower() != host + (f":{port}" if port is not None else ""):
            raise ValueError
    except ValueError:
        raise BridgeError("Use an HTTPS public DNS origin, optionally ending in /mcp.") from None
    return f"https://{host}" + (f":{port}" if port not in (None, 443) else "")


def configure(args, home):
    if args.bind != LOOPBACK:
        raise BridgeError("Only 127.0.0.1 can be used as a listener address.")
    if not 1 <= args.port <= 65535:
        raise BridgeError("Use a port in the range 1-65535.")
    origin = public_origin(args.public_url)
    if args.tunnel != "none" and origin is None:
        raise BridgeError("Set --public-url to the tunnel's HTTPS origin; the launcher does not publish a tunnel.")
    redirects = RedirectPolicy(tuple(args.redirect_uri), args.allow_loopback_redirect)
    redirects.verify_deployment(origin is not None, args.refresh_policy)
    sandbox = Sandbox(args.root, home)
    return sandbox, origin, redirects


def status(port):
    conn = http.client.HTTPConnection(LOOPBACK, port, timeout=1.5)
    try:
        conn.request("GET", "/healthz", headers={"Connection": "close"})
        with conn.getresponse() as reply:
            if reply.status == 200:
                data = json.loads(reply.read(2048))
                if (isinstance(data, dict) and data.get("service") == SERVER_NAME
                        and data.get("listen") == f"{LOOPBACK}:{port}" and data.get("mode") in ("readonly", "workspace")):
                    return {"running": True, "service": SERVER_NAME, "listen": data["listen"], "mode": data["mode"]}
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return {"running": False, "listen": f"{LOOPBACK}:{port}"}


def verify(args, sandbox, origin, redirects):
    examples = (".env", "a/.ENV.local", "a/.envrc", ".EnVBackup/notes.md", "SeCreTs/file", "a/data.enc.yaml", "cert.PEM", "file.key", "id_rsa.pub",
                "id_ed25519", "r" "clone.conf", "keys.json", "auth.json", "oauth_creds.json", "google_accounts.json",
                ".git/config", ".ssh/config", "gemini-bridge-config.json", "nested/Gemini-Bridge.notes", "GEMINI-BRIDGE-STATE/file.txt",
                "file.txt:secret", "COM1.txt", "../escape")
    denied = []
    for example in examples:
        try:
            parts_for(example)
        except BridgeError:
            denied.append(example)
    unconfigured = RedirectPolicy()
    if (len(denied) != len(examples) or any(unconfigured.allows(uri) for uri in (
            "https://gemini.google.com/unchecked", "https://oauth-redirect.googleusercontent.com/r/unchecked", "http://127.0.0.1:9999/cb"))):
        raise BridgeError("Built-in path or redirect policy verification failed.")
    return {"configuration": "passed", "bind": LOOPBACK, "mode": args.mode,
            "approved_roots": len(sandbox.roots), "checked_denials": len(denied), "public_https": origin is not None,
            "test_loopback_redirects": redirects.loopback_tests, "pinned_redirects": len(redirects.pinned),
            "refresh_policy": args.refresh_policy,
            "local_listener": status(args.port)}


def start(args, sandbox, origin, redirects, home):
    secret = os.environ.get(APPROVAL_ENV)
    if secret is not None and (not 24 <= len(secret) <= 256 or not secret.isascii() or not secret.isprintable()):
        raise BridgeError(f"{APPROVAL_ENV} must be a random printable secret of 24 to 256 ASCII characters.")
    if secret is None and not sys.stderr.isatty():
        raise BridgeError(f"Start from an interactive terminal for the one-time PIN, or configure {APPROVAL_ENV} locally.")
    tools = BridgeTools(sandbox, args.mode, home, REPO)
    bridge = Bridge(tools, home / ".cache/agent-harness/gemini-bridge-audit.jsonl", bind=args.bind, port=args.port,
                    public_origin=origin, approval_secret=secret, redirects=redirects, refresh_policy=args.refresh_policy)
    try:
        print(f"{SERVER_NAME} ({args.mode}) listening on {bridge.health()['listen']}", file=sys.stderr, flush=True)
        print(f"MCP: {bridge.oauth.resource}\nLocal approval: {bridge.owner_origin} (never tunnel this port)",
              file=sys.stderr, flush=True)
        if bridge.oauth.one_use_pin:
            print(f"One-time approval PIN: {bridge.oauth.approval_value}", file=sys.stderr, flush=True)
        if args.tunnel != "none":
            command = (f"tailscale funnel {args.port}" if args.tunnel == "tailscale" else
                       f"cloudflared tunnel --url http://{LOOPBACK}:{args.port}")
            print(f"User-managed tunnel: {command}", file=sys.stderr, flush=True)
        bridge.serve()
    except KeyboardInterrupt:
        pass
    finally:
        bridge.close()
    return 0


def main(argv=None, *, home=None):
    if sys.version_info < (3, 12):
        print("gemini-bridge-mcp requires Python 3.12+.", file=sys.stderr)
        return 2
    home = Path.home() if home is None else home
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("start", "status", "verify-security"):
        sub = commands.add_parser(command)
        sub.add_argument("--port", type=int, default=8765)
        if command != "status":
            sub.add_argument("--bind", "--host", default=LOOPBACK)
            sub.add_argument("--mode", choices=("readonly",), default="readonly")
            sub.add_argument("--root", action="append", default=[], help="Explicit approved workspace, repeatable")
            sub.add_argument("--public-url", help="HTTPS origin advertised to Gemini")
            sub.add_argument("--tunnel", choices=("none", "tailscale", "cloudflared"), default="none",
                             help="Record the type of user-managed tunnel; does not run or publish it")
            sub.add_argument("--allow-loopback-redirect", action="store_true", help="Local OAuth tests only")
            sub.add_argument("--redirect-uri", action="append", default=[], help="Exact Google callback URI for this app; repeatable")
            sub.add_argument("--refresh-policy", choices=REFRESH_POLICIES, default="rotate",
                             help="Persistent keeps refresh tokens stable for authenticated confidential clients only")
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            if not 1 <= args.port <= 65535:
                raise BridgeError("Use a port in the range 1-65535.")
            data = status(args.port)
            print(json.dumps(data))
            return 0 if data["running"] else 1
        sandbox, origin, redirects = configure(args, home)
        if args.command == "verify-security":
            print(json.dumps(verify(args, sandbox, origin, redirects)))
            return 0
        return start(args, sandbox, origin, redirects, home)
    except BridgeError as error:
        print(f"{SERVER_NAME}: {error}", file=sys.stderr)
        return 2
    except (OSError, ValueError):
        print(f"{SERVER_NAME}: local setup unavailable; check the port, roots, and audit directory permissions.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
