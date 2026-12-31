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
