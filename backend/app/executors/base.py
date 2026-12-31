"""Abstract Executor interface shared by all VoiceDesk targets."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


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

