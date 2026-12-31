"""Unit tests for SafetyPolicy and AuditLogger."""

from __future__ import annotations

import json
from pathlib import Path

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

