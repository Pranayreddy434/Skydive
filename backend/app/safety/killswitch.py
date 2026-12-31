"""Global kill switch hotkey + global double-tap Escape to abort running tasks.

On Windows:
  - Uses native Win32 `RegisterHotKey` for the configurable hotkey (default `Ctrl+Alt+Q`).
  - Also detects global **double-tap Escape** (checks ONLY `VK_ESCAPE` rising edges
    within `600ms`, zero general keylogging) so double-tap `Esc` works even when
    another window has focus.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from typing import Callable

logger = logging.getLogger(__name__)

# Win32 hotkey modifier flags
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
VK_ESCAPE = 0x1B
_HOTKEY_ID = 0x5644  # "VD"

_MOD_MAP: dict[str, int] = {
    "alt": MOD_ALT,
    "option": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "super": MOD_WIN,
}

_SPECIAL_VK: dict[str, int] = {
    "esc": VK_ESCAPE,
    "escape": VK_ESCAPE,
    "space": 0x20,
    "pause": 0x13,
    "break": 0x13,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}


class DoubleTapEscTracker:
    """Edge-triggered double-tap Escape detector (pure logic for unit testing)."""

    def __init__(self, window_seconds: float = 0.6) -> None:
        self.window_seconds = window_seconds
        self._was_down = False
        self._last_tap_at = -10.0

    def update(self, is_down: bool, now: float) -> bool:
        """Feed current `Esc` key state. Returns True once when double-tapped."""
        triggered = False
        if is_down and not self._was_down:
            if (now - self._last_tap_at) <= self.window_seconds:
                triggered = True
                self._last_tap_at = -10.0
            else:
                self._last_tap_at = now
        self._was_down = is_down
        return triggered


def parse_hotkey(hotkey: str) -> tuple[int, int]:
    """Parse a combo like `'ctrl+alt+q'` into `(win32_modifiers, virtual_key_code)`.

    Raises `ValueError` for empty or unsupported combos.
    """
    parts = [p.strip().lower() for p in hotkey.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError(
            f"Kill switch hotkey '{hotkey}' must include at least one modifier and one key "
            "(for example 'ctrl+alt+q')."
        )

    modifiers = 0
    key_part = ""
    for part in parts:
        if part in _MOD_MAP:
            modifiers |= _MOD_MAP[part]
        elif not key_part:
            key_part = part
        else:
            raise ValueError(f"Unsupported hotkey token '{part}' in '{hotkey}'.")

    if modifiers == 0 or not key_part:
        raise ValueError(
            f"Invalid kill switch hotkey '{hotkey}'. Use a modifier plus one key (e.g. 'ctrl+alt+q')."
        )

    if len(key_part) == 1 and key_part.isalnum():
        vk = ord(key_part.upper())
    elif key_part in _SPECIAL_VK:
        vk = _SPECIAL_VK[key_part]
    else:
        raise ValueError(f"Unsupported kill switch key '{key_part}' in '{hotkey}'.")

    return modifiers | MOD_NOREPEAT, vk


class GlobalKillSwitch:
    """Listens for a configurable global hotkey AND global double-tap Escape."""

    def __init__(
        self,
        hotkey: str,
        on_trigger: Callable[[], None],
        *,
        enable_double_esc: bool = True,
        double_esc_window: float = 0.6,
    ) -> None:
        self.hotkey = hotkey.strip()
        self._on_trigger = on_trigger
        self._enable_double_esc = enable_double_esc
        self._double_esc_window = double_esc_window
        self._thread: threading.Thread | None = None
        self._esc_thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._running = False
        self._ready = threading.Event()
        self.active = False

    def start(self) -> bool:
        """Start hotkey and double-tap Escape listeners. Returns True if active."""
        if self._running:
            return self.active
        if not self.hotkey and not self._enable_double_esc:
            return False

        if sys.platform != "win32":
            logger.info("Global Win32 kill switch skipped on platform '%s'.", sys.platform)
            return False

        modifiers = 0
        vk = 0
        has_hotkey = False
        if self.hotkey:
            try:
                modifiers, vk = parse_hotkey(self.hotkey)
                has_hotkey = True
            except ValueError as exc:
                logger.warning("Global kill switch hotkey disabled: %s", exc)

        if not has_hotkey and not self._enable_double_esc:
            return False

        self._running = True
        if has_hotkey:
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._run_win32_loop,
                args=(modifiers, vk),
                name="voicedesk-killswitch",
                daemon=True,
            )
            self._thread.start()
            self._ready.wait(timeout=2.0)

        if self._enable_double_esc:
            self._esc_thread = threading.Thread(
                target=self._run_double_esc_loop,
                name="voicedesk-double-esc",
                daemon=True,
            )
            self._esc_thread.start()
            if not has_hotkey:
                self.active = True

        return self.active

    def _safe_trigger(self, source: str) -> None:
        logger.warning("Kill switch triggered (%s)! Aborting active task.", source)
        try:
            self._on_trigger()
        except Exception:
            logger.exception("Kill switch callback failed")

    def _run_win32_loop(self, modifiers: int, vk: int) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        if not user32.RegisterHotKey(None, _HOTKEY_ID, modifiers, vk):
            logger.warning(
                "Could not register global kill switch hotkey '%s' (already in use?).",
                self.hotkey,
            )
            self.active = False
            self._ready.set()
            return

        self.active = True
        self._ready.set()
        logger.info("Global kill switch active on hotkey '%s'.", self.hotkey)

        msg = wintypes.MSG()
        try:
            while self._running:
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == _HOTKEY_ID:
                    self._safe_trigger(self.hotkey)
        finally:
            user32.UnregisterHotKey(None, _HOTKEY_ID)
            self.active = False

    def _run_double_esc_loop(self) -> None:
        """Lightweight global Escape-only double-tap watcher (no other keys read)."""
        import ctypes

        user32 = ctypes.windll.user32
        tracker = DoubleTapEscTracker(window_seconds=self._double_esc_window)
        logger.info("Global double-tap Esc kill switch active.")
        while self._running:
            is_down = bool(user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
            if tracker.update(is_down, time.monotonic()):
                self._safe_trigger("double-tap Esc")
            time.sleep(0.035)

    def stop(self) -> None:
        """Unregister hotkey and stop both background threads cleanly."""
        self._running = False
        if sys.platform == "win32" and self._thread_id is not None:
            try:
                import ctypes

                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                logger.debug("Could not post WM_QUIT to kill switch thread", exc_info=True)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        if self._esc_thread is not None and self._esc_thread.is_alive():
            self._esc_thread.join(timeout=1.0)
        self._thread = None
        self._esc_thread = None
        self._thread_id = None
        self.active = False
