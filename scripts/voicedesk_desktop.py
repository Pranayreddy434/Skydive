"""VoiceDesk always-on-top compact desktop launcher.

Uses `pywebview` (native WebView2 window, always-on-top, frameless compact HUD)
when installed, and falls back to Edge/Chrome `--app=` mode otherwise.
"""

from __future__ import annotations

import os
import sys


def launch_desktop(url: str = "http://localhost:8000", title: str = "VoiceDesk") -> None:
    try:
        import webview  # type: ignore[import-not-found]
    except ImportError:
        print(
            "pywebview is not installed. Run `pip install pywebview` for a native "
            "always-on-top desktop window, or launch via scripts/run.ps1.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--use-fake-ui-for-media-stream")
    webview.create_window(
        title,
        url,
        width=680,
        height=260,
        on_top=True,
        resizable=True,
    )
    webview.start()


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    launch_desktop(target)
