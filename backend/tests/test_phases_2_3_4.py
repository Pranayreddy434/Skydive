"""Tests for Phase 2 (steps 8-12), Phase 3 (steps 13-18), and Phase 4 (steps 19-24)."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.agent.fast_path import match_fast_path
from app.agent.llm.base import AgentTurn, LLMProvider, TokenUsage, ToolCall
from app.agent.llm.openrouter_provider import OpenRouterProvider
from app.agent.loop import AgentLoop, TaskState
from app.agent.prompts import build_system_prompt
from app.agent.skills import get_app_skill_text
from app.config import Settings
from app.executors.base import ControlInfo, Executor, IndexedElement, ScreenshotResult, WindowSnapshot
from app.main import create_app
from app.safety import AuditLogger, DailySpendTracker, SafetyPolicy, estimate_cost_usd


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (200, 100), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


class FakeEx(Executor):
    name = "windows"

    def __init__(self) -> None:
        self.actions: list[tuple] = []
        self.active_window = "Excel - Budget.xlsx"

    def screenshot(self) -> ScreenshotResult:
        return ScreenshotResult(_png(), 200, 100, 200, 100)

    def get_screen_size(self) -> tuple[int, int]:
        return (200, 100)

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

    def capture_ui_snapshot(self, max_elements: int = 40) -> WindowSnapshot:
        return WindowSnapshot(
            elements=[IndexedElement(id=1, name="Cell A1", control_type="Edit", center_x=50, center_y=50)],
            focused_control=ControlInfo(name="Cell A1", control_type="Edit"),
            password_regions=[],
            password_scan_ok=True,
            active_window=self.active_window,
        )


class ScriptedProvider(LLMProvider):
    def __init__(self, name: str, script: list[AgentTurn | Exception]) -> None:
        super().__init__(model=f"{name}-model", api_key="k")
        self.provider_name = name
        self._script = list(script)
        self.seen_history_texts: list[str] = []

    async def next_action(self, *, system_prompt, task, latest_screenshot, history) -> AgentTurn:
        self.seen_history_texts.append(" | ".join(h.result_text for h in history))
        if self._script:
            nxt = self._script.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return AgentTurn(ToolCall("done", {"success": True, "summary": f"By {self.provider_name}."}), TokenUsage(100, 50))


# Phase 2 Step 10: App skills for Chrome, WhatsApp, Excel, File Explorer
def test_app_skills_injected_into_prompt():
    assert "ctrl+l" in get_app_skill_text("Google Chrome").lower()
    assert "confirmation" in get_app_skill_text("WhatsApp").lower()
    assert "excel" in get_app_skill_text("Excel - Sheet1").lower()
    assert "f2" in get_app_skill_text("File Explorer").lower()
    prompt = build_system_prompt("windows", 1280, 720, active_window="WhatsApp Desktop")
    assert "App skill (WhatsApp)" in prompt


# Phase 2 Step 11: 30 everyday test tasks file exists and is valid
def test_30_everyday_benchmark_tasks_file_valid():
    path = Path(__file__).resolve().parents[2] / "ml" / "eval" / "tasks_30.json"
    items = json.loads(path.read_text(encoding="utf-8"))
    assert len(items) == 30
    langs = {i["lang"] for i in items}
    assert {"en", "te", "te-rom", "hi", "hi-rom", "mixed"}.issubset(langs)


# Phase 2 Step 12: Stream model responses and return on first complete action
@pytest.mark.asyncio
async def test_openrouter_stream_next_action_returns_first_complete_call():
    async def _fake_stream():
        yield SimpleNamespace(
            usage=None,
            choices=[SimpleNamespace(delta=SimpleNamespace(content="", tool_calls=[SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="click", arguments='{"x": 12,'))]))],
        )
        yield SimpleNamespace(
            usage=TokenUsage(10, 5),
            choices=[SimpleNamespace(delta=SimpleNamespace(content="", tool_calls=[SimpleNamespace(index=0, id=None, function=SimpleNamespace(name="", arguments=' "y": 34, "reason": "ok"}'))]))],
        )

    async def _create(**kwargs):
        assert kwargs.get("stream") is True
        return _fake_stream()

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    provider = OpenRouterProvider(model="test/model", api_key="sk-test", client=fake_client)
    turn = await provider.stream_next_action(
        system_prompt="sys", task="click", latest_screenshot=None, history=[]
    )
    assert turn.tool_call is not None
    assert turn.tool_call.name == "click"
    assert turn.tool_call.arguments == {"x": 12, "y": 34, "reason": "ok"}


# Phase 2 Step 9 + Phase 4 Step 19: retry hint, escalate to strong model after failure, then pause
@pytest.mark.asyncio
async def test_loop_escalates_to_strong_model_after_failure_and_asks_after_two(tmp_path: Path):
    ex = FakeEx()
    cheap = ScriptedProvider(
        "cheap",
        [AgentTurn(ToolCall("click_element", {"id": 999, "reason": "bad id"}), TokenUsage(10, 5))],
    )
    strong = ScriptedProvider(
        "strong",
        [
            AgentTurn(ToolCall("click_element", {"id": 888, "reason": "still bad"}), TokenUsage(20, 10)),
            AgentTurn(ToolCall("done", {"success": True, "summary": "Should not reach"}), TokenUsage(5, 5)),
        ],
    )
    confirms: list[dict] = []
    loop: AgentLoop

    async def on_ev(ev: dict) -> None:
        if ev["type"] == "confirmation_request":
            confirms.append(ev)
            asyncio.get_running_loop().call_soon(loop.resolve_confirmation, ev["confirmation_id"], False)

    loop = AgentLoop(
        executor=ex,
        provider=cheap,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        strong_provider_factory=lambda: strong,
        event_callback=on_ev,
    )
    state = TaskState("esc1", "edit cell", "windows", "openrouter", "cheap-model", 5, 60)
    await loop.run(state)
    # After step 1 failed on cheap model, step 2 escalated to strong model!
    assert len(strong.seen_history_texts) == 1
    assert "alternative method" in strong.seen_history_texts[0].lower()
    # After 2nd consecutive failure, loop asked the user & paused safely!
    assert len(confirms) == 1 and confirms[0]["category"] == "retry_needed"
    assert state.status == "stopped"


# Phase 3 Steps 13 & 18: mixed-language NLU + instant volume/brightness/search/close/folder commands
def test_mixed_language_and_extra_instant_commands():
    assert match_fast_path("volume up")[0].args["key_or_combo"] == "volumeup"
    assert match_fast_path("volume down")[0].args["key_or_combo"] == "volumedown"
    assert match_fast_path("mute")[0].args["key_or_combo"] == "volumemute"
    assert match_fast_path("brightness up")[0].action == "adjust_brightness"
    assert match_fast_path("close window")[0].args["key_or_combo"] == "alt+f4"
    assert match_fast_path("open downloads folder")[0].action == "open_folder"
    assert "youtube.com/results" in match_fast_path("search youtube for python")[0].args["url"]
    # Mixed Telugu/Hindi sentences
    mixed_te = match_fast_path("bhai chrome lo google open chey")
    assert mixed_te is not None and mixed_te[0].action == "open_url" and "google.com" in mixed_te[0].args["url"]
    mixed_hi = match_fast_path("please volume thoda badhao")
    assert mixed_hi is not None and mixed_hi[0].args["key_or_combo"] == "volumeup"


# Phase 3 Steps 15, 16, 17: live corrections, highlight event, show-me-how mode
@pytest.mark.asyncio
async def test_loop_highlight_show_me_how_and_corrections(tmp_path: Path):
    ex = FakeEx()
    prov = ScriptedProvider(
        "openrouter",
        [
            AgentTurn(ToolCall("click", {"x": 50, "y": 60, "reason": "target cell"})),
            AgentTurn(ToolCall("done", {"success": True, "summary": "Showed you."})),
        ],
    )
    events: list[dict] = []

    async def capture(ev: dict) -> None:
        events.append(ev)

    loop = AgentLoop(
        executor=ex,
        provider=prov,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        event_callback=capture,
        show_me_how=True,
    )
    loop.inject_correction("no, the other file")
    state = TaskState("sm1", "open file", "windows", "openrouter", "m", 5, 60)
    await loop.run(state)

    assert state.status == "completed"
    # Show-me-how MUST point without executing click!
    assert ex.actions == []
    hl = [e for e in events if e["type"] == "highlight"]
    assert len(hl) == 1 and hl[0]["show_only"] is True
    # Live correction was injected into model history
    assert any("no, the other file" in h for h in prov.seen_history_texts)
    # Cloud payload disclosure event emitted
    assert any(e["type"] == "cloud_payload" for e in events)


# Phase 4 Steps 20 & 21: cost tracking, daily spending limit, offline-only mode
def test_cost_tracker_and_offline_mode_endpoints(tmp_path: Path):
    assert estimate_cost_usd(1_000_000, 500_000, input_cost_per_m=0.5, output_cost_per_m=2.0) == 1.5
    tracker = DailySpendTracker(tmp_path / "spend.json", daily_limit_usd=0.05)
    assert tracker.is_limit_reached() is False
    tracker.add_spend(0.06)
    assert tracker.is_limit_reached() is True

    settings = Settings(
        _env_file=None,
        VOICEDESK_AUDIT_LOG_PATH=str(tmp_path / "audit.jsonl"),
        VOICEDESK_AUTH_TOKEN_FILE=str(tmp_path / ".auth_token"),
        VOICEDESK_AUTH_TOKEN="p4-token",
        VOICEDESK_OPENROUTER_MODEL="cheap/model",
        OPENROUTER_API_KEY="sk-test",
    )
    app = create_app(
        settings=settings,
        executor_factory=lambda *_: FakeEx(),
        provider_factory=lambda name, model, cfg: ScriptedProvider(name, []),
        enable_killswitch=False,
    )
    headers = {"X-VoiceDesk-Token": "p4-token"}
    with TestClient(app) as client:
        # Turn on offline-only mode -> cloud POST /tasks must be rejected with 400!
        client.patch("/settings", json={"offline_only": True}, headers=headers)
        r = client.post("/tasks", json={"task": "hello", "provider": "openrouter"}, headers=headers)
        assert r.status_code == 400 and "offline-only" in r.json()["detail"].lower()

        # Disable offline-only, set daily spend limit = 0.01 and test /spend endpoint
        client.patch("/settings", json={"offline_only": False, "daily_spend_limit_usd": 0.01}, headers=headers)
        sp = client.get("/spend", headers=headers)
        assert sp.status_code == 200 and sp.json()["daily_limit_usd"] == 0.01
