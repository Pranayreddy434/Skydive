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


# 2. Direct password scan passes on 2000+ controls, fails closed on timeout or unreadable control
def test_password_scan_2000_controls_passes_and_fails_closed_on_error_or_timeout():
    # Page with 2,200 controls + 1 password field at the end -> MUST succeed and find it!
    pw_rect = SimpleNamespace(left=30, top=40, right=230, bottom=70)
    pw_ctrl = SimpleNamespace(
        IsPassword=True,
        BoundingRectangle=pw_rect,
        ControlTypeName="EditControl",
        Name="Password",
        IsEnabled=True,
        GetChildren=lambda: [],
    )
    children = [
        SimpleNamespace(
            IsPassword=False,
            BoundingRectangle=None,
            ControlTypeName="TextControl",
            Name=f"label-{i}",
            IsEnabled=True,
            GetChildren=lambda: [],
        )
        for i in range(2200)
    ] + [pw_ctrl]
    big_root = SimpleNamespace(
        IsPassword=False,
        BoundingRectangle=None,
        ControlTypeName="WindowControl",
        Name="BigPage",
        IsEnabled=True,
        GetChildren=lambda: children,
    )
    auto_big = SimpleNamespace(GetForegroundControl=lambda: big_root, GetFocusedControl=lambda: None)

    regs, ok_big = detect_password_regions_uia_result(uia_module=auto_big, timeout_seconds=5.0)
    assert ok_big is True
    assert regs == [(30, 40, 230, 70)]

    snap_big = capture_windows_snapshot_uia(uia_module=auto_big, timeout_seconds=5.0)
    assert snap_big["password_scan_ok"] is True
    assert snap_big["password_regions"] == [(30, 40, 230, 70)]

    # Direct FindAllPasswordControls path (native property condition simulation)
    direct_root = SimpleNamespace(
        IsPassword=False,
        BoundingRectangle=None,
        ControlTypeName="WindowControl",
        Name="DirectBigPage",
        IsEnabled=True,
        FindAllPasswordControls=lambda: [pw_ctrl],
        GetChildren=lambda: children,
    )
    auto_direct = SimpleNamespace(GetForegroundControl=lambda: direct_root, GetFocusedControl=lambda: None)
    d_regs, d_ok = detect_password_regions_uia_result(uia_module=auto_direct, timeout_seconds=2.0)
    assert d_ok is True and d_regs == [(30, 40, 230, 70)]

    # Timeout reached -> MUST fail closed!
    _, ok_timeout = detect_password_regions_uia_result(uia_module=auto_big, timeout_seconds=0.0)
    assert ok_timeout is False

    # Unreadable child control raising on IsPassword -> MUST fail closed!
    class BadControl:
        @property
        def IsPassword(self):
            raise RuntimeError("UIA access denied")

    bad_root = SimpleNamespace(
        IsPassword=False,
        BoundingRectangle=None,
        ControlTypeName="WindowControl",
        Name="root",
        IsEnabled=True,
        GetChildren=lambda: [BadControl()],
    )
    auto_err = SimpleNamespace(GetForegroundControl=lambda: bad_root, GetFocusedControl=lambda: None)

    _, ok_err = detect_password_regions_uia_result(uia_module=auto_err)
    assert ok_err is False
    snap_err = capture_windows_snapshot_uia(uia_module=auto_err)
    assert snap_err["password_scan_ok"] is False


# 2b. Packaged paths resolve under %LOCALAPPDATA%\VoiceDesk
def test_packaged_paths_use_localappdata(tmp_path: Path, monkeypatch):
    from app.config import Settings, get_app_data_dir

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    data_dir = get_app_data_dir()
    assert data_dir == tmp_path / "VoiceDesk"

    s = Settings(_env_file=None)
    assert s.resolved_env_file == data_dir / ".env"
    assert s.resolved_audit_log_path == data_dir / "logs" / "actions.jsonl"
    assert s.resolved_token_file == data_dir / "logs" / ".auth_token"
    assert s.resolved_routines_path == data_dir / "logs" / "routines.json"
    assert s.resolved_history_path == data_dir / "logs" / "task_history.jsonl"
    assert s.resolved_secret_file == data_dir / "openrouter_key.dpapi"


# 3. First-run setup endpoint stores key securely (DPAPI) and NEVER returns it to browser
def test_first_run_setup_stores_key_securely_without_echoing(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app
    from app.safety.secrets import load_secret

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    secret_val = "dummy-test-key-for-dpapi"
    s = Settings(
        _env_file=None,
        VOICEDESK_AUTH_TOKEN="setup-tok",
        OPENROUTER_API_KEY="",
    )
    app = create_app(settings=s, enable_killswitch=False)
    headers = {"X-VoiceDesk-Token": "setup-tok"}
    with TestClient(app) as client:
        resp = client.post(
            "/setup",
            json={"openrouter_api_key": secret_val, "openrouter_model": "openai/gpt-4o-mini"},
            headers=headers,
        )
        assert resp.status_code == 200
        body_text = resp.text
        # Key must NEVER be returned to the browser!
        assert secret_val not in body_text
        data = resp.json()
        assert data["has_openrouter_key"] is True
        assert data["openrouter_model"] == "openai/gpt-4o-mini"

        # Encrypted secret file exists and decrypts back on backend
        assert s.resolved_secret_file.is_file()
        assert load_secret(s.resolved_secret_file) == secret_val
        # Model persisted to %LOCALAPPDATA%\VoiceDesk\.env without the raw API key
        env_text = s.resolved_env_file.read_text(encoding="utf-8")
        assert "VOICEDESK_OPENROUTER_MODEL=openai/gpt-4o-mini" in env_text
        assert secret_val not in env_text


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


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows and real uiautomation library")
def test_real_windows_uia_direct_password_scan_logs_path_and_timing(caplog):
    import logging
    from uiautomation.uiautomation import _AutomationClient

    assert _AutomationClient is not None
    with caplog.at_level(logging.INFO, logger="app.safety.privacy"):
        regs, ok = detect_password_regions_uia_result(timeout_seconds=3.0)

    assert isinstance(regs, list)
    assert isinstance(ok, bool)
    messages = [r.getMessage() for r in caplog.records if "Password scan path=" in r.getMessage()]
    assert len(messages) >= 1, f"Expected search path log, got: {[r.getMessage() for r in caplog.records]}"
    log_line = messages[-1]
    assert "elapsed=" in log_line
    assert any(p in log_line for p in ("path=com_findall", "path=empty_foreground"))
    assert "path=dfs_fallback" not in log_line
