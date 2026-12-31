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
from app.agent.routines import Routine
from app.executors import windows_actions
from app.executors.base import Executor, IndexedElement, ScreenshotResult
from app.safety import AuditLogger, SafetyPolicy, classify_undo, is_local_only_app, mask_image_regions

logger = logging.getLogger(__name__)

# Actions that are expected to change the active foreground window during a batch.
WINDOW_CHANGING_ACTIONS = {
    "open_url",
    "launch_app",
    "focus_window",
    "minimize_window",
    "maximize_window",
}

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
    duration_ms: float = 0.0
    target_control_name: str = ""
    target_control_type: str = ""
    stage_timings_ms: dict[str, float] = field(default_factory=dict)
    undo: dict[str, Any] = field(default_factory=lambda: {"undoable": False, "label": "Not undoable"})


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
                    "duration_ms": round(s.duration_ms, 1),
                    "target_control_name": s.target_control_name,
                    "target_control_type": s.target_control_type,
                    "stage_timings_ms": s.stage_timings_ms,
                    "undo": s.undo,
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
        privacy_mask_passwords: bool = True,
        local_only_apps: list[str] | None = None,
        local_provider_factory: Callable[[], LLMProvider] | None = None,
        strong_provider_factory: Callable[[], LLMProvider] | None = None,
        screenshot_on_demand: bool = True,
        stream_actions: bool = False,
        show_me_how: bool = False,
        offline_only: bool = False,
        input_cost_per_m: float = 0.0,
        output_cost_per_m: float = 0.0,
        spend_tracker: Any | None = None,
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
        self.privacy_mask_passwords = privacy_mask_passwords
        self.local_only_apps = list(local_only_apps or [])
        self._local_provider_factory = local_provider_factory
        self._local_provider_instance: LLMProvider | None = None
        self._strong_provider_factory = strong_provider_factory
        self._strong_provider_instance: LLMProvider | None = None
        self.screenshot_on_demand = screenshot_on_demand
        self.stream_actions = stream_actions
        self.show_me_how = show_me_how
        self.offline_only = offline_only
        self.input_cost_per_m = max(0.0, float(input_cost_per_m))
        self.output_cost_per_m = max(0.0, float(output_cost_per_m))
        self._spend_tracker = spend_tracker

        self._stop_event = asyncio.Event()
        self._confirm_event = asyncio.Event()
        self._confirm_result: bool | None = None
        self._pending_confirm_id: str | None = None
        self._pending_corrections: list[str] = []

    def inject_correction(self, text: str) -> None:
        """Accept a live user correction while a task is running (e.g. 'no, the other file')."""
        cleaned = (text or "").strip()
        if cleaned:
            self._pending_corrections.append(cleaned)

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
        provider: LLMProvider | None = None,
        system_prompt: str,
        task: str,
        screenshot_bytes: bytes | None,
        history: list[HistoryItem],
    ) -> AgentTurn:
        """Call the LLM provider with exponential backoff on rate limits / transient errors."""
        active_provider = provider or self.provider
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if self._stop_event.is_set():
                raise asyncio.CancelledError("Task stopped by user")
            try:
                if self.stream_actions and hasattr(active_provider, "stream_next_action"):
                    return await active_provider.stream_next_action(
                        system_prompt=system_prompt,
                        task=task,
                        latest_screenshot=screenshot_bytes,
                        history=history,
                    )
                return await active_provider.next_action(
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
            if self.executor.name == "android":
                return await asyncio.to_thread(self.executor.launch_app, str(args["app_name"]))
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

        if action_name == "open_folder":
            return await asyncio.to_thread(
                windows_actions.open_folder, str(args.get("folder", "downloads"))
            )

        if action_name == "adjust_brightness":
            return await asyncio.to_thread(
                windows_actions.adjust_brightness, int(args.get("delta", 10))
            )

        raise ValueError(f"Unknown action tool '{action_name}'.")

    async def _mask_screenshot_if_needed(self, shot: ScreenshotResult) -> ScreenshotResult:
        if not self.privacy_mask_passwords:
            return shot
        try:
            regions = await asyncio.to_thread(self.executor.get_password_regions)
        except Exception:
            regions = []
        if not regions:
            return shot
        origin_x, origin_y = 0, 0
        geo = getattr(self.executor, "geometry", None)
        if isinstance(geo, tuple) and len(geo) == 4:
            origin_x, origin_y = int(geo[0]), int(geo[1])
        masked = await asyncio.to_thread(
            mask_image_regions,
            shot.image_bytes,
            regions,
            origin_x=origin_x,
            origin_y=origin_y,
            raw_width=shot.raw_width,
            raw_height=shot.raw_height,
        )
        return ScreenshotResult(
            image_bytes=masked,
            width=shot.width,
            height=shot.height,
            raw_width=shot.raw_width,
            raw_height=shot.raw_height,
        )

    async def _mask_screenshot_with_regions(
        self,
        shot: ScreenshotResult,
        regions: list[tuple[int, int, int, int]],
    ) -> ScreenshotResult:
        if not self.privacy_mask_passwords or not regions:
            return shot
        origin_x, origin_y = 0, 0
        geo = getattr(self.executor, "geometry", None)
        if isinstance(geo, tuple) and len(geo) == 4:
            origin_x, origin_y = int(geo[0]), int(geo[1])
        masked = await asyncio.to_thread(
            mask_image_regions,
            shot.image_bytes,
            regions,
            origin_x=origin_x,
            origin_y=origin_y,
            raw_width=shot.raw_width,
            raw_height=shot.raw_height,
        )
        return ScreenshotResult(
            image_bytes=masked,
            width=shot.width,
            height=shot.height,
            raw_width=shot.raw_width,
            raw_height=shot.raw_height,
        )

    def _should_send_screenshot(
        self,
        *,
        elements: list[IndexedElement],
        step_provider: LLMProvider,
        force_screenshot: bool,
        last_step_failed: bool,
    ) -> bool:
        """Send pixels only when the control list is insufficient (saves speed & tokens)."""
        if not self.screenshot_on_demand or force_screenshot or last_step_failed:
            return True
        if step_provider.provider_name == "local_hf":
            return True
        if self.executor.name != "windows":
            return True
        labeled = [el for el in elements if el.name.strip()]
        return len(labeled) < 3

    def _select_provider_for_window(
        self,
        active_window: str,
        *,
        force_local_reason: str = "",
        escalate_strong: bool = False,
    ) -> LLMProvider:
        if self.offline_only and not force_local_reason:
            force_local_reason = "Offline-only mode is enabled; using local_hf model only."
        needs_local = bool(force_local_reason) or is_local_only_app(active_window, self.local_only_apps)
        if not needs_local:
            # Phase 4 Step 19: use cheap model first, stronger model only after failure
            if escalate_strong and self._strong_provider_factory is not None:
                if self._strong_provider_instance is None:
                    self._strong_provider_instance = self._strong_provider_factory()
                return self._strong_provider_instance
            return self.provider
        if self.provider.provider_name == "local_hf":
            return self.provider
        if self._local_provider_factory is not None:
            if self._local_provider_instance is None:
                self._local_provider_instance = self._local_provider_factory()
            return self._local_provider_instance
        reason = force_local_reason or (
            f"Privacy mode blocked cloud call: window '{active_window}' is configured as local-only "
            "and no local_hf model is configured."
        )
        raise LLMError(reason)

    async def _verify_routine_target(self, step_action: str, step_args: dict[str, Any], target_name: str) -> tuple[bool, Any]:
        """Verify that a saved routine step's target control is still present on screen."""
        if not target_name:
            return True, None
        target_low = target_name.strip().lower()
        if step_action == "click_element":
            try:
                els = await asyncio.to_thread(self.executor.list_elements)
            except Exception:
                return False, None
            for el in els:
                if el.name.strip().lower() == target_low:
                    return True, el
            return False, None
        if step_action in {"click", "double_click"} and "x" in step_args and "y" in step_args:
            try:
                ctrl = await asyncio.to_thread(
                    self.executor.inspect_control, int(step_args["x"]), int(step_args["y"])
                )
            except Exception:
                return False, None
            if ctrl and ctrl.name.strip().lower() == target_low:
                return True, ctrl
            return False, None
        return True, None

    async def run_routine(self, state: TaskState, routine: Routine) -> TaskState:
        """Replay a saved routine without LLM calls; fall back to LLM if a target is missing."""
        state.status = "running"
        await self._emit("transcript", state.task_id, text=f"Routine: {routine.name}")
        for idx, rstep in enumerate(routine.steps, start=1):
            if self._stop_event.is_set():
                state.status = "stopped"
                state.summary = "Stopped by user."
                break
            step_t0 = time.monotonic()
            await self._emit("step_started", state.task_id, step=idx)
            active_window = await asyncio.to_thread(self.executor.get_active_window_title)

            ok, matched = await self._verify_routine_target(
                rstep.action, rstep.args, rstep.target_control_name
            )
            if not ok:
                fallback_msg = (
                    f"Routine target '{rstep.target_control_name}' missing at step {idx}; "
                    "falling back to AI model."
                )
                logger.info(fallback_msg)
                await self._emit("error", state.task_id, message=fallback_msg)
                return await self.run(state)

            eval_action = rstep.action
            eval_args = dict(rstep.args)
            target_control = None
            if rstep.action == "click_element" and isinstance(matched, IndexedElement):
                eval_action = "double_click" if eval_args.get("double") else "click"
                eval_args = {
                    "x": matched.center_x,
                    "y": matched.center_y,
                    "button": str(eval_args.get("button", "left")),
                    "element_id": matched.id,
                    "element_name": matched.name,
                }
                src = "uiautomator" if self.executor.name == "android" else "uia"
                target_control = matched.to_control_info(source=src)
            elif matched is not None:
                target_control = matched
            elif rstep.action in {"click", "double_click"} and "x" in eval_args and "y" in eval_args:
                try:
                    target_control = await asyncio.to_thread(
                        self.executor.inspect_control, int(eval_args["x"]), int(eval_args["y"])
                    )
                except Exception:
                    target_control = None

            decision = self.policy.evaluate(
                eval_action,
                eval_args,
                active_window=active_window,
                reason=rstep.reason,
                confirmed=False,
                target_control=target_control,
            )
            step_status = "ok"
            result_text = ""
            if decision.blocked:
                result_text = f"BLOCKED: {decision.reason}"
                step_status = "blocked"
            else:
                approved = True
                if decision.requires_confirmation:
                    approved = await self._wait_for_confirmation(
                        state, idx, rstep.action, rstep.args, decision.reason, decision.category
                    )
                    if self._stop_event.is_set():
                        state.status = "stopped"
                        state.summary = "Stopped by user."
                        break
                    if not approved:
                        result_text = f"DENIED by user: {decision.reason}"
                        step_status = "denied"
                if approved:
                    try:
                        result_text = await self._execute_tool(eval_action, eval_args)
                    except Exception as exc:
                        result_text = f"Routine step failed: {exc}"
                        step_status = "error"

            step_ms = round((time.monotonic() - step_t0) * 1000.0, 1)
            undo_info = classify_undo(
                eval_action, eval_args, executor_name=self.executor.name, active_window=active_window
            )
            self.audit_logger.record(
                source="routine",
                executor=self.executor.name,
                task_id=state.task_id,
                action=rstep.action,
                params=rstep.args,
                active_window=active_window,
                decision=decision,
                status=step_status,
                extra={"routine": routine.name, "duration_ms": step_ms},
            )
            state.steps.append(
                StepRecord(
                    step=idx,
                    timestamp=_utc_now(),
                    action=rstep.action,
                    args=rstep.args,
                    reason=rstep.reason,
                    result=result_text,
                    status=step_status,
                    duration_ms=step_ms,
                    target_control_name=rstep.target_control_name,
                    target_control_type=rstep.target_control_type,
                    undo=undo_info,
                )
            )
            await self._emit(
                "action",
                state.task_id,
                step=idx,
                action=rstep.action,
                args=rstep.args,
                reason=rstep.reason,
                result=result_text,
                status=step_status,
                duration_ms=step_ms,
                undo=undo_info,
                token_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            )
            if step_status != "ok":
                state.status = "failed" if step_status == "error" else "stopped"
                state.summary = result_text
                break
        else:
            state.status = "completed"
            state.summary = f"Routine '{routine.name}' completed ({len(routine.steps)} step(s), 0 LLM tokens)."

        state.finished_at = _utc_now()
        await self._emit(
            "done",
            state.task_id,
            status=state.status,
            summary=state.summary,
            steps=len(state.steps),
            token_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        )
        return state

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
            step_t0 = time.monotonic()
            try:
                res = await self._execute_tool(fs.action, fs.args)
                status = "ok"
                step_ms = round((time.monotonic() - step_t0) * 1000.0, 1)
                self.audit_logger.record(
                    source="agent_fast_path",
                    executor=self.executor.name,
                    task_id=state.task_id,
                    action=fs.action,
                    params=fs.args,
                    active_window=active_window,
                    decision=decision,
                    status="ok",
                    extra={"duration_ms": step_ms, "input_tokens": 0, "output_tokens": 0},
                )
            except Exception as exc:
                # On fast-path lookup miss (e.g., window not found), fall back to LLM loop
                logger.info("Fast-path '%s' fell back to LLM: %s", fs.action, exc)
                return False

            results.append(res)
            undo_info = classify_undo(
                fs.action, fs.args, executor_name=self.executor.name, active_window=active_window
            )
            rec = StepRecord(
                step=idx,
                timestamp=_utc_now(),
                action=fs.action,
                args=fs.args,
                reason=fs.reason,
                result=res,
                status=status,
                duration_ms=step_ms,
                undo=undo_info,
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
                duration_ms=step_ms,
                undo=undo_info,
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

            step_num = 1
            force_screenshot = False
            last_step_failed = False
            consecutive_failures = 0
            while step_num <= self.max_steps:
                if self._stop_event.is_set():
                    state.status = "stopped"
                    state.summary = "Stopped by user."
                    break

                # Phase 3 Step 15: apply live user corrections injected mid-task
                while self._pending_corrections:
                    corr = self._pending_corrections.pop(0)
                    history.append(
                        HistoryItem(
                            step=step_num,
                            action_name="user_correction",
                            action_args={"text": corr},
                            result_text=f"USER CORRECTION (follow this now): {corr}",
                        )
                    )
                    await self._emit("transcript", state.task_id, text=f"Correction: {corr}")
                    force_screenshot = True

                # Phase 4 Step 20: enforce daily spend limit before any paid cloud call
                if self._spend_tracker is not None and self.provider.provider_name != "local_hf":
                    if self._spend_tracker.is_limit_reached():
                        raise LLMError("Daily API spending limit reached. Increase the limit in Settings or switch to local_hf.")

                elapsed = time.monotonic() - start_time
                if elapsed >= self.max_duration_seconds:
                    state.status = "stopped"
                    state.summary = f"Reached max duration limit ({self.max_duration_seconds}s)."
                    await self._emit("error", state.task_id, message=state.summary)
                    break

                turn_t0 = time.monotonic()
                stage_ms: dict[str, float] = {
                    "screenshot": 0.0,
                    "control_list": 0.0,
                    "masking": 0.0,
                    "inspection": 0.0,
                    "model_call": 0.0,
                    "action": 0.0,
                }
                await self._emit("step_started", state.task_id, step=step_num)

                # 1. Single UI snapshot reused for element listing, safety, and password masking
                snap_t0 = time.monotonic()
                try:
                    snapshot = await asyncio.to_thread(self.executor.capture_ui_snapshot)
                except Exception:
                    logger.warning("UI snapshot failed (fail-closed for password detection)", exc_info=True)
                    from app.executors.base import WindowSnapshot

                    snapshot = WindowSnapshot(
                        elements=[],
                        focused_control=None,
                        password_regions=[],
                        password_scan_ok=False,
                        active_window=await asyncio.to_thread(self.executor.get_active_window_title),
                    )
                stage_ms["control_list"] = round((time.monotonic() - snap_t0) * 1000.0, 1)

                elements = snapshot.elements
                element_map: dict[int, IndexedElement] = {el.id: el for el in elements}
                elements_text = "\n".join(el.format_line() for el in elements)
                current_window = snapshot.active_window or await asyncio.to_thread(
                    self.executor.get_active_window_title
                )

                # Fail closed if password detection failed and privacy masking is enabled
                fail_closed_reason = ""
                if self.privacy_mask_passwords and not snapshot.password_scan_ok:
                    fail_closed_reason = (
                        "Privacy mode fail-closed: password-field detection failed; "
                        "refusing to send an unmasked screenshot to the cloud."
                    )
                step_provider = self._select_provider_for_window(
                    current_window,
                    force_local_reason=fail_closed_reason,
                    escalate_strong=(consecutive_failures >= 1),
                )

                # Decide whether pixels are needed for this turn (screenshot-on-demand)
                send_pixels = self._should_send_screenshot(
                    elements=elements,
                    step_provider=step_provider,
                    force_screenshot=force_screenshot,
                    last_step_failed=last_step_failed,
                )
                force_screenshot = False
                last_step_failed = False

                shot: ScreenshotResult | None = None
                thumb = ""
                shot_w, shot_h = 1280, 720
                if send_pixels:
                    ss_t0 = time.monotonic()
                    raw_shot = await asyncio.to_thread(self.executor.screenshot)
                    stage_ms["screenshot"] = round((time.monotonic() - ss_t0) * 1000.0, 1)

                    mask_t0 = time.monotonic()
                    shot = await self._mask_screenshot_with_regions(raw_shot, snapshot.password_regions)
                    stage_ms["masking"] = round((time.monotonic() - mask_t0) * 1000.0, 1)

                    shot_w, shot_h = shot.width, shot.height
                    thumb = await asyncio.to_thread(make_thumbnail_data_url, shot.image_bytes)
                    await self._emit(
                        "screenshot",
                        state.task_id,
                        step=step_num,
                        width=shot.width,
                        height=shot.height,
                        thumbnail=thumb,
                    )
                else:
                    try:
                        shot_w, shot_h = await asyncio.to_thread(self.executor.get_screen_size)
                    except Exception:
                        pass

                # 2. Think (send masked screenshot only when needed)
                system_prompt = build_system_prompt(
                    self.executor.name,
                    shot_w,
                    shot_h,
                    active_window=current_window,
                    elements_text=elements_text,
                )
                # Phase 4 Step 21: disclose payload metadata before cloud calls
                if step_provider.provider_name != "local_hf":
                    await self._emit(
                        "cloud_payload",
                        state.task_id,
                        step=step_num,
                        provider=step_provider.provider_name,
                        model=step_provider.model,
                        sending_screenshot=bool(shot is not None),
                        controls_count=len(elements),
                        active_window=current_window,
                        passwords_masked=len(snapshot.password_regions),
                    )
                llm_t0 = time.monotonic()
                turn = await self._call_llm_with_retry(
                    provider=step_provider,
                    system_prompt=system_prompt,
                    task=state.task_text,
                    screenshot_bytes=shot.image_bytes if shot is not None else None,
                    history=history,
                )
                stage_ms["model_call"] = round((time.monotonic() - llm_t0) * 1000.0, 1)
                state.total_usage = state.total_usage + turn.usage
                if (
                    self._spend_tracker is not None
                    and step_provider.provider_name != "local_hf"
                    and (self.input_cost_per_m > 0 or self.output_cost_per_m > 0)
                ):
                    from app.safety.cost import estimate_cost_usd

                    turn_cost = estimate_cost_usd(
                        turn.usage.input_tokens,
                        turn.usage.output_tokens,
                        input_cost_per_m=self.input_cost_per_m,
                        output_cost_per_m=self.output_cost_per_m,
                    )
                    self._spend_tracker.add_spend(turn_cost)

                if self._stop_event.is_set():
                    state.status = "stopped"
                    state.summary = "Stopped by user."
                    break

                batch = turn.all_tool_calls
                # Handle invalid model output gracefully
                if turn.raw_error or not batch:
                    err_msg = turn.raw_error or (
                        "Model returned text without calling an action tool."
                    )
                    step_ms = round((time.monotonic() - turn_t0) * 1000.0, 1)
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
                        duration_ms=step_ms,
                    )
                    state.steps.append(rec)
                    history.append(
                        HistoryItem(
                            step=step_num,
                            action_name="invalid_output",
                            action_args={},
                            result_text=f"{err_msg} Please call one valid tool or `done`.",
                            assistant_text=turn.text,
                            screenshot_bytes=shot.image_bytes if shot is not None else None,
                        )
                    )
                    last_step_failed = True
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
                        duration_ms=step_ms,
                    )
                    step_num += 1
                    continue

                # 3. Execute single action or safe multi-action batch
                batch_start_window = current_window
                allow_window_change = False
                stop_task = False

                for batch_idx, tc in enumerate(batch):
                    if step_num > self.max_steps:
                        break
                    if self._stop_event.is_set():
                        state.status = "stopped"
                        state.summary = "Stopped by user."
                        stop_task = True
                        break

                    item_t0 = turn_t0 if batch_idx == 0 else time.monotonic()
                    item_in_tokens = turn.usage.input_tokens if batch_idx == 0 else 0
                    item_out_tokens = turn.usage.output_tokens if batch_idx == 0 else 0
                    tool_name = tc.name.strip().lower()
                    args = dict(tc.arguments)
                    reason = str(args.get("reason", "") or args.get("summary", ""))

                    # Allow the model to request pixels on the next turn when controls aren't enough
                    if tool_name == "request_screenshot":
                        force_screenshot = True
                        step_ms = round((time.monotonic() - item_t0) * 1000.0, 1)
                        rec = StepRecord(
                            step=step_num,
                            timestamp=_utc_now(),
                            action="request_screenshot",
                            args=args,
                            reason=reason,
                            result="Will attach a masked screenshot on the next turn.",
                            status="ok",
                            thumbnail=thumb if batch_idx == 0 else "",
                            input_tokens=item_in_tokens,
                            output_tokens=item_out_tokens,
                            duration_ms=step_ms,
                            stage_timings_ms=dict(stage_ms) if batch_idx == 0 else {},
                        )
                        state.steps.append(rec)
                        history.append(
                            HistoryItem(
                                step=step_num,
                                action_name="request_screenshot",
                                action_args=args,
                                result_text="Screenshot requested.",
                                screenshot_bytes=None,
                            )
                        )
                        step_num += 1
                        break

                    # Done tool ends the loop immediately
                    if tool_name == "done":
                        success = bool(args.get("success", True))
                        summary = str(args.get("summary", "") or turn.text or "Task finished.")
                        step_ms = round((time.monotonic() - item_t0) * 1000.0, 1)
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
                            input_tokens=item_in_tokens,
                            output_tokens=item_out_tokens,
                            duration_ms=step_ms,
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
                            extra={
                                "duration_ms": step_ms,
                                "input_tokens": item_in_tokens,
                                "output_tokens": item_out_tokens,
                            },
                        )
                        stop_task = True
                        break

                    # Check active window before each action in the batch
                    active_window = await asyncio.to_thread(self.executor.get_active_window_title)
                    if (
                        batch_idx > 0
                        and not allow_window_change
                        and batch_start_window
                        and active_window
                        and active_window != batch_start_window
                    ):
                        abort_msg = (
                            f"Batch aborted: active window changed unexpectedly from "
                            f"'{batch_start_window}' to '{active_window}'."
                        )
                        step_ms = round((time.monotonic() - item_t0) * 1000.0, 1)
                        rec = StepRecord(
                            step=step_num,
                            timestamp=_utc_now(),
                            action=tool_name,
                            args=args,
                            reason=reason,
                            assistant_text=turn.text if batch_idx == 0 else "",
                            result=abort_msg,
                            status="aborted",
                            thumbnail=thumb if batch_idx == 0 else "",
                            input_tokens=item_in_tokens,
                            output_tokens=item_out_tokens,
                            duration_ms=step_ms,
                        )
                        state.steps.append(rec)
                        history.append(
                            HistoryItem(
                                step=step_num,
                                action_name=tool_name,
                                action_args=args,
                                result_text=abort_msg,
                                assistant_text=turn.text if batch_idx == 0 else "",
                                screenshot_bytes=shot.image_bytes if (batch_idx == 0 and shot is not None) else None,
                            )
                        )
                        trim_history_screenshots(history, self.history_screenshots)
                        self.audit_logger.record(
                            source="agent",
                            executor=self.executor.name,
                            task_id=state.task_id,
                            action=tool_name,
                            params=args,
                            active_window=active_window,
                            status="aborted",
                            extra={
                                "duration_ms": step_ms,
                                "input_tokens": item_in_tokens,
                                "output_tokens": item_out_tokens,
                            },
                        )
                        await self._emit(
                            "action",
                            state.task_id,
                            step=step_num,
                            action=tool_name,
                            args=args,
                            reason=abort_msg,
                            result=abort_msg,
                            status="aborted",
                            duration_ms=step_ms,
                            token_usage={
                                "input_tokens": state.total_usage.input_tokens,
                                "output_tokens": state.total_usage.output_tokens,
                                "total_tokens": state.total_usage.total_tokens,
                            },
                        )
                        step_num += 1
                        break

                    # Resolve click_element(id) & reuse snapshot focused_control for keyboard actions
                    insp_t0 = time.monotonic()
                    eval_action = tool_name
                    eval_args = args
                    target_control = None
                    missing_element_msg = ""
                    if tool_name == "click_element":
                        try:
                            el_id = int(args.get("id", -1))
                        except (TypeError, ValueError):
                            el_id = -1
                        el = element_map.get(el_id)
                        if el is None:
                            missing_element_msg = (
                                f"Unknown element id '{args.get('id')}'. "
                                "Pick an id from the current list or use click(x, y)."
                            )
                        else:
                            is_double = bool(args.get("double", False))
                            button = str(args.get("button", "left"))
                            eval_action = "double_click" if is_double else "click"
                            eval_args = {
                                "x": el.center_x,
                                "y": el.center_y,
                                "button": button,
                                "element_id": el.id,
                                "element_name": el.name,
                                "reason": reason,
                            }
                            src = "uiautomator" if self.executor.name == "android" else "uia"
                            target_control = el.to_control_info(source=src)
                    elif tool_name in {"click", "double_click"} and "x" in args and "y" in args:
                        try:
                            target_control = await asyncio.to_thread(
                                self.executor.inspect_control, int(args["x"]), int(args["y"])
                            )
                        except Exception:
                            target_control = None
                    elif tool_name in {"press_key", "type_text"}:
                        # Reuse focused control from the single snapshot (zero extra UIA call!)
                        target_control = snapshot.focused_control
                        if target_control is None:
                            try:
                                target_control = await asyncio.to_thread(self.executor.inspect_control)
                            except Exception:
                                target_control = None
                    item_stage_ms = dict(stage_ms) if batch_idx == 0 else {}
                    item_stage_ms["inspection"] = round((time.monotonic() - insp_t0) * 1000.0, 1)

                    result_text = ""
                    step_status = "ok"
                    decision = None

                    if missing_element_msg:
                        result_text = missing_element_msg
                        step_status = "error"
                        last_step_failed = True
                    else:
                        decision = self.policy.evaluate(
                            eval_action,
                            eval_args,
                            active_window=active_window,
                            reason=reason,
                            confirmed=False,
                            target_control=target_control,
                        )
                        if decision.blocked:
                            result_text = f"BLOCKED: {decision.reason}"
                            step_status = "blocked"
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
                                    stop_task = True
                                    break
                                if not approved:
                                    result_text = f"DENIED by user: {decision.reason}"
                                    step_status = "denied"

                            if approved:
                                # Re-check the real target right before a risky action executes
                                if (
                                    decision.requires_confirmation
                                    and eval_action in {"click", "double_click"}
                                    and "x" in eval_args
                                    and "y" in eval_args
                                ):
                                    try:
                                        fresh_ctrl = await asyncio.to_thread(
                                            self.executor.inspect_control,
                                            int(eval_args["x"]),
                                            int(eval_args["y"]),
                                        )
                                        if fresh_ctrl is not None:
                                            target_control = fresh_ctrl
                                            recheck = self.policy.evaluate(
                                                eval_action,
                                                eval_args,
                                                active_window=active_window,
                                                reason=reason,
                                                confirmed=True,
                                                target_control=fresh_ctrl,
                                            )
                                            if recheck.blocked:
                                                result_text = f"BLOCKED on re-check: {recheck.reason}"
                                                step_status = "blocked"
                                    except Exception:
                                        pass

                            if approved and step_status == "ok":
                                # Phase 3 Step 16 & 17: emit highlight before click; "show me how" skips clicking!
                                if eval_action in {"click", "double_click"} and "x" in eval_args and "y" in eval_args:
                                    await self._emit(
                                        "highlight",
                                        state.task_id,
                                        step=step_num,
                                        x=int(eval_args["x"]),
                                        y=int(eval_args["y"]),
                                        width=shot_w,
                                        height=shot_h,
                                        label=str((target_control.name if target_control else "") or reason),
                                        show_only=self.show_me_how,
                                    )
                                if self.show_me_how and eval_action in {"click", "double_click", "type_text", "press_key", "drag"}:
                                    result_text = f"Show-me mode: pointed at {eval_action} ({target_control.name if target_control else reason}) without executing."
                                    step_status = "ok"
                                else:
                                    act_t0 = time.monotonic()
                                    try:
                                        result_text = await self._execute_tool(eval_action, eval_args)
                                        if tool_name == "click_element" and target_control is not None:
                                            result_text = (
                                                f"Clicked element [{eval_args['element_id']}] "
                                                f"'{target_control.name}' at ({eval_args['x']}, {eval_args['y']})."
                                            )
                                    except (KeyError, ValueError, TypeError) as exc:
                                        result_text = f"Invalid action arguments: {exc}"
                                        step_status = "error"
                                        last_step_failed = True
                                    except Exception as exc:
                                        result_text = f"Action failed: {exc}"
                                        step_status = "error"
                                        last_step_failed = True
                                    item_stage_ms["action"] = round((time.monotonic() - act_t0) * 1000.0, 1)

                                    # Phase 2 Step 8: verify expected change for window-changing actions
                                    if step_status == "ok" and eval_action in WINDOW_CHANGING_ACTIONS:
                                        after_win = await asyncio.to_thread(self.executor.get_active_window_title)
                                        if after_win and after_win != active_window:
                                            result_text += f" [Verified: active window is now '{after_win}'.]"
                                        elif eval_action in {"focus_window", "minimize_window", "maximize_window"}:
                                            result_text += " [Check: active window title did not change.]"

                    # Phase 2 Step 9: try ONE alternative method on failure, then ask the user
                    if step_status == "error":
                        consecutive_failures += 1
                        if consecutive_failures == 1:
                            result_text += " [Hint: Try one alternative method before repeating.]"
                        elif consecutive_failures >= 2:
                            ask_ok = await self._wait_for_confirmation(
                                state,
                                step_num,
                                tool_name,
                                args,
                                f"Action failed twice ({result_text}). Approve to keep trying, or Deny to stop and take over.",
                                "retry_needed",
                            )
                            if not ask_ok or self._stop_event.is_set():
                                state.status = "stopped"
                                state.summary = "Paused after repeated failures so you can take over."
                                stop_task = True
                                break
                            consecutive_failures = 0
                    elif step_status == "ok":
                        consecutive_failures = 0

                    step_ms = round((time.monotonic() - item_t0) * 1000.0, 1)
                    self.audit_logger.record(
                        source="agent",
                        executor=self.executor.name,
                        task_id=state.task_id,
                        action=tool_name,
                        params=args,
                        active_window=active_window,
                        decision=decision,
                        status=step_status,
                        error=result_text if step_status == "error" else "",
                        extra={
                            "duration_ms": step_ms,
                            "stage_timings_ms": item_stage_ms,
                            "input_tokens": item_in_tokens,
                            "output_tokens": item_out_tokens,
                            "batch_index": batch_idx,
                            "batch_size": len(batch),
                        },
                    )

                    # Record step & rolling history
                    undo_info = classify_undo(
                        eval_action,
                        eval_args,
                        executor_name=self.executor.name,
                        active_window=active_window,
                    )
                    rec = StepRecord(
                        step=step_num,
                        timestamp=_utc_now(),
                        action=tool_name,
                        args=args,
                        reason=reason,
                        assistant_text=turn.text if batch_idx == 0 else "",
                        result=result_text,
                        status=step_status,
                        thumbnail=thumb if batch_idx == 0 else "",
                        input_tokens=item_in_tokens,
                        output_tokens=item_out_tokens,
                        duration_ms=step_ms,
                        target_control_name=target_control.name if target_control else "",
                        target_control_type=target_control.control_type if target_control else "",
                        stage_timings_ms=item_stage_ms,
                        undo=undo_info,
                    )
                    state.steps.append(rec)
                    if self._training_recorder is not None and shot is not None:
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
                            assistant_text=turn.text if batch_idx == 0 else "",
                            screenshot_bytes=shot.image_bytes if (batch_idx == 0 and shot is not None) else None,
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
                        assistant_text=turn.text if batch_idx == 0 else "",
                        result=result_text,
                        status=step_status,
                        duration_ms=step_ms,
                        stage_timings_ms=item_stage_ms,
                        undo=undo_info,
                        step_tokens={
                            "input_tokens": item_in_tokens,
                            "output_tokens": item_out_tokens,
                            "total_tokens": item_in_tokens + item_out_tokens,
                        },
                        token_usage={
                            "input_tokens": state.total_usage.input_tokens,
                            "output_tokens": state.total_usage.output_tokens,
                            "total_tokens": state.total_usage.total_tokens,
                        },
                    )

                    step_num += 1
                    allow_window_change = tool_name in WINDOW_CHANGING_ACTIONS
                    if allow_window_change:
                        batch_start_window = await asyncio.to_thread(
                            self.executor.get_active_window_title
                        )
                    if step_status != "ok":
                        # Stop batch on block/deny/error so the model re-observes the screen
                        break

                if stop_task:
                    break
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
