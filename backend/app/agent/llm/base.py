"""Abstract LLM provider interface and shared data structures."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class LLMError(RuntimeError):
    """Non-retryable error from an LLM provider (e.g. bad config, missing key)."""


class TransientLLMError(LLMError):
    """Retryable network/server error from an LLM provider."""


class RateLimitError(TransientLLMError):
    """Retryable rate-limit (HTTP 429) error from an LLM provider."""


@dataclass(frozen=True)
class TokenUsage:
    """Token consumption reported for a single model call or accumulated over a task."""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )


@dataclass(frozen=True)
class ToolCall:
    """Single action/tool requested by the model."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    call_id: str = ""


@dataclass(frozen=True)
class AgentTurn:
    """Result of one LLM reasoning turn.

    Supports either a single `tool_call` or a multi-action batch via `tool_calls`.
    """

    tool_call: ToolCall | None
    text: str = ""
    usage: TokenUsage = field(default_factory=TokenUsage)
    raw_error: str = ""
    tool_calls: tuple[ToolCall, ...] = ()

    @property
    def all_tool_calls(self) -> list[ToolCall]:
        """Return ordered list of requested tool calls (1 or more)."""
        if self.tool_calls:
            return list(self.tool_calls)
        return [self.tool_call] if self.tool_call is not None else []


@dataclass
class HistoryItem:
    """One recorded step kept in the agent's rolling conversation history.

    `screenshot_bytes` may be trimmed to `None` on older steps to save tokens.
    """

    step: int
    action_name: str
    action_args: dict[str, Any]
    result_text: str
    assistant_text: str = ""
    screenshot_bytes: bytes | None = None


class LLMProvider(ABC):
    """Interface implemented by OpenRouter, Local HF, and test fake providers."""

    provider_name: str = "base"

    def __init__(self, model: str, api_key: str = "") -> None:
        self.model = model.strip()
        self.api_key = api_key.strip()

    @abstractmethod
    async def next_action(
        self,
        *,
        system_prompt: str,
        task: str,
        latest_screenshot: bytes | None,
        history: list[HistoryItem],
    ) -> AgentTurn:
        """Choose the next tool call given the task, history, and optional screenshot."""


def create_provider(
    provider_name: str,
    model: str,
    *,
    openrouter_api_key: str = "",
    openrouter_base_url: str = "https://openrouter.ai/api/v1",
    openrouter_site_url: str = "",
    openrouter_app_name: str = "VoiceDesk",
    local_adapter_path: str = "",
    local_quant: str = "none",
    local_device: str = "auto",
    local_max_new_tokens: int = 256,
) -> LLMProvider:
    """Factory returning the configured LLM provider.

    Model names are NEVER hardcoded; the caller must supply `model` via `.env`
    or request configuration.
    """
    choice = provider_name.strip().lower()
    if choice == "local_hf":
        # Lazy import so torch/transformers stay optional when using OpenRouter
        from .local_hf_provider import LocalHFProvider

        if not model or not model.strip():
            raise LLMError(
                "VOICEDESK_LOCAL_MODEL_ID is not set. Add a Hugging Face model ID in .env."
            )
        return LocalHFProvider(
            model=model,
            adapter_path=local_adapter_path,
            quant=local_quant,
            device=local_device,
            max_new_tokens=local_max_new_tokens,
        )

    if choice == "openrouter":
        from .openrouter_provider import OpenRouterProvider

        if not model or not model.strip():
            raise LLMError(
                "VOICEDESK_OPENROUTER_MODEL is not set. Pick a vision + tool-calling "
                "model ID from https://openrouter.ai/models and set it in .env."
            )
        if not openrouter_api_key:
            raise LLMError(
                "OPENROUTER_API_KEY is missing. Set it in .env or switch VOICEDESK_LLM_PROVIDER=local_hf."
            )
        return OpenRouterProvider(
            model=model,
            api_key=openrouter_api_key,
            base_url=openrouter_base_url,
            site_url=openrouter_site_url,
            app_name=openrouter_app_name,
        )

    raise LLMError(
        f"Unknown LLM provider '{provider_name}'. Choose 'openrouter' or 'local_hf'."
    )
