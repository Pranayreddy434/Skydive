"""Regression tests for the 4 requested fixes (entry point/PyInstaller/ISS,
fail-closed password scan limit/errors, MCP screenshot masking, Space confirmation).
"""

from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

from app import main as app_main
from app.executors.base import ControlInfo, Executor, ScreenshotResult, WindowSnapshot
from app.executors.windows_executor import capture_windows_snapshot_uia
from app.mcp_server.server import create_mcp_server
from app.safety import AuditLogger, SafetyPolicy, detect_password_regions_uia_result


def _white_png(w: int = 200, h: int = 100) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


class _FakeMcpExecutor(Executor):
    name = "windows"

    def __init__(self, snapshot: WindowSnapshot) -> None:
        self._snapshot = snapshot

    def screenshot(self) -> ScreenshotResult:
        return ScreenshotResult(_white_png(200, 100), 200, 100, 400, 200)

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

    def capture_ui_snapshot(self, max_elements: int = 40) -> WindowSnapshot:
        return self._snapshot


# 1. main.py entry point, PyInstaller frontend path, and Inno Setup script
def test_resolve_frontend_dist_dir_under_pyinstaller(tmp_path: Path):
    frozen_dist = tmp_path / "frontend" / "dist" / "frontend" / "browser"
    frozen_dist.mkdir(parents=True)
    (frozen_dist / "index.html").write_text("<html>VoiceDesk</html>", encoding="utf-8")

    with patch.object(sys, "frozen", True, create=True), patch.object(sys, "_MEIPASS", str(tmp_path), create=True):
        assert app_main.resolve_frontend_dist_dir() == frozen_dist


def test_main_entrypoint_starts_uvicorn_and_installer_iss_exists(monkeypatch):
    monkeypatch.setenv("VOICEDESK_NO_BROWSER", "1")
    with patch("uvicorn.run") as mock_run:
        app_main.main()
        assert mock_run.called

    iss_path = Path(__file__).resolve().parents[2] / "scripts" / "voicedesk_installer.iss"
    assert iss_path.is_file()
    content = iss_path.read_text(encoding="utf-8")
    assert "VoiceDesk.exe" in content


# 2. Password scan fails closed on node limit OR unreadable control
def test_password_scan_fails_closed_on_limit_and_unreadable_control():
    # Node limit hit: 3 nodes with max_nodes=2
    c3 = SimpleNamespace(IsPassword=False, BoundingRectangle=None, ControlTypeName="TextControl", Name="c3", IsEnabled=True, GetChildren=lambda: [])
    c2 = SimpleNamespace(IsPassword=False, BoundingRectangle=None, ControlTypeName="TextControl", Name="c2", IsEnabled=True, GetChildren=lambda: [c3])
    c1 = SimpleNamespace(IsPassword=False, BoundingRectangle=None, ControlTypeName="WindowControl", Name="c1", IsEnabled=True, GetChildren=lambda: [c2])
    auto_limit = SimpleNamespace(GetForegroundControl=lambda: c1, GetFocusedControl=lambda: None)

    _, ok_limit = detect_password_regions_uia_result(uia_module=auto_limit, max_nodes=2)
    assert ok_limit is False
    snap_limit = capture_windows_snapshot_uia(uia_module=auto_limit, max_nodes=2)
    assert snap_limit["password_scan_ok"] is False

    # Unreadable child control raising on IsPassword
    class BadControl:
        @property
        def IsPassword(self):
            raise RuntimeError("UIA access denied")

    bad_root = SimpleNamespace(IsPassword=False, BoundingRectangle=None, ControlTypeName="WindowControl", Name="root", IsEnabled=True, GetChildren=lambda: [BadControl()])
    auto_err = SimpleNamespace(GetForegroundControl=lambda: bad_root, GetFocusedControl=lambda: None)

    _, ok_err = detect_password_regions_uia_result(uia_module=auto_err)
    assert ok_err is False
    snap_err = capture_windows_snapshot_uia(uia_module=auto_err)
    assert snap_err["password_scan_ok"] is False


# 3. MCP take_screenshot applies password masking and fails closed
def test_mcp_take_screenshot_masks_passwords_and_fails_closed(tmp_path: Path):
    # Masks password region
    ex_mask = _FakeMcpExecutor(
        WindowSnapshot(password_regions=[(20, 20, 180, 80)], password_scan_ok=True, active_window="Chrome")
    )
    mcp = create_mcp_server(ex_mask, policy=SafetyPolicy([]), audit_logger=AuditLogger(tmp_path / "a1.jsonl"))
    tool_fn = mcp._tool_manager._tools["take_screenshot"].fn
    img_res = tool_fn()
    pil_img = Image.open(io.BytesIO(img_res.data))
    assert pil_img.getpixel((50, 25)) != (255, 255, 255)
    assert pil_img.getpixel((190, 90)) == (255, 255, 255)

    # Fails closed when password scan failed
    ex_fail = _FakeMcpExecutor(
        WindowSnapshot(password_regions=[], password_scan_ok=False, active_window="Chrome")
    )
    mcp_fail = create_mcp_server(ex_fail, policy=SafetyPolicy([]), audit_logger=AuditLogger(tmp_path / "a2.jsonl"))
    tool_fail_fn = mcp_fail._tool_manager._tools["take_screenshot"].fn
    with pytest.raises(RuntimeError, match="fail-closed"):
        tool_fail_fn()


# 4. Messaging, payment, and banking windows confirm Space like Enter
@pytest.mark.parametrize(
    "window_title,expected_category",
    [
        ("WhatsApp", "send_message"),
        ("Gmail - Chrome", "send_message"),
        ("PhonePe", "payment_purchase"),
        ("UPI Transfer", "payment_purchase"),
        ("HDFC Bank NetBanking", "payment_purchase"),
    ],
)
@pytest.mark.parametrize("key", ["space", " ", "enter"])
def test_space_and_enter_require_confirmation_in_risky_windows(
    window_title: str, expected_category: str, key: str
):
    policy = SafetyPolicy([])
    decision = policy.evaluate(
        "press_key",
        {"key_or_combo": key},
        active_window=window_title,
        reason="press key",
        target_control=ControlInfo(name="OK", control_type="Button"),
    )
    assert decision.requires_confirmation is True
    assert decision.category == expected_category
