"""Unit tests for WindowsExecutor with mocked mss and pyautogui."""

from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from app.executors.base import ControlInfo
from app.executors.windows_executor import (
    WindowsExecutor,
    compute_scaled_size,
    normalize_key_combo,
)


def _make_fake_mss_factory(
    width: int = 2560,
    height: int = 1440,
    left: int = 0,
    top: int = 0,
):
    """Build a fake `mss.mss` factory returning a solid BGRX frame."""
    monitor = {"left": left, "top": top, "width": width, "height": height}
    bgra = b"\x00\x80\xff\xff" * (width * height)
    fake_shot = SimpleNamespace(size=(width, height), bgra=bgra)

    class FakeMSS:
        def __init__(self) -> None:
            self.monitors = [monitor, monitor]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def grab(self, mon):
            assert mon == monitor
            return fake_shot

    return FakeMSS


def _make_fake_pyautogui() -> MagicMock:
    pg = MagicMock()
    pg.FAILSAFE = False
    pg.PAUSE = None
    return pg


def test_compute_scaled_size():
    assert compute_scaled_size(2560, 1440, 1280) == (1280, 720)
    assert compute_scaled_size(1920, 1080, 1280) == (1280, 720)
    assert compute_scaled_size(1024, 768, 1280) == (1024, 768)
    with pytest.raises(ValueError):
        compute_scaled_size(0, 1080, 1280)


def test_normalize_key_combo():
    assert normalize_key_combo("enter") == ["enter"]
    assert normalize_key_combo("Ctrl+C") == ["ctrl", "c"]
    assert normalize_key_combo("Win+R") == ["win", "r"]
    assert normalize_key_combo("control+shift+escape") == ["ctrl", "shift", "esc"]
    with pytest.raises(ValueError):
        normalize_key_combo("   ")


def test_failsafe_enabled_on_init():
    pg = _make_fake_pyautogui()
    WindowsExecutor(
        max_width=1280,
        mss_factory=_make_fake_mss_factory(),
        pyautogui_module=pg,
        init_dpi=False,
    )
    assert pg.FAILSAFE is True


def test_screenshot_downscales_and_returns_valid_png():
    pg = _make_fake_pyautogui()
    ex = WindowsExecutor(
        max_width=1280,
        mss_factory=_make_fake_mss_factory(2560, 1440),
        pyautogui_module=pg,
        init_dpi=False,
    )

    shot = ex.screenshot()
    assert shot.width == 1280
    assert shot.height == 720
    assert shot.raw_width == 2560
    assert shot.raw_height == 1440
    assert shot.image_bytes.startswith(b"\x89PNG")

    parsed = Image.open(io.BytesIO(shot.image_bytes))
    assert parsed.size == (1280, 720)


def test_coordinate_scaling_with_monitor_offset():
    pg = _make_fake_pyautogui()
    ex = WindowsExecutor(
        max_width=1280,
        mss_factory=_make_fake_mss_factory(2560, 1440, left=1920, top=100),
        pyautogui_module=pg,
        init_dpi=False,
    )

    ex.screenshot()
    ex.click(640, 360, button="left", double=False)
    # 640 * 2 + 1920 = 3200; 360 * 2 + 100 = 820
    pg.click.assert_called_once_with(x=3200, y=820, button="left")

    ex.click(100, 200, button="right", double=True)
    pg.doubleClick.assert_called_once_with(x=2120, y=500, button="right")


def test_coordinates_are_clamped_to_monitor_bounds():
    pg = _make_fake_pyautogui()
    ex = WindowsExecutor(
        max_width=1280,
        mss_factory=_make_fake_mss_factory(2560, 1440),
        pyautogui_module=pg,
        init_dpi=False,
    )
    ex.screenshot()
    assert ex.to_screen_coords(-10, -5) == (0, 0)
    assert ex.to_screen_coords(9999, 9999) == (2559, 1439)


def test_move_drag_type_press_scroll_wait():
    pg = _make_fake_pyautogui()
    slept: list[float] = []
    ex = WindowsExecutor(
        max_width=1280,
        mss_factory=_make_fake_mss_factory(2560, 1440),
        pyautogui_module=pg,
        sleep_fn=slept.append,
        init_dpi=False,
    )
    ex.get_screen_size()

    ex.move(10, 20)
    pg.moveTo.assert_called_with(x=20, y=40)

    ex.drag(10, 20, 50, 60)
    pg.dragTo.assert_called_once_with(x=100, y=120, duration=0.35, button="left")

    ex.type_text("hello\nworld")
    assert pg.write.call_count == 2
    pg.press.assert_any_call("enter")

    ex.press_key("ctrl+c")
    pg.hotkey.assert_called_once_with("ctrl", "c")

    ex.press_key("enter")
    pg.press.assert_called_with("enter")

    ex.scroll(100, 100, dx=2, dy=-3)
    pg.scroll.assert_called_once_with(-3, x=200, y=200)
    pg.hscroll.assert_called_once_with(2, x=200, y=200)

    ex.wait(0.5)
    assert slept == [0.5]


def test_inspect_control_scales_coordinates():
    seen: list[tuple] = []

    def fake_inspector(sx, sy):
        seen.append((sx, sy))
        return ControlInfo(name="Send", control_type="Button", source="uia")

    ex = WindowsExecutor(
        max_width=1280,
        mss_factory=_make_fake_mss_factory(2560, 1440, left=100, top=50),
        pyautogui_module=_make_fake_pyautogui(),
        control_inspector=fake_inspector,
        init_dpi=False,
    )
    ex.screenshot()
    info = ex.inspect_control(640, 360)
    assert info is not None and info.name == "Send" and info.control_type == "Button"
    assert seen == [(1380, 770)]

    ex.inspect_control()
    assert seen[-1] == (None, None)


def test_list_elements_scales_coords_and_filters_monitor():
    raw_items = [
        {"name": "Save", "control_type": "Button", "bounds": [1100, 150, 1300, 250]},
        {"name": "OffMonitor", "control_type": "Button", "bounds": [50, 150, 150, 250]},
    ]
    ex = WindowsExecutor(
        max_width=1280,
        mss_factory=_make_fake_mss_factory(2560, 1440, left=1000, top=100),
        pyautogui_module=_make_fake_pyautogui(),
        element_lister=lambda max_el: raw_items,
        init_dpi=False,
    )
    ex.screenshot()
    elements = ex.list_elements(max_elements=10)
    assert len(elements) == 1
    el = elements[0]
    assert el.id == 1
    assert el.name == "Save"
    assert el.control_type == "Button"
    # Raw center = (1200, 200), minus origin (1000, 100) = (200, 100), scaled by 0.5 = (100, 50)
    assert (el.center_x, el.center_y) == (100, 50)
    assert "[1] Button \"Save\" (100, 50)" in el.format_line()

