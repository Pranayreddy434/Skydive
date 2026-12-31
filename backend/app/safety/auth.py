"""Local authentication token + Host/Origin validation for REST, WS, and MCP HTTP."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

AUTH_COOKIE_NAME = "voicedesk_token"
AUTH_HEADER_NAME = "x-voicedesk-token"
LAUNCH_CODE_PARAM = "launch_code"
DEFAULT_LAUNCH_CODE_TTL_SECONDS = 60.0

_REDACT_QUERY_RE = re.compile(r"((?:launch_code|token)=)([^&\s'\"]+)", re.IGNORECASE)
_REDACT_BEARER_RE = re.compile(r"(Bearer\s+)([^\s'\",;]+)", re.IGNORECASE)


def redact_sensitive_text(text: str) -> str:
    """Redact one-time launch codes and auth tokens from log messages."""
    redacted = _REDACT_QUERY_RE.sub(r"\1[REDACTED]", text)
    return _REDACT_BEARER_RE.sub(r"\1[REDACTED]", redacted)


def _redact_obj(value: object) -> object:
    """Recursively redact sensitive strings inside `LogRecord.args` while preserving structure."""
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, tuple):
        return tuple(_redact_obj(item) for item in value)
    if isinstance(value, list):
        return [_redact_obj(item) for item in value]
    if isinstance(value, dict):
        return {k: _redact_obj(v) for k, v in value.items()}
    return value


class AccessLogRedactionFilter(logging.Filter):
    """Prevents launch codes and auth tokens from appearing in uvicorn access logs.

    Preserves the exact structure of `record.args` (e.g. uvicorn AccessFormatter's
    5-tuple `(client_addr, method, full_path, http_version, status_code)`).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = redact_sensitive_text(record.msg)
            if record.args:
                record.args = _redact_obj(record.args)  # type: ignore[assignment]
        except Exception:
            pass
        return True


def install_access_log_redactor() -> None:
    """Attach `AccessLogRedactionFilter` to uvicorn access/error loggers (idempotent)."""
    for logger_name in ("uvicorn.access", "uvicorn.error", "app.main"):
        log = logging.getLogger(logger_name)
        if not any(isinstance(f, AccessLogRedactionFilter) for f in log.filters):
            log.addFilter(AccessLogRedactionFilter())


class OneTimeLaunchCodeStore:
    """In-memory store of short-lived, single-use launch codes (stored as SHA-256 digests)."""

    def __init__(self, ttl_seconds: float = DEFAULT_LAUNCH_CODE_TTL_SECONDS) -> None:
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._codes: dict[str, float] = {}  # sha256(code) -> monotonic expiry

    @staticmethod
    def _digest(code: str) -> str:
        return hashlib.sha256(code.encode("utf-8")).hexdigest()

    def _prune_unlocked(self, now: float) -> None:
        expired = [digest for digest, exp in self._codes.items() if now >= exp]
        for digest in expired:
            del self._codes[digest]

    def register(self, code: str, *, ttl_seconds: float | None = None) -> None:
        """Register an externally generated one-time code (hashed, never logged)."""
        cleaned = (code or "").strip()
        if len(cleaned) < 16:
            return
        ttl = self.ttl_seconds if ttl_seconds is None else max(0.0, float(ttl_seconds))
        now = time.monotonic()
        with self._lock:
            self._prune_unlocked(now)
            self._codes[self._digest(cleaned)] = now + ttl

    def issue(self, *, ttl_seconds: float | None = None) -> str:
        """Create and register a fresh random one-time launch code."""
        code = secrets.token_urlsafe(24)
        self.register(code, ttl_seconds=ttl_seconds)
        return code

    def consume(self, candidate: str | None) -> bool:
        """Validate and permanently consume a one-time code (constant-time digest match)."""
        if not candidate or not candidate.strip():
            return False
        cand_digest = self._digest(candidate.strip())
        now = time.monotonic()
        matched_key: str | None = None
        with self._lock:
            self._prune_unlocked(now)
            for stored_digest in list(self._codes):
                if hmac.compare_digest(cand_digest, stored_digest):
                    matched_key = stored_digest
                    break
            if matched_key is not None:
                del self._codes[matched_key]
                return True
        return False

DEFAULT_ALLOWED_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1", "testserver")
DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1", "testserver")


def load_or_create_token(configured_token: str = "", token_file: str | Path | None = None) -> str:
    """Return configured token, or load/create a random local secret token."""
    cleaned = (configured_token or "").strip()
    if cleaned:
        return cleaned

    if token_file is not None:
        path = Path(token_file)
        if path.exists():
            existing = path.read_text(encoding="utf-8").strip()
            if len(existing) >= 16:
                return existing
        token = secrets.token_urlsafe(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token, encoding="utf-8")
        try:
            path.chmod(0o600)
        except Exception:
            pass
        return token

    return secrets.token_urlsafe(32)


def verify_token(candidate: str | None, expected: str) -> bool:
    """Constant-time token comparison."""
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate.strip(), expected.strip())


def extract_token_from_headers(headers: Headers) -> str:
    """Extract token from `Authorization: Bearer <token>` or `X-VoiceDesk-Token`."""
    auth_hdr = headers.get("authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    return headers.get(AUTH_HEADER_NAME, "").strip()


def extract_cookie_token(headers: Headers, cookie_name: str = AUTH_COOKIE_NAME) -> str:
    """Extract auth token from the HTTP `Cookie` header."""
    raw = headers.get("cookie", "")
    if not raw:
        return ""
    for part in raw.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        if k.strip() == cookie_name:
            return v.strip()
    return ""


def _strip_port(host: str) -> str:
    h = host.strip().lower()
    if h.startswith("["):
        end = h.find("]")
        if end != -1:
            return h[1:end]
        return h
    if h.count(":") == 1:
        return h.rsplit(":", 1)[0]
    return h


def is_host_allowed(host_header: str, allowed_hosts: Iterable[str] = DEFAULT_ALLOWED_HOSTS) -> bool:
    """Validate HTTP `Host` header against allowed hostnames/loopback."""
    if not host_header or not host_header.strip():
        return False
    hostname = _strip_port(host_header)
    allowed = {h.strip().lower() for h in allowed_hosts if h and h.strip()}
    if hostname in allowed:
        return True
    try:
        ip = ipaddress.ip_address(hostname)
        return ip.is_loopback and ("127.0.0.1" in allowed or "::1" in allowed)
    except ValueError:
        return False


def is_origin_allowed(
    origin_header: str,
    allowed_origins: Iterable[str] = DEFAULT_ALLOWED_ORIGINS,
) -> bool:
    """Validate HTTP `Origin` header (empty Origin is allowed for non-browser clients)."""
    if not origin_header or not origin_header.strip():
        return True
    parsed = urlparse(origin_header.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    origin_host = parsed.hostname.lower()
    origin_full = f"{parsed.scheme.lower()}://{origin_host}"
    if parsed.port:
        origin_with_port = f"{origin_full}:{parsed.port}"
    else:
        origin_with_port = origin_full

    for entry in allowed_origins:
        e = entry.strip().lower().rstrip("/")
        if not e:
            continue
        if e == origin_host or e == origin_full or e == origin_with_port:
            return True
    return False


class LocalAuthMiddleware:
    """ASGI middleware enforcing Host/Origin checks and local token auth."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        token: str,
        allowed_hosts: Iterable[str] = DEFAULT_ALLOWED_HOSTS,
        allowed_origins: Iterable[str] = DEFAULT_ALLOWED_ORIGINS,
        public_paths: Iterable[str] = ("/health",),
        static_dir: Path | str | None = None,
        spa_routes: Iterable[str] = (),
        allow_spa_paths: bool = False,
        require_token_on_all_paths: bool = False,
    ) -> None:
        self.app = app
        self.token = token
        self.allowed_hosts = tuple(allowed_hosts)
        self.allowed_origins = tuple(allowed_origins)
        self.public_paths = set(public_paths)
        self.static_dir = Path(static_dir).resolve() if static_dir is not None else None
        self.spa_routes = {
            (r.rstrip("/") or "/") for r in spa_routes if r and r.strip()
        }
        self.allow_spa_paths = allow_spa_paths
        self.require_token_on_all_paths = require_token_on_all_paths

    def _is_frontend_static_request(self, path: str, method: str, headers: Headers) -> bool:
        """Allow GET/HEAD for real frontend static files and browser HTML loads of SPA routes."""
        if method not in {"GET", "HEAD"} or self.static_dir is None:
            return False
        if path in {"/", "/index.html"}:
            return (self.static_dir / "index.html").is_file()
        # Never treat /api/* paths as frontend page loads
        if path.startswith("/api/"):
            return False
        # Allow browser document navigations (Accept: text/html) to registered SPA routes
        norm_path = path.rstrip("/") or "/"
        if norm_path in self.spa_routes:
            accept = headers.get("accept", "").lower()
            if "text/html" in accept and (self.static_dir / "index.html").is_file():
                return True
        rel = path.lstrip("/")
        if not rel or ".." in rel:
            return False
        candidate = (self.static_dir / rel).resolve()
        return self.static_dir in candidate.parents and candidate.is_file()

    def _is_protected_api_path(self, path: str, method: str = "GET", headers: Headers | None = None) -> bool:
        """Default-deny: require the local auth token on every route unless explicitly public."""
        if self.require_token_on_all_paths:
            return True
        if path in self.public_paths:
            return False
        if headers is not None and self._is_frontend_static_request(path, method, headers):
            return False
        return True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        host = headers.get("host", "")
        origin = headers.get("origin", "")
        path = scope.get("path", "")

        # 1. Host header validation (DNS rebinding defense)
        if not is_host_allowed(host, self.allowed_hosts):
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 4403})
                return
            resp = JSONResponse({"detail": "Invalid Host header."}, status_code=403)
            await resp(scope, receive, send)
            return

        # 2. Origin header validation (CSRF / cross-site hijack defense)
        if not is_origin_allowed(origin, self.allowed_origins):
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 4403})
                return
            resp = JSONResponse({"detail": "Forbidden Origin header."}, status_code=403)
            await resp(scope, receive, send)
            return

        # 3. Token validation on protected routes (REST + MCP HTTP; WS validates in route or here)
        method = scope.get("method", "GET").upper()
        if scope_type == "http" and self._is_protected_api_path(path, method, headers):
            # Allow OPTIONS preflight only if Origin was already validated above
            if method == "OPTIONS":
                await self.app(scope, receive, send)
                return
            candidate = extract_token_from_headers(headers) or extract_cookie_token(headers)
            if not verify_token(candidate, self.token):
                resp = JSONResponse(
                    {"detail": "Unauthorized: missing or invalid VoiceDesk auth token."},
                    status_code=401,
                )
                await resp(scope, receive, send)
                return

        await self.app(scope, receive, send)
