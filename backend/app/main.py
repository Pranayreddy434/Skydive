"""FastAPI backend for VoiceDesk standalone agent (REST + WebSocket)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.agent.llm import LLMError, LLMProvider, create_provider
from app.agent.loop import AgentLoop, TaskState
from app.config import Settings, get_settings
from app.executors import AndroidAdbExecutor, Executor, WindowsExecutor
from app.safety import AuditLogger, GlobalKillSwitch, SafetyPolicy
from app.transcribe import (
    TranscriptionConfigError,
    TranscriptionError,
    is_transcription_configured,
    transcribe_audio,
)

logger = logging.getLogger(__name__)


class CreateTaskRequest(BaseModel):
    """Payload for `POST /tasks`."""

    task: str = Field(..., min_length=1, max_length=2000, description="User instruction in plain text.")
    executor: Literal["windows", "android"] | None = None
    provider: Literal["openrouter", "local_hf"] | None = None
    model: str | None = None
    max_steps: int | None = Field(default=None, ge=1, le=200)
    screenshot_max_width: int | None = Field(default=None, ge=320, le=3840)


class ConfirmRequest(BaseModel):
    """Payload for `POST /tasks/{id}/confirm`."""

    confirmation_id: str
    approved: bool


class UpdateSettingsRequest(BaseModel):
    """Payload for `PATCH /settings`."""

    executor: Literal["windows", "android"] | None = None
    llm_provider: Literal["openrouter", "local_hf"] | None = None
    llm_model: str | None = None
    openrouter_model: str | None = None
    local_model_id: str | None = None
    max_steps: int | None = Field(default=None, ge=1, le=200)
    max_duration_seconds: int | None = Field(default=None, ge=10, le=3600)
    screenshot_max_width: int | None = Field(default=None, ge=320, le=3840)


@dataclass
class RuntimeConfig:
    """Mutable runtime settings initialized from `.env`."""

    executor: Literal["windows", "android"]
    llm_provider: Literal["openrouter", "local_hf"]
    llm_model: str
    openrouter_model: str
    local_model_id: str
    max_steps: int
    max_duration_seconds: int
    screenshot_max_width: int
    history_screenshots: int

    def resolve_model(self, provider: Literal["openrouter", "local_hf"], explicit: str | None = None) -> str:
        """Pick the model ID for `provider`: explicit -> per-provider -> legacy default."""
        if explicit and explicit.strip():
            return explicit.strip()
        if provider == "local_hf" and self.local_model_id.strip():
            return self.local_model_id.strip()
        if provider == "openrouter" and self.openrouter_model.strip():
            return self.openrouter_model.strip()
        return self.llm_model.strip()

    def to_public_dict(self, settings: Settings) -> dict[str, Any]:
        active_model = self.resolve_model(self.llm_provider)
        return {
            "executor": self.executor,
            "llm_provider": self.llm_provider,
            "available_providers": ["openrouter", "local_hf"],
            "llm_model": active_model,
            "openrouter_model": self.openrouter_model,
            "openrouter_base_url": settings.openrouter_base_url,
            "local_model_id": self.local_model_id,
            "local_adapter_path": settings.local_adapter_path,
            "local_quant": settings.local_quant,
            "local_device": settings.local_device,
            "record_training_data": settings.record_training_data,
            "max_steps": self.max_steps,
            "max_duration_seconds": self.max_duration_seconds,
            "screenshot_max_width": self.screenshot_max_width,
            "history_screenshots": self.history_screenshots,
            "has_openrouter_key": bool(settings.openrouter_api_key),
            "transcribe_available": is_transcription_configured(settings),
            "blocked_apps": settings.blocked_app_list,
        }


class ConnectionManager:
    """Manages active WebSocket clients for live event streaming."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, event: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._clients)
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(event)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)


ExecutorFactory = Callable[[str, int, Settings], Executor]
ProviderFactory = Callable[[str, str, Settings], LLMProvider]


def _default_executor_factory(
    executor_type: str, max_width: int, settings: Settings
) -> Executor:
    if executor_type == "windows":
        return WindowsExecutor(max_width=max_width, monitor_index=settings.windows_monitor)
    if executor_type == "android":
        return AndroidAdbExecutor(
            max_width=max_width,
            adb_path=settings.adb_path,
            device_serial=settings.adb_device,
        )
    raise ValueError(f"Unsupported executor '{executor_type}'.")


def _default_provider_factory(
    provider_name: str, model: str, settings: Settings
) -> LLMProvider:
    return create_provider(
        provider_name,
        model,
        openrouter_api_key=settings.openrouter_api_key,
        openrouter_base_url=settings.openrouter_base_url,
        openrouter_site_url=settings.openrouter_site_url,
        openrouter_app_name=settings.openrouter_app_name,
        local_adapter_path=settings.local_adapter_path,
        local_quant=settings.local_quant,
        local_device=settings.local_device,
        local_max_new_tokens=settings.local_max_new_tokens,
    )


def create_app(
    settings: Settings | None = None,
    *,
    executor_factory: ExecutorFactory | None = None,
    provider_factory: ProviderFactory | None = None,
    policy: SafetyPolicy | None = None,
    audit_logger: AuditLogger | None = None,
    enable_killswitch: bool = True,
) -> FastAPI:
    """Create the FastAPI VoiceDesk application with injectable factories."""
    cfg = settings or get_settings()
    exec_factory = executor_factory or _default_executor_factory
    prov_factory = provider_factory or _default_provider_factory
    safety_policy = policy or SafetyPolicy(cfg.blocked_app_list)
    auditor = audit_logger or AuditLogger(cfg.resolved_audit_log_path)

    runtime = RuntimeConfig(
        executor=cfg.executor,
        llm_provider=cfg.llm_provider,
        llm_model=cfg.llm_model,
        openrouter_model=cfg.openrouter_model,
        local_model_id=cfg.local_model_id,
        max_steps=cfg.max_steps,
        max_duration_seconds=cfg.max_duration_seconds,
        screenshot_max_width=cfg.screenshot_max_width,
        history_screenshots=cfg.history_screenshots,
    )

    recorder = None
    if cfg.record_training_data:
        try:
            from ml.data.recorder import TrainingRecorder

            recorder = TrainingRecorder(cfg.resolved_record_dir)
        except Exception:
            logger.warning("Opt-in training recorder could not be initialized", exc_info=True)

    ws_manager = ConnectionManager()
    tasks: dict[str, TaskState] = {}
    active_loops: dict[str, AgentLoop] = {}
    active_handles: dict[str, asyncio.Task[TaskState]] = {}

    killswitch_ref: dict[str, GlobalKillSwitch | None] = {"instance": None}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ev_loop = asyncio.get_running_loop()

        def _on_killswitch() -> None:
            stopped = _stop_running_tasks()
            if stopped:
                ev_loop.call_soon_threadsafe(
                    lambda: asyncio.create_task(
                        ws_manager.broadcast(
                            {
                                "type": "error",
                                "message": f"Global kill switch ({cfg.killswitch_hotkey}) triggered! Aborted {stopped} task(s).",
                            }
                        )
                    )
                )

        if enable_killswitch:
            ks = GlobalKillSwitch(cfg.killswitch_hotkey, _on_killswitch)
            ks.start()
            killswitch_ref["instance"] = ks
        try:
            yield
        finally:
            if killswitch_ref["instance"] is not None:
                killswitch_ref["instance"].stop()
                killswitch_ref["instance"] = None
            # Stop any still-running tasks cleanly on shutdown
            for loop in list(active_loops.values()):
                loop.request_stop()
            for handle in list(active_handles.values()):
                handle.cancel()

    app = FastAPI(
        title="VoiceDesk API",
        version="0.2.0",
        description="Standalone voice-controlled computer agent backend (REST + WebSocket).",
        lifespan=lifespan,
    )

    # Allow serving the built Angular app directly from FastAPI (no dev-server proxy hop)
    @app.middleware("http")
    async def strip_api_prefix(request: Request, call_next):
        path = request.scope.get("path", "")
        if path.startswith("/api/"):
            request.scope["path"] = path[4:] or "/"
        return await call_next(request)

    def _stop_running_tasks() -> int:
        stopped = 0
        for tid, loop in list(active_loops.items()):
            state = tasks.get(tid)
            if state and state.status in {"queued", "running", "waiting_confirmation"}:
                loop.request_stop()
                stopped += 1
        return stopped

    # Expose helpers on app.state (used by kill switch in Phase 5 & tests)
    app.state.tasks = tasks
    app.state.runtime = runtime
    app.state.stop_all_tasks = _stop_running_tasks
    app.state.ws_manager = ws_manager

    @app.get("/health")
    async def health() -> dict[str, Any]:
        ks = killswitch_ref["instance"]
        return {
            "status": "ok",
            "version": app.version,
            "executor": runtime.executor,
            "provider": runtime.llm_provider,
            "model_configured": bool(runtime.resolve_model(runtime.llm_provider)),
            "killswitch_hotkey": cfg.killswitch_hotkey,
            "killswitch_active": bool(ks and ks.active),
            "running_tasks": sum(
                1
                for t in tasks.values()
                if t.status in {"queued", "running", "waiting_confirmation"}
            ),
        }

    @app.get("/settings")
    async def get_runtime_settings() -> dict[str, Any]:
        return runtime.to_public_dict(cfg)

    @app.patch("/settings")
    async def update_runtime_settings(body: UpdateSettingsRequest) -> dict[str, Any]:
        if body.executor is not None:
            runtime.executor = body.executor
        if body.llm_provider is not None:
            runtime.llm_provider = body.llm_provider
        if body.openrouter_model is not None:
            runtime.openrouter_model = body.openrouter_model.strip()
        if body.local_model_id is not None:
            runtime.local_model_id = body.local_model_id.strip()
        if body.llm_model is not None:
            cleaned = body.llm_model.strip()
            runtime.llm_model = cleaned
            # Keep the active provider's slot in sync if caller only sent llm_model
            if runtime.llm_provider == "openrouter" and body.openrouter_model is None:
                runtime.openrouter_model = cleaned
            elif runtime.llm_provider == "local_hf" and body.local_model_id is None:
                runtime.local_model_id = cleaned
        if body.max_steps is not None:
            runtime.max_steps = body.max_steps
        if body.max_duration_seconds is not None:
            runtime.max_duration_seconds = body.max_duration_seconds
        if body.screenshot_max_width is not None:
            runtime.screenshot_max_width = body.screenshot_max_width
        return runtime.to_public_dict(cfg)

    @app.get("/tasks")
    async def list_tasks() -> list[dict[str, Any]]:
        ordered = sorted(tasks.values(), key=lambda t: t.created_at, reverse=True)
        return [t.to_dict() for t in ordered[:50]]

    @app.get("/tasks/{task_id}")
    async def get_task(task_id: str) -> dict[str, Any]:
        state = tasks.get(task_id)
        if state is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found.")
        return state.to_dict()

    @app.post("/tasks", status_code=202)
    async def start_task(body: CreateTaskRequest) -> dict[str, Any]:
        task_text = body.task.strip()
        if not task_text:
            raise HTTPException(status_code=400, detail="Task text cannot be empty.")

        # Ensure only one task drives the mouse/keyboard at a time
        for existing in tasks.values():
            if existing.status in {"queued", "running", "waiting_confirmation"}:
                raise HTTPException(
                    status_code=409,
                    detail=f"Task '{existing.task_id}' is already running. Stop it first.",
                )

        exec_choice = body.executor or runtime.executor
        prov_choice = body.provider or runtime.llm_provider
        model_choice = runtime.resolve_model(prov_choice, body.model)
        max_steps = body.max_steps or runtime.max_steps
        max_width = body.screenshot_max_width or runtime.screenshot_max_width

        try:
            executor = exec_factory(exec_choice, max_width, cfg)
            provider = prov_factory(prov_choice, model_choice, cfg)
        except LLMError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        task_id = uuid.uuid4().hex[:12]
        state = TaskState(
            task_id=task_id,
            task_text=task_text,
            executor_name=executor.name,
            provider_name=provider.provider_name,
            model=provider.model,
            max_steps=max_steps,
            max_duration_seconds=runtime.max_duration_seconds,
        )
        loop = AgentLoop(
            executor=executor,
            provider=provider,
            policy=safety_policy,
            audit_logger=auditor,
            max_steps=max_steps,
            max_duration_seconds=runtime.max_duration_seconds,
            history_screenshots=runtime.history_screenshots,
            event_callback=ws_manager.broadcast,
            training_recorder=recorder,
        )

        tasks[task_id] = state
        active_loops[task_id] = loop

        async def _runner() -> TaskState:
            try:
                return await loop.run(state)
            finally:
                active_loops.pop(task_id, None)
                active_handles.pop(task_id, None)

        active_handles[task_id] = asyncio.create_task(_runner())
        return state.to_dict()

    @app.post("/tasks/{task_id}/stop")
    async def stop_task(task_id: str) -> dict[str, Any]:
        state = tasks.get(task_id)
        if state is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found.")
        loop = active_loops.get(task_id)
        if loop is not None:
            loop.request_stop()
            return {"task_id": task_id, "stopping": True, "status": state.status}
        return {"task_id": task_id, "stopping": False, "status": state.status}

    @app.post("/tasks/{task_id}/confirm")
    async def confirm_task_action(task_id: str, body: ConfirmRequest) -> dict[str, Any]:
        state = tasks.get(task_id)
        if state is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found.")
        loop = active_loops.get(task_id)
        if loop is None:
            raise HTTPException(status_code=409, detail="Task is not currently running.")
        accepted = loop.resolve_confirmation(body.confirmation_id, body.approved)
        if not accepted:
            raise HTTPException(
                status_code=409,
                detail="No matching confirmation request is pending for this task.",
            )
        return {
            "task_id": task_id,
            "confirmation_id": body.confirmation_id,
            "approved": body.approved,
        }

    @app.post("/transcribe")
    async def transcribe_endpoint(file: UploadFile = File(...)) -> dict[str, Any]:
        """Optional Whisper-compatible speech-to-text endpoint."""
        audio_bytes = await file.read()
        if not audio_bytes:
            raise HTTPException(status_code=400, detail="Audio file is empty.")
        try:
            text = await transcribe_audio(
                audio_bytes,
                filename=file.filename or "recording.webm",
                content_type=file.content_type or "audio/webm",
                settings=cfg,
            )
        except TranscriptionConfigError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except TranscriptionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"text": text}

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws_manager.connect(ws)
        try:
            # Send current snapshot so freshly opened UI tabs see any active task
            active = next(
                (
                    t.to_dict()
                    for t in tasks.values()
                    if t.status in {"queued", "running", "waiting_confirmation"}
                ),
                None,
            )
            await ws.send_json({"type": "connected", "active_task": active})
            while True:
                msg = await ws.receive_text()
                if msg.strip().lower() == "ping":
                    await ws.send_json({"type": "pong"})
        except WebSocketDisconnect:
            pass
        finally:
            await ws_manager.disconnect(ws)

    # Serve the compiled production Angular frontend directly if built (22x smaller & much faster!)
    dist_dir = Path(__file__).resolve().parents[2] / "frontend" / "dist" / "frontend" / "browser"
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        reserved_prefixes = ("health", "settings", "tasks", "transcribe", "ws", "docs", "openapi.json", "redoc", "api/")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str):
            if full_path and any(full_path == p.rstrip("/") or full_path.startswith(p) for p in reserved_prefixes):
                raise HTTPException(status_code=404, detail="Not found.")
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_file() and dist_dir.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(dist_dir / "index.html")

    return app


app = create_app()
