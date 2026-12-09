"""Single-owner OAuth authorization code flow. All grants live in memory."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from time import monotonic
from typing import ClassVar
from urllib.parse import unquote, urlencode, urlsplit

from common import BridgeError

SCOPE = "mcp"
ACCESS_TTL = 300
GRANT_TTL = 7 * 24 * 3600
PENDING_TTL = 300
CODE_TTL = 90
AUTH_METHODS = ("client_secret_basic", "client_secret_post", "none")
GRANT_TYPES = ("authorization_code", "refresh_token")
REFRESH_POLICIES = ("rotate", "persistent")
GOOGLE_CALLBACK_HOSTS = frozenset({"oauth-redirect.googleusercontent.com", "oauth-redirect-sandbox.googleusercontent.com",
                                   "oauth-redirect-test.googleusercontent.com"})
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}\Z")
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}\Z")
OPAQUE = re.compile(r"[A-Za-z0-9_-]{31,100}\Z")
SAFE_REDIRECT_PATH = re.compile(r"/[a-zA-Z0-9._~!$&'()*+,;=:@%/-]*\Z")


class OAuthError(Exception):
    def __init__(self, error, status=400):
        super().__init__(error)
        self.error = error
        self.status = status


def exact(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def pkce(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")


def random_value(kind: str) -> str:
    return "gb_" + kind + "_" + secrets.token_urlsafe(32)


def redirect_parts(uri):
    if (not isinstance(uri, str) or len(uri) > 2048 or not re.fullmatch(r"[!-~]+", uri)
            or any(char in uri for char in "\\?#*")):
        return None
    try:
        url = urlsplit(uri)
        _ = url.port
    except ValueError:
        return None
    if not SAFE_REDIRECT_PATH.fullmatch(url.path) or re.search(r"%(?![0-9a-f]{2})", url.path, re.IGNORECASE):
        return None
    decoded = unquote(url.path)
    if (decoded.count("/") != url.path.count("/") or "//" in decoded or any(c in decoded for c in "%?#*")
            or "\\" in decoded or not re.fullmatch(r"[!-~]+", decoded)
            or any(part in {".", ".."} for part in decoded.split("/"))):
        return None
    return url


@dataclass(frozen=True)
class RedirectPolicy:
    pinned: tuple[str, ...] = ()
    loopback_tests: bool = False

    def __post_init__(self):
        if len(self.pinned) > 8 or len(set(self.pinned)) != len(self.pinned):
            raise BridgeError("Configure at most eight distinct exact callback URIs.")
        for uri in self.pinned:
            url = redirect_parts(uri)
            if not url or url.scheme != "https" or not (
                    url.netloc in GOOGLE_CALLBACK_HOSTS and url.path.startswith(("/r/", "/a/")) and len(url.path) > 3
                    or url.netloc == "gemini.google.com" and url.path != "/"):
                raise BridgeError("Pin an exact app-specific Google HTTPS callback URI with --redirect-uri.")

    def verify_deployment(self, public, refresh_policy):
        if public and self.loopback_tests:
            raise BridgeError("Test-only loopback callbacks cannot be enabled for a public origin.")
        if public and not self.pinned:
            raise BridgeError("Public OAuth requires at least one app-specific --redirect-uri.")
        if refresh_policy not in REFRESH_POLICIES or refresh_policy == "persistent" and not public:
            raise BridgeError("Persistent refresh requires a pinned public HTTPS deployment.")

    def allows(self, uri) -> bool:
        url = redirect_parts(uri)
        if url is None:
            return False
        if any(exact(uri, callback) for callback in self.pinned):
            return True
        return bool(self.loopback_tests and url.scheme == "http" and url.port and url.netloc == f"127.0.0.1:{url.port}")


@dataclass
class Client:
    client_id: str
    redirects: tuple[str, ...]
    name: str
    auth_method: str
    secret: bytes | None
    refresh: bool
    expires: float


@dataclass
class Pending:
    client: Client
    redirect: str
    state: str | None
    challenge: str
    resource: str
    expires: float


@dataclass
class Grant:
    client_id: str
    resource: str
    expires: float
    access: bytes | None = None
    access_until: float = 0
    refresh: bytes | None = None
    refresh_tags: set[bytes] = field(default_factory=set)


class RateLimiter:
    """Global per-operation windows: never trust caller-supplied forwarded IPs."""

    LIMITS: ClassVar = {"register": 12, "authorize": 48, "token": 60, "revoke": 30, "approval_page": 40, "approval_pin": 8}

    def __init__(self):
        self._buckets = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, operation):
        now = monotonic()
        with self._lock:
            bucket = self._buckets[operation]
            while bucket and bucket[0] <= now - 60:
                bucket.popleft()
            if len(bucket) >= self.LIMITS[operation]:
                raise OAuthError("temporarily_unavailable", 429)
            bucket.append(now)


class OAuth:
    def __init__(self, issuer: str, approval_secret: str | None, redirects: RedirectPolicy, refresh_policy: str):
        self.issuer = issuer
        self.resource = issuer + "/mcp"
        self.redirects = redirects
        self.refresh_policy = refresh_policy
        self.approval_value = approval_secret or f"{secrets.randbelow(10**8):08d}"
        self.one_use_pin = approval_secret is None
        self.pin_used = False
        self._key = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self.limits = RateLimiter()
        self.clients: dict[str, Client] = {}
        self.pending: dict[bytes, Pending] = {}
        self.codes: dict[bytes, Pending] = {}
        self.access: dict[bytes, Grant] = {}
        self.refresh: dict[bytes, Grant] = {}

    def _tag(self, value: str) -> bytes:
        return hmac.digest(self._key, value.encode("utf-8"), "sha256")

    def _remove(self, grant: Grant):
        self.access.pop(grant.access, None)
        for tag in grant.refresh_tags:
            self.refresh.pop(tag, None)

    def _expire(self, now):
        for table in (self.clients, self.pending, self.codes):
            for key in [key for key, item in table.items() if item.expires <= now]:
                del table[key]
        for grant in tuple(self.access.values()):
            if grant.expires <= now:
                self._remove(grant)

    def metadata(self) -> dict:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": self.issuer + "/oauth/authorize",
            "token_endpoint": self.issuer + "/oauth/token",
            "registration_endpoint": self.issuer + "/oauth/register",
            "revocation_endpoint": self.issuer + "/oauth/revoke",
            "response_types_supported": ["code"], "response_modes_supported": ["query"],
            "grant_types_supported": list(GRANT_TYPES), "scopes_supported": [SCOPE],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "revocation_endpoint_auth_methods_supported": list(AUTH_METHODS),
            "authorization_response_iss_parameter_supported": True,
        }

    def resource_metadata(self) -> dict:
        return {"resource": self.resource, "resource_name": "Gemini Bridge MCP",
                "authorization_servers": [self.issuer], "bearer_methods_supported": ["header"],
                "scopes_supported": [SCOPE]}

    def register(self, data: dict) -> dict:
        redirects = data.get("redirect_uris")
        if (not isinstance(redirects, list) or not 1 <= len(redirects) <= 8
                or not all(self.redirects.allows(uri) for uri in redirects)
                or len(set(redirects)) != len(redirects)):
            raise OAuthError("invalid_redirect_uri")
        method = data.get("token_endpoint_auth_method", "client_secret_basic")
        grants = data.get("grant_types", list(GRANT_TYPES))
        name = data.get("client_name", "Unnamed client")
        if (method not in AUTH_METHODS or not isinstance(grants, list) or not 1 <= len(grants) <= 2
                or any(grant not in GRANT_TYPES for grant in grants) or len(set(grants)) != len(grants)
                or "authorization_code" not in grants or data.get("response_types", ["code"]) != ["code"]
                or data.get("scope", SCOPE) != SCOPE or not isinstance(name, str) or not 1 <= len(name) <= 120
                or not name.isprintable()):
            raise OAuthError("invalid_client_metadata")
        if self.refresh_policy == "persistent" and method == "none" and "refresh_token" in grants:
            raise OAuthError("invalid_client_metadata")
        now = monotonic()
        with self._lock:
            self._expire(now)
            if len(self.clients) >= 128:
                raise OAuthError("temporarily_unavailable", 503)
            client_id = secrets.token_urlsafe(24)
            secret = random_value("cs") if method != "none" else None
            self.clients[client_id] = Client(client_id, tuple(redirects), name, method,
                                              self._tag(secret) if secret else None,
                                              "refresh_token" in grants, now + 1800)
        result = {"client_id": client_id, "client_id_issued_at": int(time.time()), "redirect_uris": redirects,
                  "client_name": name, "token_endpoint_auth_method": method, "grant_types": grants,
                  "response_types": ["code"], "scope": SCOPE}
        if secret:
            result.update(client_secret=secret, client_secret_expires_at=0)
        return result

    def _resource(self, data: dict) -> str:
        # There is exactly one audience. A client that omits the indicator can
        # only receive tokens for it; an explicit mismatch is always rejected.
        if not exact(data.get("resource", self.resource), self.resource):
            raise OAuthError("invalid_target")
        return self.resource

    def begin(self, data: dict) -> str:
        client_id = data.get("client_id", "")
        redirect = data.get("redirect_uri", "")
        challenge = data.get("code_challenge", "")
        state = data.get("state")
        if (data.get("response_type") != "code" or data.get("response_mode", "query") != "query"
                or data.get("code_challenge_method") != "S256" or not CHALLENGE.fullmatch(challenge)
                or state is not None and (not 1 <= len(state) <= 8192 or not state.isprintable())):
            raise OAuthError("invalid_request")
        if data.get("scope", SCOPE) != SCOPE:
            raise OAuthError("invalid_scope")
        resource = self._resource(data)
        now = monotonic()
        with self._lock:
            self._expire(now)
            client = self.clients.get(client_id)
            if not client or not exact(client_id, client.client_id) or not any(exact(redirect, uri) for uri in client.redirects):
                raise OAuthError("invalid_request")
            if len(self.pending) >= 64:
                raise OAuthError("temporarily_unavailable", 503)
            handle = random_value("pending")
            self.pending[self._tag(handle)] = Pending(client, redirect, state, challenge, resource, now + PENDING_TTL)
            return handle

    def _pending(self, handle, now):
        self._expire(now)
        pending = self.pending.get(self._tag(handle)) if OPAQUE.fullmatch(handle) else None
        if pending is None:
            raise OAuthError("invalid_request", 404)
        return pending

    def preview(self, handle: str) -> Pending:
        with self._lock:
            return self._pending(handle, monotonic())

    def consent(self, handle: str, pin: str, *, approve: bool) -> str:
        now = monotonic()
        with self._lock:
            pending = self._pending(handle, now)
            if not exact(pin, self.approval_value) or self.pin_used:
                raise OAuthError("access_denied", 403)
            if approve:
                if len(self.codes) >= 64:
                    raise OAuthError("temporarily_unavailable", 503)
                self.pin_used = self.one_use_pin
                code = random_value("code")
                pending.expires = now + CODE_TTL
                pending.client.expires = max(pending.client.expires, pending.expires)
                self.codes[self._tag(code)] = pending
                result = {"code": code}
            else:
                result = {"error": "access_denied"}
            del self.pending[self._tag(handle)]
            result["iss"] = self.issuer
            if pending.state is not None:
                result["state"] = pending.state
            return pending.redirect + "?" + urlencode(result)

    def _client(self, data, basic):
        if basic is not None:
            if "client_id" in data or "client_secret" in data:
                raise OAuthError("invalid_request")
            client_id, secret = basic
            method = "client_secret_basic"
        else:
            client_id, secret = data.get("client_id", ""), data.get("client_secret")
            method = "client_secret_post" if secret is not None else "none"
        client = self.clients.get(client_id)
        if (not client or not exact(client_id, client.client_id) or not exact(method, client.auth_method)
                or secret is not None and (client.secret is None or not hmac.compare_digest(self._tag(secret), client.secret))):
            raise OAuthError("invalid_client", 401)
        return client

    def _issue(self, grant: Grant, now, refresh: bool) -> dict:
        self.access.pop(grant.access, None)
        token = random_value("at")
        grant.access = self._tag(token)
        lifetime = min(ACCESS_TTL, max(1, int(grant.expires - now)))
        grant.access_until = now + lifetime
        self.access[grant.access] = grant
        result = {"access_token": token, "token_type": "Bearer", "expires_in": lifetime, "scope": SCOPE}
        if refresh:
            token = random_value("rt")
            grant.refresh = self._tag(token)
            grant.refresh_tags.add(grant.refresh)
            self.refresh[grant.refresh] = grant
            result["refresh_token"] = token
        return result

    def exchange(self, data, basic=None):
        now = monotonic()
        with self._lock:
            self._expire(now)
            client = self._client(data, basic)
            resource = self._resource(data)
            grant_type = data.get("grant_type")
            if grant_type == "authorization_code":
                code, verifier = data.get("code", ""), data.get("code_verifier", "")
                key = self._tag(code) if OPAQUE.fullmatch(code) else None
                pending = self.codes.get(key)
                if (not pending or not exact(pending.client.client_id, client.client_id)
                        or not exact(pending.redirect, data.get("redirect_uri", ""))
                        or not exact(pending.resource, resource) or not VERIFIER.fullmatch(verifier)
                        or not exact(pkce(verifier), pending.challenge)):
                    raise OAuthError("invalid_grant")
                if len(self.access) >= 64:
                    raise OAuthError("temporarily_unavailable", 503)
                del self.codes[key]
                grant = Grant(client.client_id, resource, now + (GRANT_TTL if client.refresh else ACCESS_TTL))
                client.expires = max(client.expires, grant.expires)
                return self._issue(grant, now, client.refresh)
            if grant_type == "refresh_token" and client.refresh:
                token = data.get("refresh_token", "")
                key = self._tag(token) if OPAQUE.fullmatch(token) else None
                grant = self.refresh.get(key)
                if not grant or not exact(grant.client_id, client.client_id) or not exact(grant.resource, resource):
                    raise OAuthError("invalid_grant")
                if data.get("scope", SCOPE) != SCOPE:
                    raise OAuthError("invalid_scope")
                if not hmac.compare_digest(key, grant.refresh) or len(grant.refresh_tags) >= 2048:
                    self._remove(grant)
                    raise OAuthError("invalid_grant")
                if self.refresh_policy == "persistent":
                    # The already authenticated client supplied the matching token.
                    # Echo it without ever retaining a plaintext copy server-side.
                    grant.expires = now + GRANT_TTL
                    client.expires = max(client.expires, grant.expires)
                    return {**self._issue(grant, now, False), "refresh_token": token}
                return self._issue(grant, now, True)
            raise OAuthError("unsupported_grant_type")

    def revoke(self, data, basic=None):
        now = monotonic()
        with self._lock:
            self._expire(now)
            client = self._client(data, basic)
            token = data.get("token", "")
            if not token:
                raise OAuthError("invalid_request")
            if not OPAQUE.fullmatch(token):
                return
            key = self._tag(token)
            grant = self.refresh.get(key) or self.access.get(key)
            if grant is not None and exact(grant.client_id, client.client_id):
                self._remove(grant)

    def authorized(self, token: str) -> bool:
        if not OPAQUE.fullmatch(token):
            return False
        key = self._tag(token)
        with self._lock:
            grant = self.access.get(key)
            now = monotonic()
            return bool(grant and now < min(grant.access_until, grant.expires) and exact(grant.resource, self.resource)
                        and hmac.compare_digest(key, grant.access))
