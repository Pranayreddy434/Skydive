"""Tests for Phase 1 Speed & Safety (steps 1-7)."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.agent.llm.base import AgentTurn, LLMProvider, TokenUsage, ToolCall
from app.agent.loop import AgentLoop, TaskState
from app.executors.base import ControlInfo, Executor, IndexedElement, ScreenshotResult, WindowSnapshot
from app.executors.windows_executor import capture_windows_snapshot_uia
from app.safety import AuditLogger, SafetyPolicy, detect_password_regions_uia_result


def _make_png(w: int = 200, h: int = 100) -> bytes:
    img = Image.new("RGB", (w, h), color=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeP1Executor(Executor):
    name = "windows"

    def __init__(self, snapshot: WindowSnapshot | None = None) -> None:
        self.actions: list[tuple] = []
        self.active_window = "Notepad"
        self.snapshot = snapshot or WindowSnapshot(active_window="Notepad", password_scan_ok=True)
        self.snapshot_calls = 0
        self.screenshot_calls = 0
        self.inspect_calls: list[tuple[int | None, int | None]] = []
        self.fresh_control: ControlInfo | None = None

    def screenshot(self) -> ScreenshotResult:
        self.screenshot_calls += 1
        return ScreenshotResult(_make_png(), 200, 100, 400, 200)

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
        self.snapshot_calls += 1
        return self.snapshot

    def inspect_control(self, x: int | None = None, y: int | None = None) -> ControlInfo | None:
        self.inspect_calls.append((x, y))
        return self.fresh_control


class RecordingProvider(LLMProvider):
    def __init__(self, script: list[AgentTurn], name: str = "openrouter") -> None:
        super().__init__(model=f"{name}-m", api_key="k")
        self.provider_name = name
        self._script = list(script)
        self.seen_screenshots: list[bool] = []

    async def next_action(self, *, system_prompt, task, latest_screenshot, history) -> AgentTurn:
        self.seen_screenshots.append(latest_screenshot is not None)
        if self._script:
            return self._script.pop(0)
        return AgentTurn(ToolCall("done", {"success": True, "summary": "Done."}), TokenUsage(10, 5))


# Step 2: In-process uiautomation snapshot + fail-closed password scan
def test_in_process_uia_snapshot_single_pass_and_failure():
    pw_rect = SimpleNamespace(left=10, top=20, right=210, bottom=50)
    btn_rect = SimpleNamespace(left=20, top=70, right=120, bottom=100)
    pw_ctrl = SimpleNamespace(Name="Password", ControlTypeName="EditControl", IsPassword=True, IsEnabled=True, BoundingRectangle=pw_rect, GetChildren=lambda: [])
    btn_ctrl = SimpleNamespace(Name="Sign In", ControlTypeName="ButtonControl", IsPassword=False, IsEnabled=True, BoundingRectangle=btn_rect, GetChildren=lambda: [])
    root = SimpleNamespace(Name="Login", ControlTypeName="WindowControl", IsPassword=False, IsEnabled=True, BoundingRectangle=None, GetChildren=lambda: [pw_ctrl, btn_ctrl])

    fake_auto = SimpleNamespace(
        GetForegroundControl=lambda: root,
        GetFocusedControl=lambda: pw_ctrl,
    )
    snap = capture_windows_snapshot_uia(max_elements=10, uia_module=fake_auto)
    assert snap["password_scan_ok"] is True
    assert snap["password_regions"] == [(10, 20, 210, 50)]
    assert len(snap["elements"]) == 2
    assert snap["focused_control"].is_password is True
    assert snap["duration_ms"] >= 0.0

    pw_regs, ok = detect_password_regions_uia_result(uia_module=fake_auto)
    assert ok is True and pw_regs == [(10, 20, 210, 50)]

    # Broken UIA module must return password_scan_ok=False (fail-closed!)
    def boom():
        raise RuntimeError("COM failure")

    broken_auto = SimpleNamespace(GetForegroundControl=boom, GetFocusedControl=boom)
    bad_snap = capture_windows_snapshot_uia(uia_module=broken_auto)
    assert bad_snap["password_scan_ok"] is False
    _, bad_ok = detect_password_regions_uia_result(uia_module=broken_auto)
    assert bad_ok is False


# Step 1, 3 & 4: Per-stage timings, snapshot reuse, and screenshot-on-demand
@pytest.mark.asyncio
async def test_loop_stage_timings_snapshot_reuse_and_screenshot_on_demand(tmp_path: Path):
    rich_snap = WindowSnapshot(
        elements=[
            IndexedElement(id=1, name="File", control_type="MenuItem", center_x=20, center_y=10),
            IndexedElement(id=2, name="Edit", control_type="MenuItem", center_x=60, center_y=10),
            IndexedElement(id=3, name="Save", control_type="Button", center_x=100, center_y=10),
        ],
        focused_control=ControlInfo(name="Editor", control_type="Edit", source="uia"),
        password_regions=[],
        password_scan_ok=True,
        active_window="Notepad",
    )
    ex = FakeP1Executor(snapshot=rich_snap)
    prov = RecordingProvider(
        [
            # Turn 1: rich controls list -> NO screenshot sent!
            AgentTurn(ToolCall("type_text", {"text": "hello", "reason": "write note"}), TokenUsage(40, 10)),
            # Turn 2: model explicitly requests screenshot
            AgentTurn(ToolCall("request_screenshot", {"reason": "verify layout"}), TokenUsage(20, 5)),
            # Turn 3: screenshot MUST now be sent
            AgentTurn(ToolCall("done", {"success": True, "summary": "All set."}), TokenUsage(60, 10)),
        ]
    )
    audit_path = tmp_path / "audit.jsonl"
    loop = AgentLoop(
        executor=ex,
        provider=prov,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(audit_path),
        screenshot_on_demand=True,
    )
    state = TaskState("s1", "type hello", "windows", "openrouter", "m", 6, 60)
    await loop.run(state)

    assert state.status == "completed"
    # Screenshot omitted on turn 1 & 2, attached on turn 3 after request_screenshot!
    assert prov.seen_screenshots == [False, False, True]
    assert ex.screenshot_calls == 1
    assert ex.snapshot_calls == 3
    # Focused control reused from snapshot -> NO extra inspect_control call for type_text!
    assert ex.inspect_calls == []
    # Stage timings present in StepRecord, to_dict(), and JSONL audit log
    timings = state.steps[0].stage_timings_ms
    for key in ("screenshot", "control_list", "masking", "inspection", "model_call", "action"):
        assert key in timings
    audit_entry = json.loads(audit_path.read_text(encoding="utf-8").splitlines()[0])
    assert "stage_timings_ms" in audit_entry["extra"]


# Step 5: Fail-closed password detection (route to local or stop; NEVER cloud unmasked)
@pytest.mark.asyncio
async def test_loop_fail_closed_when_password_scan_fails(tmp_path: Path):
    bad_snap = WindowSnapshot(elements=[], password_regions=[], password_scan_ok=False, active_window="Chrome")
    ex = FakeP1Executor(snapshot=bad_snap)
    cloud = RecordingProvider([], name="openrouter")
    local = RecordingProvider([], name="local_hf")

    # Case A: local_hf configured -> routes safely to local_hf, cloud NEVER called
    loop_local = AgentLoop(
        executor=ex,
        provider=cloud,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "a1.jsonl"),
        privacy_mask_passwords=True,
        local_provider_factory=lambda: local,
    )
    st1 = TaskState("f1", "check screen", "windows", "openrouter", "m", 5, 60)
    await loop_local.run(st1)
    assert st1.status == "completed"
    assert len(cloud.seen_screenshots) == 0
    assert len(local.seen_screenshots) == 1

    # Case B: no local model -> refuses to call cloud and fails safely
    loop_stop = AgentLoop(
        executor=ex,
        provider=cloud,
        policy=SafetyPolicy([]),
        audit_logger=AuditLogger(tmp_path / "a2.jsonl"),
        privacy_mask_passwords=True,
        local_provider_factory=None,
    )
    st2 = TaskState("f2", "check screen", "windows", "openrouter", "m", 5, 60)
    await loop_stop.run(st2)
    assert st2.status == "failed"
    assert "fail-closed" in st2.error.lower()
    assert len(cloud.seen_screenshots) == 0


# Step 6 & 7: Payment/banking confirmations + never type passwords/OTPs/UPI PINs
def test_phase1_payment_banking_and_secret_handoff_rules():
    policy = SafetyPolicy([])

    # "Proceed" in PhonePe -> MUST confirm
    d1 = policy.evaluate(
        "click",
        {"x": 100, "y": 200},
        active_window="PhonePe",
        reason="click button",
        target_control=ControlInfo(name="Proceed", control_type="Button"),
    )
    assert d1.requires_confirmation and d1.category == "payment_purchase"

    # "Transfer" on a UPI page -> MUST confirm
    d2 = policy.evaluate(
        "click",
        {"x": 100, "y": 200},
        active_window="UPI Payments",
        reason="continue",
        target_control=ControlInfo(name="Transfer", control_type="Button"),
    )
    assert d2.requires_confirmation and d2.category == "payment_purchase"

    # Enter on Amazon with unreadable control -> MUST confirm
    d3 = policy.evaluate(
        "press_key",
        {"key_or_combo": "enter"},
        active_window="Amazon Checkout - Chrome",
        reason="confirm",
        target_control=None,
    )
    assert d3.requires_confirmation and d3.category == "payment_purchase"

    # Space on Paytm -> MUST confirm
    d4 = policy.evaluate(
        "press_key",
        {"key_or_combo": "space"},
        active_window="Paytm",
        reason="activate",
        target_control=ControlInfo(name="Continue", control_type="Button"),
    )
    assert d4.requires_confirmation and d4.category == "payment_purchase"

    # Never type passwords, OTPs, or UPI PINs -> hard hand-off block
    for ctrl, reason in [
        (ControlInfo(name="Login", control_type="Edit", is_password=True), "enter text"),
        (ControlInfo(name="Enter OTP", control_type="Edit"), "fill code"),
        (ControlInfo(name="UPI PIN", control_type="Edit"), "submit"),
        (ControlInfo(name="Field", control_type="Edit"), "type my password"),
    ]:
        d_sec = policy.evaluate(
            "type_text",
            {"text": "123456"},
            active_window="Chrome",
            reason=reason,
            target_control=ctrl,
        )
        assert d_sec.blocked is True
        assert d_sec.category == "secret_handoff"
        assert "never types passwords" in d_sec.reason.lower()
