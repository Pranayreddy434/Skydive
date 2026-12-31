"""Unit tests for AndroidAdbExecutor with mocked ADB subprocess calls."""

from __future__ import annotations

import io
import subprocess

import pytest
from PIL import Image

from app.executors.android_adb_executor import (
    AdbError,
    AndroidAdbExecutor,
    escape_adb_text,
    parse_adb_devices,
    parse_wm_size,
)


def _make_png(width: int, height: int) -> bytes:
    img = Image.new("RGB", (width, height), color=(10, 120, 240))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_escape_adb_text():
    assert escape_adb_text("hello world") == "hello%sworld"
    assert escape_adb_text("a&b;c(d)") == r"a\&b\;c\(d\)"
    assert escape_adb_text("100%") == r"100\%"


def test_parse_wm_size_prefers_override():
    sample = "Physical size: 1080x2400\nOverride size: 720x1600\n"
    assert parse_wm_size(sample) == (720, 1600)
    assert parse_wm_size("Physical size: 1080x2400\n") == (1080, 2400)
    with pytest.raises(AdbError):
        parse_wm_size("unexpected output")


def test_parse_adb_devices():
    out = (
        "List of devices attached\n"
        "emulator-5554\tdevice\n"
        "R58N123456\tunauthorized\n"
    )
    assert parse_adb_devices(out) == [
        ("emulator-5554", "device"),
        ("R58N123456", "unauthorized"),
    ]


def test_missing_adb_raises_clear_error():
    ex = AndroidAdbExecutor(which_fn=lambda _: None)
    with pytest.raises(AdbError, match="ADB was not found"):
        ex.get_screen_size()


def test_no_device_raises_clear_error():
    def fake_runner(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="List of devices attached\n\n", stderr="")

    ex = AndroidAdbExecutor(runner=fake_runner, which_fn=lambda _: "adb")
    with pytest.raises(AdbError, match="No Android device detected"):
        ex.get_screen_size()


def test_unauthorized_device_raises_clear_error():
    def fake_runner(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 0, stdout="List of devices attached\nabc123\tunauthorized\n", stderr=""
        )

    ex = AndroidAdbExecutor(runner=fake_runner, which_fn=lambda _: "adb")
    with pytest.raises(AdbError, match="authorized/ready"):
        ex.get_screen_size()


def test_android_actions_and_scaling():
    calls: list[list[str]] = []
    png_bytes = _make_png(2160, 1080)

    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        if cmd == ["adb", "devices"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="List of devices attached\nemulator-5554\tdevice\n", stderr=""
            )
        if cmd[-3:] == ["shell", "wm", "size"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="Physical size: 2160x1080\n", stderr=""
            )
        if cmd[-3:] == ["exec-out", "screencap", "-p"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=png_bytes, stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    slept: list[float] = []
    ex = AndroidAdbExecutor(
        max_width=1080,
        runner=fake_runner,
        which_fn=lambda _: "adb",
        sleep_fn=slept.append,
    )

    shot = ex.screenshot()
    assert (shot.width, shot.height) == (1080, 540)
    assert (shot.raw_width, shot.raw_height) == (2160, 1080)

    # Tap scaled coord (540, 270) -> real (1080, 540)
    ex.click(540, 270, double=True)
    assert ["adb", "-s", "emulator-5554", "shell", "input", "tap", "1080", "540"] in calls
    assert len(slept) == 1

    ex.drag(100, 100, 200, 200)
    assert [
        "adb", "-s", "emulator-5554", "shell", "input", "swipe", "200", "200", "400", "400", "350"
    ] in calls

    ex.type_text("hello world")
    assert [
        "adb", "-s", "emulator-5554", "shell", "input", "text", "hello%sworld"
    ] in calls

    ex.press_key("home")
    assert [
        "adb", "-s", "emulator-5554", "shell", "input", "keyevent", "KEYCODE_HOME"
    ] in calls

    ex.press_key("back")
    assert [
        "adb", "-s", "emulator-5554", "shell", "input", "keyevent", "KEYCODE_BACK"
    ] in calls

    ex.press_key("recents")
    assert [
        "adb", "-s", "emulator-5554", "shell", "input", "keyevent", "KEYCODE_APP_SWITCH"
    ] in calls

    ex.scroll(500, 300, dy=-2)
    assert any(c[-1] == "250" and c[-6] == "swipe" for c in calls)

    with pytest.raises(ValueError, match="Unsupported Android key"):
        ex.press_key("ctrl+shift+z")

