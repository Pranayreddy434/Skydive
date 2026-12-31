"""Unit tests for the global kill switch hotkey parser and lifecycle."""

from __future__ import annotations

import pytest

from app.safety.killswitch import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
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
    ks = GlobalKillSwitch("", lambda: None)
    assert ks.start() is False
    ks.stop()
