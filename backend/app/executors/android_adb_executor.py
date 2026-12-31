"""Android device executor controlled from Windows via the `adb` command line."""

from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import time
from typing import Any, Callable

from PIL import Image

from .base import Executor, ScreenshotResult
from .windows_executor import compute_scaled_size

logger = logging.getLogger(__name__)

# Android KeyEvent mapping for common desktop/mobile keys
ANDROID_KEYEVENTS: dict[str, str] = {
    "home": "KEYCODE_HOME",
    "back": "KEYCODE_BACK",
    "recents": "KEYCODE_APP_SWITCH",
    "recent": "KEYCODE_APP_SWITCH",
    "appswitch": "KEYCODE_APP_SWITCH",
    "overview": "KEYCODE_APP_SWITCH",
    "menu": "KEYCODE_MENU",
    "enter": "KEYCODE_ENTER",
    "return": "KEYCODE_ENTER",
    "backspace": "KEYCODE_DEL",
    "del": "KEYCODE_FORWARD_DEL",
    "delete": "KEYCODE_FORWARD_DEL",
    "tab": "KEYCODE_TAB",
    "space": "KEYCODE_SPACE",
    "spacebar": "KEYCODE_SPACE",
    "esc": "KEYCODE_ESCAPE",
    "escape": "KEYCODE_ESCAPE",
    "up": "KEYCODE_DPAD_UP",
    "down": "KEYCODE_DPAD_DOWN",
    "left": "KEYCODE_DPAD_LEFT",
    "right": "KEYCODE_DPAD_RIGHT",
    "power": "KEYCODE_POWER",
    "volume_up": "KEYCODE_VOLUME_UP",
    "volume_down": "KEYCODE_VOLUME_DOWN",
    "mute": "KEYCODE_VOLUME_MUTE",
    "search": "KEYCODE_SEARCH",
    "camera": "KEYCODE_CAMERA",
    "copy": "KEYCODE_COPY",
    "paste": "KEYCODE_PASTE",
    "cut": "KEYCODE_CUT",
    "ctrl+c": "KEYCODE_COPY",
    "ctrl+v": "KEYCODE_PASTE",
    "ctrl+x": "KEYCODE_CUT",
    "ctrl+a": "KEYCODE_MOVE_HOME",
}

_SIZE_RE = re.compile(r"(Override|Physical)\s+size:\s*(\d+)x(\d+)", re.IGNORECASE)
_FOCUS_RE = re.compile(r"mCurrentFocus=Window\{[^\}]*\s([^\s/\}]+/[^\s\}]+)\}")
_RESUMED_RE = re.compile(r"topResumedActivity=ActivityRecord\{[^\}]*\s([^\s/\}]+/[^\s\}]+)")

# Characters that need escaping before passing to `adb shell input text`
_SHELL_SPECIAL_CHARS = set(r'\"\'`$&|;()<>[]{}*?~#!')


class AdbError(RuntimeError):
    """Raised when `adb` is missing, misconfigured, or no device is available."""


def escape_adb_text(text: str) -> str:
    """Escape text for safe use with `adb shell input text`.

    ADB splits on spaces unless encoded as `%s`, and the remote Android shell
    interprets metacharacters unless backslash-escaped.
    """
    out: list[str] = []
    for ch in text:
        if ch == " ":
            out.append("%s")
        elif ch == "%":
            out.append("\\%")
        elif ch in _SHELL_SPECIAL_CHARS:
            out.append(f"\\{ch}")
        else:
            out.append(ch)
    return "".join(out)


def parse_wm_size(output: str) -> tuple[int, int]:
    """Parse `adb shell wm size` output, preferring Override size over Physical."""
    override: tuple[int, int] | None = None
    physical: tuple[int, int] | None = None
    for match in _SIZE_RE.finditer(output):
        kind = match.group(1).lower()
        dims = (int(match.group(2)), int(match.group(3)))
        if kind == "override":
            override = dims
        elif kind == "physical":
            physical = dims
    if override:
        return override
    if physical:
        return physical
    raise AdbError(
        f"Could not parse screen size from 'adb shell wm size' output: {output!r}"
    )


def parse_adb_devices(output: str) -> list[tuple[str, str]]:
    """Return list of `(serial, state)` pairs from `adb devices` output."""
    devices: list[tuple[str, str]] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.lower().startswith("list of devices"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1]))
    return devices


RunnerFn = Callable[..., subprocess.CompletedProcess[Any]]


class AndroidAdbExecutor(Executor):
    """Controls an Android phone/emulator over ADB from Windows."""

    name = "android"

    def __init__(
        self,
        max_width: int = 1280,
        adb_path: str = "",
        device_serial: str = "",
        *,
        runner: RunnerFn | None = None,
        which_fn: Callable[[str], str | None] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        command_timeout: float = 15.0,
    ) -> None:
        self.max_width = max_width
        self._configured_adb_path = adb_path.strip()
        self._configured_serial = device_serial.strip()
        self._runner: RunnerFn = runner or subprocess.run
        self._which_fn = which_fn or shutil.which
        self._sleep_fn = sleep_fn or time.sleep
        self.command_timeout = command_timeout

        self._adb_bin: str | None = None
        self._serial: str | None = self._configured_serial or None
        self._raw_width = 0
        self._raw_height = 0
        self._scaled_width = 0
        self._scaled_height = 0

    def _resolve_adb(self) -> str:
        if self._adb_bin:
            return self._adb_bin
        if self._configured_adb_path:
            self._adb_bin = self._configured_adb_path
            return self._adb_bin
        found = self._which_fn("adb")
        if not found:
            raise AdbError(
                "ADB was not found on your PATH. Install Android Platform Tools, "
                "add the folder containing adb.exe to PATH, or set VOICEDESK_ADB_PATH in .env."
            )
        self._adb_bin = found
        return found

    def _run_adb(
        self,
        args: list[str],
        *,
        binary: bool = False,
        include_serial: bool = True,
    ) -> subprocess.CompletedProcess[Any]:
        adb_bin = self._resolve_adb()
        cmd = [adb_bin]
        if include_serial:
            serial = self._ensure_device()
            cmd.extend(["-s", serial])
        cmd.extend(args)

        try:
            proc = self._runner(
                cmd,
                capture_output=True,
                text=not binary,
                timeout=self.command_timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise AdbError(
                f"Could not execute ADB at '{adb_bin}'. Verify VOICEDESK_ADB_PATH or your PATH."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"ADB command timed out: {' '.join(cmd)}") from exc

        if proc.returncode != 0:
            stderr = proc.stderr
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            raise AdbError(
                f"ADB command failed ({' '.join(args)}): {(stderr or '').strip()}"
            )
        return proc

    def _ensure_device(self) -> str:
        if self._serial:
            return self._serial

        adb_bin = self._resolve_adb()
        try:
            proc = self._runner(
                [adb_bin, "devices"],
                capture_output=True,
                text=True,
                timeout=self.command_timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise AdbError(
                f"Could not execute ADB at '{adb_bin}'. Install Android Platform Tools."
            ) from exc

        if proc.returncode != 0:
            raise AdbError(f"'adb devices' failed: {(proc.stderr or '').strip()}")

        devices = parse_adb_devices(proc.stdout or "")
        if not devices:
            raise AdbError(
                "No Android device detected. Connect your phone via USB (or Wi-Fi debugging), "
                "enable Developer Options -> USB debugging, and run 'adb devices'."
            )

        ready = [serial for serial, state in devices if state == "device"]
        if not ready:
            states = ", ".join(f"{s} ({st})" for s, st in devices)
            raise AdbError(
                f"Android device(s) found, but none are authorized/ready: {states}. "
                "Unlock the phone and accept the USB debugging prompt."
            )

        if len(ready) > 1:
            logger.warning(
                "Multiple Android devices detected (%s); using %s. "
                "Set VOICEDESK_ADB_DEVICE to pick a specific device.",
                ", ".join(ready),
                ready[0],
            )
        self._serial = ready[0]
        return self._serial

    def _update_geometry(self, raw_width: int, raw_height: int) -> tuple[int, int]:
        scaled_width, scaled_height = compute_scaled_size(
            raw_width, raw_height, self.max_width
        )
        self._raw_width = raw_width
        self._raw_height = raw_height
        self._scaled_width = scaled_width
        self._scaled_height = scaled_height
        return scaled_width, scaled_height

    def _ensure_geometry(self) -> None:
        if self._raw_width > 0 and self._scaled_width > 0:
            return
        self.get_screen_size()

    def to_device_coords(self, x: int, y: int) -> tuple[int, int]:
        """Scale screenshot-space `(x, y)` back to real Android screen pixels."""
        self._ensure_geometry()
        scale_x = self._raw_width / float(self._scaled_width)
        scale_y = self._raw_height / float(self._scaled_height)
        dx = int(round(x * scale_x))
        dy = int(round(y * scale_y))
        dx = max(0, min(self._raw_width - 1, dx))
        dy = max(0, min(self._raw_height - 1, dy))
        return dx, dy

    def get_screen_size(self) -> tuple[int, int]:
        """Query `adb shell wm size` and return scaled `(width, height)`."""
        proc = self._run_adb(["shell", "wm", "size"])
        raw_w, raw_h = parse_wm_size(proc.stdout or "")
        return self._update_geometry(raw_w, raw_h)

    def screenshot(self) -> ScreenshotResult:
        """Capture PNG via `adb exec-out screencap -p` and optionally downscale."""
        proc = self._run_adb(["exec-out", "screencap", "-p"], binary=True)
        raw_bytes = proc.stdout or b""
        if not raw_bytes.startswith(b"\x89PNG"):
            raise AdbError(
                "Invalid PNG received from 'adb exec-out screencap -p'. "
                "Make sure the device screen is unlocked and not showing a secure flag."
            )

        img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        raw_w, raw_h = img.size
        scaled_w, scaled_h = self._update_geometry(raw_w, raw_h)

        if (scaled_w, scaled_h) != (raw_w, raw_h):
            img = img.resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            out_bytes = buf.getvalue()
        else:
            out_bytes = raw_bytes

        return ScreenshotResult(
            image_bytes=out_bytes,
            width=scaled_w,
            height=scaled_h,
            raw_width=raw_w,
            raw_height=raw_h,
        )

    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        double: bool = False,
    ) -> None:
        dx, dy = self.to_device_coords(x, y)
        if button.lower() == "right":
            # Simulate right-click as a short long-press on Android touchscreens
            self._run_adb(["shell", "input", "swipe", str(dx), str(dy), str(dx), str(dy), "500"])
            return
        self._run_adb(["shell", "input", "tap", str(dx), str(dy)])
        if double:
            self._sleep_fn(0.08)
            self._run_adb(["shell", "input", "tap", str(dx), str(dy)])

    def move(self, x: int, y: int) -> None:
        # Android touchscreens do not have a hover cursor.
        logger.debug("Ignoring move(%s, %s) on Android touchscreen", x, y)

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        dx1, dy1 = self.to_device_coords(x1, y1)
        dx2, dy2 = self.to_device_coords(x2, y2)
        self._run_adb(
            ["shell", "input", "swipe", str(dx1), str(dy1), str(dx2), str(dy2), "350"]
        )

    def type_text(self, text: str) -> None:
        if not text:
            return
        lines = text.split("\n")
        for idx, line in enumerate(lines):
            if line:
                escaped = escape_adb_text(line)
                self._run_adb(["shell", "input", "text", escaped])
            if idx < len(lines) - 1:
                self._run_adb(["shell", "input", "keyevent", "KEYCODE_ENTER"])

    def press_key(self, key_or_combo: str) -> None:
        normalized = key_or_combo.strip().lower()
        if not normalized:
            raise ValueError("key_or_combo cannot be empty")
        if normalized.startswith("keycode_"):
            keycode = normalized.upper()
        elif normalized in ANDROID_KEYEVENTS:
            keycode = ANDROID_KEYEVENTS[normalized]
        elif normalized.isdigit():
            keycode = normalized
        else:
            raise ValueError(
                f"Unsupported Android key '{key_or_combo}'. "
                f"Known keys: {', '.join(sorted(ANDROID_KEYEVENTS))} or a KEYCODE_* name."
            )
        self._run_adb(["shell", "input", "keyevent", keycode])

    def scroll(self, x: int, y: int, dx: int = 0, dy: int = 0) -> None:
        start_x, start_y = self.to_device_coords(x, y)
        # Convert scroll units into swipe pixel deltas (clamped to screen bounds)
        # Positive dy scrolls UP (content moves down -> finger swipes down)
        # Negative dy scrolls DOWN (content moves up -> finger swipes up)
        step_y = max(-600, min(600, int(dy * 80))) if dy else 0
        step_x = max(-600, min(600, int(dx * 80))) if dx else 0
        if step_x == 0 and step_y == 0:
            return
        end_x = max(0, min(self._raw_width - 1, start_x + step_x))
        end_y = max(0, min(self._raw_height - 1, start_y + step_y))
        self._run_adb(
            [
                "shell",
                "input",
                "swipe",
                str(start_x),
                str(start_y),
                str(end_x),
                str(end_y),
                "250",
            ]
        )

    def wait(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("seconds must be non-negative")
        self._sleep_fn(seconds)

    def get_active_window_title(self) -> str:
        """Best-effort lookup of the focused Android app/activity."""
        try:
            proc = self._run_adb(["shell", "dumpsys", "window"])
            out = proc.stdout or ""
            match = _FOCUS_RE.search(out) or _RESUMED_RE.search(out)
            return match.group(1) if match else ""
        except AdbError:
            return ""

