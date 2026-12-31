"""Unit tests for OpenRouterProvider and provider registration."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent.llm.base import HistoryItem, LLMError, create_provider
from app.agent.llm.openrouter_provider import OpenRouterProvider, build_openrouter_messages


def test_create_provider_openrouter_and_validation():
    provider = create_provider(
        "openrouter",
        "openai/gpt-4o-mini",
        openrouter_api_key="sk-or-test-key",
        openrouter_base_url="https://openrouter.ai/api/v1/",
        openrouter_site_url="http://localhost:4200",
        openrouter_app_name="VoiceDesk Test",
    )
    assert isinstance(provider, OpenRouterProvider)
    assert provider.provider_name == "openrouter"
    assert provider.model == "openai/gpt-4o-mini"
    assert provider.base_url == "https://openrouter.ai/api/v1"
    assert provider.default_headers["HTTP-Referer"] == "http://localhost:4200"
    assert provider.default_headers["X-Title"] == "VoiceDesk Test"

    with pytest.raises(LLMError, match="OPENROUTER_API_KEY"):
        create_provider("openrouter", "openai/gpt-4o-mini", openrouter_api_key="")

    with pytest.raises(LLMError, match="VOICEDESK_OPENROUTER_MODEL"):
        create_provider("openrouter", "", openrouter_api_key="sk-or-test-key")

    with pytest.raises(LLMError, match="Unknown LLM provider"):
        create_provider("anthropic", "some-model")


@pytest.mark.asyncio
async def test_openrouter_next_action_parses_tool_call_and_usage():
    fake_resp = SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=120, completion_tokens=24),
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="Opening Notepad",
                    tool_calls=[
                        SimpleNamespace(
                            id="call_1",
                            function=SimpleNamespace(
                                name="press_key",
                                arguments='{"key_or_combo": "win+r", "reason": "open Run"}',
                            ),
                        )
                    ],
                )
            )
        ],
    )
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(return_value=fake_resp))
        )
    )
    provider = OpenRouterProvider(
        model="google/gemini-2.5-flash",
        api_key="sk-or-test",
        client=fake_client,
    )

    turn = await provider.next_action(
        system_prompt="sys",
        task="open Notepad",
        latest_screenshot=b"\x89PNGfake",
        history=[],
    )
    assert turn.tool_call is not None
    assert turn.tool_call.name == "press_key"
    assert turn.tool_call.arguments == {"key_or_combo": "win+r", "reason": "open Run"}
    assert turn.usage.input_tokens == 120
    assert turn.usage.output_tokens == 24
    assert turn.usage.total_tokens == 144

    kwargs = fake_client.chat.completions.create.call_args.kwargs
    assert kwargs["model"] == "google/gemini-2.5-flash"
    assert kwargs["max_tokens"] == 1024
    assert "max_completion_tokens" not in kwargs


@pytest.mark.asyncio
async def test_openrouter_handles_invalid_tool_json():
    fake_resp = SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="",
                    tool_calls=[
                        SimpleNamespace(
                            id="call_bad",
                            function=SimpleNamespace(name="click", arguments="{not json"),
                        )
                    ],
                )
            )
        ],
    )
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(return_value=fake_resp))
        )
    )
    provider = OpenRouterProvider(
        model="test/model",
        api_key="sk-or-test",
        client=fake_client,
    )
    turn = await provider.next_action(
        system_prompt="sys",
        task="click",
        latest_screenshot=b"\x89PNGfake",
        history=[],
    )
    assert turn.tool_call is None
    assert "Invalid tool JSON" in turn.raw_error


@pytest.mark.asyncio
async def test_openrouter_parses_multi_action_batch_capped_at_five():
    raw_calls = [
        SimpleNamespace(
            id=f"call_{i}",
            function=SimpleNamespace(
                name="click",
                arguments=f'{{"x": {i * 10}, "y": 20, "reason": "step {i}"}}',
            ),
        )
        for i in range(7)
    ]
    fake_resp = SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=200, completion_tokens=60),
        choices=[SimpleNamespace(message=SimpleNamespace(content="batch", tool_calls=raw_calls))],
    )
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(return_value=fake_resp))
        )
    )
    provider = OpenRouterProvider(model="test/model", api_key="sk-or-test", client=fake_client)
    turn = await provider.next_action(
        system_prompt="sys",
        task="do batch",
        latest_screenshot=b"\x89PNGfake",
        history=[],
    )
    assert len(turn.all_tool_calls) == 5
    assert turn.tool_call == turn.all_tool_calls[0]
    assert [c.arguments["x"] for c in turn.all_tool_calls] == [0, 10, 20, 30, 40]


def test_openrouter_history_screenshot_label_says_before_step():
    hist = [
        HistoryItem(
            step=2,
            action_name="click",
            action_args={"x": 10, "y": 20},
            result_text="Clicked",
            screenshot_bytes=b"\x89PNGfake",
        )
    ]
    msgs = build_openrouter_messages("sys", "task", hist, b"\x89PNGlatest")
    texts = [
        part["text"]
        for part in msgs[1]["content"]
        if isinstance(part, dict) and part.get("type") == "text"
    ]
    assert any("before step 2" in t for t in texts)
    assert not any("after step 2" in t for t in texts)
