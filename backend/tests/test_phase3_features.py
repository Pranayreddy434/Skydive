"""Tests for Phase 3 features: Telugu/Hindi fast-path, privacy masking, local-only routing,
routines (replay/fallback/safety), Android launch/Unicode/wireless pair, and honest Undo.
"""

from __future__ import annotations

import asyncio
import io
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.agent.fast_path import match_fast_path
from app.agent.llm.base import AgentTurn, LLMError, LLMProvider, TokenUsage, ToolCall
from app.agent.loop import AgentLoop, TaskState
from app.agent.routines import (
    Routine,
    RoutineStep,
    RoutineStore,
    build_routine_from_task_dict,
)
from app.config import Settings
from app.executors.android_adb_executor import AdbError, AndroidAdbExecutor, resolve_android_package
from app.executors.base import ControlInfo, Executor, IndexedElement, ScreenshotResult
from app.main import create_app
from app.safety import (
    AuditLogger,
    SafetyPolicy,
    classify_undo,
    detect_password_regions_android_xml,
    is_local_only_app,
    mask_image_regions,
)


def _make_png(width: int = 200, height: int = 100, color=(255, 255, 255)) -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakePhase3Executor(Executor):
    name = "windows"

    def __init__(self) -> None:
        self.actions: list[tuple] = []
        self.active_window = "Notepad"
        self.elements: list[IndexedElement] = []
        self.password_regions: list[tuple[int, int, int, int]] = []
        self.png = _make_png(200, 100)

    def screenshot(self) -> ScreenshotResult:
        return ScreenshotResult(self.png, width=200, height=100, raw_width=400, raw_height=200)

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

    def list_elements(self, max_elements: int = 40) -> list[IndexedElement]:
        return list(self.elements[:max_elements])

    def get_password_regions(self) -> list[tuple[int, int, int, int]]:
        return list(self.password_regions)


class SpyProvider(LLMProvider):
    def __init__(self, name: str, script: list[AgentTurn] | None = None) -> None:
        super().__init__(model=f"{name}-model", api_key="k")
        self.provider_name = name
        self.calls: list[bytes] = []
        self._script = list(script or [])

    async def next_action(self, *, system_prompt, task, latest_screenshot, history) -> AgentTurn:
        self.calls.append(latest_screenshot)
        if self._script:
            return self._script.pop(0)
        return AgentTurn(ToolCall("done", {"success": True, "summary": f"Handled by {self.provider_name}."}), TokenUsage(5, 5))


# 11. Telugu & Hindi fast-path commands (script + romanised)
def test_telugu_and_hindi_fast_path_commands():
    # Telugu script & romanised
    steps = match_fast_path("నోట్‌ప్యాడ్ తెరువు")
    assert steps is not None and steps[0].action == "launch_app" and steps[0].args["app_name"] == "notepad"

    steps = match_fast_path("youtube teruvu")
    assert steps is not None and steps[0].action == "open_url" and "youtube.com" in steps[0].args["url"]

    steps = match_fast_path("chrome minimize chey")
    assert steps is not None and steps[0].action == "minimize_window" and steps[0].args["title_query"] == "chrome"

    # Hindi script & romanised
    steps = match_fast_path("यूट्यूब खोलो")
    assert steps is not None and steps[0].action == "open_url" and "youtube.com" in steps[0].args["url"]

    steps = match_fast_path("calculator kholo")
    assert steps is not None and steps[0].action == "launch_app" and steps[0].args["app_name"] == "calculator"

    steps = match_fast_path("क्रोम मिनिमाइज करो")
    assert steps is not None and steps[0].action == "minimize_window" and steps[0].args["title_query"] == "chrome"

    # Sensitive Telugu/Hindi commands must NEVER fast-path
    assert match_fast_path("ఫైల్ తొలగించు") is None
    assert match_fast_path("sandesh bhejo") is None
    assert match_fast_path("payment karo") is None


# 14. Privacy mode: mask password fields + local-only app routing
def test_mask_image_regions_and_android_password_xml():
    raw_png = _make_png(200, 100, color=(255, 255, 255))
    # Physical region (20, 20, 180, 80) on a 400x200 raw screen -> scaled (10, 10, 90, 40)
    masked = mask_image_regions(raw_png, [(20, 20, 180, 80)], raw_width=400, raw_height=200)
    img = Image.open(io.BytesIO(masked))
    # Inside masked box must no longer be pure white
    assert img.getpixel((50, 25)) != (255, 255, 255)
    # Outside masked box remains white
    assert img.getpixel((190, 90)) == (255, 255, 255)

    xml = (
        '<hierarchy rotation="0">'
        '<node bounds="[10,20][300,90]" password="true" class="android.widget.EditText" />'
        '<node bounds="[10,100][300,160]" password="false" class="android.widget.EditText" />'
        "</hierarchy>"
    )
    assert detect_password_regions_android_xml(xml) == [(10, 20, 300, 90)]
    assert is_local_only_app("My Private Notes - Notepad", ["notepad"]) is True
    assert is_local_only_app("Chrome - YouTube", ["notepad"]) is False


@pytest.mark.asyncio
async def test_loop_masks_passwords_and_routes_local_only_app(tmp_path: Path):
    ex = FakePhase3Executor()
    ex.active_window = "Secret - Notepad"
    ex.password_regions = [(20, 20, 180, 80)]

    cloud = SpyProvider("openrouter")
    local = SpyProvider("local_hf")

    loop = AgentLoop(
        executor=ex,
        provider=cloud,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        privacy_mask_passwords=True,
        local_only_apps=["notepad"],
        local_provider_factory=lambda: local,
    )
    state = TaskState("p1", "read screen", "windows", "openrouter", "m", 5, 60)
    await loop.run(state)

    assert state.status == "completed"
    # Cloud provider must NEVER have been called for a local-only window!
    assert len(cloud.calls) == 0
    assert len(local.calls) == 1
    # And the screenshot sent to the local model had the password region masked
    sent_img = Image.open(io.BytesIO(local.calls[0]))
    assert sent_img.getpixel((50, 25)) != (255, 255, 255)


@pytest.mark.asyncio
async def test_loop_blocks_cloud_when_local_only_and_no_local_model(tmp_path: Path):
    ex = FakePhase3Executor()
    ex.active_window = "Vault App"
    cloud = SpyProvider("openrouter")

    loop = AgentLoop(
        executor=ex,
        provider=cloud,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        local_only_apps=["vault"],
        local_provider_factory=None,
    )
    state = TaskState("p2", "read screen", "windows", "openrouter", "m", 5, 60)
    await loop.run(state)
    assert state.status == "failed"
    assert "local-only" in state.error.lower()
    assert len(cloud.calls) == 0


# 15. Android launch_app, Unicode typing, wireless pair/connect
def test_android_launch_app_unicode_and_wireless_pair():
    assert resolve_android_package("Chrome") == "com.android.chrome"
    assert resolve_android_package("com.example.myapp") == "com.example.myapp"
    with pytest.raises(AdbError, match="Unknown Android app"):
        resolve_android_package("not_a_real_app")

    calls: list[list[str]] = []

    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        if cmd == ["adb", "devices"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="List of devices attached\nemulator-5554\tdevice\n", stderr="")
        if "ADB_INPUT_B64" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="Broadcasting: Intent\nBroadcast completed: result=-1\n", stderr="")
        if cmd[1] == "pair":
            return subprocess.CompletedProcess(cmd, 0, stdout="Successfully paired to 192.168.1.42:37123\n", stderr="")
        if cmd[1] == "connect":
            return subprocess.CompletedProcess(cmd, 0, stdout="connected to 192.168.1.42:5555\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    ex = AndroidAdbExecutor(runner=fake_runner, which_fn=lambda _: "adb")
    msg = ex.launch_app("settings")
    assert "com.android.settings" in msg
    assert ["adb", "-s", "emulator-5554", "shell", "monkey", "-p", "com.android.settings", "-c", "android.intent.category.LAUNCHER", "1"] in calls

    ex.type_text("నమస్కారం")
    assert any("ADB_INPUT_B64" in c for c in calls)

    pair_out = ex.pair_wireless("192.168.1.42:37123", "123456")
    assert "paired" in pair_out.lower()
    conn_out = ex.connect_wireless("192.168.1.42:5555")
    assert "connected" in conn_out.lower()

    with pytest.raises(AdbError, match="Invalid host:port"):
        ex.pair_wireless("badhost", "123456")


# 13. Routines: replay without LLM, verify target control, fallback, safety confirmations
@pytest.mark.asyncio
async def test_routine_replay_zero_llm_and_fallback_and_safety(tmp_path: Path):
    ex = FakePhase3Executor()
    ex.active_window = "Gmail - Chrome"
    ex.elements = [
        IndexedElement(id=1, name="Search", control_type="Edit", center_x=100, center_y=20),
    ]
    cloud = SpyProvider("openrouter")
    routine = Routine(
        name="search_gmail",
        task_text="click search",
        executor="windows",
        steps=[
            RoutineStep(
                action="click_element",
                args={"id": 1, "reason": "click search box"},
                reason="click search box",
                target_control_name="Search",
                target_control_type="Edit",
            )
        ],
    )
    loop = AgentLoop(
        executor=ex,
        provider=cloud,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
    )
    state = TaskState("r1", "click search", "windows", "openrouter", "m", 5, 60)
    await loop.run_routine(state, routine)
    assert state.status == "completed"
    assert len(cloud.calls) == 0  # Zero LLM calls!
    assert ex.actions == [("click", 100, 20, "left", False)]

    # Now remove target control -> must fall back to LLM!
    ex.elements = []
    state2 = TaskState("r2", "click search", "windows", "openrouter", "m", 5, 60)
    loop2 = AgentLoop(
        executor=ex,
        provider=cloud,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
    )
    await loop2.run_routine(state2, routine)
    assert len(cloud.calls) == 1

    # Safety confirmations MUST still apply on routine replay!
    ex.elements = [IndexedElement(id=1, name="Send", control_type="Button", center_x=80, center_y=80)]
    send_routine = Routine(
        name="send_mail",
        task_text="send",
        executor="windows",
        steps=[
            RoutineStep(
                action="click_element",
                args={"id": 1, "reason": "blue button"},
                reason="blue button",
                target_control_name="Send",
            )
        ],
    )
    confirms: list[dict] = []
    loop3: AgentLoop

    async def on_ev(ev: dict) -> None:
        if ev["type"] == "confirmation_request":
            confirms.append(ev)
            asyncio.get_running_loop().call_soon(loop3.resolve_confirmation, ev["confirmation_id"], False)

    loop3 = AgentLoop(
        executor=ex,
        provider=cloud,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
        event_callback=on_ev,
    )
    state3 = TaskState("r3", "send", "windows", "openrouter", "m", 5, 60)
    await loop3.run_routine(state3, send_routine)
    assert len(confirms) == 1
    assert state3.status == "stopped"
    assert state3.steps[0].status == "denied"


# 16. Honest Undo classification & REST endpoints for routines/history/undo
def test_honest_undo_classification():
    u_type = classify_undo("type_text", {"text": "hello"}, executor_name="windows")
    assert u_type["undoable"] is True
    assert u_type["undo_action"] == "press_key"
    assert u_type["undo_args"]["key_or_combo"] == "ctrl+z"

    u_min = classify_undo("minimize_window", {"title_query": "Chrome"}, executor_name="windows")
    assert u_min["undoable"] is True
    assert u_min["undo_action"] == "focus_window"

    assert classify_undo("click", {"x": 10, "y": 20})["undoable"] is False
    assert "not undoable" in classify_undo("click", {"x": 10, "y": 20})["label"].lower()
    assert classify_undo("type_text", {"text": "hi"}, executor_name="android")["undoable"] is False


def test_routines_history_and_undo_endpoints(tmp_path: Path):
    ex = FakePhase3Executor()
    settings = Settings(
        _env_file=None,
        VOICEDESK_AUDIT_LOG_PATH=str(tmp_path / "audit.jsonl"),
        VOICEDESK_AUTH_TOKEN_FILE=str(tmp_path / ".auth_token"),
        VOICEDESK_AUTH_TOKEN="test-token-p3",
        VOICEDESK_OPENROUTER_MODEL="test/model",
        OPENROUTER_API_KEY="sk-test",
    )
    app = create_app(
        settings=settings,
        executor_factory=lambda *_: ex,
        provider_factory=lambda name, model, cfg: SpyProvider(name),
        enable_killswitch=False,
    )
    headers = {"X-VoiceDesk-Token": "test-token-p3"}
    with TestClient(app) as client:
        # Update Phase 3 settings
        r = client.patch(
            "/settings",
            json={
                "voice_language": "te-IN",
                "wake_word_enabled": True,
                "wake_word": "hey desk",
                "push_to_talk": True,
                "privacy_mask_passwords": True,
                "local_only_apps": "keepass,notes",
            },
            headers=headers,
        )
        assert r.status_code == 200
        assert r.json()["voice_language"] == "te-IN"
        assert r.json()["local_only_app_list"] == ["keepass", "notes"]

        # Seed a completed task with one undoable step (type_text) and one non-undoable step (click)
        st = TaskState("t100", "open note", "windows", "openrouter", "m", 5, 60, status="completed")
        from app.agent.loop import StepRecord

        st.steps.append(
            StepRecord(
                step=1,
                timestamp="2026-01-01T00:00:00Z",
                action="type_text",
                args={"text": "hello"},
                status="ok",
                undo=classify_undo("type_text", {"text": "hello"}, executor_name="windows"),
            )
        )
        st.steps.append(
            StepRecord(
                step=2,
                timestamp="2026-01-01T00:00:01Z",
                action="click",
                args={"x": 10, "y": 20},
                status="ok",
                undo=classify_undo("click", {"x": 10, "y": 20}, executor_name="windows"),
            )
        )
        app.state.tasks["t100"] = st

        # Undo truly reversible step succeeds
        u1 = client.post("/tasks/t100/steps/1/undo", headers=headers)
        assert u1.status_code == 200 and u1.json()["undone"] is True
        assert ("press_key", "ctrl+z") in ex.actions

        # Undo non-reversible click honestly returns 400
        u2 = client.post("/tasks/t100/steps/2/undo", headers=headers)
        assert u2.status_code == 400
        assert "not undoable" in u2.json()["detail"].lower()

        # Save routine, list, and delete
        sr = client.post("/routines", json={"name": "my_macro", "task_id": "t100"}, headers=headers)
        assert sr.status_code == 201
        lr = client.get("/routines", headers=headers)
        assert any(item["name"] == "my_macro" for item in lr.json())
        dr = client.delete("/routines/my_macro", headers=headers)
        assert dr.status_code == 200 and dr.json()["deleted"] is True
