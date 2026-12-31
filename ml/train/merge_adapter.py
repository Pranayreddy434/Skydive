"""Optional helper to merge a trained LoRA adapter into its base model weights.

Merged weights avoid runtime PEFT overhead (slightly faster inference), but they
require full disk space for a copy of the base model:
  - 2B model in fp16: ~4-5 GB
  - 4B model in fp16: ~8-10 GB
  - 7B model in fp16: ~14-16 GB

Usage:
    python ml/train/merge_adapter.py --base-model showlab/ShowUI-2B --adapter ml/outputs/run1/adapter --out ml/outputs/run1/merged
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Merge a LoRA adapter into base weights")
    parser.add_argument("--base-model", required=True, help="Base Hugging Face model ID.")
    parser.add_argument("--adapter", required=True, help="Path to saved LoRA adapter directory.")
    parser.add_argument("--out", required=True, help="Output directory for merged model.")
    args = parser.parse_args(argv)

    out_dir = Path(args.out)
    free_gb = shutil.disk_usage(out_dir.parent if out_dir.parent.exists() else Path(".")).free / (1024 ** 3)
    print(f"Free disk space: {free_gb:.1f} GB")
    print("NOTE: Merging saves a FULL copy of the base model (~4-16 GB depending on size).")

    try:
        import torch
        from peft import PeftModel
        from transformers import AutoModelForImageTextToText, AutoProcessor
    except ImportError as exc:
        raise SystemExit("Install ML dependencies first: pip install -r ml/requirements-ml.txt") from exc

    dtype = torch.float16 if torch.cuda.is_available() else torch.float32
    base = AutoModelForImageTextToText.from_pretrained(
        args.base_model, torch_dtype=dtype, trust_remote_code=True
    )
    peft_model = PeftModel.from_pretrained(base, args.adapter)
    merged = peft_model.merge_and_unload()

    out_dir.mkdir(parents=True, exist_ok=True)
    merged.save_pretrained(str(out_dir))
    processor = AutoProcessor.from_pretrained(args.base_model, trust_remote_code=True)
    processor.save_pretrained(str(out_dir))
    print(f"Merged model saved to: {out_dir}")


if __name__ == "__main__":
    main()
