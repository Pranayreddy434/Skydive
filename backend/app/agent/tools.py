"""Editable tool schemas shared across Anthropic and OpenAI LLM providers."""

from __future__ import annotations

from typing import Any

# Provider-agnostic tool definitions.
# Edit these schemas here to add, remove, or tune actions available to the agent.
TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "click_element",
        "description": "Click an interactive element from the numbered on-screen controls list by its `id`. Prefer this over raw (x, y) coordinates whenever the element is listed!",
        "properties": {
            "id": {"type": "integer", "description": "Numeric element ID from the on-screen controls list."},
            "button": {
                "type": "string",
                "enum": ["left", "right", "middle"],
                "description": "Mouse button (defaults to left).",
            },
            "double": {
                "type": "boolean",
                "description": "Set true to double-click the element (defaults to false).",
            },
            "reason": {"type": "string", "description": "Short explanation of why you are clicking this element."},
        },
        "required": ["id", "reason"],
    },
    {
        "name": "click",
        "description": "Click (or tap on Android) at (x, y) in screenshot coordinates.",
        "properties": {
            "x": {"type": "integer", "description": "Horizontal pixel coordinate in the latest screenshot."},
            "y": {"type": "integer", "description": "Vertical pixel coordinate in the latest screenshot."},
            "button": {
                "type": "string",
                "enum": ["left", "right", "middle"],
                "description": "Mouse button (defaults to left).",
            },
            "reason": {"type": "string", "description": "Short explanation of why you are clicking here."},
        },
        "required": ["x", "y", "reason"],
    },
    {
        "name": "double_click",
        "description": "Double-click at (x, y) in screenshot coordinates.",
        "properties": {
            "x": {"type": "integer", "description": "Horizontal pixel coordinate."},
            "y": {"type": "integer", "description": "Vertical pixel coordinate."},
            "reason": {"type": "string", "description": "Short explanation of this action."},
        },
        "required": ["x", "y", "reason"],
    },
    {
        "name": "move",
        "description": "Move the mouse cursor to (x, y) without clicking.",
        "properties": {
            "x": {"type": "integer", "description": "Horizontal pixel coordinate."},
            "y": {"type": "integer", "description": "Vertical pixel coordinate."},
            "reason": {"type": "string", "description": "Short explanation of this action."},
        },
        "required": ["x", "y", "reason"],
    },
    {
        "name": "drag",
        "description": "Drag from (x1, y1) to (x2, y2) in screenshot coordinates.",
        "properties": {
            "x1": {"type": "integer", "description": "Start X coordinate."},
            "y1": {"type": "integer", "description": "Start Y coordinate."},
            "x2": {"type": "integer", "description": "End X coordinate."},
            "y2": {"type": "integer", "description": "End Y coordinate."},
            "reason": {"type": "string", "description": "Short explanation of this drag."},
        },
        "required": ["x1", "y1", "x2", "y2", "reason"],
    },
    {
        "name": "type_text",
        "description": "Type text into the currently focused input field or window.",
        "properties": {
            "text": {"type": "string", "description": "Exact text to type."},
            "reason": {"type": "string", "description": "Short explanation of what you are typing."},
        },
        "required": ["text", "reason"],
    },
    {
        "name": "press_key",
        "description": "Press a key or keyboard shortcut (e.g. 'enter', 'win', 'win+r', 'ctrl+c', 'alt+tab', 'home', 'back').",
        "properties": {
            "key_or_combo": {"type": "string", "description": "Key name or '+' separated combination."},
            "reason": {"type": "string", "description": "Short explanation of why you are pressing this key."},
        },
        "required": ["key_or_combo", "reason"],
    },
    {
        "name": "scroll",
        "description": "Scroll at (x, y). Positive dy scrolls up; negative dy scrolls down.",
        "properties": {
            "x": {"type": "integer", "description": "Horizontal pixel coordinate."},
            "y": {"type": "integer", "description": "Vertical pixel coordinate."},
            "dx": {"type": "integer", "description": "Horizontal scroll amount (default 0)."},
            "dy": {"type": "integer", "description": "Vertical scroll amount (positive=up, negative=down)."},
            "reason": {"type": "string", "description": "Short explanation of this scroll."},
        },
        "required": ["x", "y", "reason"],
    },
    {
        "name": "wait",
        "description": "Wait briefly for an app or page to finish loading (0.1 to 10 seconds).",
        "properties": {
            "seconds": {"type": "number", "description": "Seconds to wait."},
            "reason": {"type": "string", "description": "What you are waiting for."},
        },
        "required": ["seconds", "reason"],
    },
    {
        "name": "open_url",
        "description": "Open a website URL (http/https) instantly in the default browser. Always prefer this over clicking address bars!",
        "properties": {
            "url": {"type": "string", "description": "Domain or URL, e.g. 'youtube.com' or 'https://github.com'."},
            "reason": {"type": "string", "description": "Short explanation of why you are opening this URL."},
        },
        "required": ["url", "reason"],
    },
    {
        "name": "launch_app",
        "description": "Launch a common Windows app instantly (notepad, calculator, chrome, edge, explorer, paint, cmd, powershell, terminal, task manager, settings, vscode). Prefer this over Start menu clicks!",
        "properties": {
            "app_name": {"type": "string", "description": "App name to launch."},
            "reason": {"type": "string", "description": "Short explanation of why you are launching this app."},
        },
        "required": ["app_name", "reason"],
    },
    {
        "name": "focus_window",
        "description": "Bring an open Windows window matching `title_query` directly to the front. Always prefer this over blind alt+tab!",
        "properties": {
            "title_query": {"type": "string", "description": "Part of the window title, e.g. 'Chrome', 'Notepad', 'Antigravity'."},
            "reason": {"type": "string", "description": "Short explanation of why you are switching to this window."},
        },
        "required": ["title_query", "reason"],
    },
    {
        "name": "minimize_window",
        "description": "Minimize an open window matching `title_query`, or the currently active window if empty.",
        "properties": {
            "title_query": {"type": "string", "description": "Optional part of the window title (empty minimizes active window)."},
            "reason": {"type": "string", "description": "Short explanation of why you are minimizing this window."},
        },
        "required": ["reason"],
    },
    {
        "name": "request_screenshot",
        "description": "Request a visual screenshot of the current screen when the numbered controls list is not enough to decide accurately.",
        "properties": {
            "reason": {"type": "string", "description": "Short reason why you need to see the screenshot."},
        },
        "required": ["reason"],
    },
    {
        "name": "done",
        "description": "Call this when the user's task is complete or cannot be completed safely.",
        "properties": {
            "success": {"type": "boolean", "description": "True if the task succeeded, False if blocked/impossible."},
            "summary": {"type": "string", "description": "Concise final message for the user."},
        },
        "required": ["success", "summary"],
    },
]


def to_anthropic_tools() -> list[dict[str, Any]]:
    """Convert `TOOL_DEFINITIONS` into Anthropic Messages API tool format."""
    return [
        {
            "name": tool["name"],
            "description": tool["description"],
            "input_schema": {
                "type": "object",
                "properties": tool["properties"],
                "required": tool["required"],
            },
        }
        for tool in TOOL_DEFINITIONS
    ]


def to_openai_tools() -> list[dict[str, Any]]:
    """Convert `TOOL_DEFINITIONS` into OpenAI Chat Completions tool format."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": {
                    "type": "object",
                    "properties": tool["properties"],
                    "required": tool["required"],
                },
            },
        }
        for tool in TOOL_DEFINITIONS
    ]
