"""Unit tests for the global kill switch hotkey parser and lifecycle."""

from __future__ import annotations

import pytest

from app.safety.killswitch import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    DoubleTapEscTracker,
    GlobalKillSwitch,
    parse_hotkey,
)


def test_parse_hotkey_valid_combos():
    mods, vk = parse_hotkey("ctrl+alt+q")
    assert mods == (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT)
    assert vk == ord("Q")

    mods2, vk2 = parse_hotkey("Ctrl+Shift+F12")
    assert mods2 == (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT)
    assert vk2 == 0x7B


def test_parse_hotkey_rejects_invalid_combos():
    with pytest.raises(ValueError):
        parse_hotkey("")
    with pytest.raises(ValueError):
        parse_hotkey("q")  # missing modifier
    with pytest.raises(ValueError):
        parse_hotkey("ctrl+alt")  # missing key
    with pytest.raises(ValueError):
        parse_hotkey("ctrl+notakey")


def test_killswitch_disabled_when_hotkey_empty():
    ks = GlobalKillSwitch("", lambda: None, enable_double_esc=False)
    assert ks.start() is False
    ks.stop()


def test_double_tap_esc_tracker():
    tracker = DoubleTapEscTracker(window_seconds=0.6)
    # Single press + hold + release -> no trigger
    assert tracker.update(True, 1.0) is False
    assert tracker.update(True, 1.1) is False
    assert tracker.update(False, 1.2) is False
    # Second tap within 0.6s -> triggers once
    assert tracker.update(True, 1.45) is True
    assert tracker.update(False, 1.5) is False
    # Third tap soon after does not immediately re-trigger (reset)
    assert tracker.update(True, 1.7) is False
    # Wait past window, then press again -> no trigger
    assert tracker.update(False, 2.5) is False
    assert tracker.update(True, 2.6) is False
