"""Unit tests for the VoiceDesk FastMCP server."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.executors.base import Executor, ScreenshotResult
from app.mcp_server.server import create_mcp_server
from app.safety import AuditLogger, SafetyPolicy


class FakeExecutor(Executor):
    name = "fake"

    def __init__(self) -> None:
        self.actions: list[tuple] = []
        self.active_window = "Untitled - Notepad"

    def screenshot(self) -> ScreenshotResult:
        # Minimal valid 1x1 PNG bytes
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        return ScreenshotResult(png, width=1280, height=720, raw_width=1920, raw_height=1080)

    def get_screen_size(self) -> tuple[int, int]:
        return 1280, 720

    def click(self, x: int, y: int, button: str = "left", double: bool = False) -> None:
        self.actions.append(("click", x, y, button, double))

    def move(self, x: int, y: int) -> None:
        self.actions.append(("move", x, y))

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.actions.append(("drag", x1, y1, x2, y2))

    def type_text(self, text: str) -> None:
        self.actions.append(("type_text", text))

    def press_key(self, key_or_combo: str) -> None:
        self.actions.append(("press_key", key_or_combo))

    def scroll(self, x: int, y: int, dx: int = 0, dy: int = 0) -> None:
        self.actions.append(("scroll", x, y, dx, dy))

    def wait(self, seconds: float) -> None:
        self.actions.append(("wait", seconds))

    def get_active_window_title(self) -> str:
        return self.active_window


@pytest.mark.asyncio
async def test_mcp_exposes_all_required_tools(tmp_path: Path):
    fake = FakeExecutor()
    mcp = create_mcp_server(
        fake,
        policy=SafetyPolicy(["1password"]),
        audit_logger=AuditLogger(tmp_path / "audit.jsonl"),
    )
    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    expected = {
        "take_screenshot",
        "click",
        "double_click",
        "type_text",
        "press_key",
        "scroll",
        "drag",
        "wait",
        "get_screen_size",
    }
    assert expected.issubset(tool_names)


@pytest.mark.asyncio
async def test_mcp_tools_enforce_safety_and_audit(tmp_path: Path):
    log_path = tmp_path / "audit.jsonl"
    fake = FakeExecutor()
    mcp = create_mcp_server(
        fake,
        policy=SafetyPolicy(["1password"]),
        audit_logger=AuditLogger(log_path),
    )

    # Normal action succeeds
    res = await mcp.call_tool("type_text", {"text": "hello"})
    assert "OK" in str(res)
    assert ("type_text", "hello") in fake.actions

    # Sensitive action requires confirmation first
    res2 = await mcp.call_tool("press_key", {"key_or_combo": "shift+delete"})
    assert "CONFIRMATION_REQUIRED" in str(res2)
    assert not any(a[0] == "press_key" for a in fake.actions)

    # Retry with confirm=True succeeds
    res3 = await mcp.call_tool("press_key", {"key_or_combo": "shift+delete", "confirm": True})
    assert "OK" in str(res3)
    assert ("press_key", "shift+delete") in fake.actions

    # Blocked app refuses action
    fake.active_window = "1Password"
    res4 = await mcp.call_tool("click", {"x": 50, "y": 50})
    assert "BLOCKED" in str(res4)
    assert not any(a[0] == "click" for a in fake.actions)

    # Take screenshot returns image content
    shot_res = await mcp.call_tool("take_screenshot", {})
    assert shot_res is not None

    # Verify JSONL audit entries were written
    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    statuses = [e["status"] for e in entries]
    assert "ok" in statuses
    assert "confirmation_required" in statuses
    assert "blocked" in statuses

