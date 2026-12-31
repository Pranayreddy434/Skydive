"""Windows desktop executor built with `mss` (capture) and `pyautogui` (input)."""

from __future__ import annotations

import ctypes
import io
import json
import logging
import subprocess
import sys
import time
from typing import Any

from PIL import Image

from .base import ControlInfo, Executor, IndexedElement, ScreenshotResult
from app.safety.privacy import detect_password_regions_uia

logger = logging.getLogger(__name__)

# Friendly aliases so models can emit "ctrl+c", "win+r", "esc", etc.
KEY_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "option": "alt",
    "shift": "shift",
    "win": "win",
    "windows": "win",
    "super": "win",
    "meta": "win",
    "cmd": "win",
    "enter": "enter",
    "return": "enter",
    "esc": "esc",
    "escape": "esc",
    "del": "delete",
    "delete": "delete",
    "bs": "backspace",
    "backspace": "backspace",
    "space": "space",
    "spacebar": "space",
    "tab": "tab",
    "pgup": "pageup",
    "page_up": "pageup",
    "pageup": "pageup",
    "pgdn": "pagedown",
    "page_down": "pagedown",
    "pagedown": "pagedown",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
}

VALID_BUTTONS = {"left", "right", "middle"}


def enable_dpi_awareness() -> bool:
    """Make the current process DPI-aware on Windows so coordinates match pixels.

    Returns True if DPI awareness was configured, False on non-Windows platforms
    or if the OS call failed.
    """
    if sys.platform != "win32":
        return False

    try:
        # Per-Monitor v2 DPI awareness (Windows 10 1703+)
        dpi_context_per_monitor_v2 = ctypes.c_void_p(-4)
        user32 = ctypes.windll.user32
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            if user32.SetProcessDpiAwarenessContext(dpi_context_per_monitor_v2):
                return True
    except Exception:
        logger.debug("SetProcessDpiAwarenessContext failed; trying fallback", exc_info=True)

    try:
        # Per-Monitor DPI awareness (Windows 8.1+)
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(2) == 0:
            return True
    except Exception:
        logger.debug("SetProcessDpiAwareness failed; trying legacy fallback", exc_info=True)

    try:
        # System DPI aware (Windows Vista+)
        return bool(ctypes.windll.user32.SetProcessDPIAware())
    except Exception:
        logger.warning("Could not enable Windows DPI awareness", exc_info=True)
        return False


def get_windows_active_window_title() -> str:
    """Return the title of the currently focused Windows window."""
    if sys.platform != "win32":
        return ""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        logger.debug("Failed to read active window title", exc_info=True)
        return ""


def normalize_key_combo(key_or_combo: str) -> list[str]:
    """Parse a combo like `"ctrl+shift+s"` into normalized pyautogui key names."""
    parts = [p.strip().lower() for p in key_or_combo.split("+") if p.strip()]
    if not parts:
        raise ValueError("key_or_combo cannot be empty")
    return [KEY_ALIASES.get(part, part) for part in parts]


def inspect_windows_control_uia(
    screen_x: int | None = None,
    screen_y: int | None = None,
    *,
    timeout: float = 2.0,
) -> ControlInfo | None:
    """Query the real control under `(screen_x, screen_y)` or keyboard focus via Windows UIA.

    Uses built-in .NET `UIAutomationClient` (zero extra pip packages needed).
    Returns `None` on non-Windows platforms, timeouts, or errors.
    """
    if sys.platform != "win32":
        return None

    if screen_x is not None and screen_y is not None:
        ps_target = (
            f"$el = [System.Windows.Automation.AutomationElement]::FromPoint("
            f"[System.Windows.Point]::new({int(screen_x)}, {int(screen_y)}))"
        )
    else:
        ps_target = "$el = [System.Windows.Automation.AutomationElement]::FocusedElement"

    ps_script = (
        "Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase; "
        f"{ps_target}; "
        "if ($null -eq $el) { exit 0 }; "
        "$r = $el.Current.BoundingRectangle; "
        "$obj = @{ name = [string]$el.Current.Name; "
        "control_type = [string]$el.Current.ControlType.ProgrammaticName; "
        "bounds = @([int]$r.Left, [int]$r.Top, [int]$r.Right, [int]$r.Bottom) }; "
        "$obj | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        raw = (proc.stdout or "").strip()
        if proc.returncode != 0 or not raw:
            return None
        data = json.loads(raw)
        b = data.get("bounds")
        bounds = (int(b[0]), int(b[1]), int(b[2]), int(b[3])) if isinstance(b, list) and len(b) == 4 else None
        return ControlInfo(
            name=str(data.get("name", "") or "").strip(),
            control_type=str(data.get("control_type", "") or "").strip(),
            source="uia",
            bounds=bounds,
        )
    except Exception:
        logger.debug("Windows UIA control inspection failed", exc_info=True)
        return None


def list_windows_elements_uia(max_elements: int = 40, *, timeout: float = 2.5) -> list[dict[str, Any]]:
    """List visible interactive controls inside the foreground window via Windows UIA."""
    if sys.platform != "win32":
        return []
    ps_script = (
        "Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase; "
        "$fg = [System.Windows.Automation.AutomationElement]::FocusedElement; "
        "$win = [System.Windows.Automation.AutomationElement]::RootElement; "
        "if ($null -ne $fg) { "
        "  $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker; "
        "  $cur = $fg; while ($null -ne $cur) { $p = $walker.GetParent($cur); "
        "    if ($null -eq $p -or $p.Current.ClassName -eq '#32769') { $win = $cur; break }; $cur = $p } "
        "}; "
        "$cond = New-Object System.Windows.Automation.PropertyCondition("
        "[System.Windows.Automation.AutomationElement]::IsEnabledProperty, $true); "
        "$items = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond); "
        "$out = @(); "
        "$wanted = @('ControlType.Button','ControlType.Hyperlink','ControlType.MenuItem',"
        "'ControlType.Edit','ControlType.CheckBox','ControlType.RadioButton',"
        "'ControlType.TabItem','ControlType.ComboBox','ControlType.ListItem'); "
        f"foreach ($el in $items) {{ if ($out.Count -ge {int(max_elements)}) {{ break }}; "
        "  $ct = [string]$el.Current.ControlType.ProgrammaticName; "
        "  if ($wanted -notcontains $ct) { continue }; "
        "  $name = [string]$el.Current.Name; "
        "  if ([string]::IsNullOrWhiteSpace($name)) { continue }; "
        "  $r = $el.Current.BoundingRectangle; "
        "  if ($r.Width -le 2 -or $r.Height -le 2) { continue }; "
        "  $out += @{ name = $name.Trim(); control_type = $ct.Replace('ControlType.',''); "
        "    bounds = @([int]$r.Left, [int]$r.Top, [int]$r.Right, [int]$r.Bottom) } "
        "}; "
        "$out | ConvertTo-Json -Compress -Depth 3"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        raw = (proc.stdout or "").strip()
        if proc.returncode != 0 or not raw:
            return []
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return [parsed]
        return parsed if isinstance(parsed, list) else []
    except Exception:
        logger.debug("Windows UIA element listing failed", exc_info=True)
        return []


def compute_scaled_size(
    raw_width: int, raw_height: int, max_width: int
) -> tuple[int, int]:
    """Compute `(width, height)` preserving aspect ratio within `max_width`."""
    if raw_width <= 0 or raw_height <= 0:
        raise ValueError(f"Invalid screen dimensions: {raw_width}x{raw_height}")
    if max_width <= 0 or raw_width <= max_width:
        return raw_width, raw_height
    ratio = max_width / float(raw_width)
    scaled_height = max(1, int(round(raw_height * ratio)))
    return max_width, scaled_height


class WindowsExecutor(Executor):
    """Controls the local Windows desktop using `mss` and `pyautogui`.

    Screenshots are optionally downscaled to `max_width` (default 1280 px).
    All coordinates passed to action methods are automatically scaled back to
    physical screen coordinates (including multi-monitor offsets).
    """

    name = "windows"

    def __init__(
        self,
        max_width: int = 1280,
        monitor_index: int = 1,
        *,
        mss_factory: Any | None = None,
        pyautogui_module: Any | None = None,
        active_window_fn: Any | None = None,
        control_inspector: Any | None = None,
        element_lister: Any | None = None,
        password_region_fn: Any | None = None,
        sleep_fn: Any | None = None,
        init_dpi: bool = True,
    ) -> None:
        self.max_width = max_width
        self.monitor_index = monitor_index
        self._mss_factory = mss_factory
        self._pyautogui = pyautogui_module
        self._active_window_fn = active_window_fn or get_windows_active_window_title
        self._control_inspector = control_inspector or inspect_windows_control_uia
        self._element_lister = element_lister or list_windows_elements_uia
        self._password_region_fn = password_region_fn or detect_password_regions_uia
        self._sleep_fn = sleep_fn or time.sleep

        # Coordinate mapping state updated on each screenshot / screen-size query
        self._origin_x = 0
        self._origin_y = 0
        self._raw_width = 0
        self._raw_height = 0
        self._scaled_width = 0
        self._scaled_height = 0

        if init_dpi:
            enable_dpi_awareness()

        # Configure pyautogui fail-safe immediately if a module was injected
        if self._pyautogui is not None:
            self._configure_pyautogui(self._pyautogui)

    def _get_pyautogui(self) -> Any:
        if self._pyautogui is None:
            import pyautogui  # Imported lazily so headless tests can mock it

            self._configure_pyautogui(pyautogui)
            self._pyautogui = pyautogui
        return self._pyautogui

    @staticmethod
    def _configure_pyautogui(pg: Any) -> None:
        # Fail-safe: slamming the mouse into any screen corner aborts execution.
        pg.FAILSAFE = True
        if not hasattr(pg, "PAUSE") or pg.PAUSE is None:
            pg.PAUSE = 0.05

    def _get_mss_factory(self) -> Any:
        if self._mss_factory is None:
            import mss

            self._mss_factory = mss.mss
        return self._mss_factory

    def _update_geometry(self, monitor: dict[str, int]) -> tuple[int, int, int, int]:
        raw_width = int(monitor["width"])
        raw_height = int(monitor["height"])
        origin_x = int(monitor.get("left", 0))
        origin_y = int(monitor.get("top", 0))
        scaled_width, scaled_height = compute_scaled_size(
            raw_width, raw_height, self.max_width
        )

        self._origin_x = origin_x
        self._origin_y = origin_y
        self._raw_width = raw_width
        self._raw_height = raw_height
        self._scaled_width = scaled_width
        self._scaled_height = scaled_height
        return raw_width, raw_height, scaled_width, scaled_height

    def _ensure_geometry(self) -> None:
        if self._raw_width > 0 and self._scaled_width > 0:
            return
        with self._get_mss_factory()() as sct:
            monitor = self._select_monitor(sct)
            self._update_geometry(monitor)

    def _select_monitor(self, sct: Any) -> dict[str, int]:
        monitors = sct.monitors
        if 0 <= self.monitor_index < len(monitors):
            return monitors[self.monitor_index]
        # Fall back to primary monitor (index 1) or combined virtual screen (index 0)
        fallback = 1 if len(monitors) > 1 else 0
        logger.warning(
            "Monitor index %s out of range (0..%s); falling back to %s",
            self.monitor_index,
            len(monitors) - 1,
            fallback,
        )
        return monitors[fallback]

    def to_screen_coords(self, x: int, y: int) -> tuple[int, int]:
        """Scale screenshot-space `(x, y)` back to real physical screen coords."""
        self._ensure_geometry()
        scale_x = self._raw_width / float(self._scaled_width)
        scale_y = self._raw_height / float(self._scaled_height)

        real_x = self._origin_x + int(round(x * scale_x))
        real_y = self._origin_y + int(round(y * scale_y))

        # Clamp strictly inside the target monitor bounds to prevent out-of-range moves
        min_x, max_x = self._origin_x, self._origin_x + self._raw_width - 1
        min_y, max_y = self._origin_y, self._origin_y + self._raw_height - 1
        real_x = max(min_x, min(max_x, real_x))
        real_y = max(min_y, min(max_y, real_y))
        return real_x, real_y

    def get_screen_size(self) -> tuple[int, int]:
        """Return `(width, height)` in the downscaled screenshot coordinate space."""
        with self._get_mss_factory()() as sct:
            monitor = self._select_monitor(sct)
            _, _, scaled_width, scaled_height = self._update_geometry(monitor)
        return scaled_width, scaled_height

    def screenshot(self) -> ScreenshotResult:
        """Capture the selected monitor as PNG, downscaled to `max_width`."""
        with self._get_mss_factory()() as sct:
            monitor = self._select_monitor(sct)
            raw_width, raw_height, scaled_width, scaled_height = self._update_geometry(
                monitor
            )
            sct_img = sct.grab(monitor)

        img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
        if (scaled_width, scaled_height) != (raw_width, raw_height):
            img = img.resize((scaled_width, scaled_height), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return ScreenshotResult(
            image_bytes=buf.getvalue(),
            width=scaled_width,
            height=scaled_height,
            raw_width=raw_width,
            raw_height=raw_height,
        )

    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        double: bool = False,
    ) -> None:
        btn = button.lower()
        if btn not in VALID_BUTTONS:
            raise ValueError(f"Invalid mouse button '{button}'. Choose from {sorted(VALID_BUTTONS)}.")
        sx, sy = self.to_screen_coords(x, y)
        pg = self._get_pyautogui()
        if double:
            pg.doubleClick(x=sx, y=sy, button=btn)
        else:
            pg.click(x=sx, y=sy, button=btn)

    def move(self, x: int, y: int) -> None:
        sx, sy = self.to_screen_coords(x, y)
        self._get_pyautogui().moveTo(x=sx, y=sy)

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        sx1, sy1 = self.to_screen_coords(x1, y1)
        sx2, sy2 = self.to_screen_coords(x2, y2)
        pg = self._get_pyautogui()
        pg.moveTo(x=sx1, y=sy1)
        pg.dragTo(x=sx2, y=sy2, duration=0.35, button="left")

    def type_text(self, text: str) -> None:
        if not text:
            return
        pg = self._get_pyautogui()
        # Handle newlines explicitly so multi-line text works reliably
        lines = text.split("\n")
        for idx, line in enumerate(lines):
            if line:
                pg.write(line, interval=0.01)
            if idx < len(lines) - 1:
                pg.press("enter")

    def press_key(self, key_or_combo: str) -> None:
        keys = normalize_key_combo(key_or_combo)
        pg = self._get_pyautogui()
        if len(keys) == 1:
            pg.press(keys[0])
        else:
            pg.hotkey(*keys)

    def scroll(self, x: int, y: int, dx: int = 0, dy: int = 0) -> None:
        sx, sy = self.to_screen_coords(x, y)
        pg = self._get_pyautogui()
        if dy:
            pg.scroll(int(dy), x=sx, y=sy)
        if dx and hasattr(pg, "hscroll"):
            pg.hscroll(int(dx), x=sx, y=sy)

    def wait(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("seconds must be non-negative")
        self._sleep_fn(seconds)

    def get_active_window_title(self) -> str:
        return str(self._active_window_fn() or "")

    def inspect_control(
        self, x: int | None = None, y: int | None = None
    ) -> ControlInfo | None:
        if x is not None and y is not None:
            sx, sy = self.to_screen_coords(x, y)
            return self._control_inspector(sx, sy)
        return self._control_inspector(None, None)

    def _to_screenshot_coords(self, screen_x: int, screen_y: int) -> tuple[int, int]:
        self._ensure_geometry()
        scale_x = self._scaled_width / float(self._raw_width)
        scale_y = self._scaled_height / float(self._raw_height)
        sx = int(round((screen_x - self._origin_x) * scale_x))
        sy = int(round((screen_y - self._origin_y) * scale_y))
        sx = max(0, min(self._scaled_width - 1, sx))
        sy = max(0, min(self._scaled_height - 1, sy))
        return sx, sy

    def list_elements(self, max_elements: int = 40) -> list[IndexedElement]:
        self._ensure_geometry()
        raw_items = self._element_lister(max_elements)
        elements: list[IndexedElement] = []
        for idx, item in enumerate(raw_items, start=1):
            b = item.get("bounds")
            if not isinstance(b, list) or len(b) != 4:
                continue
            x1, y1, x2, y2 = int(b[0]), int(b[1]), int(b[2]), int(b[3])
            cx_raw, cy_raw = (x1 + x2) // 2, (y1 + y2) // 2
            # Skip elements outside the active monitor
            if not (
                self._origin_x <= cx_raw < self._origin_x + self._raw_width
                and self._origin_y <= cy_raw < self._origin_y + self._raw_height
            ):
                continue
            cx, cy = self._to_screenshot_coords(cx_raw, cy_raw)
            elements.append(
                IndexedElement(
                    id=len(elements) + 1,
                    name=str(item.get("name", "")).strip(),
                    control_type=str(item.get("control_type", "")).strip(),
                    center_x=cx,
                    center_y=cy,
                    bounds=(x1, y1, x2, y2),
                )
            )
            if len(elements) >= max_elements:
                break
        return elements

    def get_password_regions(self) -> list[tuple[int, int, int, int]]:
        try:
            regions = self._password_region_fn()
            return list(regions) if regions else []
        except Exception:
            logger.debug("Password region lookup failed", exc_info=True)
            return []

    @property
    def geometry(self) -> tuple[int, int, int, int]:
        """Return `(origin_x, origin_y, raw_width, raw_height)` of the captured monitor."""
        self._ensure_geometry()
        return self._origin_x, self._origin_y, self._raw_width, self._raw_height

