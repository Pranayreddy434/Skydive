"""Safety policy: app/window blocklist, multilingual confirmation rules, and control inspection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from app.config import DEFAULT_BLOCKED_APPS
from app.executors.base import ControlInfo

# Multilingual sensitive-action patterns (English, Telugu script/romanised, Hindi script/romanised).
# Evaluated against:
#   - the real UI control under the click/focus (`target_control.name`)
#   - typed text (`params["text"]`)
#   - the model's stated `reason` (never relied on alone!)
SENSITIVE_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "delete_files",
        re.compile(
            r"("
            r"\b(rm\s+-[rf]+|del\s+/[fqsa]|rmdir\s+/s|remove-item|format\s+[a-z]:|"
            r"delete|empty\s+recycle\s+bin|permanently\s+delete|move\s+to\s+trash|"
            r"erase\s+file|remove\s+file|remove\s+folder)\b|"
            # Telugu (script + romanised)
            r"తొలగించ|డిలీట్|\b(tolaginchu|tolaginchandi|delete\s+chey|delete\s+cheyandi)\b|"
            # Hindi (script + romanised)
            r"मिटाएं|मिटाओ|हटाएं|हटाओ|डिलीट|\b(hatao|hataye|hatayein|mita\s*do|mitao|delete\s+karo|delete\s+kare)\b"
            r")",
            re.IGNORECASE,
        ),
        "This action may delete files or folders.",
    ),
    (
        "install_uninstall",
        re.compile(
            r"("
            r"\b(winget\s+(install|uninstall)|choco\s+(install|uninstall)|"
            r"pip\s+uninstall|msiexec|setup\.exe|uninstall|install\s+software|"
            r"adb\s+(install|uninstall))\b|"
            # Telugu
            r"ఇన్‌స్టాల్|అన్‌ఇన్‌స్టాల్|"
            # Hindi
            r"इंस्टॉल|अनइंस्टॉल"
            r")",
            re.IGNORECASE,
        ),
        "This action may install or uninstall software.",
    ),
    (
        "send_message",
        re.compile(
            r"("
            r"\b(send|send\s+(email|mail|message|dm|sms|reply|now)|submit\s+email|"
            r"confirm\s+send|post\s+message)\b|"
            # Telugu (script + romanised)
            r"పంపండి|పంపు|సందేశం\s+పంప|\b(pampandi|pampu|pampinchu|pampinchandi|send\s+chey|send\s+cheyandi)\b|"
            # Hindi (script + romanised)
            r"भेजें|भेजो|संदेश\s+भेज|\b(bhejo|bhejein|bhejna|send\s+karo|send\s+kare|bhej\s+do)\b"
            r")",
            re.IGNORECASE,
        ),
        "This action sends a message or email to someone.",
    ),
    (
        "payment_purchase",
        re.compile(
            r"("
            r"\b(pay|pay\s+now|proceed|proceed\s+to\s+(?:buy|pay|checkout)|transfer|upi\s+transfer|"
            r"place\s+(?:your\s+)?order|complete\s+purchase|buy\s+now|"
            r"checkout|confirm\s+payment|confirm\s+transfer|"
            r"wire\s+transfer|send\s+money|make\s+payment|submit\s+order|authorize\s+payment)\b|"
            # Telugu (script + romanised)
            r"చెల్లించండి|చెల్లించు|ఆర్డర్|కొనుగోలు|కొనండి|ట్రాన్స్‌ఫర్|బదిలీ|\b(chellinchandi|chellinchu|pay\s+cheyandi|pay\s+chey|order\s+pettandi|konandi|konu|transfer\s+chey)\b|"
            # Hindi (script + romanised)
            r"भुगतान|पे\s+करें|ऑर्डर|खरीदें|खरीदो|ट्रांसफर|भेजें\s+पैसे|\b(bhugtan|paise\s+bhejo|pay\s+karo|pay\s+kare|order\s+kare|order\s+karo|order\s+lagao|kharido|kharidein|transfer\s+karo|aage\s+badhein)\b"
            r")",
            re.IGNORECASE,
        ),
        "This action may make a payment, transfer, or purchase.",
    ),
    (
        "password_security",
        re.compile(
            r"("
            r"\b(change\s+password|reset\s+password|disable\s+(firewall|defender|antivirus|2fa|mfa)|"
            r"turn\s+off\s+(firewall|defender|security)|net\s+user\s+|"
            r"security\s+settings|grant\s+admin|run\s+as\s+administrator|change\s+pin)\b|"
            # Telugu
            r"పాస్‌వర్డ్\s+మార్చ|\b(password\s+marchu|password\s+marchandi)\b|"
            # Hindi
            r"पासवर्ड\s+बदल|\b(password\s+badlo|password\s+badlein)\b"
            r")",
            re.IGNORECASE,
        ),
        "This action may change passwords or security settings.",
    ),
]

# Risky window hints where actions require real control verification (or fail-safe confirmation)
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

_SHOPPING_WINDOW_HINTS = (
    "amazon",
    "flipkart",
    "myntra",
    "ebay",
    "shopify",
    "stripe",
    "razorpay",
    "paytm",
    "phonepe",
    "gpay",
    "google pay",
    "bhim",
    "upi",
    "netbanking",
    "net banking",
    "neft",
    "rtgs",
    "imps",
    "checkout",
    "cart",
    "payment",
    "billing",
    "wallet",
    "bank",
)

# Secret fields VoiceDesk must NEVER type into (passwords, OTPs, UPI PINs, CVV).
_SECRET_INPUT_RE = re.compile(
    r"("
    r"\b(password|passwd|passcode|otp|one[\s\-]?time\s+password|verification\s+code|"
    r"upi\s*pin|m[\s\-]?pin|atm\s*pin|card\s*pin|security\s+code|cvv|cvc)\b|"
    r"పాస్‌వర్డ్|ఓటీపీ|పిన్|"
    r"पासवर्ड|ओटीपी|पिन"
    r")",
    re.IGNORECASE,
)

# State-changing actions in payment/banking contexts that always require confirmation.
_PAYMENT_STATE_CHANGE_ACTIONS = {"click", "double_click", "click_element", "press_key", "type_text", "drag"}
_PAYMENT_COMMIT_KEYS = {"enter", "return", "space", " ", "ctrl+enter", "ctrl+return"}

_FILE_MANAGER_WINDOW_HINTS = (
    "file explorer",
    "explorer",
    "program manager",  # Windows Desktop
    "files",
    "my computer",
    "this pc",
)

_DANGEROUS_KEY_COMBOS = {
    "shift+delete": ("delete_files", "Shift+Delete permanently deletes files without using the Recycle Bin."),
    "shift+del": ("delete_files", "Shift+Delete permanently deletes files without using the Recycle Bin."),
}

_DELETE_KEYS = {"delete", "del"}
_SEND_KEY_COMBOS = {"enter", "return", "space", "ctrl+enter", "ctrl+return", "alt+s"}

# Read-only actions that never mutate system state
READ_ONLY_ACTIONS = {"screenshot", "take_screenshot", "get_screen_size", "wait"}

# Window/app actions whose labels are checked against blocklist only
_SAFE_CLICK_ACTIONS = {"click", "double_click"}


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
        target_control: ControlInfo | None = None,
    ) -> PolicyDecision:
        """Evaluate whether `action_name` may execute right now.

        Does NOT rely only on the model's `reason`. Also inspects:
          - `target_control` (real UI element name/type from UIA or `uiautomator dump`)
          - `active_window` context + key presses (Enter in WhatsApp, Delete in Explorer)
          - fails safe (requires confirmation) if a risky context is active and the
            target control cannot be identified.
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

        control_name = (target_control.name if target_control else "") or ""
        control_type = (target_control.control_type if target_control else "") or ""
        control_is_password = bool(target_control and target_control.is_password)
        control_identified = bool(target_control and target_control.is_identified)

        # 1b. Hard hand-off rule: NEVER type passwords, OTPs, or UPI PINs!
        if action_lower == "type_text":
            secret_blob = f"{control_name} {reason or ''}".strip()
            if control_is_password or (secret_blob and _SECRET_INPUT_RE.search(secret_blob)):
                return PolicyDecision(
                    allowed=False,
                    blocked=True,
                    category="secret_handoff",
                    reason=(
                        "Handed off to user: VoiceDesk never types passwords, OTPs, or UPI PINs. "
                        "Please type it directly yourself."
                    ),
                )

        # 2. Check real control name FIRST (independent of what the model claimed in `reason`)
        if control_name:
            # Bare "Send" / "Pay" / "Proceed" / "Transfer" / "Delete" / "Order" inside any UI control label
            for category, pattern, explanation in SENSITIVE_PATTERNS:
                if pattern.search(control_name):
                    return self._confirm_or_allow(
                        category,
                        f"Target control '{control_name}' ({control_type or 'control'}): {explanation}",
                        confirmed,
                    )

        # 2b. Strict payment/banking/shopping context rule: confirm EVERY state-changing
        # action (including Enter and Space, even if the target control is unreadable).
        if self._is_shopping_window(active_window) and action_lower in _PAYMENT_STATE_CHANGE_ACTIONS:
            if action_lower == "press_key":
                raw_k = str(params.get("key_or_combo", ""))
                combo = "space" if raw_k == " " else raw_k.strip().lower()
                if combo in _PAYMENT_COMMIT_KEYS or not control_identified:
                    return self._confirm_or_allow(
                        "payment_purchase",
                        f"Pressing '{combo}' inside payment/shopping window '{active_window}' may submit a payment or order.",
                        confirmed,
                    )
            else:
                return self._confirm_or_allow(
                    "payment_purchase",
                    f"Action '{action_lower}' inside payment/shopping window '{active_window}' requires confirmation.",
                    confirmed,
                )

        # 3. Check key combos & context-sensitive single keys
        if action_lower == "press_key":
            raw_combo = str(params.get("key_or_combo", ""))
            combo = "space" if raw_combo == " " else raw_combo.strip().lower().replace(" ", "")
            if combo in _DANGEROUS_KEY_COMBOS:
                cat, msg = _DANGEROUS_KEY_COMBOS[combo]
                return self._confirm_or_allow(cat, msg, confirmed)
            if combo in _DELETE_KEYS and self._is_file_manager_window(active_window):
                return self._confirm_or_allow(
                    "delete_files",
                    f"Pressing '{combo}' in '{active_window}' may delete selected files.",
                    confirmed,
                )
            if combo in _SEND_KEY_COMBOS and self._is_messaging_window(active_window):
                return self._confirm_or_allow(
                    "send_message",
                    f"Pressing '{combo}' inside '{active_window}' may send a message or email.",
                    confirmed,
                )

        # 4. Check sensitive intent patterns in typed text and stated reason
        text_blobs = [str(reason or "")]
        if "text" in params and params["text"]:
            text_blobs.append(str(params["text"]))
        combined_text = " ".join(text_blobs).strip()
        if combined_text:
            for category, pattern, explanation in SENSITIVE_PATTERNS:
                if pattern.search(combined_text):
                    return self._confirm_or_allow(category, explanation, confirmed)

        # 5. Fail-safe: risky context + unidentifiable control -> ask the user!
        if action_lower in _SAFE_CLICK_ACTIONS and not control_identified:
            risk_cat = self._risky_window_category(active_window)
            if risk_cat:
                return self._confirm_or_allow(
                    risk_cat,
                    (
                        f"Could not identify the UI element under this click inside "
                        f"'{active_window}'. Confirm before proceeding."
                    ),
                    confirmed,
                )

        return PolicyDecision(allowed=True)

    @staticmethod
    def _is_messaging_window(window_title: str) -> bool:
        if not window_title:
            return False
        lowered = window_title.lower()
        return any(hint in lowered for hint in _MESSAGING_WINDOW_HINTS)

    @staticmethod
    def _is_shopping_window(window_title: str) -> bool:
        if not window_title:
            return False
        lowered = window_title.lower()
        return any(hint in lowered for hint in _SHOPPING_WINDOW_HINTS)

    @staticmethod
    def _is_file_manager_window(window_title: str) -> bool:
        if not window_title:
            return False
        lowered = window_title.lower()
        return any(hint in lowered for hint in _FILE_MANAGER_WINDOW_HINTS)

    @classmethod
    def _risky_window_category(cls, window_title: str) -> str:
        if cls._is_shopping_window(window_title):
            return "payment_purchase"
        if cls._is_messaging_window(window_title):
            return "send_message"
        if cls._is_file_manager_window(window_title):
            return "delete_files"
        return ""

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
