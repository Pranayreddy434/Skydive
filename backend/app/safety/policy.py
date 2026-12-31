"""Safety policy: app/window blocklist and sensitive-action confirmation rules."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from app.config import DEFAULT_BLOCKED_APPS

# Categories of sensitive actions that MUST be confirmed before executing.
SENSITIVE_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "delete_files",
        re.compile(
            r"\b(rm\s+-[rf]+|del\s+/[fqsa]|rmdir\s+/s|remove-item|format\s+[a-z]:|"
            r"delete\s+(file|folder|directory|all)|empty\s+recycle\s+bin|"
            r"permanently\s+delete)\b",
            re.IGNORECASE,
        ),
        "This action may delete files or folders.",
    ),
    (
        "install_uninstall",
        re.compile(
            r"\b(winget\s+(install|uninstall)|choco\s+(install|uninstall)|"
            r"pip\s+uninstall|msiexec|setup\.exe|uninstall\s+app|"
            r"install\s+software|adb\s+uninstall)\b",
            re.IGNORECASE,
        ),
        "This action may install or uninstall software.",
    ),
    (
        "send_message",
        re.compile(
            r"\b(send\s+(email|mail|message|dm|sms|reply)|submit\s+email|"
            r"confirm\s+send)\b",
            re.IGNORECASE,
        ),
        "This action sends a message or email to someone.",
    ),
    (
        "payment_purchase",
        re.compile(
            r"\b(pay\s+now|place\s+order|complete\s+purchase|buy\s+now|"
            r"checkout|confirm\s+payment|wire\s+transfer|send\s+money)\b",
            re.IGNORECASE,
        ),
        "This action may make a payment or purchase.",
    ),
    (
        "password_security",
        re.compile(
            r"\b(change\s+password|reset\s+password|disable\s+(firewall|defender|antivirus|2fa|mfa)|"
            r"turn\s+off\s+(firewall|defender|security)|net\s+user\s+|"
            r"security\s+settings|grant\s+admin|run\s+as\s+administrator)\b",
            re.IGNORECASE,
        ),
        "This action may change passwords or security settings.",
    ),
]

# Window title hints where pressing Enter/Ctrl+Enter could send a message or complete a purchase
_MESSAGING_WINDOW_HINTS = (
    "outlook",
    "gmail",
    "mail",
    "thunderbird",
    "slack",
    "discord",
    "teams",
    "whatsapp",
    "telegram",
    "messages",
    "signal",
)

_DANGEROUS_KEY_COMBOS = {
    "shift+delete": ("delete_files", "Shift+Delete permanently deletes files without using the Recycle Bin."),
    "shift+del": ("delete_files", "Shift+Delete permanently deletes files without using the Recycle Bin."),
}

_SEND_KEY_COMBOS = {"ctrl+enter", "ctrl+return", "alt+s"}

# Read-only actions that never mutate system state
READ_ONLY_ACTIONS = {"screenshot", "take_screenshot", "get_screen_size", "wait"}


@dataclass(frozen=True)
class PolicyDecision:
    """Result of evaluating a proposed action against `SafetyPolicy`."""

    allowed: bool
    blocked: bool = False
    requires_confirmation: bool = False
    category: str = ""
    reason: str = ""


class SafetyPolicy:
    """Checks every executor / MCP action against blocklist and confirmation rules."""

    def __init__(self, blocked_apps: Iterable[str] | None = None) -> None:
        if blocked_apps is None:
            blocked_apps = DEFAULT_BLOCKED_APPS.split(",")
        self.blocked_apps: list[str] = [
            app.strip().lower() for app in blocked_apps if app and app.strip()
        ]

    def is_window_blocked(self, window_title: str) -> str | None:
        """Return the matching blocklist entry if `window_title` is forbidden."""
        if not window_title:
            return None
        lowered = window_title.lower()
        for entry in self.blocked_apps:
            if entry in lowered:
                return entry
        return None

    def evaluate(
        self,
        action_name: str,
        params: dict[str, Any] | None = None,
        *,
        active_window: str = "",
        reason: str = "",
        confirmed: bool = False,
    ) -> PolicyDecision:
        """Evaluate whether `action_name` may execute right now.

        Returns:
          - `blocked=True, allowed=False` if the active window matches the blocklist.
          - `requires_confirmation=True, allowed=False` if the action is sensitive
            and `confirmed` is False.
          - `allowed=True` otherwise.
        """
        params = params or {}
        action_lower = action_name.strip().lower()

        if action_lower in READ_ONLY_ACTIONS:
            return PolicyDecision(allowed=True)

        # 1. Hard blocklist: never interact with blocked apps (password managers, banks, etc.)
        matched_app = self.is_window_blocked(active_window)
        if matched_app:
            return PolicyDecision(
                allowed=False,
                blocked=True,
                category="blocked_app",
                reason=(
                    f"Blocked by safety policy: active window '{active_window}' "
                    f"matches blocklist entry '{matched_app}'."
                ),
            )

        # Also block if the user/model reason explicitly targets a blocked app name
        text_blobs = [str(reason or "")]
        if "text" in params and params["text"]:
            text_blobs.append(str(params["text"]))
        combined_text = " ".join(text_blobs).strip()

        # 2. Check dangerous key combos
        if action_lower == "press_key":
            combo = str(params.get("key_or_combo", "")).strip().lower().replace(" ", "")
            if combo in _DANGEROUS_KEY_COMBOS:
                cat, msg = _DANGEROUS_KEY_COMBOS[combo]
                return self._confirm_or_allow(cat, msg, confirmed)
            if combo in _SEND_KEY_COMBOS and self._is_messaging_window(active_window):
                return self._confirm_or_allow(
                    "send_message",
                    f"Pressing '{combo}' inside '{active_window}' may send a message or email.",
                    confirmed,
                )

        # 3. Check sensitive intent patterns in typed text and stated reason
        if combined_text:
            for category, pattern, explanation in SENSITIVE_PATTERNS:
                if pattern.search(combined_text):
                    return self._confirm_or_allow(category, explanation, confirmed)

        return PolicyDecision(allowed=True)

    @staticmethod
    def _is_messaging_window(window_title: str) -> bool:
        if not window_title:
            return False
        lowered = window_title.lower()
        return any(hint in lowered for hint in _MESSAGING_WINDOW_HINTS)

    @staticmethod
    def _confirm_or_allow(
        category: str, explanation: str, confirmed: bool
    ) -> PolicyDecision:
        if confirmed:
            return PolicyDecision(
                allowed=True,
                requires_confirmation=False,
                category=category,
                reason=f"User confirmed sensitive action ({category}).",
            )
        return PolicyDecision(
            allowed=False,
            requires_confirmation=True,
            category=category,
            reason=f"Confirmation required ({category}): {explanation}",
        )

