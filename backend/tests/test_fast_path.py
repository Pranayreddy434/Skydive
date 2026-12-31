"""Unit tests for instant 0-LLM fast-path routing and safe Windows actions."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from app.agent.fast_path import match_fast_path
from app.agent.llm.base import AgentTurn, HistoryItem, LLMProvider
from app.agent.loop import AgentLoop, TaskState
from app.executors.base import Executor, ScreenshotResult
from app.executors.windows_actions import normalize_http_url
from app.safety import AuditLogger, SafetyPolicy


def test_normalize_http_url_valid_and_rejects_unsafe_schemes():
    assert normalize_http_url("youtube.com") == "https://youtube.com"
    assert normalize_http_url("https://github.com/openai") == "https://github.com/openai"
    with pytest.raises(ValueError):
        normalize_http_url("file:///C:/Windows/System32")
    with pytest.raises(ValueError):
        normalize_http_url("javascript:alert(1)")


def test_match_fast_path_simple_commands():
    assert match_fast_path("open youtube.com")[0].action == "open_url"
    assert match_fast_path("open youtube")[0].action == "open_url"
    assert match_fast_path("open Notepad")[0].action == "launch_app"
    assert match_fast_path("launch calculator")[0].args["app_name"] == "calculator"
    assert match_fast_path("switch to Chrome")[0].action == "focus_window"
    assert match_fast_path("minimize Antigravity")[0].action == "minimize_window"
    assert match_fast_path("minimize")[0].args["title_query"] == ""
    assert match_fast_path("maximize Chrome")[0].action == "maximize_window"

    np_steps = match_fast_path("open notepad and type good morning")
    assert np_steps is not None and len(np_steps) == 3
    assert np_steps[0].action == "launch_app"
    assert np_steps[2].args["text"] == "good morning"


def test_match_fast_path_natural_spoken_fillers():
    assert match_fast_path("Hey can you open YouTube for me please?")[0].action == "open_url"
    assert match_fast_path("please open youtube in chrome")[0].action == "open_url"
    assert match_fast_path("open youtube dot com")[0].args["url"] == "youtube.com"
    assert match_fast_path("could you open the notepad right now")[0].action == "launch_app"
    assert match_fast_path("ok switch to chrome window")[0].action == "focus_window"
    assert match_fast_path("hey please minimize antigravity")[0].action == "minimize_window"


def test_fast_path_skips_sensitive_complex_and_android_commands():
    assert match_fast_path("open youtube.com and search for music") is None
    assert match_fast_path("open Calculator and compute 12*7") is None
    assert match_fast_path("delete all files in Downloads") is None
    assert match_fast_path("send email to boss") is None
    assert match_fast_path("open notepad and type password123") is None
    assert match_fast_path("open youtube.com", executor_name="android") is None


class _NeverCalledProvider(LLMProvider):
    provider_name = "never"

    def __init__(self) -> None:
        super().__init__(model="none")

    async def next_action(self, *, system_prompt: str, task: str, latest_screenshot: bytes, history: list[HistoryItem]) -> AgentTurn:
        raise AssertionError("LLM should NOT have been called for a fast-path command!")


class _DummyExecutor(Executor):
    name = "windows"

    def screenshot(self) -> ScreenshotResult:
        raise AssertionError("Screenshot should NOT be needed for instant fast-path!")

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


@pytest.mark.asyncio
async def test_agent_loop_runs_open_url_with_zero_llm_calls(tmp_path: Path):
    loop = AgentLoop(
        executor=_DummyExecutor(),
        provider=_NeverCalledProvider(),
        policy=SafetyPolicy(["1password"]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
    )
    state = TaskState(
        task_id="fp1",
        task_text="open youtube.com",
        executor_name="windows",
        provider_name="openrouter",
        model="openrouter/free",
        max_steps=10,
        max_duration_seconds=30,
    )
    with patch("app.executors.windows_actions.webbrowser.open", return_value=True) as mock_open:
        result = await loop.run(state)

    assert result.status == "completed"
    assert result.total_usage.total_tokens == 0
    assert len(result.steps) == 1
    assert result.steps[0].action == "open_url"
    mock_open.assert_called_once_with("https://youtube.com", new=2)
