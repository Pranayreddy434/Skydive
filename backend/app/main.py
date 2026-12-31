"""FastAPI backend for VoiceDesk standalone agent (REST + WebSocket)."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
import uuid
import webbrowser
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlencode

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.agent.llm import LLMError, LLMProvider, create_provider
from app.agent.loop import AgentLoop, TaskState
from app.agent.routines import RoutineStore, TaskHistoryStore, build_routine_from_task_dict
from app.config import Settings, get_settings
from app.executors import AndroidAdbExecutor, Executor, WindowsExecutor
from app.executors.android_adb_executor import AdbError
from app.safety import (
    AUTH_COOKIE_NAME,
    LAUNCH_CODE_PARAM,
    AuditLogger,
    DailySpendTracker,
    GlobalKillSwitch,
    LocalAuthMiddleware,
    OneTimeLaunchCodeStore,
    SafetyPolicy,
    estimate_cost_usd,
    extract_cookie_token,
    extract_token_from_headers,
    install_access_log_redactor,
    load_or_create_token,
    verify_token,
)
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
    voice_language: Literal["en-US", "en-IN", "te-IN", "hi-IN"] | None = None
    wake_word_enabled: bool | None = None
    wake_word: str | None = Field(default=None, max_length=60)
    push_to_talk: bool | None = None
    privacy_mask_passwords: bool | None = None
    local_only_apps: str | None = None
    speak_replies: bool | None = None
    show_me_how: bool | None = None
    strong_openrouter_model: str | None = None
    input_cost_per_m: float | None = Field(default=None, ge=0.0)
    output_cost_per_m: float | None = Field(default=None, ge=0.0)
    daily_spend_limit_usd: float | None = Field(default=None, ge=0.0)
    offline_only: bool | None = None
    screenshot_on_demand: bool | None = None
    stream_actions: bool | None = None


class CorrectionRequest(BaseModel):
    """Payload for `POST /tasks/{id}/correct`."""

    text: str = Field(..., min_length=1, max_length=1000)


class FirstRunSetupRequest(BaseModel):
    """Payload for `POST /setup` (stores API key via DPAPI; never echoed back)."""

    openrouter_api_key: str = Field(default="", max_length=500)
    openrouter_model: str = Field(default="", max_length=200)
    llm_provider: Literal["openrouter", "local_hf"] | None = None


class SaveRoutineRequest(BaseModel):
    """Payload for `POST /routines`."""

    name: str = Field(..., min_length=1, max_length=80)
    task_id: str = Field(..., min_length=1)


class AndroidPairRequest(BaseModel):
    """Payload for `POST /android/pair`."""

    host_port: str = Field(..., min_length=3, max_length=100)
    pairing_code: str = Field(..., min_length=4, max_length=12)


class AndroidConnectRequest(BaseModel):
    """Payload for `POST /android/connect`."""

    host_port: str = Field(..., min_length=3, max_length=100)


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
    voice_language: Literal["en-US", "en-IN", "te-IN", "hi-IN"] = "en-US"
    wake_word_enabled: bool = False
    wake_word: str = "hey desk"
    push_to_talk: bool = False
    privacy_mask_passwords: bool = True
    local_only_apps: str = ""
    speak_replies: bool = False
    show_me_how: bool = False
    strong_openrouter_model: str = ""
    input_cost_per_m: float = 0.0
    output_cost_per_m: float = 0.0
    daily_spend_limit_usd: float = 0.0
    offline_only: bool = False
    screenshot_on_demand: bool = True
    stream_actions: bool = False

    @property
    def local_only_app_list(self) -> list[str]:
        return [item.strip().lower() for item in self.local_only_apps.split(",") if item.strip()]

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
            "voice_language": self.voice_language,
            "wake_word_enabled": self.wake_word_enabled,
            "wake_word": self.wake_word,
            "push_to_talk": self.push_to_talk,
            "privacy_mask_passwords": self.privacy_mask_passwords,
            "local_only_apps": self.local_only_apps,
            "local_only_app_list": self.local_only_app_list,
            "speak_replies": self.speak_replies,
            "show_me_how": self.show_me_how,
            "strong_openrouter_model": self.strong_openrouter_model,
            "input_cost_per_m": self.input_cost_per_m,
            "output_cost_per_m": self.output_cost_per_m,
            "daily_spend_limit_usd": self.daily_spend_limit_usd,
            "offline_only": self.offline_only,
            "screenshot_on_demand": self.screenshot_on_demand,
            "stream_actions": self.stream_actions,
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


def resolve_frontend_dist_dir() -> Path:
    """Resolve the compiled Angular frontend directory both in dev and inside PyInstaller."""
    if getattr(sys, "frozen", False):
        meipass = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        frozen_dir = meipass / "frontend" / "dist" / "frontend" / "browser"
        if frozen_dir.exists():
            return frozen_dir
    return Path(__file__).resolve().parents[2] / "frontend" / "dist" / "frontend" / "browser"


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
        voice_language=cfg.voice_language,
        wake_word_enabled=cfg.wake_word_enabled,
        wake_word=cfg.wake_word,
        push_to_talk=cfg.push_to_talk,
        privacy_mask_passwords=cfg.privacy_mask_passwords,
        local_only_apps=cfg.local_only_apps,
        speak_replies=cfg.speak_replies,
        show_me_how=cfg.show_me_how,
        strong_openrouter_model=cfg.strong_openrouter_model,
        input_cost_per_m=cfg.input_cost_per_m,
        output_cost_per_m=cfg.output_cost_per_m,
        daily_spend_limit_usd=cfg.daily_spend_limit_usd,
        offline_only=cfg.offline_only,
        screenshot_on_demand=cfg.screenshot_on_demand,
        stream_actions=cfg.stream_actions,
    )
    routine_store = RoutineStore(cfg.resolved_routines_path)
    history_store = TaskHistoryStore(cfg.resolved_history_path)
    spend_tracker = DailySpendTracker(
        cfg.resolved_audit_log_path.parent / "daily_spend.json",
        daily_limit_usd=cfg.daily_spend_limit_usd,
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

    install_access_log_redactor()
    auth_token = load_or_create_token(cfg.auth_token, cfg.resolved_token_file)
    app.state.auth_token = auth_token

    launch_codes = OneTimeLaunchCodeStore()
    initial_code = os.environ.pop("VOICEDESK_LAUNCH_CODE", "").strip()
    if initial_code:
        launch_codes.register(initial_code)
    app.state.launch_codes = launch_codes

    # Allow serving the built Angular app directly from FastAPI (no dev-server proxy hop)
    @app.middleware("http")
    async def strip_api_prefix(request: Request, call_next):
        path = request.scope.get("path", "")
        if path.startswith("/api/"):
            request.scope["voicedesk_is_api_prefix"] = True
            request.scope["path"] = path[4:] or "/"
        return await call_next(request)

    # Serve the compiled production Angular frontend directly if built (works inside PyInstaller too)
    dist_dir = resolve_frontend_dist_dir()
    static_dir_arg = dist_dir if dist_dir.exists() and (dist_dir / "index.html").exists() else None

    # Enforce Host/Origin validation + random local token on EVERY route by default.
    # Only /health, frontend static files, and browser HTML navigations to SPA routes
    # (/, /history, /settings) are allowed without a token.
    app.add_middleware(
        LocalAuthMiddleware,
        token=auth_token,
        allowed_hosts=cfg.allowed_host_list,
        allowed_origins=cfg.allowed_origin_list,
        public_paths=("/health", "/auth/exchange", "/api/auth/exchange"),
        static_dir=static_dir_arg,
        spa_routes=("/", "/history", "/settings") if static_dir_arg is not None else (),
    )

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

    @app.post("/auth/exchange")
    async def exchange_launch_code(request: Request) -> JSONResponse:
        """Exchange a single-use launch code for the HttpOnly auth cookie (used by dev proxy too)."""
        code = ""
        try:
            body = await request.json()
            if isinstance(body, dict):
                code = str(body.get("code") or "").strip()
        except Exception:
            code = ""
        if not launch_codes.consume(code):
            return JSONResponse(
                {"detail": "Invalid or expired launch code."},
                status_code=401,
            )
        resp = JSONResponse({"authenticated": True})
        resp.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=auth_token,
            httponly=True,
            samesite="strict",
            secure=False,
            path="/",
        )
        return resp

    def _spa_index_response(request: Request) -> Any:
        assert static_dir_arg is not None
        code = request.query_params.get(LAUNCH_CODE_PARAM, "").strip()
        if code:
            if not launch_codes.consume(code):
                return JSONResponse(
                    {"detail": "Invalid or expired launch code."},
                    status_code=401,
                )
            # Strip launch_code from URL via 303 redirect and set HttpOnly cookie once
            remaining = [
                (k, v)
                for k, v in request.query_params.multi_items()
                if k != LAUNCH_CODE_PARAM
            ]
            clean_url = request.url.path or "/"
            if remaining:
                clean_url = f"{clean_url}?{urlencode(remaining)}"
            redirect = RedirectResponse(url=clean_url, status_code=303)
            redirect.set_cookie(
                key=AUTH_COOKIE_NAME,
                value=auth_token,
                httponly=True,
                samesite="strict",
                secure=False,
                path="/",
            )
            return redirect
        # Loading "/" or any SPA route without a launch code NEVER hands out the auth token
        return FileResponse(static_dir_arg / "index.html")

    @app.get("/settings")
    async def get_runtime_settings(request: Request) -> Any:
        # Handle clash between the Angular /settings page and the GET /settings JSON API:
        # direct browser HTML navigations receive index.html; API calls (/api/settings or
        # non-HTML Accept headers) remain protected and return JSON.
        accept = request.headers.get("accept", "").lower()
        is_api_prefix = bool(request.scope.get("voicedesk_is_api_prefix"))
        if static_dir_arg is not None and not is_api_prefix and "text/html" in accept:
            return _spa_index_response(request)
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
        if body.voice_language is not None:
            runtime.voice_language = body.voice_language
        if body.wake_word_enabled is not None:
            runtime.wake_word_enabled = body.wake_word_enabled
        if body.wake_word is not None:
            runtime.wake_word = body.wake_word.strip() or "hey desk"
        if body.push_to_talk is not None:
            runtime.push_to_talk = body.push_to_talk
        if body.privacy_mask_passwords is not None:
            runtime.privacy_mask_passwords = body.privacy_mask_passwords
        if body.local_only_apps is not None:
            runtime.local_only_apps = body.local_only_apps.strip()
        if body.speak_replies is not None:
            runtime.speak_replies = body.speak_replies
        if body.show_me_how is not None:
            runtime.show_me_how = body.show_me_how
        if body.strong_openrouter_model is not None:
            runtime.strong_openrouter_model = body.strong_openrouter_model.strip()
        if body.input_cost_per_m is not None:
            runtime.input_cost_per_m = body.input_cost_per_m
        if body.output_cost_per_m is not None:
            runtime.output_cost_per_m = body.output_cost_per_m
        if body.daily_spend_limit_usd is not None:
            runtime.daily_spend_limit_usd = body.daily_spend_limit_usd
            spend_tracker.daily_limit_usd = body.daily_spend_limit_usd
        if body.offline_only is not None:
            runtime.offline_only = body.offline_only
        if body.screenshot_on_demand is not None:
            runtime.screenshot_on_demand = body.screenshot_on_demand
        if body.stream_actions is not None:
            runtime.stream_actions = body.stream_actions
        out = runtime.to_public_dict(cfg)
        out["spend"] = spend_tracker.summary(daily_limit_usd=runtime.daily_spend_limit_usd)
        return out

    @app.get("/spend")
    async def get_spend_summary() -> dict[str, Any]:
        return spend_tracker.summary(daily_limit_usd=runtime.daily_spend_limit_usd)

    @app.post("/setup")
    async def first_run_setup(body: FirstRunSetupRequest) -> dict[str, Any]:
        """Store API key securely (DPAPI on Windows) and model ID; never return the key."""
        from app.safety.secrets import save_secret, upsert_env_var

        if body.llm_provider is not None:
            runtime.llm_provider = body.llm_provider
            upsert_env_var(cfg.resolved_env_file, "VOICEDESK_LLM_PROVIDER", body.llm_provider)

        if body.openrouter_model.strip():
            model_id = body.openrouter_model.strip()
            runtime.openrouter_model = model_id
            upsert_env_var(cfg.resolved_env_file, "VOICEDESK_OPENROUTER_MODEL", model_id)

        if body.openrouter_api_key.strip():
            save_secret(body.openrouter_api_key.strip(), cfg.resolved_secret_file)
            cfg.openrouter_api_key = body.openrouter_api_key.strip()

        # Always return public dict only (contains has_openrouter_key boolean, NEVER the key)
        return runtime.to_public_dict(cfg)

    def _make_strong_provider_factory() -> Callable[[], LLMProvider] | None:
        if not runtime.strong_openrouter_model.strip():
            return None
        return lambda: prov_factory("openrouter", runtime.strong_openrouter_model.strip(), cfg)

    def _find_task_dict(task_id: str) -> dict[str, Any] | None:
        state = tasks.get(task_id)
        if state is not None:
            return state.to_dict()
        for entry in history_store.load_recent(100):
            if entry.get("task_id") == task_id:
                return entry
        return None

    def _make_local_provider_factory() -> Callable[[], LLMProvider] | None:
        if not runtime.local_model_id.strip():
            return None
        return lambda: prov_factory("local_hf", runtime.local_model_id.strip(), cfg)

    @app.get("/tasks")
    async def list_tasks() -> list[dict[str, Any]]:
        by_id: dict[str, dict[str, Any]] = {}
        for entry in history_store.load_recent(50):
            tid = str(entry.get("task_id", ""))
            if tid:
                by_id[tid] = entry
        for tid, st in tasks.items():
            by_id[tid] = st.to_dict()
        ordered = sorted(by_id.values(), key=lambda t: str(t.get("created_at", "")), reverse=True)
        return ordered[:50]

    @app.get("/tasks/{task_id}")
    async def get_task(task_id: str) -> dict[str, Any]:
        found = _find_task_dict(task_id)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found.")
        return found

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
        prov_choice = body.provider or ("local_hf" if runtime.offline_only else runtime.llm_provider)
        model_choice = runtime.resolve_model(prov_choice, body.model)
        if runtime.offline_only and prov_choice != "local_hf":
            raise HTTPException(
                status_code=400,
                detail="Offline-only mode is enabled. Disable offline-only mode or use local_hf.",
            )
        if prov_choice != "local_hf" and spend_tracker.is_limit_reached(daily_limit_usd=runtime.daily_spend_limit_usd):
            raise HTTPException(
                status_code=429,
                detail=f"Daily spending limit (${runtime.daily_spend_limit_usd:.2f}) reached.",
            )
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
            privacy_mask_passwords=runtime.privacy_mask_passwords,
            local_only_apps=runtime.local_only_app_list,
            local_provider_factory=_make_local_provider_factory(),
            strong_provider_factory=_make_strong_provider_factory(),
            screenshot_on_demand=runtime.screenshot_on_demand,
            stream_actions=runtime.stream_actions,
            show_me_how=runtime.show_me_how,
            offline_only=runtime.offline_only,
            input_cost_per_m=runtime.input_cost_per_m,
            output_cost_per_m=runtime.output_cost_per_m,
            spend_tracker=spend_tracker,
        )

        tasks[task_id] = state
        active_loops[task_id] = loop

        async def _runner() -> TaskState:
            try:
                res = await loop.run(state)
                d = res.to_dict()
                d["est_cost_usd"] = (
                    0.0
                    if res.provider_name == "local_hf"
                    else estimate_cost_usd(
                        res.total_usage.input_tokens,
                        res.total_usage.output_tokens,
                        input_cost_per_m=runtime.input_cost_per_m,
                        output_cost_per_m=runtime.output_cost_per_m,
                    )
                )
                history_store.append(d)
                return res
            finally:
                active_loops.pop(task_id, None)
                active_handles.pop(task_id, None)

        active_handles[task_id] = asyncio.create_task(_runner())
        return state.to_dict()

    @app.post("/tasks/{task_id}/correct")
    async def correct_task(task_id: str, body: CorrectionRequest) -> dict[str, Any]:
        """Inject a live spoken/typed correction into a running task."""
        loop = active_loops.get(task_id)
        if loop is None:
            raise HTTPException(status_code=409, detail="Task is not currently running.")
        loop.inject_correction(body.text)
        return {"task_id": task_id, "accepted": True, "text": body.text.strip()}

    @app.post("/tasks/{task_id}/replay", status_code=202)
    async def replay_task(task_id: str) -> dict[str, Any]:
        found = _find_task_dict(task_id)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found.")
        return await start_task(
            CreateTaskRequest(
                task=str(found.get("task_text", "")),
                executor=found.get("executor") if found.get("executor") in {"windows", "android"} else None,
            )
        )

    @app.post("/tasks/{task_id}/steps/{step_num}/undo")
    async def undo_step(task_id: str, step_num: int) -> dict[str, Any]:
        found = _find_task_dict(task_id)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found.")
        target_step = next(
            (s for s in (found.get("steps") or []) if int(s.get("step", -1)) == step_num),
            None,
        )
        if target_step is None:
            raise HTTPException(status_code=404, detail=f"Step {step_num} not found in task '{task_id}'.")
        undo_meta = target_step.get("undo") or {}
        if not undo_meta.get("undoable"):
            raise HTTPException(
                status_code=400,
                detail=str(undo_meta.get("label") or "This action is not undoable."),
            )
        undo_action = str(undo_meta.get("undo_action", ""))
        undo_args = dict(undo_meta.get("undo_args") or {})
        exec_choice = found.get("executor") if found.get("executor") in {"windows", "android"} else runtime.executor
        executor = exec_factory(exec_choice, runtime.screenshot_max_width, cfg)
        active_window = await asyncio.to_thread(executor.get_active_window_title)
        decision = safety_policy.evaluate(undo_action, undo_args, active_window=active_window, reason="user undo")
        if decision.blocked:
            raise HTTPException(status_code=403, detail=decision.reason)
        if undo_action == "press_key":
            await asyncio.to_thread(executor.press_key, str(undo_args["key_or_combo"]))
        elif undo_action == "focus_window":
            from app.executors import windows_actions

            await asyncio.to_thread(windows_actions.focus_window, str(undo_args.get("title_query", "")))
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported undo action '{undo_action}'.")
        auditor.record(
            source="undo",
            executor=executor.name,
            task_id=task_id,
            action=undo_action,
            params=undo_args,
            active_window=active_window,
            decision=decision,
            status="ok",
        )
        return {"task_id": task_id, "step": step_num, "undone": True, "label": undo_meta.get("label", "")}

    @app.get("/routines")
    async def list_routines() -> list[dict[str, Any]]:
        return [r.to_dict() for r in routine_store.list_all()]

    @app.post("/routines", status_code=201)
    async def save_routine(body: SaveRoutineRequest) -> dict[str, Any]:
        found = _find_task_dict(body.task_id)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Task '{body.task_id}' not found.")
        try:
            routine = build_routine_from_task_dict(body.name, found)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        routine_store.save(routine)
        return routine.to_dict()

    @app.delete("/routines/{name}")
    async def delete_routine(name: str) -> dict[str, Any]:
        deleted = routine_store.delete(name)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Routine '{name}' not found.")
        return {"name": name, "deleted": True}

    @app.post("/routines/{name}/run", status_code=202)
    async def run_routine(name: str) -> dict[str, Any]:
        routine = routine_store.get(name)
        if routine is None:
            raise HTTPException(status_code=404, detail=f"Routine '{name}' not found.")
        for existing in tasks.values():
            if existing.status in {"queued", "running", "waiting_confirmation"}:
                raise HTTPException(
                    status_code=409,
                    detail=f"Task '{existing.task_id}' is already running. Stop it first.",
                )
        exec_choice = routine.executor if routine.executor in {"windows", "android"} else runtime.executor
        executor = exec_factory(exec_choice, runtime.screenshot_max_width, cfg)
        model_choice = runtime.resolve_model(runtime.llm_provider)
        try:
            provider = prov_factory(runtime.llm_provider, model_choice, cfg)
        except LLMError:
            # Allow routine replay even without an LLM configured (fails only if fallback is needed)
            class _NoopProvider(LLMProvider):
                provider_name = "none"

                async def next_action(self, **kwargs):
                    raise LLMError("Routine target missing and no LLM provider is configured for fallback.")

            provider = _NoopProvider(model="", api_key="")

        task_id = uuid.uuid4().hex[:12]
        state = TaskState(
            task_id=task_id,
            task_text=routine.task_text or f"Routine: {routine.name}",
            executor_name=executor.name,
            provider_name=provider.provider_name,
            model=provider.model,
            max_steps=runtime.max_steps,
            max_duration_seconds=runtime.max_duration_seconds,
        )
        loop = AgentLoop(
            executor=executor,
            provider=provider,
            policy=safety_policy,
            audit_logger=auditor,
            max_steps=runtime.max_steps,
            max_duration_seconds=runtime.max_duration_seconds,
            history_screenshots=runtime.history_screenshots,
            event_callback=ws_manager.broadcast,
            training_recorder=recorder,
            privacy_mask_passwords=runtime.privacy_mask_passwords,
            local_only_apps=runtime.local_only_app_list,
            local_provider_factory=_make_local_provider_factory(),
        )
        tasks[task_id] = state
        active_loops[task_id] = loop

        async def _routine_runner() -> TaskState:
            try:
                res = await loop.run_routine(state, routine)
                history_store.append(res.to_dict())
                return res
            finally:
                active_loops.pop(task_id, None)
                active_handles.pop(task_id, None)

        active_handles[task_id] = asyncio.create_task(_routine_runner())
        return state.to_dict()

    @app.post("/android/pair")
    async def android_pair(body: AndroidPairRequest) -> dict[str, Any]:
        adb_exec = AndroidAdbExecutor(adb_path=cfg.adb_path, device_serial=cfg.adb_device)
        try:
            msg = await asyncio.to_thread(adb_exec.pair_wireless, body.host_port, body.pairing_code)
            return {"ok": True, "message": msg}
        except AdbError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/android/connect")
    async def android_connect(body: AndroidConnectRequest) -> dict[str, Any]:
        adb_exec = AndroidAdbExecutor(adb_path=cfg.adb_path, device_serial=cfg.adb_device)
        try:
            msg = await asyncio.to_thread(adb_exec.connect_wireless, body.host_port)
            return {"ok": True, "message": msg}
        except AdbError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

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
        # Require valid local auth token via query param or HttpOnly cookie BEFORE accept
        candidate = (
            ws.query_params.get("token", "").strip()
            or extract_token_from_headers(ws.headers)
            or extract_cookie_token(ws.headers)
        )
        if not verify_token(candidate, auth_token):
            await ws.close(code=4401)
            return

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

    # Mount SPA route when the production Angular bundle exists
    if static_dir_arg is not None:
        reserved_prefixes = ("health", "auth/", "settings", "setup", "spend", "tasks", "routines", "android", "transcribe", "ws", "docs", "openapi.json", "redoc", "api/")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str, request: Request):
            if full_path and any(full_path == p.rstrip("/") or full_path.startswith(p) for p in reserved_prefixes):
                raise HTTPException(status_code=404, detail="Not found.")
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_file() and dist_dir.resolve() in candidate.parents:
                return FileResponse(candidate)
            return _spa_index_response(request)

    return app


app = create_app()


def main() -> None:
    """Start the VoiceDesk backend and open the UI with a one-time launch code."""
    import uvicorn

    install_access_log_redactor()
    cfg = get_settings()
    code = app.state.launch_codes.issue()
    url = f"http://localhost:{cfg.port}/?{LAUNCH_CODE_PARAM}={code}"
    if os.environ.get("VOICEDESK_NO_BROWSER", "").strip().lower() not in {"1", "true", "yes"}:
        timer = threading.Timer(1.2, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()
    uvicorn.run(app, host=cfg.host, port=cfg.port)


if __name__ == "__main__":
    main()
