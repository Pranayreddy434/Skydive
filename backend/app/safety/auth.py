"""Local authentication token + Host/Origin validation for REST, WS, and MCP HTTP."""

from __future__ import annotations

import hmac
import ipaddress
import secrets
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

AUTH_COOKIE_NAME = "voicedesk_token"
AUTH_HEADER_NAME = "x-voicedesk-token"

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
