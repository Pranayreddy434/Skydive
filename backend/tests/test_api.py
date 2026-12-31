"""API & WebSocket tests for the VoiceDesk FastAPI backend."""

from __future__ import annotations

import io
import time
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app.agent.llm.base import AgentTurn, HistoryItem, LLMProvider, TokenUsage, ToolCall
from app.config import Settings
from app.executors.base import Executor, ScreenshotResult
from app.main import create_app
from app.safety import AuditLogger, SafetyPolicy


def _make_png() -> bytes:
    img = Image.new("RGB", (320, 180), color=(40, 80, 160))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeExecutor(Executor):
    name = "windows"

    def screenshot(self) -> ScreenshotResult:
        return ScreenshotResult(_make_png(), width=320, height=180, raw_width=640, raw_height=360)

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


class InstantFakeProvider(LLMProvider):
    provider_name = "fake"

    def __init__(self) -> None:
        super().__init__(model="fake-model", api_key="none")
        self.step = 0

    async def next_action(
        self,
        *,
        system_prompt: str,
        task: str,
        latest_screenshot: bytes,
        history: list[HistoryItem],
    ) -> AgentTurn:
        self.step += 1
        if self.step == 1:
            return AgentTurn(
                ToolCall("press_key", {"key_or_combo": "win+r", "reason": "open Run"}),
                usage=TokenUsage(20, 5),
            )
        return AgentTurn(
            ToolCall("done", {"success": True, "summary": f"Completed: {task}"}),
            usage=TokenUsage(15, 5),
        )


def _build_test_app(tmp_path: Path):
    settings = Settings(
        VOICEDESK_EXECUTOR="windows",
        VOICEDESK_LLM_PROVIDER="openrouter",
        VOICEDESK_LLM_MODEL="test-model",
        VOICEDESK_OPENROUTER_MODEL="",
        OPENROUTER_API_KEY="sk-or-test-key",
        VOICEDESK_AUTH_TOKEN="test-auth-token-1234567890",
    )
    return create_app(
        settings,
        executor_factory=lambda *_: FakeExecutor(),
        provider_factory=lambda *_: InstantFakeProvider(),
        policy=SafetyPolicy(["1password"]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        enable_killswitch=False,
    )


def _auth_headers(app) -> dict[str, str]:
    return {"X-VoiceDesk-Token": app.state.auth_token}


def test_health_and_settings(tmp_path: Path):
    app = _build_test_app(tmp_path)
    headers = _auth_headers(app)
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        s = client.get("/settings", headers=headers)
        assert s.status_code == 200
        assert s.json()["llm_model"] == "test-model"
        # API keys must NEVER be returned in settings response
        assert "test-key" not in s.text

        p = client.patch("/settings", headers=headers, json={"max_steps": 12, "executor": "android"})
        assert p.status_code == 200
        assert p.json()["max_steps"] == 12
        assert p.json()["executor"] == "android"


def test_post_task_completes_and_streams_ws_events(tmp_path: Path):
    app = _build_test_app(tmp_path)
    headers = _auth_headers(app)
    token = app.state.auth_token
    with TestClient(app) as client:
        with client.websocket_connect(f"/ws?token={token}") as ws:
            welcome = ws.receive_json()
            assert welcome["type"] == "connected"

            resp = client.post("/tasks", headers=headers, json={"task": "open Calculator and compute 12*7"})
            assert resp.status_code == 202
            task_id = resp.json()["task_id"]

            # Drain events until done
            seen_types: set[str] = set()
            for _ in range(20):
                ev = ws.receive_json()
                seen_types.add(ev["type"])
                if ev["type"] == "done":
                    assert ev["status"] == "completed"
                    break

            assert {"transcript", "step_started", "screenshot", "action", "done"}.issubset(
                seen_types
            )

        # Confirm GET /tasks/{id} returns full completed log
        for _ in range(10):
            detail = client.get(f"/tasks/{task_id}", headers=headers)
            if detail.json()["status"] == "completed":
                break
            time.sleep(0.05)
        data = detail.json()
        assert data["status"] == "completed"
        assert data["token_usage"]["total_tokens"] == 45
        assert len(data["steps"]) == 2


def test_stop_and_missing_task_endpoints(tmp_path: Path):
    app = _build_test_app(tmp_path)
    headers = _auth_headers(app)
    with TestClient(app) as client:
        assert client.get("/tasks/doesnotexist", headers=headers).status_code == 404
        assert client.post("/tasks/doesnotexist/stop", headers=headers).status_code == 404


def test_transcribe_returns_503_when_unconfigured(tmp_path: Path):
    app = _build_test_app(tmp_path)
    headers = _auth_headers(app)
    with TestClient(app) as client:
        resp = client.post(
            "/transcribe",
            headers=headers,
            files={"file": ("clip.webm", b"fake-audio-bytes", "audio/webm")},
        )
        assert resp.status_code == 503
        assert "Web Speech API" in resp.json()["detail"]


def test_switch_between_openrouter_and_local_hf_models(tmp_path: Path):
    settings = Settings(
        VOICEDESK_EXECUTOR="windows",
        VOICEDESK_LLM_PROVIDER="openrouter",
        VOICEDESK_OPENROUTER_MODEL="openai/gpt-4o-mini",
        VOICEDESK_LOCAL_MODEL_ID="showlab/ShowUI-2B",
        OPENROUTER_API_KEY="sk-or-secret-value",
        VOICEDESK_AUTH_TOKEN="test-auth-token-9876543210",
    )
    app = create_app(
        settings,
        executor_factory=lambda *_: FakeExecutor(),
        provider_factory=lambda *_: InstantFakeProvider(),
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        enable_killswitch=False,
    )
    headers = _auth_headers(app)
    with TestClient(app) as client:
        s1 = client.get("/settings", headers=headers).json()
        assert s1["llm_provider"] == "openrouter"
        assert s1["available_providers"] == ["openrouter", "local_hf"]
        assert s1["llm_model"] == "openai/gpt-4o-mini"
        assert s1["has_openrouter_key"] is True
        assert "sk-or-secret-value" not in str(s1)

        s2 = client.patch("/settings", headers=headers, json={"llm_provider": "local_hf"}).json()
        assert s2["llm_provider"] == "local_hf"
        assert s2["llm_model"] == "showlab/ShowUI-2B"

        s3 = client.patch("/settings", headers=headers, json={"llm_provider": "openrouter"}).json()
        assert s3["llm_provider"] == "openrouter"
        assert s3["llm_model"] == "openai/gpt-4o-mini"
