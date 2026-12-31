"""Fast native Windows OS actions (open URL, launch app, focus/minimize/maximize window).

Used by both the 0-LLM instant fast-path router and as native tools for the LLM
so VoiceDesk doesn't waste 6+ screenshot turns blindly pressing Alt+Tab or clicking
address bars.
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import shutil
import subprocess
import sys
import webbrowser
from ctypes import wintypes
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# Friendly app name -> Windows launch command / executable
WINDOWS_APPS: dict[str, str] = {
    "notepad": "notepad.exe",
    "note pad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "chrome": "chrome",
    "google chrome": "chrome",
    "browser": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "firefox": "firefox",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "paint": "mspaint.exe",
    "ms paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "task manager": "taskmgr.exe",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "control panel": "control.exe",
    "wordpad": "write.exe",
    "snipping tool": "snippingtool.exe",
    "vscode": "code",
    "vs code": "code",
    "visual studio code": "code",
    "code": "code",
}

_COMMON_PATHS: dict[str, list[str]] = {
    "chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ],
    "msedge": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
    "firefox": [
        r"C:\Program Files\Mozilla Firefox\firefox.exe",
        r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
    ],
}

# Win32 window state constants
SW_RESTORE = 9
SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_SHOW = 5

_URL_SCHEME_RE = re.compile(r"^https?://", re.IGNORECASE)


def normalize_http_url(raw: str) -> str:
    """Normalize a bare domain like `'youtube.com'` to `'https://youtube.com'`.

    Rejects non-HTTP(S) schemes (e.g. `file://`, `javascript:`) for safety.
    """
    cleaned = raw.strip().strip("\"'.,;")
    if not cleaned:
        raise ValueError("URL cannot be empty.")

    if "://" in cleaned:
        parsed = urlparse(cleaned)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"Only http:// and https:// URLs are allowed (got '{raw}').")
        return cleaned

    if " " in cleaned or "." not in cleaned:
        raise ValueError(f"Not a valid web URL: '{raw}'.")

    candidate = f"https://{cleaned}"
    parsed = urlparse(candidate)
    if not parsed.netloc:
        raise ValueError(f"Not a valid web URL: '{raw}'.")
    return candidate


def open_url(url: str) -> str:
    """Open an http/https URL instantly in the default browser."""
    normalized = normalize_http_url(url)
    webbrowser.open(normalized, new=2)
    return f"Opened {normalized} in browser."


def launch_app(app_name: str) -> str:
    """Launch a known Windows app immediately without clicking through Start menu."""
    key = app_name.strip().lower()
    if key not in WINDOWS_APPS:
        raise ValueError(
            f"Unknown app '{app_name}'. Try one of: {', '.join(sorted(WINDOWS_APPS))}."
        )
    target = WINDOWS_APPS[key]

    if sys.platform != "win32":
        return f"Simulated launch of '{target}' (non-Windows)."

    # Handle URI schemes like `ms-settings:`
    if target.endswith(":"):
        os.startfile(target)  # type: ignore[attr-defined]
        return f"Launched {app_name}."

    # Resolve full executable path if known (faster & avoids PATH issues for Chrome/Edge)
    exe_path = shutil.which(target)
    if not exe_path and target in _COMMON_PATHS:
        for cand in _COMMON_PATHS[target]:
            if os.path.exists(cand):
                exe_path = cand
                break

    if exe_path:
        subprocess.Popen([exe_path], close_fds=True)
    else:
        os.startfile(target)  # type: ignore[attr-defined]
    return f"Launched {app_name}."


def _list_visible_windows() -> list[tuple[int, str]]:
    """Return `(hwnd, title)` pairs for all visible top-level Windows windows."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.windll.user32
    results: list[tuple[int, str]] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if title:
            results.append((int(hwnd), title))
        return True

    user32.EnumWindows(EnumWindowsProc(_callback), 0)
    return results


def find_window_by_title(title_query: str) -> tuple[int, str] | None:
    """Find the best visible window matching `title_query` (case-insensitive substring)."""
    query = title_query.strip().lower()
    if not query:
        return None
    windows = _list_visible_windows()
    # Exact/prefix match first, then substring match; avoid matching our own tiny blank overlays
    for hwnd, title in windows:
        if title.lower() == query:
            return hwnd, title
    for hwnd, title in windows:
        if query in title.lower():
            return hwnd, title
    return None


def focus_window(title_query: str) -> str:
    """Bring the matching window straight to the foreground (no blind Alt+Tab)."""
    if sys.platform != "win32":
        return f"Simulated focus on '{title_query}' (non-Windows)."

    match = find_window_by_title(title_query)
    if not match:
        raise ValueError(f"No open window matching '{title_query}' found.")

    hwnd, title = match
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        user32.ShowWindow(hwnd, SW_SHOW)

    # Brief Alt key tap lets Windows allow foreground transfer reliably
    try:
        user32.keybd_event(0x12, 0, 0, 0)  # ALT down
        user32.keybd_event(0x12, 0, 2, 0)  # ALT up
    except Exception:
        pass
    user32.SetForegroundWindow(hwnd)
    return f"Focused window '{title}'."


def minimize_window(title_query: str = "") -> str:
    """Minimize the matching window, or the currently active window if blank."""
    if sys.platform != "win32":
        return f"Simulated minimize '{title_query or 'active'}' (non-Windows)."

    user32 = ctypes.windll.user32
    if title_query.strip():
        match = find_window_by_title(title_query)
        if not match:
            raise ValueError(f"No open window matching '{title_query}' found.")
        hwnd, title = match
    else:
        hwnd = int(user32.GetForegroundWindow())
        if not hwnd:
            raise ValueError("No active window to minimize.")
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip() or "active window"

    user32.ShowWindow(hwnd, SW_MINIMIZE)
    return f"Minimized '{title}'."


def maximize_window(title_query: str = "") -> str:
    """Maximize the matching window, or the currently active window if blank."""
    if sys.platform != "win32":
        return f"Simulated maximize '{title_query or 'active'}' (non-Windows)."

    user32 = ctypes.windll.user32
    if title_query.strip():
        match = find_window_by_title(title_query)
        if not match:
            raise ValueError(f"No open window matching '{title_query}' found.")
        hwnd, title = match
    else:
        hwnd = int(user32.GetForegroundWindow())
        if not hwnd:
            raise ValueError("No active window to maximize.")
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip() or "active window"

    user32.ShowWindow(hwnd, SW_MAXIMIZE)
    return f"Maximized '{title}'."


_FOLDER_SHELL_TARGETS = {
    "downloads": "shell:Downloads",
    "documents": "shell:Personal",
    "desktop": "shell:Desktop",
    "pictures": "shell:My Pictures",
    "photos": "shell:My Pictures",
    "music": "shell:My Music",
    "videos": "shell:My Video",
}


def open_folder(folder_name: str) -> str:
    """Open a common Windows user folder (Downloads, Documents, Desktop, Pictures, etc.)."""
    key = folder_name.strip().lower().rstrip("s")
    target_key = folder_name.strip().lower()
    if target_key not in _FOLDER_SHELL_TARGETS:
        target_key = key + "s" if (key + "s") in _FOLDER_SHELL_TARGETS else target_key
    if target_key not in _FOLDER_SHELL_TARGETS:
        raise ValueError(f"Unknown folder '{folder_name}'.")
    target = _FOLDER_SHELL_TARGETS[target_key]
    if sys.platform != "win32":
        return f"Simulated opening folder '{target_key}' (non-Windows)."
    subprocess.Popen(["explorer.exe", target], close_fds=True)
    return f"Opened {target_key.title()} folder."


def adjust_brightness(delta: int = 10) -> str:
    """Adjust laptop screen brightness by `delta` (-100..100) via Windows WMI."""
    step = max(-50, min(50, int(delta)))
    if sys.platform != "win32":
        return f"Simulated brightness change {step:+d}% (non-Windows)."
    ps_cmd = (
        "$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction SilentlyContinue; "
        "if (-not $m) { Write-Output 'UNSUPPORTED'; exit 0 }; "
        f"$next = [Math]::Max(0, [Math]::Min(100, [int]$m.CurrentBrightness + ({step}))); "
        "Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | "
        "Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{ Timeout = 1; Brightness = $next } | Out-Null; "
        "Write-Output $next"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    out = (proc.stdout or "").strip()
    if out == "UNSUPPORTED" or proc.returncode != 0:
        raise RuntimeError("Brightness adjustment is not supported on this display (external desktop monitor).")
    return f"Adjusted brightness to {out}%."
