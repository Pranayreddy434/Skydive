"""Application settings loaded from environment variables and `.env`."""

from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve repo root `.env` relative to backend/app/config.py
_REPO_ROOT = Path(__file__).resolve().parents[2]


def is_packaged() -> bool:
    """Return True when running from a frozen PyInstaller executable."""
    return bool(getattr(sys, "frozen", False))


def get_app_data_dir() -> Path:
    """Return per-user writable data dir (`%LOCALAPPDATA%\\VoiceDesk` when packaged)."""
    if is_packaged():
        base = os.environ.get("LOCALAPPDATA", "").strip()
        if base:
            return Path(base) / "VoiceDesk"
        return Path.home() / "AppData" / "Local" / "VoiceDesk"
    return _REPO_ROOT


_DEFAULT_ENV_FILE = get_app_data_dir() / ".env"

DEFAULT_BLOCKED_APPS = (
    "1password,bitwarden,keepass,lastpass,dashlane,nordpass,proton pass,"
    "bank,banking,chase,wells fargo,citibank,paypal,coinbase,metamask"
)


class Settings(BaseSettings):
    """Typed configuration for VoiceDesk loaded from `.env`."""

    model_config = SettingsConfigDict(
        env_file=str(_DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # Executor
    executor: Literal["windows", "android"] = Field(
        default="windows", alias="VOICEDESK_EXECUTOR"
    )
    screenshot_max_width: int = Field(
        default=1280, ge=320, le=3840, alias="VOICEDESK_SCREENSHOT_MAX_WIDTH"
    )
    windows_monitor: int = Field(
        default=1, ge=0, alias="VOICEDESK_WINDOWS_MONITOR"
    )
    adb_path: str = Field(default="", alias="VOICEDESK_ADB_PATH")
    adb_device: str = Field(default="", alias="VOICEDESK_ADB_DEVICE")

    # LLM Provider (no hardcoded model names; configured via .env)
    llm_provider: Literal["openrouter", "local_hf"] = Field(
        default="openrouter", alias="VOICEDESK_LLM_PROVIDER"
    )
    llm_model: str = Field(default="", alias="VOICEDESK_LLM_MODEL")
    # OpenRouter configuration (https://openrouter.ai/models)
    openrouter_model: str = Field(default="", alias="VOICEDESK_OPENROUTER_MODEL")
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", alias="VOICEDESK_OPENROUTER_BASE_URL"
    )
    openrouter_site_url: str = Field(default="", alias="VOICEDESK_OPENROUTER_SITE_URL")
    openrouter_app_name: str = Field(
        default="VoiceDesk", alias="VOICEDESK_OPENROUTER_APP_NAME"
    )

    # Local Hugging Face provider (offline-capable, no external API calls)
    local_model_id: str = Field(default="", alias="VOICEDESK_LOCAL_MODEL_ID")
    local_adapter_path: str = Field(default="", alias="VOICEDESK_LOCAL_ADAPTER_PATH")
    local_quant: Literal["none", "8bit", "4bit"] = Field(
        default="none", alias="VOICEDESK_LOCAL_QUANT"
    )
    local_device: Literal["auto", "cuda", "cpu"] = Field(
        default="auto", alias="VOICEDESK_LOCAL_DEVICE"
    )
    local_max_new_tokens: int = Field(
        default=256, ge=16, le=2048, alias="VOICEDESK_LOCAL_MAX_NEW_TOKENS"
    )

    # Opt-in training data recording (default OFF)
    record_training_data: bool = Field(
        default=False, alias="VOICEDESK_RECORD_TRAINING_DATA"
    )
    record_dir: str = Field(default="ml/data/raw", alias="VOICEDESK_RECORD_DIR")

    # Agent limits
    max_steps: int = Field(default=25, ge=1, le=200, alias="VOICEDESK_MAX_STEPS")
    max_duration_seconds: int = Field(
        default=300, ge=10, le=3600, alias="VOICEDESK_MAX_DURATION_SECONDS"
    )
    history_screenshots: int = Field(
        default=1, ge=1, le=10, alias="VOICEDESK_HISTORY_SCREENSHOTS"
    )

    # Safety
    killswitch_hotkey: str = Field(
        default="ctrl+alt+q", alias="VOICEDESK_KILLSWITCH_HOTKEY"
    )
    blocked_apps: str = Field(
        default=DEFAULT_BLOCKED_APPS, alias="VOICEDESK_BLOCKED_APPS"
    )
    audit_log_path: str = Field(
        default="logs/actions.jsonl", alias="VOICEDESK_AUDIT_LOG_PATH"
    )
    # Privacy mode (Phase 3)
    privacy_mask_passwords: bool = Field(
        default=True, alias="VOICEDESK_PRIVACY_MASK_PASSWORDS"
    )
    local_only_apps: str = Field(
        default="", alias="VOICEDESK_LOCAL_ONLY_APPS"
    )
    # Voice / Indian-language / Wake-word / PTT defaults (Phase 3)
    voice_language: Literal["en-US", "en-IN", "te-IN", "hi-IN"] = Field(
        default="en-US", alias="VOICEDESK_VOICE_LANGUAGE"
    )
    wake_word_enabled: bool = Field(
        default=False, alias="VOICEDESK_WAKE_WORD_ENABLED"
    )
    wake_word: str = Field(
        default="hey desk", alias="VOICEDESK_WAKE_WORD"
    )
    push_to_talk: bool = Field(
        default=False, alias="VOICEDESK_PUSH_TO_TALK"
    )
    speak_replies: bool = Field(
        default=False, alias="VOICEDESK_SPEAK_REPLIES"
    )
    show_me_how: bool = Field(
        default=False, alias="VOICEDESK_SHOW_ME_HOW"
    )
    # Phase 4: Cost, routing, offline mode
    strong_openrouter_model: str = Field(
        default="", alias="VOICEDESK_STRONG_OPENROUTER_MODEL"
    )
    input_cost_per_m: float = Field(
        default=0.0, ge=0.0, alias="VOICEDESK_INPUT_COST_PER_M"
    )
    output_cost_per_m: float = Field(
        default=0.0, ge=0.0, alias="VOICEDESK_OUTPUT_COST_PER_M"
    )
    daily_spend_limit_usd: float = Field(
        default=0.0, ge=0.0, alias="VOICEDESK_DAILY_SPEND_LIMIT_USD"
    )
    offline_only: bool = Field(
        default=False, alias="VOICEDESK_OFFLINE_ONLY"
    )
    screenshot_on_demand: bool = Field(
        default=True, alias="VOICEDESK_SCREENSHOT_ON_DEMAND"
    )
    stream_actions: bool = Field(
        default=False, alias="VOICEDESK_STREAM_ACTIONS"
    )
    # Auth (random token auto-generated if blank)
    auth_token: str = Field(default="", alias="VOICEDESK_AUTH_TOKEN")
    auth_token_file: str = Field(default="logs/.auth_token", alias="VOICEDESK_AUTH_TOKEN_FILE")
    allowed_hosts: str = Field(
        default="127.0.0.1,localhost,::1,testserver", alias="VOICEDESK_ALLOWED_HOSTS"
    )
    allowed_origins: str = Field(
        default="127.0.0.1,localhost,::1,testserver", alias="VOICEDESK_ALLOWED_ORIGINS"
    )

    # Optional Whisper-compatible transcription
    transcribe_api_key: str = Field(default="", alias="VOICEDESK_TRANSCRIBE_API_KEY")
    transcribe_base_url: str = Field(default="", alias="VOICEDESK_TRANSCRIBE_BASE_URL")
    transcribe_model: str = Field(default="", alias="VOICEDESK_TRANSCRIBE_MODEL")

    # Server
    host: str = Field(default="127.0.0.1", alias="VOICEDESK_HOST")
    port: int = Field(default=8000, ge=1, le=65535, alias="VOICEDESK_PORT")
    mcp_host: str = Field(default="127.0.0.1", alias="VOICEDESK_MCP_HOST")
    mcp_port: int = Field(default=8001, ge=1, le=65535, alias="VOICEDESK_MCP_PORT")

    @property
    def blocked_app_list(self) -> list[str]:
        """Return normalized lowercase substrings for the app/window blocklist."""
        return [
            item.strip().lower()
            for item in self.blocked_apps.split(",")
            if item.strip()
        ]

    @property
    def resolved_env_file(self) -> Path:
        return get_app_data_dir() / ".env"

    @property
    def resolved_secret_file(self) -> Path:
        if is_packaged():
            return get_app_data_dir() / "openrouter_key.dpapi"
        return self.resolved_audit_log_path.parent / "openrouter_key.dpapi"

    @property
    def resolved_audit_log_path(self) -> Path:
        """Resolve audit log path (`%LOCALAPPDATA%\\VoiceDesk\\logs` when packaged)."""
        path = Path(self.audit_log_path)
        if path.is_absolute():
            return path
        if is_packaged():
            return get_app_data_dir() / path
        backend_root = Path(__file__).resolve().parents[1]
        return backend_root / path

    @property
    def resolved_record_dir(self) -> Path:
        """Resolve the opt-in training recording directory."""
        path = Path(self.record_dir)
        if path.is_absolute():
            return path
        return get_app_data_dir() / path

    @property
    def resolved_token_file(self) -> Path:
        """Resolve local auth token file (`%LOCALAPPDATA%\\VoiceDesk\\logs` when packaged)."""
        path = Path(self.auth_token_file)
        if path.is_absolute():
            return path
        if is_packaged():
            return get_app_data_dir() / path
        backend_root = Path(__file__).resolve().parents[1]
        return backend_root / path

    @property
    def allowed_host_list(self) -> list[str]:
        return [h.strip().lower() for h in self.allowed_hosts.split(",") if h.strip()]

    @property
    def allowed_origin_list(self) -> list[str]:
        return [o.strip().lower() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def local_only_app_list(self) -> list[str]:
        return [item.strip().lower() for item in self.local_only_apps.split(",") if item.strip()]

    @property
    def resolved_routines_path(self) -> Path:
        return self.resolved_audit_log_path.parent / "routines.json"

    @property
    def resolved_history_path(self) -> Path:
        return self.resolved_audit_log_path.parent / "task_history.jsonl"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance (loading DPAPI secret if `.env` key is blank)."""
    s = Settings()
    if not s.openrouter_api_key:
        from app.safety.secrets import load_secret

        stored = load_secret(s.resolved_secret_file)
        if stored:
            s.openrouter_api_key = stored
    return s

