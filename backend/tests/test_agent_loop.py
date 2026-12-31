"""Unit tests for the VoiceDesk AgentLoop using fake LLM and fake Executor."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest
from PIL import Image

from app.agent.llm.base import (
    AgentTurn,
    HistoryItem,
    LLMProvider,
    RateLimitError,
    TokenUsage,
    ToolCall,
)
from app.agent.loop import AgentLoop, TaskState
from app.executors.base import Executor, ScreenshotResult
from app.safety import AuditLogger, SafetyPolicy


def _make_png(width: int = 640, height: int = 360) -> bytes:
    img = Image.new("RGB", (width, height), color=(30, 60, 120))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeExecutor(Executor):
    name = "windows"

    def __init__(self) -> None:
        self.actions: list[tuple] = []
        self.active_window = "Desktop"
        self.png = _make_png()

    def screenshot(self) -> ScreenshotResult:
        return ScreenshotResult(self.png, width=640, height=360, raw_width=1280, raw_height=720)

    def click(self, x: int, y: int, button: str = "left", double: bool = False) -> None:
        self.actions.append(("click", x, y, button, double))

    def move(self, x: int, y: int) -> None:
        self.actions.append(("move", x, y))

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.actions.append(("drag", x1, y1, x2, y2))

    def type_text(self, text: str) -> None:
        self.actions.append(("type_text", text))

    def press_key(self, key_or_combo: str) -> None:
        self.actions.append(("press_key", key_or_combo))

    def scroll(self, x: int, y: int, dx: int = 0, dy: int = 0) -> None:
        self.actions.append(("scroll", x, y, dx, dy))

    def wait(self, seconds: float) -> None:
        self.actions.append(("wait", seconds))

    def get_active_window_title(self) -> str:
        return self.active_window


class FakeProvider(LLMProvider):
    provider_name = "fake"

    def __init__(self, script: list[AgentTurn | Exception]) -> None:
        super().__init__(model="fake-model", api_key="fake-key")
        self._script = list(script)
        self.seen_histories: list[list[bool]] = []

    async def next_action(
        self,
        *,
        system_prompt: str,
        task: str,
        latest_screenshot: bytes,
        history: list[HistoryItem],
    ) -> AgentTurn:
        # Record which historical items still have screenshot bytes attached
        self.seen_histories.append([h.screenshot_bytes is not None for h in history])
        if not self._script:
            return AgentTurn(
                tool_call=ToolCall("done", {"success": True, "summary": "Finished."}),
                usage=TokenUsage(10, 5),
            )
        nxt = self._script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _make_state(task: str = "open Calculator and compute 12*7") -> TaskState:
    return TaskState(
        task_id="t1",
        task_text=task,
        executor_name="windows",
        provider_name="fake",
        model="fake-model",
        max_steps=10,
        max_duration_seconds=60,
    )


@pytest.mark.asyncio
async def test_loop_completes_task_and_trims_screenshots(tmp_path: Path):
    fake_ex = FakeExecutor()
    provider = FakeProvider(
        [
            AgentTurn(
                ToolCall("press_key", {"key_or_combo": "win+r", "reason": "open Run"}),
                usage=TokenUsage(100, 20),
            ),
            AgentTurn(
                ToolCall("type_text", {"text": "calc", "reason": "launch Calculator"}),
                usage=TokenUsage(110, 25),
            ),
            AgentTurn(
                ToolCall("press_key", {"key_or_combo": "enter", "reason": "confirm Run"}),
                usage=TokenUsage(120, 25),
            ),
            AgentTurn(
                ToolCall("done", {"success": True, "summary": "Calculator opened."}),
                usage=TokenUsage(90, 15),
            ),
        ]
    )
    events: list[dict] = []

    async def capture(ev: dict) -> None:
        events.append(ev)

    loop = AgentLoop(
        executor=fake_ex,
        provider=provider,
        policy=SafetyPolicy(["1password"]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        history_screenshots=1,
        event_callback=capture,
    )
    state = await loop.run(_make_state())

    assert state.status == "completed"
    assert state.summary == "Calculator opened."
    assert len(state.steps) == 4
    assert state.total_usage.input_tokens == 420
    assert state.total_usage.output_tokens == 85
    assert ("press_key", "win+r") in fake_ex.actions
    assert ("type_text", "calc") in fake_ex.actions
    # On step 4 (history length 3), only the latest 1 historical screenshot should remain
    assert provider.seen_histories[3] == [False, False, True]

    event_types = {e["type"] for e in events}
    assert {"transcript", "step_started", "screenshot", "action", "done"}.issubset(event_types)


@pytest.mark.asyncio
async def test_loop_retries_on_rate_limit(tmp_path: Path):
    provider = FakeProvider(
        [
            RateLimitError("429 too many requests"),
            AgentTurn(
                ToolCall("done", {"success": True, "summary": "Recovered after retry."}),
                usage=TokenUsage(50, 10),
            ),
        ]
    )
    loop = AgentLoop(
        executor=FakeExecutor(),
        provider=provider,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        retry_base_delay=0.01,
    )
    state = await loop.run(_make_state())
    assert state.status == "completed"
    assert state.summary == "Recovered after retry."


@pytest.mark.asyncio
async def test_loop_handles_invalid_model_output(tmp_path: Path):
    provider = FakeProvider(
        [
            AgentTurn(tool_call=None, text="Hmm, let me think.", raw_error="Invalid JSON"),
            AgentTurn(ToolCall("done", {"success": True, "summary": "Fixed on next turn."})),
        ]
    )
    loop = AgentLoop(
        executor=FakeExecutor(),
        provider=provider,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
    )
    state = await loop.run(_make_state())
    assert state.status == "completed"
    assert state.steps[0].action == "invalid_output"
    assert state.steps[0].status == "error"


@pytest.mark.asyncio
async def test_loop_respects_max_steps(tmp_path: Path):
    provider = FakeProvider(
        [
            AgentTurn(ToolCall("click", {"x": 10, "y": 10, "reason": "loop"}))
            for _ in range(5)
        ]
    )
    loop = AgentLoop(
        executor=FakeExecutor(),
        provider=provider,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        max_steps=3,
    )
    state = await loop.run(_make_state())
    assert state.status == "stopped"
    assert "max steps" in state.summary.lower()
    assert len(state.steps) == 3


@pytest.mark.asyncio
async def test_loop_blocks_forbidden_window(tmp_path: Path):
    fake_ex = FakeExecutor()
    fake_ex.active_window = "1Password Vault"
    provider = FakeProvider(
        [
            AgentTurn(ToolCall("click", {"x": 10, "y": 10, "reason": "click vault"})),
            AgentTurn(ToolCall("done", {"success": False, "summary": "Blocked by policy."})),
        ]
    )
    loop = AgentLoop(
        executor=fake_ex,
        provider=provider,
        policy=SafetyPolicy(["1password"]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
    )
    state = await loop.run(_make_state())
    assert fake_ex.actions == []
    assert state.steps[0].status == "blocked"
    assert state.status == "failed"


@pytest.mark.asyncio
async def test_loop_confirmation_approve_and_deny(tmp_path: Path):
    fake_ex = FakeExecutor()
    provider = FakeProvider(
        [
            AgentTurn(ToolCall("press_key", {"key_or_combo": "shift+delete", "reason": "delete file"})),
            AgentTurn(ToolCall("press_key", {"key_or_combo": "shift+delete", "reason": "delete file"})),
            AgentTurn(ToolCall("done", {"success": True, "summary": "Done."})),
        ]
    )

    decisions = [False, True]
    loop: AgentLoop

    async def on_event(ev: dict) -> None:
        if ev["type"] == "confirmation_request":
            approved = decisions.pop(0)
            # Resolve asynchronously just like the UI calling POST /tasks/{id}/confirm
            asyncio.get_running_loop().call_soon(
                loop.resolve_confirmation, ev["confirmation_id"], approved
            )

    loop = AgentLoop(
        executor=fake_ex,
        provider=provider,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        event_callback=on_event,
    )
    state = await loop.run(_make_state())
    assert state.status == "completed"
    assert state.steps[0].status == "denied"
    assert state.steps[1].status == "ok"
    assert fake_ex.actions == [("press_key", "shift+delete")]


@pytest.mark.asyncio
async def test_loop_stop_signal_aborts_immediately(tmp_path: Path):
    fake_ex = FakeExecutor()
    provider = FakeProvider(
        [
            AgentTurn(ToolCall("click", {"x": 10, "y": 10, "reason": "first"})),
            AgentTurn(ToolCall("click", {"x": 20, "y": 20, "reason": "second"})),
        ]
    )
    loop: AgentLoop

    async def on_event(ev: dict) -> None:
        if ev["type"] == "action" and ev["step"] == 1:
            loop.request_stop()

    loop = AgentLoop(
        executor=fake_ex,
        provider=provider,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        event_callback=on_event,
    )
    state = await loop.run(_make_state())
    assert state.status == "stopped"
    assert len(fake_ex.actions) == 1
