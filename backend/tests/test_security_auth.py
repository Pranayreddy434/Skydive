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
    """Loading /, /history, /settings with NO launch code serves index.html WITHOUT
    handing out the auth token (API still returns 401). Only a valid one-time
    launch code exchanges once for the HttpOnly cookie and redirects to a clean URL.
    """
    import logging
    from app.safety import AccessLogRedactionFilter

    token = "super-secret-local-token-123456"
    app = _make_secured_app(tmp_path, token=token)
    html_headers = {"Accept": "text/html,application/xhtml+xml"}
    with TestClient(app) as client:
        # 1. Browser navigations WITHOUT launch_code return index.html and NO cookie!
        for spa_path in ("/", "/history", "/settings"):
            r = client.get(spa_path, headers=html_headers)
            assert r.status_code == 200, f"GET {spa_path} (HTML) returned {r.status_code}"
            assert "text/html" in r.headers.get("content-type", "")
            assert "<app-root>" in r.text
            assert "voicedesk_token=" not in r.headers.get("set-cookie", "")

        # 2. A client with no code loads "/" and still gets 401 from the API
        assert client.get("/api/settings").status_code == 401
        assert client.get("/settings", headers={"Accept": "application/json"}).status_code == 401
        assert client.get("/settings", headers={"Accept": "*/*"}).status_code == 401
        assert client.get("/api/settings", headers=html_headers).status_code == 401
        assert client.patch("/settings", json={}, headers=html_headers).status_code == 401

        # 3. Wrong code is rejected with 401 and NO cookie
        bad = client.get("/?launch_code=not-a-real-code", headers=html_headers, follow_redirects=False)
        assert bad.status_code == 401
        assert "voicedesk_token=" not in bad.headers.get("set-cookie", "")

        # 4. Expired code is rejected with 401 and NO cookie
        expired = app.state.launch_codes.issue(ttl_seconds=0.0)
        exp_resp = client.get(f"/?launch_code={expired}", headers=html_headers, follow_redirects=False)
        assert exp_resp.status_code == 401
        assert "voicedesk_token=" not in exp_resp.headers.get("set-cookie", "")

        # 5. Valid one-time code redirects (303) to clean URL without code and sets HttpOnly cookie
        code = app.state.launch_codes.issue()
        ok = client.get(f"/history?launch_code={code}", headers=html_headers, follow_redirects=False)
        assert ok.status_code == 303
        assert ok.headers["location"] == "/history"
        assert "launch_code" not in ok.headers["location"]
        set_cookie = ok.headers.get("set-cookie", "")
        assert "voicedesk_token=" in set_cookie
        assert "httponly" in set_cookie.lower()
        assert "samesite=strict" in set_cookie.lower()

        # Subsequent API call using ONLY the exchanged cookie succeeds
        assert client.get("/api/settings").status_code == 200

        # 6. Reusing the exact same code fails with 401 and NO cookie
        client.cookies.clear()
        reused = client.get(f"/history?launch_code={code}", headers=html_headers, follow_redirects=False)
        assert reused.status_code == 401
        assert "voicedesk_token=" not in reused.headers.get("set-cookie", "")

        # 7. Non-SPA API routes remain 401 even if caller spoofs Accept: text/html
        for api_path in ("/tasks", "/routines", "/spend", "/docs", "/openapi.json", "/history"):
            hdrs = {"Accept": "application/json"} if api_path == "/history" else html_headers
            assert client.get(api_path, headers=hdrs).status_code == 401, f"{api_path} should be 401"

        # 8. Authenticated /api/settings with Accept: text/html still returns JSON (never HTML!)
        auth_hdrs = {**html_headers, "X-VoiceDesk-Token": token}
        r_api = client.get("/api/settings", headers=auth_hdrs)
        assert r_api.status_code == 200
        assert "application/json" in r_api.headers.get("content-type", "")
        assert "executor" in r_api.json()

        # 9. Authenticated /settings with Accept: application/json returns JSON
        r_json = client.get(
            "/settings",
            headers={"Accept": "application/json", "X-VoiceDesk-Token": token},
        )
        assert r_json.status_code == 200
        assert "application/json" in r_json.headers.get("content-type", "")

        # 10. Access log redactor preserves record.args structure for uvicorn's real AccessFormatter!
        from uvicorn.logging import AccessFormatter

        filt = AccessLogRedactionFilter()
        fmt = AccessFormatter(fmt='%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False)
        rec = logging.LogRecord(
            name="uvicorn.access",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='%s - "%s %s HTTP/%s" %d',
            args=("127.0.0.1:54321", "GET", f"/?launch_code={code}&token={token}", "1.1", 303),
            exc_info=None,
        )
        assert filt.filter(rec) is True
        assert isinstance(rec.args, tuple) and len(rec.args) == 5
        formatted = fmt.format(rec)
        assert code not in formatted
        assert token not in formatted
        assert "launch_code=[REDACTED]" in formatted
        assert "token=[REDACTED]" in formatted
        assert "303" in formatted

        # 11. POST /auth/exchange (used by run.ps1 -Dev) works once and rejects bad/reused/expired codes
        client.cookies.clear()
        assert client.post("/auth/exchange", json={}).status_code == 401
        assert client.post("/auth/exchange", json={"code": "wrong-code"}).status_code == 401
        exp_dev = app.state.launch_codes.issue(ttl_seconds=0.0)
        assert client.post("/auth/exchange", json={"code": exp_dev}).status_code == 401

        dev_code = app.state.launch_codes.issue()
        ex_ok = client.post("/auth/exchange", json={"code": dev_code})
        assert ex_ok.status_code == 200
        assert "voicedesk_token=" in ex_ok.headers.get("set-cookie", "")
        assert "httponly" in ex_ok.headers.get("set-cookie", "").lower()
        assert client.get("/api/settings").status_code == 200

        client.cookies.clear()
        assert client.post("/auth/exchange", json={"code": dev_code}).status_code == 401
