"""Abstract Executor interface shared by all VoiceDesk targets."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ScreenshotResult:
    """PNG screenshot plus coordinate-space dimensions.

    `width` and `height` are the dimensions of the returned PNG image (which may
    be downscaled for token efficiency). Action coordinates passed into the
    executor use this same `(width, height)` coordinate space.

    `raw_width` and `raw_height` are the physical screen dimensions in pixels.
    """

    image_bytes: bytes
    width: int
    height: int
    raw_width: int
    raw_height: int


@dataclass(frozen=True)
class ControlInfo:
    """Metadata describing the real UI control under a click point or keyboard focus."""

    name: str = ""
    control_type: str = ""
    source: str = ""  # e.g. "uia", "uiautomator"
    bounds: tuple[int, int, int, int] | None = None  # (x1, y1, x2, y2) in raw pixels
    is_password: bool = False

    @property
    def is_identified(self) -> bool:
        """True if at least a non-empty name or control type was detected."""
        return bool(self.name.strip() or self.control_type.strip() or self.is_password)


@dataclass(frozen=True)
class IndexedElement:
    """Interactive on-screen control indexed for `click_element(id)`."""

    id: int
    name: str
    control_type: str
    center_x: int  # In screenshot coordinate space
    center_y: int  # In screenshot coordinate space
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    is_password: bool = False

    def to_control_info(self, source: str = "") -> ControlInfo:
        return ControlInfo(
            name=self.name,
            control_type=self.control_type,
            source=source,
            bounds=self.bounds,
            is_password=self.is_password,
        )

    def format_line(self) -> str:
        label = self.name or "(unnamed)"
        suffix = " [PASSWORD]" if self.is_password else ""
        return f"[{self.id}] {self.control_type or 'Control'} \"{label}\" ({self.center_x}, {self.center_y}){suffix}"


@dataclass(frozen=True)
class WindowSnapshot:
    """Single-pass UI snapshot reused for element targeting, safety, and password masking."""

    elements: list[IndexedElement] = field(default_factory=list)
    focused_control: ControlInfo | None = None
    password_regions: list[tuple[int, int, int, int]] = field(default_factory=list)
    password_scan_ok: bool = True
    active_window: str = ""
    duration_ms: float = 0.0


class Executor(ABC):
    """Contract for executing GUI actions on a target OS or device."""

    name: str = "base"

    @abstractmethod
    def screenshot(self) -> ScreenshotResult:
        """Capture the screen and return PNG bytes with width and height."""

    @abstractmethod
    def click(
        self,
        x: int,
        y: int,
        button: str = "left",
        double: bool = False,
    ) -> None:
        """Click at `(x, y)` in screenshot coordinate space."""

    @abstractmethod
    def move(self, x: int, y: int) -> None:
        """Move the pointer to `(x, y)` in screenshot coordinate space."""

    @abstractmethod
    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        """Drag from `(x1, y1)` to `(x2, y2)` in screenshot coordinate space."""

    @abstractmethod
    def type_text(self, text: str) -> None:
        """Type the given text string into the focused control."""

    @abstractmethod
    def press_key(self, key_or_combo: str) -> None:
        """Press a single key or combo (for example `"enter"`, `"ctrl+c"`)."""

    @abstractmethod
    def scroll(self, x: int, y: int, dx: int = 0, dy: int = 0) -> None:
        """Scroll at `(x, y)`. Positive `dy` scrolls up; negative scrolls down."""

    @abstractmethod
    def wait(self, seconds: float) -> None:
        """Pause execution for the given number of seconds."""

    def get_screen_size(self) -> tuple[int, int]:
        """Return `(width, height)` in the coordinate space used by `click()`.

        Subclasses can override this to avoid taking a full screenshot.
        """
        shot = self.screenshot()
        return shot.width, shot.height

    def get_active_window_title(self) -> str:
        """Return the active window/app title for safety blocklist checks."""
        return ""

    def inspect_control(
        self, x: int | None = None, y: int | None = None
    ) -> ControlInfo | None:
        """Inspect the real UI control at `(x, y)` (screenshot coords) or keyboard focus.

        Subclasses implement this via Windows UI Automation or Android `uiautomator dump`.
        Returns `None` when the element cannot be identified.
        """
        return None

    def list_elements(self, max_elements: int = 40) -> list[IndexedElement]:
        """Return a numbered list of interactive on-screen elements for `click_element(id)`.

        Coordinates are in the same screenshot coordinate space used by `click()`.
        """
        return []

    def get_password_regions(self) -> list[tuple[int, int, int, int]]:
        """Return physical-screen `(x1, y1, x2, y2)` rects for visible password fields."""
        return []

    def capture_ui_snapshot(self, max_elements: int = 40) -> WindowSnapshot:
        """Capture elements, focused control, and password regions in one pass when supported.

        Subclasses override this to avoid multiple expensive UIA / ADB tree dumps per step.
        """
        elements = self.list_elements(max_elements=max_elements)
        focused = self.inspect_control()
        password_scan_ok = True
        try:
            pw_regions = self.get_password_regions()
        except Exception:
            pw_regions = []
            password_scan_ok = False
        return WindowSnapshot(
            elements=elements,
            focused_control=focused,
            password_regions=pw_regions,
            password_scan_ok=password_scan_ok,
            active_window=self.get_active_window_title(),
        )

    def launch_app(self, app_name: str) -> str:
        """Optional native app launcher (implemented by AndroidAdbExecutor)."""
        raise NotImplementedError(f"{self.name} executor does not implement launch_app directly.")
