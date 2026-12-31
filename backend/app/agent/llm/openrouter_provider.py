"""OpenRouter API provider implementation (OpenAI-compatible Chat Completions).

Lets VoiceDesk use any vision + tool-calling model hosted on OpenRouter
(https://openrouter.ai/models) with a single API key and configurable model ID.
"""

from __future__ import annotations

import base64
import io
import json
from typing import Any

from PIL import Image

from app.agent.tools import to_openai_tools

from .base import (
    AgentTurn,
    HistoryItem,
    LLMError,
    LLMProvider,
    RateLimitError,
    TokenUsage,
    ToolCall,
    TransientLLMError,
)

DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def _image_data_url(data: bytes, *, jpeg_quality: int = 72) -> str:
    """Encode screenshot as compact JPEG for faster uploads (falls back to PNG)."""
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
        encoded = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{encoded}"
    except Exception:
        encoded = base64.b64encode(data).decode("ascii")
        return f"data:image/png;base64,{encoded}"


def build_openrouter_messages(
    system_prompt: str,
    task: str,
    history: list[HistoryItem],
    latest_screenshot: bytes,
) -> list[dict[str, Any]]:
    """Build OpenAI-compatible Chat Completions messages with rolling screenshot history."""
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]

    if not history:
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"Task: {task}\n\nHere is the current screen."},
                    {
                        "type": "image_url",
                        "image_url": {"url": _image_data_url(latest_screenshot)},
                    },
                ],
            }
        )
        return messages

    lines = [f"Task: {task}", "", "Previous steps:"]
    for item in history:
        lines.append(
            f"- Step {item.step}: {item.action_name}({item.action_args}) "
            f"-> {item.result_text}"
        )
    lines.append("")
    lines.append("Decide the next action (or a short safe batch of actions) using the latest screenshot below.")

    content: list[dict[str, Any]] = [{"type": "text", "text": "\n".join(lines)}]
    for item in history:
        if item.screenshot_bytes:
            content.append(
                {
                    "type": "text",
                    "text": f"[Historical screenshot before step {item.step}]",
                }
            )
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": _image_data_url(item.screenshot_bytes)},
                }
            )

    content.append({"type": "text", "text": "[Latest screenshot]"})
    content.append(
        {
            "type": "image_url",
            "image_url": {"url": _image_data_url(latest_screenshot)},
        }
    )
    messages.append({"role": "user", "content": content})
    return messages


class OpenRouterProvider(LLMProvider):
    """Uses OpenRouter's OpenAI-compatible endpoint via the `openai` SDK."""

    provider_name = "openrouter"

    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        base_url: str = DEFAULT_OPENROUTER_BASE_URL,
        site_url: str = "",
        app_name: str = "VoiceDesk",
        max_tokens: int = 1024,
        client: Any | None = None,
    ) -> None:
        super().__init__(model=model, api_key=api_key)
        self.base_url = (base_url or DEFAULT_OPENROUTER_BASE_URL).strip().rstrip("/")
        self.site_url = site_url.strip()
        self.app_name = app_name.strip() or "VoiceDesk"
        self.max_tokens = max_tokens

        import openai

        self._openai = openai
        default_headers: dict[str, str] = {"X-Title": self.app_name}
        if self.site_url:
            default_headers["HTTP-Referer"] = self.site_url
        self.default_headers = default_headers

        self._client = client or openai.AsyncOpenAI(
            base_url=self.base_url,
            api_key=self.api_key,
            default_headers=default_headers,
        )
        self._tools = to_openai_tools()

    async def next_action(
        self,
        *,
        system_prompt: str,
        task: str,
        latest_screenshot: bytes,
        history: list[HistoryItem],
    ) -> AgentTurn:
        messages = build_openrouter_messages(system_prompt, task, history, latest_screenshot)
        try:
            response = await self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                tools=self._tools,
                tool_choice="auto",
                max_tokens=self.max_tokens,
            )
        except self._openai.RateLimitError as exc:
            raise RateLimitError(f"OpenRouter rate limit: {exc}") from exc
        except (
            self._openai.APIConnectionError,
            self._openai.APITimeoutError,
            self._openai.InternalServerError,
        ) as exc:
            raise TransientLLMError(f"OpenRouter temporary error: {exc}") from exc
        except self._openai.APIStatusError as exc:
            if getattr(exc, "status_code", 0) >= 500:
                raise TransientLLMError(
                    f"OpenRouter server error ({exc.status_code}): {exc}"
                ) from exc
            raise LLMError(f"OpenRouter API error ({exc.status_code}): {exc}") from exc
        except Exception as exc:
            raise TransientLLMError(f"OpenRouter request failed: {exc}") from exc

        usage_obj = getattr(response, "usage", None)
        usage = TokenUsage(
            input_tokens=int(getattr(usage_obj, "prompt_tokens", 0) or 0),
            output_tokens=int(getattr(usage_obj, "completion_tokens", 0) or 0),
        )

        choices = getattr(response, "choices", []) or []
        if not choices:
            return AgentTurn(
                tool_call=None,
                usage=usage,
                raw_error="OpenRouter returned no choices.",
            )

        message = choices[0].message
        text = str(getattr(message, "content", "") or "").strip()
        tool_calls = getattr(message, "tool_calls", None) or []
        if not tool_calls:
            return AgentTurn(tool_call=None, text=text, usage=usage)

        parsed_calls: list[ToolCall] = []
        for tc in tool_calls[:5]:  # Cap batch size to keep actions safe & predictable
            raw_args = getattr(tc.function, "arguments", "{}") or "{}"
            try:
                parsed_args = json.loads(raw_args)
                if not isinstance(parsed_args, dict):
                    raise ValueError("Arguments must be a JSON object")
            except Exception as exc:
                if not parsed_calls:
                    return AgentTurn(
                        tool_call=None,
                        text=text,
                        usage=usage,
                        raw_error=f"Invalid tool JSON arguments ({raw_args!r}): {exc}",
                    )
                break
            parsed_calls.append(
                ToolCall(
                    name=str(tc.function.name),
                    arguments=parsed_args,
                    call_id=str(getattr(tc, "id", "")),
                )
            )

        return AgentTurn(
            tool_call=parsed_calls[0],
            tool_calls=tuple(parsed_calls),
            text=text,
            usage=usage,
        )
