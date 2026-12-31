"""Android device executor controlled from Windows via the `adb` command line."""

from __future__ import annotations

import base64
import io
import logging
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from typing import Any, Callable

from PIL import Image

from .base import ControlInfo, Executor, IndexedElement, ScreenshotResult, WindowSnapshot
from .windows_executor import compute_scaled_size
from app.safety.privacy import detect_password_regions_android_xml

logger = logging.getLogger(__name__)

# Common Android app names -> package identifiers for `launch_app(app_name)`
ANDROID_APP_PACKAGES: dict[str, str] = {
    "settings": "com.android.settings",
    "chrome": "com.android.chrome",
    "youtube": "com.google.android.youtube",
    "whatsapp": "com.whatsapp",
    "camera": "com.android.camera",
    "calculator": "com.google.android.calculator",
    "calc": "com.google.android.calculator",
    "clock": "com.google.android.deskclock",
    "calendar": "com.google.android.calendar",
    "gmail": "com.google.android.gm",
    "maps": "com.google.android.apps.maps",
    "play store": "com.android.vending",
    "contacts": "com.google.android.contacts",
    "messages": "com.google.android.apps.messaging",
    "files": "com.google.android.apps.nbu.files",
    "phone": "com.google.android.dialer",
    "dialer": "com.google.android.dialer",
}

_PKG_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z0-9_]+)+$")
_HOST_PORT_RE = re.compile(r"^[a-zA-Z0-9.\-:\[\]]+:\d{1,5}$")
_PAIR_CODE_RE = re.compile(r"^\d{4,12}$")


def resolve_android_package(app_name: str) -> str:
    """Resolve a friendly Android app name or package id to a launchable package name."""
    cleaned = (app_name or "").strip().lower()
    if not cleaned:
        raise AdbError("Android app name cannot be empty.")
    if cleaned in ANDROID_APP_PACKAGES:
        return ANDROID_APP_PACKAGES[cleaned]
    if _PKG_NAME_RE.match(app_name.strip()):
        return app_name.strip()
    raise AdbError(
        f"Unknown Android app '{app_name}'. Supported names: "
        f"{', '.join(sorted(ANDROID_APP_PACKAGES))} (or pass a package id like com.example.app)."
    )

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
_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def parse_uiautomator_xml(
    xml_text: str,
    x: int | None = None,
    y: int | None = None,
) -> ControlInfo | None:
    """Parse `adb shell uiautomator dump /dev/tty` XML into a `ControlInfo`.

    When `(x, y)` are given (raw device pixels), returns the smallest enclosing
    node (preferring nodes with text/content-desc). Otherwise returns the focused node.
    """
    if not xml_text:
        return None
    start = xml_text.find("<hierarchy")
    if start == -1:
        start = xml_text.find("<?xml")
    if start == -1:
        return None
    xml_slice = xml_text[start:]
    end = xml_slice.rfind("</hierarchy>")
    if end != -1:
        xml_slice = xml_slice[: end + len("</hierarchy>")]

    try:
        root = ET.fromstring(xml_slice)
    except ET.ParseError:
        return None

    best_area: int | None = None
    best_info: ControlInfo | None = None

    for node in root.iter("node"):
        name = (node.attrib.get("text") or node.attrib.get("content-desc") or "").strip()
        cls = (node.attrib.get("class") or "").strip()
        bounds_str = node.attrib.get("bounds", "")
        m = _BOUNDS_RE.match(bounds_str)
        bounds: tuple[int, int, int, int] | None = None
        if m:
            bounds = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))

        if x is not None and y is not None:
            if not bounds:
                continue
            x1, y1, x2, y2 = bounds
            if not (x1 <= x <= x2 and y1 <= y <= y2):
                continue
            area = max(1, (x2 - x1) * (y2 - y1))
            if best_area is None or area < best_area or (area == best_area and name and not (best_info and best_info.name)):
                best_area = area
                best_info = ControlInfo(
                    name=name,
                    control_type=cls,
                    source="uiautomator",
                    bounds=bounds,
                    is_password=node.attrib.get("password", "").lower() == "true",
                )
        else:
            if node.attrib.get("focused", "").lower() == "true":
                info = ControlInfo(
                    name=name,
                    control_type=cls,
                    source="uiautomator",
                    bounds=bounds,
                    is_password=node.attrib.get("password", "").lower() == "true",
                )
                if info.is_identified:
                    return info
                best_info = best_info or info

    return best_info


def parse_uiautomator_elements(
    xml_text: str,
    raw_width: int,
    raw_height: int,
    scaled_width: int,
    scaled_height: int,
    max_elements: int = 40,
) -> list[IndexedElement]:
    """Extract a numbered list of interactive Android elements from `uiautomator dump` XML."""
    if not xml_text or raw_width <= 0 or raw_height <= 0:
        return []
    start = xml_text.find("<hierarchy")
    if start == -1:
        start = xml_text.find("<?xml")
    if start == -1:
        return []
    xml_slice = xml_text[start:]
    end = xml_slice.rfind("</hierarchy>")
    if end != -1:
        xml_slice = xml_slice[: end + len("</hierarchy>")]
    try:
        root = ET.fromstring(xml_slice)
    except ET.ParseError:
        return []

    sx_ratio = scaled_width / float(raw_width)
    sy_ratio = scaled_height / float(raw_height)
    elements: list[IndexedElement] = []

    for node in root.iter("node"):
        name = (node.attrib.get("text") or node.attrib.get("content-desc") or "").strip()
        if not name:
            continue
        clickable = node.attrib.get("clickable", "").lower() == "true"
        cls = (node.attrib.get("class") or "").strip()
        if not clickable and not any(t in cls for t in ("Button", "EditText", "Switch", "CheckBox")):
            continue
        m = _BOUNDS_RE.match(node.attrib.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        if x2 <= x1 or y2 <= y1:
            continue
        cx = max(0, min(scaled_width - 1, int(round(((x1 + x2) / 2.0) * sx_ratio))))
        cy = max(0, min(scaled_height - 1, int(round(((y1 + y2) / 2.0) * sy_ratio))))
        short_cls = cls.rsplit(".", 1)[-1] if cls else "Control"
        elements.append(
            IndexedElement(
                id=len(elements) + 1,
                name=name,
                control_type=short_cls,
                center_x=cx,
                center_y=cy,
                bounds=(x1, y1, x2, y2),
            )
        )
        if len(elements) >= max_elements:
            break
    return elements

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
        # Non-ASCII Unicode (e.g. Telugu, Hindi, emoji) cannot be typed by `adb shell input text`.
        # Use ADBKeyboard base64 broadcast if installed, otherwise fail clearly.
        if not text.isascii():
            b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
            try:
                proc = self._run_adb(
                    ["shell", "am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", b64]
                )
            except AdbError as exc:
                raise AdbError(
                    "Unicode text typing on Android requires the ADBKeyboard IME app "
                    "(com.android.adbkeyboard) to be installed and enabled."
                ) from exc
            out = (proc.stdout or "") if isinstance(proc.stdout, str) else ""
            if "result=-1" in out or "Broadcast completed" in out:
                return
            raise AdbError(
                "Unicode text could not be entered: install and select ADBKeyboard on the Android device."
            )

        lines = text.split("\n")
        for idx, line in enumerate(lines):
            if line:
                escaped = escape_adb_text(line)
                self._run_adb(["shell", "input", "text", escaped])
            if idx < len(lines) - 1:
                self._run_adb(["shell", "input", "keyevent", "KEYCODE_ENTER"])

    def launch_app(self, app_name: str) -> str:
        """Launch an Android app by friendly name (e.g. 'chrome', 'settings') or package id."""
        pkg = resolve_android_package(app_name)
        self._run_adb(
            ["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"]
        )
        return f"Launched Android app '{app_name}' ({pkg})."

    def pair_wireless(self, host_port: str, pairing_code: str) -> str:
        """Pair with an Android 11+ device over Wi-Fi debugging (`adb pair`)."""
        hp = host_port.strip()
        code = pairing_code.strip()
        if not _HOST_PORT_RE.match(hp):
            raise AdbError(f"Invalid host:port '{host_port}'. Example: 192.168.1.42:37123")
        if not _PAIR_CODE_RE.match(code):
            raise AdbError("Pairing code must be digits only (e.g. 123456).")
        proc = self._run_adb(["pair", hp, code], include_serial=False)
        return (proc.stdout or "").strip() or f"Paired with {hp}."

    def connect_wireless(self, host_port: str) -> str:
        """Connect to a paired Android device over Wi-Fi debugging (`adb connect`)."""
        hp = host_port.strip()
        if not _HOST_PORT_RE.match(hp):
            raise AdbError(f"Invalid host:port '{host_port}'. Example: 192.168.1.42:5555")
        proc = self._run_adb(["connect", hp], include_serial=False)
        out = (proc.stdout or "").strip()
        if "cannot connect" in out.lower() or "failed" in out.lower():
            raise AdbError(out or f"Failed to connect to {hp}.")
        self._serial = hp
        return out or f"Connected to {hp}."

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

    def inspect_control(
        self, x: int | None = None, y: int | None = None
    ) -> ControlInfo | None:
        """Inspect Android UI element via `adb shell uiautomator dump /dev/tty`."""
        try:
            proc = self._run_adb(["shell", "uiautomator", "dump", "/dev/tty"])
            raw_xml = proc.stdout or ""
            if x is not None and y is not None:
                dx, dy = self.to_device_coords(x, y)
                return parse_uiautomator_xml(raw_xml, dx, dy)
            return parse_uiautomator_xml(raw_xml)
        except AdbError:
            return None

    def list_elements(self, max_elements: int = 40) -> list[IndexedElement]:
        """List interactive Android controls via `adb shell uiautomator dump /dev/tty`."""
        try:
            self._ensure_geometry()
            proc = self._run_adb(["shell", "uiautomator", "dump", "/dev/tty"])
            return parse_uiautomator_elements(
                proc.stdout or "",
                self._raw_width,
                self._raw_height,
                self._scaled_width,
                self._scaled_height,
                max_elements=max_elements,
            )
        except AdbError:
            return []

    def get_password_regions(self) -> list[tuple[int, int, int, int]]:
        try:
            proc = self._run_adb(["shell", "uiautomator", "dump", "/dev/tty"])
            return detect_password_regions_android_xml(proc.stdout or "")
        except AdbError:
            return []

    def capture_ui_snapshot(self, max_elements: int = 40) -> WindowSnapshot:
        """Single-pass Android snapshot using one `uiautomator dump /dev/tty` call."""
        t0 = time.monotonic()
        active_window = self.get_active_window_title()
        try:
            self._ensure_geometry()
            proc = self._run_adb(["shell", "uiautomator", "dump", "/dev/tty"])
            raw_xml = proc.stdout or ""
            elements = parse_uiautomator_elements(
                raw_xml,
                self._raw_width,
                self._raw_height,
                self._scaled_width,
                self._scaled_height,
                max_elements=max_elements,
            )
            focused = parse_uiautomator_xml(raw_xml)
            pw_regions = detect_password_regions_android_xml(raw_xml)
            return WindowSnapshot(
                elements=elements,
                focused_control=focused,
                password_regions=pw_regions,
                password_scan_ok=True,
                active_window=active_window,
                duration_ms=round((time.monotonic() - t0) * 1000.0, 1),
            )
        except AdbError:
            return WindowSnapshot(
                elements=[],
                focused_control=None,
                password_regions=[],
                password_scan_ok=False,
                active_window=active_window,
                duration_ms=round((time.monotonic() - t0) * 1000.0, 1),
            )

