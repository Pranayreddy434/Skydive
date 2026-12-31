"""Unit tests for LocalHFProvider using a fake model loader and generator."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.agent.llm.base import LLMError, TokenUsage, create_provider
from app.agent.llm.local_hf_provider import LocalHFProvider


def _make_png(w: int = 1280, h: int = 720) -> bytes:
    img = Image.new("RGB", (w, h), color=(20, 40, 80))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_create_provider_registers_local_hf():
    provider = create_provider(
        "local_hf",
        "showlab/ShowUI-2B",
        local_quant="none",
        local_device="cpu",
    )
    assert isinstance(provider, LocalHFProvider)
    assert provider.provider_name == "local_hf"
    assert provider.model == "showlab/ShowUI-2B"

    with pytest.raises(LLMError, match="VOICEDESK_LOCAL_MODEL_ID"):
        create_provider("local_hf", "")


@pytest.mark.asyncio
async def test_lazy_load_once_and_caches_in_memory():
    load_calls = 0

    def fake_loader(model_id, adapter_path, quant, device):
        nonlocal load_calls
        load_calls += 1
        return object(), object()

    def fake_gen(model, processor, image, prompt_text, max_new_tokens):
        return '{"action":"press_key","key_or_combo":"win+r","reason":"open Run"}', TokenUsage(100, 18)

    provider = LocalHFProvider(
        model="fake/gui-model",
        model_loader=fake_loader,
        generator=fake_gen,
        use_cache=False,
    )
    assert load_calls == 0  # Lazy: not loaded on __init__

    turn1 = await provider.next_action(
        system_prompt="sys",
        task="open Notepad",
        latest_screenshot=_make_png(),
        history=[],
    )
    turn2 = await provider.next_action(
        system_prompt="sys",
        task="open Notepad",
        latest_screenshot=_make_png(),
        history=[],
    )
    assert load_calls == 1  # Loaded once and kept in memory
    assert turn1.tool_call is not None and turn1.tool_call.name == "press_key"
    assert turn2.tool_call is not None and turn2.tool_call.arguments["key_or_combo"] == "win+r"


@pytest.mark.asyncio
async def test_retries_once_on_malformed_output_then_succeeds():
    outputs = [
        ("Oops I forgot JSON formatting!", TokenUsage(50, 8)),
        ('{"action":"click","x":640,"y":360,"reason":"retry ok"}', TokenUsage(60, 14)),
    ]
    calls = 0

    def fake_gen(model, processor, image, prompt_text, max_new_tokens):
        nonlocal calls
        calls += 1
        if calls == 2:
            assert "could not be parsed" in prompt_text
        return outputs[calls - 1]

    provider = LocalHFProvider(
        model="fake/gui-model",
        model_loader=lambda *_: (object(), object()),
        generator=fake_gen,
        use_cache=False,
    )
    turn = await provider.next_action(
        system_prompt="sys",
        task="click center",
        latest_screenshot=_make_png(),
        history=[],
    )
    assert calls == 2
    assert turn.tool_call is not None and turn.tool_call.name == "click"
    assert turn.usage.total_tokens == 132


@pytest.mark.asyncio
async def test_fails_safely_after_second_malformed_output():
    provider = LocalHFProvider(
        model="fake/gui-model",
        model_loader=lambda *_: (object(), object()),
        generator=lambda *_: ("still invalid output", TokenUsage(40, 5)),
        use_cache=False,
    )
    turn = await provider.next_action(
        system_prompt="sys",
        task="open Notepad",
        latest_screenshot=_make_png(),
        history=[],
    )
    assert turn.tool_call is None
    assert "failed to parse after retry" in turn.raw_error
