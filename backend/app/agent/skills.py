"""Per-app skill hints injected into the system prompt (Chrome, WhatsApp, Excel, File Explorer)."""

from __future__ import annotations

APP_SKILLS: list[tuple[tuple[str, ...], str, str]] = [
    (
        ("chrome", "edge", "firefox", "brave"),
        "Browser",
        (
            "- Prefer `open_url` to navigate directly instead of clicking address bars.\n"
            "- Shortcuts: `ctrl+l` focuses address bar, `ctrl+t` opens new tab, `ctrl+w` closes tab, `ctrl+f` finds text on page.\n"
            "- Verify the page tab title changed before clicking inside a freshly opened site."
        ),
    ),
    (
        ("whatsapp",),
        "WhatsApp",
        (
            "- Shortcuts: `ctrl+f` searches chats/contacts, `ctrl+n` starts a new chat.\n"
            "- Clicking Send or pressing Enter sends a real message — ALWAYS stop for user confirmation before sending."
        ),
    ),
    (
        ("excel", "libreoffice calc", "google sheets"),
        "Excel / Spreadsheet",
        (
            "- Shortcuts: `ctrl+g` jumps to a cell (e.g., B12), `tab` moves right, `enter` confirms cell and moves down, `ctrl+s` saves.\n"
            "- Prefer typing formulas (`=SUM(A1:A5)`) via `type_text` after focusing the target cell."
        ),
    ),
    (
        ("file explorer", "explorer", "this pc", "files"),
        "File Explorer",
        (
            "- Shortcuts: `ctrl+l` focuses path bar, `ctrl+f` searches folder, `f2` renames selected item, `ctrl+shift+n` creates new folder.\n"
            "- Pressing Delete or Shift+Delete deletes files — ALWAYS require user confirmation first."
        ),
    ),
]


def get_app_skill_text(active_window: str) -> str:
    """Return compact skill guidance matching `active_window`, or empty string."""
    if not active_window:
        return ""
    lowered = active_window.lower()
    for keywords, title, body in APP_SKILLS:
        if any(kw in lowered for kw in keywords):
            return f"App skill ({title}):\n{body}"
    return ""
