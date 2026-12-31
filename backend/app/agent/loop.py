"""The VoiceDesk screenshot -> think -> act agent loop."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from PIL import Image

from app.agent.fast_path import match_fast_path
from app.agent.llm.base import (
    AgentTurn,
    HistoryItem,
    LLMError,
    LLMProvider,
    RateLimitError,
    TokenUsage,
    TransientLLMError,
)
from app.agent.prompts import build_system_prompt
from app.executors import windows_actions
from app.executors.base import Executor
from app.safety import AuditLogger, SafetyPolicy

logger = logging.getLogger(__name__)

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_thumbnail_data_url(png_bytes: bytes, max_width: int = 480) -> str:
    """Create a small JPEG data URL thumbnail for live WebSocket previews."""
    try:
        img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        if img.width > max_width:
            ratio = max_width / float(img.width)
            new_h = max(1, int(round(img.height * ratio)))
            img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=68, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
    except Exception:
        logger.debug("Thumbnail creation failed", exc_info=True)
        return ""


@dataclass
class StepRecord:
    """Serializable summary of a single agent step."""

    step: int
    timestamp: str
    action: str
    args: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    assistant_text: str = ""
    result: str = ""
    status: str = "ok"
    thumbnail: str = ""
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class TaskState:
    """Runtime state of an agent task exposed over REST & WebSocket."""

    task_id: str
    task_text: str
    executor_name: str
    provider_name: str
    model: str
    max_steps: int
    max_duration_seconds: int
    status: str = "queued"  # queued | running | waiting_confirmation | completed | stopped | failed
    summary: str = ""
    error: str = ""
    created_at: str = field(default_factory=_utc_now)
    finished_at: str = ""
    steps: list[StepRecord] = field(default_factory=list)
    total_usage: TokenUsage = field(default_factory=TokenUsage)
    pending_confirmation: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "task_text": self.task_text,
            "executor": self.executor_name,
            "provider": self.provider_name,
            "model": self.model,
            "max_steps": self.max_steps,
            "max_duration_seconds": self.max_duration_seconds,
            "status": self.status,
            "summary": self.summary,
            "error": self.error,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "token_usage": {
                "input_tokens": self.total_usage.input_tokens,
                "output_tokens": self.total_usage.output_tokens,
                "total_tokens": self.total_usage.total_tokens,
            },
            "pending_confirmation": self.pending_confirmation,
            "steps": [
                {
                    "step": s.step,
                    "timestamp": s.timestamp,
                    "action": s.action,
                    "args": s.args,
                    "reason": s.reason,
                    "assistant_text": s.assistant_text,
                    "result": s.result,
                    "status": s.status,
                    "thumbnail": s.thumbnail,
                    "input_tokens": s.input_tokens,
                    "output_tokens": s.output_tokens,
                }
                for s in self.steps
            ],
        }


def trim_history_screenshots(history: list[HistoryItem], keep_last: int) -> None:
    """Keep screenshots only for the most recent `keep_last` history items."""
    if keep_last <= 0:
        for item in history:
            item.screenshot_bytes = None
        return
    cutoff = max(0, len(history) - keep_last)
    for idx in range(cutoff):
        history[idx].screenshot_bytes = None


class AgentLoop:
    """Executes one task with safety checks, retries, rolling history, and live events."""

    def __init__(
        self,
        *,
        executor: Executor,
        provider: LLMProvider,
        policy: SafetyPolicy,
        audit_logger: AuditLogger,
        max_steps: int = 25,
        max_duration_seconds: int = 300,
        history_screenshots: int = 2,
        max_retries: int = 3,
        retry_base_delay: float = 1.0,
        confirmation_timeout: float = 120.0,
        event_callback: EventCallback | None = None,
        training_recorder: Any | None = None,
    ) -> None:
        self.executor = executor
        self.provider = provider
        self.policy = policy
        self.audit_logger = audit_logger
        self.max_steps = max_steps
        self.max_duration_seconds = max_duration_seconds
        self.history_screenshots = history_screenshots
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self.confirmation_timeout = confirmation_timeout
        self._event_callback = event_callback
        self._training_recorder = training_recorder

        self._stop_event = asyncio.Event()
        self._confirm_event = asyncio.Event()
        self._confirm_result: bool | None = None
        self._pending_confirm_id: str | None = None

    def request_stop(self) -> None:
        """Signal the loop to abort immediately (even while awaiting confirmation)."""
        self._stop_event.set()
        self._confirm_result = False
        self._confirm_event.set()

    def resolve_confirmation(self, confirmation_id: str, approved: bool) -> bool:
        """Supply the user's Approve/Deny decision for a pending action."""
        if self._pending_confirm_id != confirmation_id:
            return False
        self._confirm_result = approved
        self._confirm_event.set()
        return True

    async def _emit(self, event_type: str, task_id: str, **payload: Any) -> None:
        if self._event_callback is None:
            return
        event = {
            "type": event_type,
            "task_id": task_id,
            "timestamp": _utc_now(),
            **payload,
        }
        try:
            await self._event_callback(event)
        except Exception:
            logger.debug("Event callback failed for %s", event_type, exc_info=True)

    async def _call_llm_with_retry(
        self,
        *,
        system_prompt: str,
        task: str,
        screenshot_bytes: bytes,
        history: list[HistoryItem],
    ) -> AgentTurn:
        """Call the LLM provider with exponential backoff on rate limits / transient errors."""
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if self._stop_event.is_set():
                raise asyncio.CancelledError("Task stopped by user")
            try:
                return await self.provider.next_action(
                    system_prompt=system_prompt,
                    task=task,
                    latest_screenshot=screenshot_bytes,
                    history=history,
                )
            except (RateLimitError, TransientLLMError) as exc:
                last_exc = exc
                if attempt >= self.max_retries:
                    break
                delay = self.retry_base_delay * (2 ** attempt)
                logger.warning(
                    "LLM transient error (attempt %d/%d): %s. Retrying in %.1fs",
                    attempt + 1,
                    self.max_retries + 1,
                    exc,
                    delay,
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                    raise asyncio.CancelledError("Task stopped by user")
                except asyncio.TimeoutError:
                    pass
        raise TransientLLMError(f"LLM failed after retries: {last_exc}")

    async def _wait_for_confirmation(
        self,
        state: TaskState,
        step_num: int,
        action_name: str,
        args: dict[str, Any],
        reason: str,
        category: str,
    ) -> bool:
        confirm_id = uuid.uuid4().hex[:12]
        self._pending_confirm_id = confirm_id
        self._confirm_result = None
        self._confirm_event.clear()

        payload = {
            "confirmation_id": confirm_id,
            "step": step_num,
            "action": action_name,
            "args": args,
            "category": category,
            "reason": reason,
        }
        state.status = "waiting_confirmation"
        state.pending_confirmation = payload
        await self._emit("confirmation_request", state.task_id, **payload)

        try:
            await asyncio.wait_for(
                self._confirm_event.wait(), timeout=self.confirmation_timeout
            )
        except asyncio.TimeoutError:
            self._confirm_result = False
        finally:
            self._pending_confirm_id = None
            state.pending_confirmation = None
            if not self._stop_event.is_set():
                state.status = "running"

        return bool(self._confirm_result)

    async def _execute_tool(self, action_name: str, args: dict[str, Any]) -> str:
        """Execute one GUI action in a worker thread so the event loop stays responsive."""
        if action_name == "click":
            x = int(args["x"])
            y = int(args["y"])
            button = str(args.get("button", "left"))
            await asyncio.to_thread(self.executor.click, x, y, button, False)
            return f"Clicked ({x}, {y}) [{button}]."

        if action_name == "double_click":
            x = int(args["x"])
            y = int(args["y"])
            button = str(args.get("button", "left"))
            await asyncio.to_thread(self.executor.click, x, y, button, True)
            return f"Double-clicked ({x}, {y}) [{button}]."

        if action_name == "move":
            x = int(args["x"])
            y = int(args["y"])
            await asyncio.to_thread(self.executor.move, x, y)
            return f"Moved cursor to ({x}, {y})."

        if action_name == "drag":
            x1, y1, x2, y2 = int(args["x1"]), int(args["y1"]), int(args["x2"]), int(args["y2"])
            await asyncio.to_thread(self.executor.drag, x1, y1, x2, y2)
            return f"Dragged from ({x1}, {y1}) to ({x2}, {y2})."

        if action_name == "type_text":
            text = str(args["text"])
            await asyncio.to_thread(self.executor.type_text, text)
            return f"Typed {len(text)} character(s)."

        if action_name == "press_key":
            combo = str(args["key_or_combo"])
            await asyncio.to_thread(self.executor.press_key, combo)
            return f"Pressed '{combo}'."

        if action_name == "scroll":
            x, y = int(args["x"]), int(args["y"])
            dx, dy = int(args.get("dx", 0)), int(args.get("dy", 0))
            await asyncio.to_thread(self.executor.scroll, x, y, dx, dy)
            return f"Scrolled at ({x}, {y}) dx={dx} dy={dy}."

        if action_name == "wait":
            seconds = max(0.0, min(10.0, float(args.get("seconds", 1.0))))
            await asyncio.sleep(seconds)
            return f"Waited {seconds:.2f}s."

        if action_name == "open_url":
            return await asyncio.to_thread(windows_actions.open_url, str(args["url"]))

        if action_name == "launch_app":
            return await asyncio.to_thread(windows_actions.launch_app, str(args["app_name"]))

        if action_name == "focus_window":
            return await asyncio.to_thread(
                windows_actions.focus_window, str(args.get("title_query", ""))
            )

        if action_name == "minimize_window":
            return await asyncio.to_thread(
                windows_actions.minimize_window, str(args.get("title_query", ""))
            )

        if action_name == "maximize_window":
            return await asyncio.to_thread(
                windows_actions.maximize_window, str(args.get("title_query", ""))
            )

        raise ValueError(f"Unknown action tool '{action_name}'.")

    async def _try_fast_path(self, state: TaskState) -> bool:
        """Execute simple, safe Windows commands instantly (0 LLM calls).

        Returns True if handled (completed or failed on fast action), False to
        proceed to the full LLM screenshot -> think -> act loop.
        """
        fast_steps = match_fast_path(state.task_text, self.executor.name)
        if not fast_steps:
            return False

        active_window = await asyncio.to_thread(self.executor.get_active_window_title)
        results: list[str] = []

        for idx, fs in enumerate(fast_steps, start=1):
            if self._stop_event.is_set():
                state.status = "stopped"
                state.summary = "Stopped by user."
                return True

            # Safety policy ALWAYS gates fast-path actions too!
            decision = self.policy.evaluate(
                fs.action,
                fs.args,
                active_window=active_window,
                reason=fs.reason,
                confirmed=False,
            )
            if decision.blocked or decision.requires_confirmation:
                # Fall back cleanly to full loop so user confirmation / block handling runs
                return False

            await self._emit("step_started", state.task_id, step=idx)
            try:
                res = await self._execute_tool(fs.action, fs.args)
                status = "ok"
                self.audit_logger.record(
                    source="agent_fast_path",
                    executor=self.executor.name,
                    task_id=state.task_id,
                    action=fs.action,
                    params=fs.args,
                    active_window=active_window,
                    decision=decision,
                    status="ok",
                )
            except Exception as exc:
                # On fast-path lookup miss (e.g., window not found), fall back to LLM loop
                logger.info("Fast-path '%s' fell back to LLM: %s", fs.action, exc)
                return False

            results.append(res)
            rec = StepRecord(
                step=idx,
                timestamp=_utc_now(),
                action=fs.action,
                args=fs.args,
                reason=fs.reason,
                result=res,
                status=status,
            )
            state.steps.append(rec)
            await self._emit(
                "action",
                state.task_id,
                step=idx,
                action=fs.action,
                args=fs.args,
                reason=fs.reason,
                result=res,
                status=status,
                token_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            )

        state.status = "completed"
        state.summary = " ".join(results) if results else "Done."
        return True

    async def run(self, state: TaskState) -> TaskState:
        """Run the full task loop and mutate/return `state`."""
        state.status = "running"
        start_time = time.monotonic()
        history: list[HistoryItem] = []

        await self._emit("transcript", state.task_id, text=state.task_text)

        try:
            # Instant 0-LLM fast path for simple, safe commands (open URL/app, switch/minimize window)
            if await self._try_fast_path(state):
                return state

            for step_num in range(1, self.max_steps + 1):
                if self._stop_event.is_set():
                    state.status = "stopped"
                    state.summary = "Stopped by user."
                    break

                elapsed = time.monotonic() - start_time
                if elapsed >= self.max_duration_seconds:
                    state.status = "stopped"
                    state.summary = f"Reached max duration limit ({self.max_duration_seconds}s)."
                    await self._emit("error", state.task_id, message=state.summary)
                    break

                await self._emit("step_started", state.task_id, step=step_num)

                # 1. Capture screenshot
                shot = await asyncio.to_thread(self.executor.screenshot)
                thumb = await asyncio.to_thread(make_thumbnail_data_url, shot.image_bytes)
                await self._emit(
                    "screenshot",
                    state.task_id,
                    step=step_num,
                    width=shot.width,
                    height=shot.height,
                    thumbnail=thumb,
                )

                # 2. Think (ask LLM provider for next tool call, with active window context)
                current_window = await asyncio.to_thread(self.executor.get_active_window_title)
                system_prompt = build_system_prompt(
                    self.executor.name,
                    shot.width,
                    shot.height,
                    active_window=current_window,
                )
                turn = await self._call_llm_with_retry(
                    system_prompt=system_prompt,
                    task=state.task_text,
                    screenshot_bytes=shot.image_bytes,
                    history=history,
                )
                state.total_usage = state.total_usage + turn.usage

                if self._stop_event.is_set():
                    state.status = "stopped"
                    state.summary = "Stopped by user."
                    break

                # Handle invalid model output gracefully
                if turn.raw_error or turn.tool_call is None:
                    err_msg = turn.raw_error or (
                        "Model returned text without calling an action tool."
                    )
                    rec = StepRecord(
                        step=step_num,
                        timestamp=_utc_now(),
                        action="invalid_output",
                        assistant_text=turn.text,
                        result=err_msg,
                        status="error",
                        thumbnail=thumb,
                        input_tokens=turn.usage.input_tokens,
                        output_tokens=turn.usage.output_tokens,
                    )
                    state.steps.append(rec)
                    history.append(
                        HistoryItem(
                            step=step_num,
                            action_name="invalid_output",
                            action_args={},
                            result_text=f"{err_msg} Please call one valid tool or `done`.",
                            assistant_text=turn.text,
                            screenshot_bytes=shot.image_bytes,
                        )
                    )
                    trim_history_screenshots(history, self.history_screenshots)
                    await self._emit(
                        "action",
                        state.task_id,
                        step=step_num,
                        action="invalid_output",
                        args={},
                        reason=err_msg,
                        result=err_msg,
                        status="error",
                    )
                    continue

                tool_name = turn.tool_call.name.strip().lower()
                args = dict(turn.tool_call.arguments)
                reason = str(args.get("reason", "") or args.get("summary", ""))

                # 3. Done tool ends the loop
                if tool_name == "done":
                    success = bool(args.get("success", True))
                    summary = str(args.get("summary", "") or turn.text or "Task finished.")
                    rec = StepRecord(
                        step=step_num,
                        timestamp=_utc_now(),
                        action="done",
                        args=args,
                        reason=reason,
                        assistant_text=turn.text,
                        result=summary,
                        status="ok" if success else "error",
                        thumbnail=thumb,
                        input_tokens=turn.usage.input_tokens,
                        output_tokens=turn.usage.output_tokens,
                    )
                    state.steps.append(rec)
                    state.status = "completed" if success else "failed"
                    state.summary = summary
                    self.audit_logger.record(
                        source="agent",
                        executor=self.executor.name,
                        task_id=state.task_id,
                        action="done",
                        params=args,
                        status="ok" if success else "failed",
                    )
                    break

                # 4. Safety policy check
                active_window = await asyncio.to_thread(self.executor.get_active_window_title)
                decision = self.policy.evaluate(
                    tool_name,
                    args,
                    active_window=active_window,
                    reason=reason,
                    confirmed=False,
                )

                result_text = ""
                step_status = "ok"

                if decision.blocked:
                    result_text = f"BLOCKED: {decision.reason}"
                    step_status = "blocked"
                    self.audit_logger.record(
                        source="agent",
                        executor=self.executor.name,
                        task_id=state.task_id,
                        action=tool_name,
                        params=args,
                        active_window=active_window,
                        decision=decision,
                        status="blocked",
                    )
                else:
                    approved = True
                    if decision.requires_confirmation:
                        approved = await self._wait_for_confirmation(
                            state,
                            step_num,
                            tool_name,
                            args,
                            decision.reason,
                            decision.category,
                        )
                        if self._stop_event.is_set():
                            state.status = "stopped"
                            state.summary = "Stopped by user."
                            break
                        if not approved:
                            result_text = f"DENIED by user: {decision.reason}"
                            step_status = "denied"
                            self.audit_logger.record(
                                source="agent",
                                executor=self.executor.name,
                                task_id=state.task_id,
                                action=tool_name,
                                params=args,
                                active_window=active_window,
                                decision=decision,
                                status="denied",
                            )

                    if approved:
                        try:
                            result_text = await self._execute_tool(tool_name, args)
                            self.audit_logger.record(
                                source="agent",
                                executor=self.executor.name,
                                task_id=state.task_id,
                                action=tool_name,
                                params=args,
                                active_window=active_window,
                                decision=decision,
                                status="ok",
                            )
                        except (KeyError, ValueError, TypeError) as exc:
                            result_text = f"Invalid action arguments: {exc}"
                            step_status = "error"
                            self.audit_logger.record(
                                source="agent",
                                executor=self.executor.name,
                                task_id=state.task_id,
                                action=tool_name,
                                params=args,
                                active_window=active_window,
                                decision=decision,
                                status="error",
                                error=str(exc),
                            )
                        except Exception as exc:
                            result_text = f"Action failed: {exc}"
                            step_status = "error"
                            self.audit_logger.record(
                                source="agent",
                                executor=self.executor.name,
                                task_id=state.task_id,
                                action=tool_name,
                                params=args,
                                active_window=active_window,
                                decision=decision,
                                status="error",
                                error=str(exc),
                            )

                # Record step & rolling history
                rec = StepRecord(
                    step=step_num,
                    timestamp=_utc_now(),
                    action=tool_name,
                    args=args,
                    reason=reason,
                    assistant_text=turn.text,
                    result=result_text,
                    status=step_status,
                    thumbnail=thumb,
                    input_tokens=turn.usage.input_tokens,
                    output_tokens=turn.usage.output_tokens,
                )
                state.steps.append(rec)
                if self._training_recorder is not None:
                    try:
                        hist_summary = [
                            {"step": h.step, "action": h.action_name, "args": h.action_args, "result": h.result_text}
                            for h in history
                        ]
                        await asyncio.to_thread(
                            self._training_recorder.record_step,
                            task_id=state.task_id,
                            task_text=state.task_text,
                            executor=self.executor.name,
                            step=step_num,
                            screenshot_bytes=shot.image_bytes,
                            width=shot.width,
                            height=shot.height,
                            active_window=active_window,
                            history_summary=hist_summary,
                            action_name=tool_name,
                            action_args=args,
                            result_text=result_text,
                            status=step_status,
                        )
                    except Exception:
                        logger.debug("Opt-in training step recording failed", exc_info=True)
                history.append(
                    HistoryItem(
                        step=step_num,
                        action_name=tool_name,
                        action_args=args,
                        result_text=result_text,
                        assistant_text=turn.text,
                        screenshot_bytes=shot.image_bytes,
                    )
                )
                trim_history_screenshots(history, self.history_screenshots)

                await self._emit(
                    "action",
                    state.task_id,
                    step=step_num,
                    action=tool_name,
                    args=args,
                    reason=reason,
                    assistant_text=turn.text,
                    result=result_text,
                    status=step_status,
                    token_usage={
                        "input_tokens": state.total_usage.input_tokens,
                        "output_tokens": state.total_usage.output_tokens,
                        "total_tokens": state.total_usage.total_tokens,
                    },
                )
            else:
                if state.status == "running":
                    state.status = "stopped"
                    state.summary = f"Reached max steps limit ({self.max_steps})."
                    await self._emit("error", state.task_id, message=state.summary)

        except asyncio.CancelledError:
            state.status = "stopped"
            state.summary = "Stopped by user."
        except LLMError as exc:
            state.status = "failed"
            state.error = str(exc)
            state.summary = str(exc)
            await self._emit("error", state.task_id, message=str(exc))
        except Exception as exc:
            logger.exception("Unhandled error in task %s", state.task_id)
            state.status = "failed"
            state.error = str(exc)
            state.summary = f"Task failed: {exc}"
            await self._emit("error", state.task_id, message=state.summary)
        finally:
            state.finished_at = _utc_now()
            if self._training_recorder is not None:
                try:
                    await asyncio.to_thread(
                        self._training_recorder.finalize_run,
                        task_id=state.task_id,
                        task_text=state.task_text,
                        executor=self.executor.name,
                        status=state.status,
                        summary=state.summary,
                        steps_count=len(state.steps),
                    )
                except Exception:
                    logger.debug("Opt-in training run finalize failed", exc_info=True)
            await self._emit(
                "done",
                state.task_id,
                status=state.status,
                summary=state.summary,
                error=state.error,
                steps=len(state.steps),
                token_usage={
                    "input_tokens": state.total_usage.input_tokens,
                    "output_tokens": state.total_usage.output_tokens,
                    "total_tokens": state.total_usage.total_tokens,
                },
            )
        return state
