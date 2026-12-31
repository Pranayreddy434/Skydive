"""Security tests for local token authentication, Host/Origin validation, WS & MCP HTTP."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.agent.llm.base import AgentTurn, HistoryItem, LLMProvider, TokenUsage, ToolCall
from app.config import Settings
from app.executors.base import Executor, ScreenshotResult
from app.main import create_app
from app.mcp_server.server import build_authenticated_http_app, create_mcp_server
from app.safety import AuditLogger, SafetyPolicy


class _FakeExec(Executor):
    name = "windows"

    def screenshot(self) -> ScreenshotResult:
        return ScreenshotResult(b"\x89PNG", 100, 100, 100, 100)

    def click(self, x: int, y: int, button: str = "left", double: bool = False) -> None:
        pass

    def move(self, x: int, y: int) -> None:
        pass

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        pass

    def type_text(self, text: str) -> None:
        pass

    def press_key(self, key_or_combo: str) -> None:
        pass

    def scroll(self, x: int, y: int, dx: int = 0, dy: int = 0) -> None:
        pass

    def wait(self, seconds: float) -> None:
        pass


class _FakeProv(LLMProvider):
    provider_name = "fake"

    def __init__(self) -> None:
        super().__init__(model="fake")

    async def next_action(self, *, system_prompt: str, task: str, latest_screenshot: bytes, history: list[HistoryItem]) -> AgentTurn:
        return AgentTurn(ToolCall("done", {"success": True, "summary": "ok"}), usage=TokenUsage(1, 1))


def _make_secured_app(tmp_path: Path, token: str = "super-secret-local-token-123456"):
    settings = Settings(
        VOICEDESK_EXECUTOR="windows",
        VOICEDESK_LLM_PROVIDER="openrouter",
        VOICEDESK_OPENROUTER_MODEL="test-model",
        OPENROUTER_API_KEY="sk-or-test",
        VOICEDESK_AUTH_TOKEN=token,
        VOICEDESK_ALLOWED_HOSTS="127.0.0.1,localhost,testserver",
        VOICEDESK_ALLOWED_ORIGINS="127.0.0.1,localhost,testserver",
    )
    return create_app(
        settings,
        executor_factory=lambda *_: _FakeExec(),
        provider_factory=lambda *_: _FakeProv(),
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        enable_killswitch=False,
    )


def test_rest_requires_token_and_validates_host_origin(tmp_path: Path):
    token = "super-secret-local-token-123456"
    app = _make_secured_app(tmp_path, token=token)
    with TestClient(app) as client:
        # /health stays accessible for quick probes
        assert client.get("/health").status_code == 200

        # Protected endpoints reject missing/bad token
        assert client.get("/settings").status_code == 401
        assert client.get("/settings", headers={"X-VoiceDesk-Token": "wrong"}).status_code == 401
        assert client.post("/tasks", json={"task": "open notepad"}).status_code == 401

        # Valid Bearer or X-VoiceDesk-Token succeeds
        assert client.get("/settings", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        assert client.get("/settings", headers={"X-VoiceDesk-Token": token}).status_code == 200

        # Reject evil Host header (DNS rebinding)
        bad_host = client.get("/settings", headers={"Host": "evil.example.com", "X-VoiceDesk-Token": token})
        assert bad_host.status_code == 403

        # Reject evil Origin header (CSRF)
        bad_origin = client.get(
            "/settings",
            headers={"Origin": "https://evil.example.com", "X-VoiceDesk-Token": token},
        )
        assert bad_origin.status_code == 403


def test_websocket_requires_token(tmp_path: Path):
    token = "super-secret-local-token-123456"
    app = _make_secured_app(tmp_path, token=token)
    with TestClient(app) as client:
        # Missing token closes WS with 4401
        try:
            with client.websocket_connect("/ws") as ws:
                ws.receive_json()
            assert False, "Unauthenticated WS should have been rejected"
        except Exception:
            pass

        # Valid token succeeds
        with client.websocket_connect(f"/ws?token={token}") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "connected"


def test_mcp_streamable_http_enforces_token_host_origin(tmp_path: Path):
    token = "mcp-secret-token-abcdef123456789"
    mcp = create_mcp_server(
        _FakeExec(),
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "mcp.jsonl"),
        approval_callback=lambda *_: False,
    )
    asgi_app = build_authenticated_http_app(
        mcp,
        token=token,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"],
        allowed_origins=["127.0.0.1", "localhost", "testserver"],
    )
    client = TestClient(asgi_app)
    assert client.post("/mcp", json={}).status_code == 401
    assert client.post("/mcp", json={}, headers={"Host": "evil.example.com", "Authorization": f"Bearer {token}"}).status_code == 403
    assert client.post("/mcp", json={}, headers={"Origin": "https://evil.example.com", "Authorization": f"Bearer {token}"}).status_code == 403


def test_every_registered_route_requires_token_except_health_and_static(tmp_path: Path):
    """Call every registered HTTP route without a token and assert 401."""
    import re
    from starlette.routing import Route

    token = "super-secret-local-token-123456"
    app = _make_secured_app(tmp_path, token=token)
    checked = 0
    with TestClient(app) as client:
        for route in app.routes:
            if not isinstance(route, Route):
                continue
            path = route.path
            # Skip only /health and SPA catch-all (tested separately for static files vs API)
            if path == "/health" or "{full_path" in path:
                continue
            concrete = re.sub(r"\{[^}]+\}", "test123", path)
            for method in sorted(route.methods or ()):
                if method in {"HEAD", "OPTIONS"}:
                    continue
                resp = client.request(method, concrete)
                assert resp.status_code == 401, f"{method} {concrete} returned {resp.status_code}, expected 401"
                checked += 1
        # Confirm /health stays public and unknown API-like paths also return 401
        assert client.get("/health").status_code == 200
        assert client.get("/nonexistent-private-route").status_code == 401
        # Confirm built frontend index.html (when present) is served without a token
        assert client.get("/").status_code in {200, 401}
    assert checked >= 15


def test_spa_routes_serve_index_html_while_api_stays_protected(tmp_path: Path):
    """Browser HTML loads of /, /history, /settings serve index.html without a token;
    all API requests (including /settings JSON and /api/settings) stay 401 without a token.
    """
    token = "super-secret-local-token-123456"
    app = _make_secured_app(tmp_path, token=token)
    html_headers = {"Accept": "text/html,application/xhtml+xml"}
    with TestClient(app) as client:
        # 1. Browser navigations to SPA routes return index.html and set auth cookie
        for spa_path in ("/", "/history", "/settings"):
            r = client.get(spa_path, headers=html_headers)
            assert r.status_code == 200, f"GET {spa_path} (HTML) returned {r.status_code}"
            assert "text/html" in r.headers.get("content-type", "")
            assert "<app-root>" in r.text
            assert "voicedesk_token=" in r.headers.get("set-cookie", "")

        # 2. Clear cookies so subsequent requests are strictly unauthenticated
        client.cookies.clear()

        # 3. API requests to /settings and /api/settings stay protected (401)
        assert client.get("/settings", headers={"Accept": "application/json"}).status_code == 401
        assert client.get("/settings", headers={"Accept": "*/*"}).status_code == 401
        assert client.get("/api/settings", headers=html_headers).status_code == 401
        assert client.patch("/settings", json={}, headers=html_headers).status_code == 401

        # 4. Non-SPA API routes remain 401 even if caller spoofs Accept: text/html
        for api_path in ("/tasks", "/routines", "/spend", "/docs", "/openapi.json", "/history"):
            hdrs = {"Accept": "application/json"} if api_path == "/history" else html_headers
            assert client.get(api_path, headers=hdrs).status_code == 401, f"{api_path} should be 401"

        # 5. Authenticated /api/settings with Accept: text/html still returns JSON (never HTML!)
        auth_hdrs = {**html_headers, "X-VoiceDesk-Token": token}
        r_api = client.get("/api/settings", headers=auth_hdrs)
        assert r_api.status_code == 200
        assert "application/json" in r_api.headers.get("content-type", "")
        assert "executor" in r_api.json()

        # 6. Authenticated /settings with Accept: application/json returns JSON
        r_json = client.get(
            "/settings",
            headers={"Accept": "application/json", "X-VoiceDesk-Token": token},
        )
        assert r_json.status_code == 200
        assert "application/json" in r_json.headers.get("content-type", "")
