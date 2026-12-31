"""Safety policy, audit logging, auth helpers, and global kill switch."""

from .audit_log import AuditLogger
from .auth import (
    AUTH_COOKIE_NAME,
    AUTH_HEADER_NAME,
    LocalAuthMiddleware,
    extract_cookie_token,
    extract_token_from_headers,
    is_host_allowed,
    is_origin_allowed,
    load_or_create_token,
    verify_token,
)
from .killswitch import DoubleTapEscTracker, GlobalKillSwitch, parse_hotkey
from .policy import PolicyDecision, SafetyPolicy
from .privacy import (
    detect_password_regions_android_xml,
    detect_password_regions_uia,
    is_local_only_app,
    mask_image_regions,
)
from .undo import classify_undo

__all__ = [
    "AUTH_COOKIE_NAME",
    "AUTH_HEADER_NAME",
    "AuditLogger",
    "DoubleTapEscTracker",
    "GlobalKillSwitch",
    "LocalAuthMiddleware",
    "PolicyDecision",
    "SafetyPolicy",
    "classify_undo",
    "detect_password_regions_android_xml",
    "detect_password_regions_uia",
    "extract_cookie_token",
    "extract_token_from_headers",
    "is_host_allowed",
    "is_local_only_app",
    "is_origin_allowed",
    "load_or_create_token",
    "mask_image_regions",
    "parse_hotkey",
    "verify_token",
]
