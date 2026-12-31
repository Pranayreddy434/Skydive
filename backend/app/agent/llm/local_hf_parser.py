"""Parser converting native open-weight GUI VLM outputs into VoiceDesk ToolCalls.

Supports common output formats used by open-weight computer-use VLMs:
  1. JSON tool format:   {"action": "click", "x": 420, "y": 280, "reason": "..."}
                         {"name": "type_text", "arguments": {"text": "hi"}}
  2. ShowUI dict format: {'action': 'CLICK', 'value': None, 'position': [0.5, 0.25]}
                         {'action': 'TYPE', 'value': 'hello', 'position': None}
  3. Function syntax:    Click(640, 360) | click(x=0.5, y=0.25) | type_text("hi")
  4. UI-TARS syntax:     click(start_box='(500,300)') | type(content='hi') | finished(content='ok')

Coordinate scaling rules:
  - Values in [0.0, 1.0] (floats, or ShowUI `position`) are treated as normalized
    fractions of `(width, height)`.
  - Values tagged as `coord_scale="1000"` (e.g. OS-Atlas / UI-TARS 0-1000 boxes)
    are scaled from `[0, 1000]` to `[0, width-1]` / `[0, height-1]`.
  - Pixel coordinates are clamped safely inside `[0, width-1]` / `[0, height-1]`.
"""

from __future__ import annotations

import ast
import json
import re
from typing import Any

from app.agent.llm.base import ToolCall

_CODE_FENCE_RE = re.compile(r"```(?:json|python|text)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_JSON_OBJ_RE = re.compile(r"\{.*\}", re.DOTALL)
_FUNC_CALL_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_]*)\s*\((.*)\)", re.DOTALL)
_TARS_BOX_RE = re.compile(r"\(?\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\)?")

_VALID_ACTIONS = {
    "click",
    "double_click",
    "move",
    "drag",
    "type_text",
    "press_key",
    "scroll",
    "wait",
    "done",
}

_SHOWUI_ACTION_MAP = {
    "click": "click",
    "left_click": "click",
    "tap": "click",
    "double_click": "double_click",
    "right_click": "click",
    "type": "type_text",
    "type_text": "type_text",
    "input": "type_text",
    "press": "press_key",
    "press_key": "press_key",
    "hotkey": "press_key",
    "enter": "press_key",
    "scroll": "scroll",
    "swipe": "drag",
    "drag": "drag",
    "wait": "wait",
    "done": "done",
    "finished": "done",
    "finish": "done",
    "stop": "done",
    "complete": "done",
}


def scale_coordinate(
    x: float,
    y: float,
    width: int,
    height: int,
    *,
    coord_scale: str = "auto",
) -> tuple[int, int]:
    """Scale model coordinates `(x, y)` into VoiceDesk screenshot pixel bounds.

    `coord_scale`:
      - `"auto"`: values where both `0 <= x <= 1` and `0 <= y <= 1` are treated as
        normalized `[0, 1]`; otherwise treated as pixel coordinates.
      - `"normalized"`: always `[0, 1]`.
      - `"1000"`: always `[0, 1000]` (OS-Atlas / UI-TARS style).
      - `"pixel"`: always raw pixels.
    """
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid screenshot size: {width}x{height}")

    mode = coord_scale.lower()
    if mode == "normalized" or (
        mode == "auto" and 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and (isinstance(x, float) or isinstance(y, float) or (x in (0, 1) and y in (0, 1)))
    ):
        px = int(round(float(x) * (width - 1)))
        py = int(round(float(y) * (height - 1)))
    elif mode == "1000":
        px = int(round((float(x) / 1000.0) * (width - 1)))
        py = int(round((float(y) / 1000.0) * (height - 1)))
    else:
        px = int(round(float(x)))
        py = int(round(float(y)))

    px = max(0, min(width - 1, px))
    py = max(0, min(height - 1, py))
    return px, py


def _strip_fences(raw_text: str) -> str:
    text = raw_text.strip()
    match = _CODE_FENCE_RE.search(text)
    if match:
        return match.group(1).strip()
    return text


def _normalize_dict_action(
    data: dict[str, Any],
    width: int,
    height: int,
    coord_scale: str,
) -> tuple[ToolCall | None, str]:
    # Support {"name": "...", "arguments": {...}}
    if "name" in data and isinstance(data.get("arguments"), dict):
        name = str(data["name"]).strip().lower()
        args = dict(data["arguments"])
    else:
        raw_name = str(data.get("action") or data.get("type") or "").strip().lower()
        name = _SHOWUI_ACTION_MAP.get(raw_name, raw_name)
        args = dict(data)
        # Preserve ShowUI right_click -> button='right'
        if raw_name == "right_click":
            args["button"] = "right"

    if name not in _VALID_ACTIONS:
        return None, f"Unsupported action name '{name}'."

    reason = str(args.get("reason") or f"Local model action: {name}")

    # ShowUI `position: [x, y]`
    if "position" in args and isinstance(args["position"], (list, tuple)) and len(args["position"]) >= 2:
        try:
            rx, ry = float(args["position"][0]), float(args["position"][1])
            px, py = scale_coordinate(rx, ry, width, height, coord_scale="normalized" if (0 <= rx <= 1 and 0 <= ry <= 1) else coord_scale)
            args["x"], args["y"] = px, py
        except (TypeError, ValueError) as exc:
            return None, f"Invalid position coordinates: {exc}"

    if name in {"click", "double_click", "move"}:
        if "x" not in args or "y" not in args:
            return None, f"Action '{name}' requires x and y coordinates."
        try:
            px, py = scale_coordinate(args["x"], args["y"], width, height, coord_scale=coord_scale)
        except (TypeError, ValueError) as exc:
            return None, f"Invalid coordinates for '{name}': {exc}"
        out_args: dict[str, Any] = {"x": px, "y": py, "reason": reason}
        if name == "click":
            out_args["button"] = str(args.get("button", "left")).lower()
        return ToolCall(name=name, arguments=out_args), ""

    if name == "drag":
        try:
            x1, y1 = scale_coordinate(args["x1"], args["y1"], width, height, coord_scale=coord_scale)
            x2, y2 = scale_coordinate(args["x2"], args["y2"], width, height, coord_scale=coord_scale)
        except (KeyError, TypeError, ValueError) as exc:
            return None, f"Invalid drag coordinates: {exc}"
        return ToolCall(name="drag", arguments={"x1": x1, "y1": y1, "x2": x2, "y2": y2, "reason": reason}), ""

    if name == "type_text":
        text = args.get("text") if "text" in args else args.get("value", args.get("content"))
        if text is None or not str(text):
            return None, "Action 'type_text' requires non-empty text."
        return ToolCall(name="type_text", arguments={"text": str(text), "reason": reason}), ""

    if name == "press_key":
        raw_action = str(data.get("action") or "").strip().lower()
        key = args.get("key_or_combo") or args.get("key") or args.get("value")
        if not key and raw_action == "enter":
            key = "enter"
        if not key:
            return None, "Action 'press_key' requires key_or_combo."
        key_str = str(key).strip().lower().replace(" ", "+")
        return ToolCall(name="press_key", arguments={"key_or_combo": key_str, "reason": reason}), ""

    if name == "scroll":
        try:
            px, py = scale_coordinate(
                args.get("x", width // 2),
                args.get("y", height // 2),
                width,
                height,
                coord_scale=coord_scale,
            )
        except (TypeError, ValueError):
            px, py = width // 2, height // 2
        dx = int(args.get("dx", 0) or 0)
        dy = int(args.get("dy", -3) if args.get("dy") is not None else -3)
        return ToolCall(name="scroll", arguments={"x": px, "y": py, "dx": dx, "dy": dy, "reason": reason}), ""

    if name == "wait":
        try:
            secs = max(0.1, min(10.0, float(args.get("seconds", args.get("value", 1.0)))))
        except (TypeError, ValueError):
            secs = 1.0
        return ToolCall(name="wait", arguments={"seconds": secs, "reason": reason}), ""

    if name == "done":
        success = bool(args.get("success", True))
        summary = str(args.get("summary") or args.get("value") or args.get("content") or "Task completed.")
        return ToolCall(name="done", arguments={"success": success, "summary": summary}), ""

    return None, f"Unhandled action '{name}'."


def _parse_function_syntax(
    text: str,
    width: int,
    height: int,
    coord_scale: str,
) -> tuple[ToolCall | None, str]:
    match = _FUNC_CALL_RE.search(text)
    if not match:
        return None, "Could not find a JSON object or function call in model output."

    raw_fn = match.group(1).strip().lower()
    raw_args = match.group(2).strip()
    mapped = _SHOWUI_ACTION_MAP.get(raw_fn, raw_fn)
    if mapped not in _VALID_ACTIONS:
        return None, f"Unknown function '{raw_fn}' in model output."

    # UI-TARS style: click(start_box='(500,300)')
    if "start_box" in raw_args:
        box_match = _TARS_BOX_RE.search(raw_args)
        if not box_match:
            return None, f"Could not parse start_box coordinates from '{raw_args}'."
        rx, ry = float(box_match.group(1)), float(box_match.group(2))
        mode = coord_scale if coord_scale != "auto" else ("normalized" if rx <= 1 and ry <= 1 else "1000")
        px, py = scale_coordinate(rx, ry, width, height, coord_scale=mode)
        return ToolCall(name=mapped if mapped in {"click", "double_click"} else "click", arguments={"x": px, "y": py, "button": "right" if raw_fn == "right_click" else "left", "reason": f"Local model {raw_fn}"}), ""

    # Click(x, y) / DoubleClick(x, y)
    if mapped in {"click", "double_click", "move"}:
        nums = re.findall(r"-?\d+(?:\.\d+)?", raw_args)
        if len(nums) >= 2:
            rx, ry = float(nums[0]), float(nums[1])
            px, py = scale_coordinate(rx, ry, width, height, coord_scale=coord_scale)
            out: dict[str, Any] = {"x": px, "y": py, "reason": f"Local model {raw_fn}"}
            if mapped == "click":
                out["button"] = "right" if raw_fn == "right_click" else "left"
            return ToolCall(name=mapped, arguments=out), ""
        return None, f"Function '{raw_fn}' requires two coordinates."

    # type_text("hello") or type(content='hello')
    if mapped == "type_text":
        val = re.sub(r"^(?:text|content|value)\s*=\s*", "", raw_args).strip()
        if (val.startswith(("'", '"')) and val.endswith(("'", '"'))) and len(val) >= 2:
            try:
                val = str(ast.literal_eval(val))
            except Exception:
                val = val[1:-1]
        if not val:
            return None, "Function 'type_text' requires non-empty text."
        return ToolCall(name="type_text", arguments={"text": val, "reason": "Local model type"}), ""

    if mapped == "press_key":
        val = re.sub(r"^(?:key_or_combo|key|value)\s*=\s*", "", raw_args).strip().strip("'\"")
        if not val:
            return None, "Function 'press_key' requires a key name."
        return ToolCall(name="press_key", arguments={"key_or_combo": val.lower().replace(" ", "+"), "reason": "Local model keypress"}), ""

    if mapped == "done":
        val = re.sub(r"^(?:summary|content|value)\s*=\s*", "", raw_args).strip().strip("'\"")
        return ToolCall(name="done", arguments={"success": True, "summary": val or "Task finished."}), ""

    if mapped == "wait":
        nums = re.findall(r"\d+(?:\.\d+)?", raw_args)
        secs = float(nums[0]) if nums else 1.0
        return ToolCall(name="wait", arguments={"seconds": max(0.1, min(10.0, secs)), "reason": "Local model wait"}), ""

    return None, f"Could not parse arguments for '{raw_fn}': {raw_args!r}"


def parse_local_model_output(
    raw_text: str,
    width: int,
    height: int,
    *,
    coord_scale: str = "auto",
) -> tuple[ToolCall | None, str]:
    """Parse raw text output from a local Hugging Face VLM into a `ToolCall`.

    Returns `(tool_call, "")` on success, or `(None, error_reason)` on malformed output.
    """
    if not raw_text or not raw_text.strip():
        return None, "Model produced empty output."

    cleaned = _strip_fences(raw_text)

    # 1. Try JSON object first
    json_match = _JSON_OBJ_RE.search(cleaned)
    if json_match:
        candidate = json_match.group(0)
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return _normalize_dict_action(parsed, width, height, coord_scale)
        except json.JSONDecodeError:
            # 2. Try Python dict literal (ShowUI emits single-quoted dicts)
            try:
                parsed = ast.literal_eval(candidate)
                if isinstance(parsed, dict):
                    return _normalize_dict_action(parsed, width, height, coord_scale)
            except Exception:
                pass

    # 3. Fallback to function-call syntax (Holo / UI-TARS / Click(x, y))
    return _parse_function_syntax(cleaned, width, height, coord_scale)
