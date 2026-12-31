"""Local Hugging Face vision-language model provider (offline-capable, optional LoRA).

No external API calls are made during inference. Once downloaded from Hugging Face
Hub (or cached locally with `HF_HUB_OFFLINE=1`), everything runs locally on your GPU
or CPU.

ML dependencies (`torch`, `transformers`, `peft`, `bitsandbytes`) are imported
lazily so normal backend installs stay light.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import time
from typing import Any, Callable

from PIL import Image

from .base import AgentTurn, HistoryItem, LLMError, LLMProvider, TokenUsage
from .local_hf_parser import parse_local_model_output

logger = logging.getLogger(__name__)

# In-process singleton cache so the model stays in memory between steps/tasks
_MODEL_CACHE: dict[tuple[str, str, str, str], tuple[Any, Any]] = {}


def _format_local_prompt(
    system_prompt: str,
    task: str,
    history: list[HistoryItem],
    width: int,
    height: int,
    *,
    retry_hint: bool = False,
) -> str:
    """Build a compact prompt guiding open-weight GUI VLMs to emit a parseable action."""
    lines = [
        system_prompt,
        "",
        f"Current task: {task}",
        f"Screen size: {width}x{height} pixels.",
    ]
    if history:
        lines.append("Recent steps:")
        for item in history[-5:]:
            lines.append(f"- Step {item.step}: {item.action_name}({item.action_args}) -> {item.result_text}")
    lines.extend(
        [
            "",
            "Respond with ONE action as strict JSON (no extra prose):",
            '  {"action":"click","x":640,"y":360,"reason":"..."}',
            '  {"action":"type_text","text":"hello","reason":"..."}',
            '  {"action":"press_key","key_or_combo":"win+r","reason":"..."}',
            '  {"action":"scroll","x":640,"y":360,"dy":-3,"reason":"..."}',
            '  {"action":"wait","seconds":1.0,"reason":"..."}',
            '  {"action":"done","success":true,"summary":"..."}',
        ]
    )
    if retry_hint:
        lines.append("")
        lines.append(
            "IMPORTANT: Your previous output could not be parsed. Output ONLY ONE valid JSON object."
        )
    return "\n".join(lines)


def _default_load_hf_model(
    model_id: str,
    adapter_path: str,
    quant: str,
    device: str,
) -> tuple[Any, Any]:
    """Load a Hugging Face VLM + processor with optional bitsandbytes & LoRA adapter."""
    try:
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor
    except ImportError as exc:
        raise LLMError(
            "Local Hugging Face dependencies are not installed. "
            "Run `.\\scripts\\ml_setup.ps1` (or `pip install -r ml/requirements-ml.txt`)."
        ) from exc

    q = quant.strip().lower()
    dev = device.strip().lower()
    use_cuda = (dev == "cuda") or (dev == "auto" and torch.cuda.is_available())
    local_only = os.environ.get("HF_HUB_OFFLINE", "").strip() in {"1", "true", "yes"}

    if q in {"4bit", "8bit"} and not use_cuda:
        raise LLMError(
            f"VOICEDESK_LOCAL_QUANT={q} requires a CUDA GPU (bitsandbytes). "
            "On CPU, set VOICEDESK_LOCAL_QUANT=none and VOICEDESK_LOCAL_DEVICE=cpu."
        )

    load_kwargs: dict[str, Any] = {
        "local_files_only": local_only,
        "trust_remote_code": True,
    }
    if q in {"4bit", "8bit"}:
        from transformers import BitsAndBytesConfig

        if q == "4bit":
            load_kwargs["quantization_config"] = BitsAndBytesConfig(
                load_in_4bit=True,
                bnb_4bit_quant_type="nf4",
                bnb_4bit_use_double_quant=True,
                bnb_4bit_compute_dtype=torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16,
            )
        else:
            load_kwargs["quantization_config"] = BitsAndBytesConfig(load_in_8bit=True)
        load_kwargs["device_map"] = "auto"
    else:
        # Use half precision + low_cpu_mem_usage on CPU too so a 2B model takes ~4.4 GB
        # instead of ~8.8 GB RAM (float32). Replace deprecated `torch_dtype` with `dtype`.
        load_kwargs["dtype"] = torch.float16 if use_cuda else torch.bfloat16
        load_kwargs["low_cpu_mem_usage"] = True
        load_kwargs["use_safetensors"] = True
        load_kwargs["device_map"] = "auto" if use_cuda else None

    start = time.monotonic()
    logger.info(
        "Loading local HF model '%s' (quant=%s, device=%s, adapter=%s, offline=%s)...",
        model_id,
        q,
        dev,
        adapter_path or "none",
        local_only,
    )
    # Resolve relative adapter paths against the repo root (since uvicorn runs from backend/)
    resolved_adapter = adapter_path
    if adapter_path:
        from pathlib import Path

        cand = Path(adapter_path)
        if not cand.is_absolute() and not cand.exists():
            repo_cand = Path(__file__).resolve().parents[4] / cand
            if repo_cand.exists():
                resolved_adapter = str(repo_cand)
                logger.info("Resolved adapter path relative to repo root: '%s'.", resolved_adapter)

    # Prefer the processor saved alongside the adapter when present (avoids
    # Qwen2VL `size` schema mismatches in older Hub `preprocessor_config.json` files).
    processor_source = model_id
    if resolved_adapter:
        from pathlib import Path

        if (Path(resolved_adapter) / "preprocessor_config.json").exists():
            processor_source = resolved_adapter
            logger.info("Loading processor from adapter path '%s'.", resolved_adapter)

    try:
        processor = AutoProcessor.from_pretrained(
            processor_source,
            local_files_only=(local_only if processor_source == model_id else True),
            trust_remote_code=True,
        )
    except ValueError as exc:
        if "shortest_edge" not in str(exc):
            raise
        logger.warning(
            "Model '%s' preprocessor_config.json lacks size.shortest_edge/longest_edge; "
            "retrying with Qwen2VL-compatible size dict.",
            processor_source,
        )
        processor = AutoProcessor.from_pretrained(
            processor_source,
            local_files_only=local_only,
            trust_remote_code=True,
            size={"shortest_edge": 3136, "longest_edge": 12845056},
        )
    model = AutoModelForImageTextToText.from_pretrained(model_id, **load_kwargs)

    if resolved_adapter:
        try:
            from peft import PeftModel
        except ImportError as exc:
            raise LLMError(
                "peft is required to load VOICEDESK_LOCAL_ADAPTER_PATH. "
                "Install `ml/requirements-ml.txt`."
            ) from exc
        model = PeftModel.from_pretrained(model, resolved_adapter)
        logger.info("Loaded LoRA adapter from '%s'.", resolved_adapter)

    model.eval()
    elapsed = time.monotonic() - start
    logger.info("Local HF model '%s' loaded in %.2fs.", model_id, elapsed)
    return model, processor


def _default_generate(
    model: Any,
    processor: Any,
    image: Image.Image,
    prompt_text: str,
    max_new_tokens: int,
) -> tuple[str, TokenUsage]:
    """Run one greedy generation pass and return `(decoded_text, token_usage)`."""
    import torch

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "image", "image": image},
                {"type": "text", "text": prompt_text},
            ],
        }
    ]
    if hasattr(processor, "apply_chat_template"):
        text = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    else:
        text = prompt_text

    # Disable implicit truncation: Qwen2VL expands each screenshot into ~500-1200+
    # image tokens, so any tokenizer default max_length chops image tokens mid-stream.
    inputs = processor(
        text=[text],
        images=[image],
        return_tensors="pt",
        truncation=False,
    )
    device = next(model.parameters()).device
    inputs = {k: v.to(device) if hasattr(v, "to") else v for k, v in inputs.items()}

    with torch.inference_mode():
        output_ids = model.generate(
            **inputs,
            max_new_tokens=max_new_tokens,
            do_sample=False,
        )

    input_len = inputs["input_ids"].shape[1] if "input_ids" in inputs else 0
    gen_ids = output_ids[:, input_len:] if input_len and output_ids.shape[1] > input_len else output_ids
    decoded = processor.batch_decode(gen_ids, skip_special_tokens=True)[0].strip()
    out_tokens = int(gen_ids.shape[1]) if hasattr(gen_ids, "shape") else 0
    return decoded, TokenUsage(input_tokens=int(input_len), output_tokens=out_tokens)


class LocalHFProvider(LLMProvider):
    """Runs an open-weight Hugging Face vision-language model locally."""

    provider_name = "local_hf"

    def __init__(
        self,
        model: str,
        *,
        adapter_path: str = "",
        quant: str = "none",
        device: str = "auto",
        max_new_tokens: int = 256,
        coord_scale: str = "auto",
        model_loader: Callable[[str, str, str, str], tuple[Any, Any]] | None = None,
        generator: Callable[[Any, Any, Image.Image, str, int], tuple[str, TokenUsage]] | None = None,
        use_cache: bool = True,
    ) -> None:
        super().__init__(model=model, api_key="")
        if not self.model:
            raise LLMError(
                "VOICEDESK_LOCAL_MODEL_ID is not set. Add a Hugging Face model ID in .env."
            )
        self.adapter_path = adapter_path.strip()
        self.quant = quant.strip().lower() or "none"
        self.device = device.strip().lower() or "auto"
        self.max_new_tokens = int(max_new_tokens)
        self.coord_scale = coord_scale
        self._model_loader = model_loader or _default_load_hf_model
        self._generator = generator or _default_generate
        self._use_cache = use_cache
        self._model: Any | None = None
        self._processor: Any | None = None

    def _ensure_loaded(self) -> tuple[Any, Any]:
        if self._model is not None and self._processor is not None:
            return self._model, self._processor

        cache_key = (self.model, self.adapter_path, self.quant, self.device)
        if self._use_cache and cache_key in _MODEL_CACHE:
            self._model, self._processor = _MODEL_CACHE[cache_key]
            return self._model, self._processor

        model, processor = self._model_loader(
            self.model, self.adapter_path, self.quant, self.device
        )
        self._model = model
        self._processor = processor
        if self._use_cache:
            _MODEL_CACHE[cache_key] = (model, processor)
        return model, processor

    async def next_action(
        self,
        *,
        system_prompt: str,
        task: str,
        latest_screenshot: bytes,
        history: list[HistoryItem],
    ) -> AgentTurn:
        model, processor = await asyncio.to_thread(self._ensure_loaded)
        image = Image.open(io.BytesIO(latest_screenshot)).convert("RGB")
        width, height = image.size

        total_usage = TokenUsage()
        last_error = ""
        last_text = ""

        # Try once, and retry once with an explicit format reminder on malformed output
        for attempt in range(2):
            prompt_text = _format_local_prompt(
                system_prompt,
                task,
                history,
                width,
                height,
                retry_hint=(attempt == 1),
            )
            step_start = time.monotonic()
            raw_text, usage = await asyncio.to_thread(
                self._generator,
                model,
                processor,
                image,
                prompt_text,
                self.max_new_tokens,
            )
            step_ms = (time.monotonic() - step_start) * 1000.0
            total_usage = total_usage + usage
            last_text = raw_text
            logger.info(
                "local_hf inference step completed in %.0fms (attempt %d/2, out_tokens=%d)",
                step_ms,
                attempt + 1,
                usage.output_tokens,
            )

            tool_call, err = parse_local_model_output(
                raw_text,
                width,
                height,
                coord_scale=self.coord_scale,
            )
            if tool_call is not None:
                return AgentTurn(tool_call=tool_call, text=raw_text, usage=total_usage)
            last_error = err

        return AgentTurn(
            tool_call=None,
            text=last_text,
            usage=total_usage,
            raw_error=f"Local model output failed to parse after retry: {last_error}",
        )
