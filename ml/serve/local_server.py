"""Optional standalone local inference server for a Hugging Face GUI VLM.

Useful if you want to keep the model warm in a separate process (e.g. on a
different machine on your LAN or GPU box) with zero external API calls.

Usage:
    python ml/serve/local_server.py --model showlab/ShowUI-2B --port 8010
"""

from __future__ import annotations

import argparse
import base64
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

_BACKEND_ROOT = Path(__file__).resolve().parents[2] / "backend"
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.agent.llm.local_hf_provider import LocalHFProvider


class PredictRequest(BaseModel):
    system_prompt: str = "You are VoiceDesk."
    task: str
    image_base64: str


def build_local_app(model_id: str, adapter_path: str, quant: str, device: str, max_new_tokens: int) -> FastAPI:
    app = FastAPI(title="VoiceDesk Local HF Inference Server")
    provider = LocalHFProvider(
        model=model_id,
        adapter_path=adapter_path,
        quant=quant,
        device=device,
        max_new_tokens=max_new_tokens,
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "model": model_id, "adapter": adapter_path or None}

    @app.post("/predict")
    async def predict(body: PredictRequest) -> dict[str, Any]:
        try:
            img_bytes = base64.b64decode(body.image_base64)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid base64 image: {exc}") from exc

        turn = await provider.next_action(
            system_prompt=body.system_prompt,
            task=body.task,
            latest_screenshot=img_bytes,
            history=[],
        )
        return {
            "raw_text": turn.text,
            "tool_call": (
                {"name": turn.tool_call.name, "arguments": turn.tool_call.arguments}
                if turn.tool_call
                else None
            ),
            "error": turn.raw_error,
            "usage": {
                "input_tokens": turn.usage.input_tokens,
                "output_tokens": turn.usage.output_tokens,
            },
        }

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="VoiceDesk local HF inference server")
    parser.add_argument("--model", required=True)
    parser.add_argument("--adapter", default="")
    parser.add_argument("--quant", default="none", choices=["none", "8bit", "4bit"])
    parser.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    parser.add_argument("--max-new-tokens", type=int, default=256)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()

    app = build_local_app(args.model, args.adapter, args.quant, args.device, args.max_new_tokens)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
