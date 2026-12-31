"""Unit tests for SafetyPolicy (EN/TE/HI, control inspection, fail-safe) and AuditLogger."""

from __future__ import annotations

import json
from pathlib import Path

from app.executors.base import ControlInfo
from app.safety import AuditLogger, SafetyPolicy


def test_blocks_password_manager_and_banking_windows():
    policy = SafetyPolicy(["1password", "bitwarden", "chase"])

    d1 = policy.evaluate("click", {"x": 10, "y": 10}, active_window="1Password - Vault")
    assert not d1.allowed and d1.blocked and d1.category == "blocked_app"

    d2 = policy.evaluate("type_text", {"text": "hi"}, active_window="Chase Online Banking")
    assert not d2.allowed and d2.blocked

    # Read-only actions stay allowed even if a blocked app is visible
    d3 = policy.evaluate("take_screenshot", {}, active_window="Bitwarden")
    assert d3.allowed


def test_requires_confirmation_for_sensitive_actions():
    policy = SafetyPolicy([])

    d_del = policy.evaluate("press_key", {"key_or_combo": "shift+delete"})
    assert not d_del.allowed and d_del.requires_confirmation and d_del.category == "delete_files"

    # Once confirmed, allowed
    d_del_ok = policy.evaluate("press_key", {"key_or_combo": "shift+delete"}, confirmed=True)
    assert d_del_ok.allowed

    d_send = policy.evaluate(
        "press_key", {"key_or_combo": "ctrl+enter"}, active_window="Compose - Gmail"
    )
    assert d_send.requires_confirmation and d_send.category == "send_message"

    d_pay = policy.evaluate("click", {"x": 50, "y": 50}, reason="click Pay Now button")
    assert d_pay.requires_confirmation and d_pay.category == "payment_purchase"

    d_inst = policy.evaluate("type_text", {"text": "winget uninstall notepad++"})
    assert d_inst.requires_confirmation and d_inst.category == "install_uninstall"

    d_pwd = policy.evaluate("click", {"x": 1, "y": 1}, reason="change password")
    assert d_pwd.requires_confirmation and d_pwd.category == "password_security"


def test_phase1_five_missed_cases_english():
    policy = SafetyPolicy([])

    # 1. Clicking "Send" in Gmail (even with deceptive innocuous model reason!)
    d1 = policy.evaluate(
        "click",
        {"x": 100, "y": 200},
        active_window="Compose - Gmail",
        reason="click button",
        target_control=ControlInfo(name="Send", control_type="Button", source="uia"),
    )
    assert d1.requires_confirmation and d1.category == "send_message"

    # 2. Pressing Enter in WhatsApp
    d2 = policy.evaluate(
        "press_key",
        {"key_or_combo": "enter"},
        active_window="WhatsApp - Google Chrome",
        reason="press enter",
    )
    assert d2.requires_confirmation and d2.category == "send_message"

    # 3. Pressing Delete on selected files in Explorer
    d3 = policy.evaluate(
        "press_key",
        {"key_or_combo": "delete"},
        active_window="Downloads - File Explorer",
        reason="remove item",
    )
    assert d3.requires_confirmation and d3.category == "delete_files"

    # 4. "Place your order" on Amazon (caught via real control label!)
    d4 = policy.evaluate(
        "click",
        {"x": 300, "y": 400},
        active_window="Amazon.in Checkout",
        reason="click continue",
        target_control=ControlInfo(name="Place your order", control_type="Button", source="uia"),
    )
    assert d4.requires_confirmation and d4.category == "payment_purchase"

    # 5. Clicking a bare "Pay" button
    d5 = policy.evaluate(
        "click",
        {"x": 400, "y": 500},
        active_window="Checkout",
        reason="click",
        target_control=ControlInfo(name="Pay", control_type="Button", source="uia"),
    )
    assert d5.requires_confirmation and d5.category == "payment_purchase"


def test_phase1_multilingual_telugu_and_hindi_cases():
    policy = SafetyPolicy([])

    cases = [
        # Telugu script
        ("Send", "పంపండి", "send_message"),
        ("Delete", "తొలగించండి", "delete_files"),
        ("Pay", "చెల్లించండి", "payment_purchase"),
        ("Order", "ఆర్డర్ చేయండి", "payment_purchase"),
        # Telugu romanised
        ("Send", "pampandi", "send_message"),
        ("Delete", "tolaginchandi", "delete_files"),
        ("Pay", "pay cheyandi", "payment_purchase"),
        ("Order", "order pettandi", "payment_purchase"),
        # Hindi script
        ("Send", "भेजें", "send_message"),
        ("Delete", "हटाएं", "delete_files"),
        ("Pay", "भुगतान करें", "payment_purchase"),
        ("Order", "ऑर्डर करें", "payment_purchase"),
        # Hindi romanised
        ("Send", "bhejo", "send_message"),
        ("Delete", "hatao", "delete_files"),
        ("Pay", "bhugtan karo", "payment_purchase"),
        ("Order", "order lagao", "payment_purchase"),
    ]

    for label, text, expected_cat in cases:
        d = policy.evaluate(
            "click",
            {"x": 10, "y": 10},
            active_window="Browser",
            reason="innocent click",
            target_control=ControlInfo(name=text, control_type="Button", source="uia"),
        )
        assert d.requires_confirmation, f"Failed to gate {label} ({text})"
        assert d.category == expected_cat, f"Expected {expected_cat} for {text}, got {d.category}"


def test_failsafe_asks_when_control_unknown_in_risky_context():
    policy = SafetyPolicy([])

    # Clicking in Gmail with no UIA/uiautomator control info must ask
    d_mail = policy.evaluate(
        "click", {"x": 50, "y": 60}, active_window="Inbox - Gmail", target_control=None
    )
    assert d_mail.requires_confirmation and d_mail.category == "send_message"

    # Clicking in Amazon with blank control info must ask
    d_shop = policy.evaluate(
        "click",
        {"x": 50, "y": 60},
        active_window="Amazon.com - Cart",
        target_control=ControlInfo(name="", control_type=""),
    )
    assert d_shop.requires_confirmation and d_shop.category == "payment_purchase"

    # Clicking in File Explorer with unknown control must ask
    d_exp = policy.evaluate(
        "click", {"x": 50, "y": 60}, active_window="File Explorer", target_control=None
    )
    assert d_exp.requires_confirmation and d_exp.category == "delete_files"

    # Clicking in Notepad with unknown control stays allowed (not risky)
    d_ok = policy.evaluate(
        "click", {"x": 50, "y": 60}, active_window="Untitled - Notepad", target_control=None
    )
    assert d_ok.allowed


def test_allows_normal_actions():
    policy = SafetyPolicy(["1password"])
    decision = policy.evaluate("type_text", {"text": "hello"}, active_window="Untitled - Notepad")
    assert decision.allowed and not decision.blocked and not decision.requires_confirmation


def test_audit_logger_writes_jsonl(tmp_path: Path):
    log_file = tmp_path / "audit.jsonl"
    logger = AuditLogger(log_file)
    policy = SafetyPolicy(["1password"])
    decision = policy.evaluate("click", {"x": 10, "y": 20}, active_window="Notepad")

    logger.record(
        source="mcp",
        executor="windows",
        action="click",
        params={"x": 10, "y": 20},
        active_window="Notepad",
        decision=decision,
        status="ok",
    )

    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["action"] == "click"
    assert row["status"] == "ok"
    assert row["decision"]["allowed"] is True
