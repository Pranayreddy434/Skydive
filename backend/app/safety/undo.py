"""Honest Undo classification for VoiceDesk actions.

Only actions that can truly be reversed safely are marked `undoable=True`.
Everything else is explicitly labeled `"Not undoable"`.
"""

from __future__ import annotations

from typing import Any


def classify_undo(
    action: str,
    args: dict[str, Any] | None = None,
    *,
    executor_name: str = "windows",
    active_window: str = "",
) -> dict[str, Any]:
    """Return honest undo metadata for one executed step."""
    params = args or {}
    act = (action or "").strip().lower()
    is_windows = executor_name.lower() == "windows"

    if act == "type_text" and is_windows and str(params.get("text", "")):
        return {
            "undoable": True,
            "undo_action": "press_key",
            "undo_args": {"key_or_combo": "ctrl+z"},
            "label": "Undo typing (Ctrl+Z)",
        }

    if act == "minimize_window" and is_windows:
        title = str(params.get("title_query", "") or active_window).strip()
        if title:
            return {
                "undoable": True,
                "undo_action": "focus_window",
                "undo_args": {"title_query": title},
                "label": f"Restore '{title}' window",
            }
        return {
            "undoable": False,
            "label": "Not undoable (window title unknown)",
        }

    if act == "maximize_window":
        return {
            "undoable": False,
            "label": "Not undoable (previous window size not recorded)",
        }

    if act in {"click", "double_click", "click_element", "drag", "press_key"}:
        return {
            "undoable": False,
            "label": "Not undoable (UI side effect cannot be safely reversed)",
        }

    if act in {"open_url", "launch_app", "focus_window"}:
        return {
            "undoable": False,
            "label": "Not undoable",
        }

    return {
        "undoable": False,
        "label": "Not undoable",
    }
