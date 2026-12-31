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

from .base import ControlInfo, Executor, IndexedElement, ScreenshotResult, WindowSnapshot
from app.safety.privacy import detect_password_regions_uia, detect_password_regions_uia_result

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


_WANTED_UIA_TYPES = {
    "ButtonControl": "Button",
    "HyperlinkControl": "Hyperlink",
    "MenuItemControl": "MenuItem",
    "EditControl": "Edit",
    "CheckBoxControl": "CheckBox",
    "RadioButtonControl": "RadioButton",
    "TabItemControl": "TabItem",
    "ComboBoxControl": "ComboBox",
    "ListItemControl": "ListItem",
}


def _rect_tuple(rect: Any) -> tuple[int, int, int, int] | None:
    if rect is None:
        return None
    try:
        x1, y1, x2, y2 = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        if x2 > x1 + 2 and y2 > y1 + 2:
            return (x1, y1, x2, y2)
    except Exception:
        pass
    return None


def capture_windows_snapshot_uia(
    max_elements: int = 40,
    *,
    uia_module: Any | None = None,
    max_nodes: int = 500,
) -> dict[str, Any]:
    """Read interactive elements, focused control, and password rects in ONE in-process UIA pass.

    Replaces slow PowerShell subprocess spawns (typically 10-30x faster per step).
    Returns `password_scan_ok=False` on error, node-limit hit, or unreadable control
    so callers fail closed instead of sending an unmasked screenshot to the cloud.
    """
    t0 = time.monotonic()
    if sys.platform != "win32" and uia_module is None:
        return {
            "elements": [],
            "focused_control": None,
            "password_regions": [],
            "password_scan_ok": False,
            "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

    def _walk(auto: Any) -> dict[str, Any]:
        fg = auto.GetForegroundControl()
        focused_info: ControlInfo | None = None
        try:
            foc = auto.GetFocusedControl()
            if foc is not None:
                focused_info = ControlInfo(
                    name=str(getattr(foc, "Name", "") or "").strip(),
                    control_type=_WANTED_UIA_TYPES.get(
                        str(getattr(foc, "ControlTypeName", "") or ""),
                        str(getattr(foc, "ControlTypeName", "") or "").replace("Control", ""),
                    ),
                    source="uia",
                    bounds=_rect_tuple(getattr(foc, "BoundingRectangle", None)),
                    is_password=bool(getattr(foc, "IsPassword", False)),
                )
        except Exception:
            focused_info = None

        elements: list[dict[str, Any]] = []
        password_regions: list[tuple[int, int, int, int]] = []
        password_scan_ok = True
        if fg is not None:
            stack = [fg]
            visited = 0
            while stack:
                if visited >= max_nodes:
                    logger.warning("Windows UIA snapshot hit node limit (%d); failing closed.", max_nodes)
                    password_scan_ok = False
                    break
                ctrl = stack.pop()
                visited += 1
                try:
                    is_pw = bool(ctrl.IsPassword)
                    bounds = _rect_tuple(ctrl.BoundingRectangle)
                    if is_pw and bounds is not None:
                        password_regions.append(bounds)
                    ct_name = str(ctrl.ControlTypeName or "")
                    short_type = _WANTED_UIA_TYPES.get(ct_name, "")
                    if (
                        len(elements) < max_elements
                        and short_type
                        and bounds is not None
                        and bool(ctrl.IsEnabled)
                    ):
                        name = str(ctrl.Name or "").strip()
                        if name or is_pw:
                            elements.append(
                                {
                                    "name": name,
                                    "control_type": short_type,
                                    "bounds": list(bounds),
                                    "is_password": is_pw,
                                }
                            )
                    children = ctrl.GetChildren()
                    if children:
                        stack.extend(children)
                except Exception:
                    logger.warning("Windows UIA snapshot could not read a control; failing closed.", exc_info=True)
                    password_scan_ok = False
                    break
        return {
            "elements": elements,
            "focused_control": focused_info,
            "password_regions": password_regions,
            "password_scan_ok": password_scan_ok,
            "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

    try:
        auto = uia_module
        if auto is None:
            import uiautomation as auto  # type: ignore[no-redef]
        init_ctx = getattr(auto, "UIAutomationInitializerInThread", None)
        if init_ctx is not None:
            with init_ctx():
                return _walk(auto)
        return _walk(auto)
    except Exception:
        logger.warning("In-process Windows UIA snapshot failed (fail-closed)", exc_info=True)
        return {
            "elements": [],
            "focused_control": None,
            "password_regions": [],
            "password_scan_ok": False,
            "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }


def inspect_windows_control_uia(
    screen_x: int | None = None,
    screen_y: int | None = None,
    *,
    timeout: float = 2.0,
    uia_module: Any | None = None,
) -> ControlInfo | None:
    """Query the real control under `(screen_x, screen_y)` or keyboard focus via in-process UIA."""
    if sys.platform != "win32" and uia_module is None:
        return None

    def _query(auto: Any) -> ControlInfo | None:
        if screen_x is not None and screen_y is not None:
            ctrl = auto.ControlFromPoint(int(screen_x), int(screen_y))
        else:
            ctrl = auto.GetFocusedControl()
        if ctrl is None:
            return None
        ct_raw = str(getattr(ctrl, "ControlTypeName", "") or "")
        return ControlInfo(
            name=str(getattr(ctrl, "Name", "") or "").strip(),
            control_type=_WANTED_UIA_TYPES.get(ct_raw, ct_raw.replace("Control", "")),
            source="uia",
            bounds=_rect_tuple(getattr(ctrl, "BoundingRectangle", None)),
            is_password=bool(getattr(ctrl, "IsPassword", False)),
        )

    try:
        auto = uia_module
        if auto is None:
            import uiautomation as auto  # type: ignore[no-redef]
        init_ctx = getattr(auto, "UIAutomationInitializerInThread", None)
        if init_ctx is not None:
            with init_ctx():
                return _query(auto)
        return _query(auto)
    except Exception:
        logger.debug("In-process Windows UIA control inspection failed", exc_info=True)
        return None


def list_windows_elements_uia(max_elements: int = 40, *, timeout: float = 2.5) -> list[dict[str, Any]]:
    """List visible interactive controls inside the foreground window via in-process UIA."""
    return capture_windows_snapshot_uia(max_elements=max_elements)["elements"]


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
        snapshot_fn: Any | None = None,
        sleep_fn: Any | None = None,
        init_dpi: bool = True,
    ) -> None:
        self.max_width = max_width
        self.monitor_index = monitor_index
        self._mss_factory = mss_factory
        self._pyautogui = pyautogui_module
        self._active_window_fn = active_window_fn or get_windows_active_window_title
        self._control_inspector = control_inspector or inspect_windows_control_uia
        self._element_lister = element_lister
        self._password_region_fn = password_region_fn
        self._snapshot_fn = snapshot_fn or capture_windows_snapshot_uia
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

    def _convert_raw_elements(self, raw_items: list[dict[str, Any]], max_elements: int) -> list[IndexedElement]:
        elements: list[IndexedElement] = []
        for item in raw_items:
            b = item.get("bounds")
            if not isinstance(b, list) or len(b) != 4:
                continue
            x1, y1, x2, y2 = int(b[0]), int(b[1]), int(b[2]), int(b[3])
            cx_raw, cy_raw = (x1 + x2) // 2, (y1 + y2) // 2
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
                    is_password=bool(item.get("is_password", False)),
                )
            )
            if len(elements) >= max_elements:
                break
        return elements

    def list_elements(self, max_elements: int = 40) -> list[IndexedElement]:
        self._ensure_geometry()
        raw_items = self._element_lister(max_elements) if self._element_lister else list_windows_elements_uia(max_elements)
        return self._convert_raw_elements(raw_items, max_elements)

    def get_password_regions(self) -> list[tuple[int, int, int, int]]:
        if self._password_region_fn is not None:
            regions = self._password_region_fn()
            return list(regions) if regions else []
        regions, _ = detect_password_regions_uia_result()
        return regions

    def capture_ui_snapshot(self, max_elements: int = 40) -> WindowSnapshot:
        """Read elements, focused control, and password regions in one in-process UIA pass."""
        self._ensure_geometry()
        t0 = time.monotonic()
        active_window = self.get_active_window_title()
        # Honor injected test hooks cleanly if provided
        if self._element_lister is not None or self._password_region_fn is not None:
            elements = self.list_elements(max_elements)
            focused = self.inspect_control()
            pw_ok = True
            try:
                pw_regions = self.get_password_regions()
            except Exception:
                pw_regions = []
                pw_ok = False
            return WindowSnapshot(
                elements=elements,
                focused_control=focused,
                password_regions=pw_regions,
                password_scan_ok=pw_ok,
                active_window=active_window,
                duration_ms=round((time.monotonic() - t0) * 1000.0, 1),
            )

        snap = self._snapshot_fn(max_elements)
        elements = self._convert_raw_elements(list(snap.get("elements") or []), max_elements)
        return WindowSnapshot(
            elements=elements,
            focused_control=snap.get("focused_control"),
            password_regions=list(snap.get("password_regions") or []),
            password_scan_ok=bool(snap.get("password_scan_ok", False)),
            active_window=active_window,
            duration_ms=float(snap.get("duration_ms", round((time.monotonic() - t0) * 1000.0, 1))),
        )

    @property
    def geometry(self) -> tuple[int, int, int, int]:
        """Return `(origin_x, origin_y, raw_width, raw_height)` of the captured monitor."""
        self._ensure_geometry()
        return self._origin_x, self._origin_y, self._raw_width, self._raw_height

