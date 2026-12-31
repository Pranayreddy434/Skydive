"""Executor implementations for controlling desktop and mobile targets."""

from .android_adb_executor import AdbError, AndroidAdbExecutor
from .base import Executor, ScreenshotResult
from .windows_executor import WindowsExecutor

__all__ = [
    "AdbError",
    "AndroidAdbExecutor",
    "Executor",
    "ScreenshotResult",
    "WindowsExecutor",
]

