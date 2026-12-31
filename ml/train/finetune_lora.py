"""Fine-tune an open-weight GUI VLM with LoRA / QLoRA using transformers + peft + trl.

All hyperparameters live in YAML (`ml/configs/train_lora.yaml` or `train_smoke.yaml`).
Loss is masked so training ONLY learns the assistant's JSON action tokens (not the
prompt or image tokens).

Usage:
    python ml/train/finetune_lora.py --config ml/configs/train_smoke.yaml
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from PIL import Image

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _load_config(config_path: str | Path) -> dict[str, Any]:
    data = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid YAML config at {config_path}")
    return data


def _file_sha256_short(path: Path) -> str:
    if not path.exists():
        return "missing"
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _load_jsonl_records(jsonl_path: Path, max_samples: int | None = None) -> list[dict[str, Any]]:
    if not jsonl_path.exists():
        raise FileNotFoundError(
            f"Dataset split not found: {jsonl_path}. Run ml/data/collect.py first."
        )
    records = [
        json.loads(line)
        for line in jsonl_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if max_samples and max_samples > 0:
        records = records[:max_samples]
    return records


def _resize_image_if_needed(img: Image.Image, max_w: int, max_h: int) -> Image.Image:
    if img.width <= max_w and img.height <= max_h:
        return img
    ratio = min(max_w / float(img.width), max_h / float(img.height))
    new_size = (max(1, int(round(img.width * ratio))), max(1, int(round(img.height * ratio))))
    return img.resize(new_size, Image.Resampling.LANCZOS)


def _fill_model_card(run_dir: Path, meta: dict[str, Any]) -> None:
    """Auto-fill ml/MODEL_CARD.md template into the run directory."""
    template_path = _REPO_ROOT / "ml" / "MODEL_CARD.md"
    if not template_path.exists():
        return
    tpl = template_path.read_text(encoding="utf-8")
    rendered = tpl.format(
        run_name=meta["run_name"],
        base_model_id=meta["base_model_id"],
        trained_at=meta["trained_at"],
        dataset_hash=meta["dataset_hash"],
        train_examples=meta["train_examples"],
        val_examples=meta["val_examples"],
        lora_r=meta["lora_r"],
        lora_alpha=meta["lora_alpha"],
        use_4bit=meta["use_4bit"],
        adapter_path=meta["adapter_path"],
    )
    (run_dir / "MODEL_CARD.md").write_text(rendered, encoding="utf-8")


def _print_oom_help() -> None:
    print(
        "\n=== OUT OF MEMORY (OOM) HELP ===\n"
        "Edit your YAML config (e.g. ml/configs/train_lora.yaml) and lower:\n"
        "  1. per_device_train_batch_size: 1\n"
        "  2. max_image_width: 640   (and max_image_height: 360)\n"
        "  3. max_seq_length: 768    (or 512)\n"
        "  4. gradient_accumulation_steps: 16\n"
        "  5. lora_r: 8\n"
        "  6. Make sure use_4bit: true and gradient_checkpointing: true\n"
        "If you have no CUDA GPU, run ml/notebooks/finetune_colab.ipynb on Google Colab/Kaggle.\n",
        file=sys.stderr,
    )


def _write_csv_metrics(log_history: list[dict[str, Any]], csv_path: Path) -> None:
    rows = [r for r in log_history if "loss" in r or "eval_loss" in r]
    if not rows:
        return
    keys = sorted({k for r in rows for k in r.keys()})
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=keys)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="VoiceDesk LoRA/QLoRA Vision SFT Trainer")
    parser.add_argument("--config", default="ml/configs/train_lora.yaml")
    args = parser.parse_args(argv)

    cfg = _load_config(args.config)
    base_model_id = str(cfg.get("base_model_id") or os.environ.get("VOICEDESK_LOCAL_MODEL_ID", "")).strip()
    if not base_model_id:
        raise ValueError("Set base_model_id in your YAML config or VOICEDESK_LOCAL_MODEL_ID in .env.")

    # Disable Weights & Biases unless explicitly opted in
    if not cfg.get("use_wandb", False):
        os.environ["WANDB_DISABLED"] = "true"

    dataset_dir = Path(cfg["dataset_dir"])
    train_path = dataset_dir / "train.jsonl"
    val_path = dataset_dir / "val.jsonl"
    max_samples = cfg.get("max_train_samples")
    train_records = _load_jsonl_records(train_path, max_samples=max_samples)
    val_records = _load_jsonl_records(val_path, max_samples=max_samples) if val_path.exists() else []
    if not train_records:
        raise ValueError(
            f"No training examples found in {train_path}. "
            "Record tasks with VOICEDESK_RECORD_TRAINING_DATA=true, review them, and run collect.py."
        )

    try:
        import torch
        from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
        from transformers import (
            AutoModelForImageTextToText,
            AutoProcessor,
            BitsAndBytesConfig,
            Trainer,
            TrainingArguments,
        )
    except ImportError as exc:
        raise SystemExit(
            "Missing ML training dependencies. Run `.\\scripts\\ml_setup.ps1` "
            "(or `pip install -r ml/requirements-ml.txt`)."
        ) from exc

    seed = int(cfg.get("seed", 42))
    torch.manual_seed(seed)

    use_cuda = torch.cuda.is_available()
    use_4bit = bool(cfg.get("use_4bit", True)) and use_cuda
    prec = str(cfg.get("precision", "auto")).lower()
    if prec == "auto":
        use_bf16 = use_cuda and torch.cuda.is_bf16_supported()
        use_fp16 = use_cuda and not use_bf16
    elif prec == "bf16":
        use_bf16, use_fp16 = use_cuda, False
    elif prec == "fp16":
        use_bf16, use_fp16 = False, use_cuda
    else:
        use_bf16, use_fp16 = False, False

    compute_dtype = torch.bfloat16 if use_bf16 else (torch.float16 if use_fp16 else torch.float32)
    local_only = os.environ.get("HF_HUB_OFFLINE", "").strip() in {"1", "true", "yes"}

    run_name = str(cfg.get("run_name", "voicedesk-lora"))
    run_dir = Path(cfg.get("output_dir", "ml/outputs")) / run_name
    adapter_dir = run_dir / "adapter"
    ckpt_dir = run_dir / "checkpoints"
    run_dir.mkdir(parents=True, exist_ok=True)

    print(f"=== VoiceDesk QLoRA/LoRA Training: {run_name} ===")
    print(f"Base model:  {base_model_id}")
    print(f"Examples:    train={len(train_records)}, val={len(val_records)}")
    print(f"Device:      {'CUDA' if use_cuda else 'CPU'} | 4-bit={use_4bit} | bf16={use_bf16} | fp16={use_fp16}")

    load_kwargs: dict[str, Any] = {
        "local_files_only": local_only,
        "trust_remote_code": True,
    }
    if use_4bit:
        load_kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=compute_dtype,
        )
        load_kwargs["device_map"] = "auto"
    else:
        load_kwargs["torch_dtype"] = compute_dtype
        load_kwargs["device_map"] = "auto" if use_cuda else None

    try:
        processor = AutoProcessor.from_pretrained(
            base_model_id, local_files_only=local_only, trust_remote_code=True
        )
        model = AutoModelForImageTextToText.from_pretrained(base_model_id, **load_kwargs)
        if use_4bit:
            model = prepare_model_for_kbit_training(model)
        if cfg.get("gradient_checkpointing", True):
            model.gradient_checkpointing_enable()

        lora_cfg = LoraConfig(
            r=int(cfg.get("lora_r", 16)),
            lora_alpha=int(cfg.get("lora_alpha", 32)),
            lora_dropout=float(cfg.get("lora_dropout", 0.05)),
            target_modules=list(cfg.get("lora_target_modules", ["q_proj", "k_proj", "v_proj", "o_proj"])),
            bias="none",
            task_type="CAUSAL_LM",
        )
        model = get_peft_model(model, lora_cfg)
        model.print_trainable_parameters()

        max_w = int(cfg.get("max_image_width", 960))
        max_h = int(cfg.get("max_image_height", 540))
        max_len = int(cfg.get("max_seq_length", 1024))

        def collate_fn(batch: list[dict[str, Any]]) -> dict[str, Any]:
            """Build tensors and mask prompt/image tokens so loss trains ONLY on assistant JSON."""
            prompt_texts: list[str] = []
            full_texts: list[str] = []
            images: list[Image.Image] = []

            for rec in batch:
                img = Image.open(dataset_dir / rec["image"]).convert("RGB")
                img = _resize_image_if_needed(img, max_w, max_h)
                images.append(img)

                msgs = rec["messages"]
                prompt_msgs = msgs[:-1]
                # Render prompt prefix (no assistant output) to find exact mask cutoff length
                prompt_str = processor.apply_chat_template(
                    prompt_msgs, tokenize=False, add_generation_prompt=True
                )
                full_str = processor.apply_chat_template(
                    msgs, tokenize=False, add_generation_prompt=False
                )
                prompt_texts.append(prompt_str)
                full_texts.append(full_str)

            full_inputs = processor(
                text=full_texts,
                images=images,
                padding=True,
                truncation=True,
                max_length=max_len,
                return_tensors="pt",
            )
            prompt_inputs = processor(
                text=prompt_texts,
                images=images,
                padding=True,
                truncation=True,
                max_length=max_len,
                return_tensors="pt",
            )

            labels = full_inputs["input_ids"].clone()
            pad_id = processor.tokenizer.pad_token_id
            for idx in range(len(batch)):
                # Mask everything up to the end of the prompt + image tokens
                if "attention_mask" in prompt_inputs:
                    prompt_len = int(prompt_inputs["attention_mask"][idx].sum().item())
                else:
                    prompt_len = int((prompt_inputs["input_ids"][idx] != pad_id).sum().item())
                labels[idx, :prompt_len] = -100
                if pad_id is not None:
                    labels[idx, labels[idx] == pad_id] = -100

            full_inputs["labels"] = labels
            return full_inputs

        report_to: list[str] = []
        if cfg.get("use_tensorboard", False):
            report_to.append("tensorboard")
        if cfg.get("use_wandb", False):
            report_to.append("wandb")

        t_args = TrainingArguments(
            output_dir=str(ckpt_dir),
            num_train_epochs=float(cfg.get("num_train_epochs", 3)),
            max_steps=int(cfg.get("max_steps", -1)),
            learning_rate=float(cfg.get("learning_rate", 2e-4)),
            lr_scheduler_type=str(cfg.get("lr_scheduler_type", "cosine")),
            warmup_ratio=float(cfg.get("warmup_ratio", 0.05)),
            weight_decay=float(cfg.get("weight_decay", 0.01)),
            per_device_train_batch_size=int(cfg.get("per_device_train_batch_size", 1)),
            gradient_accumulation_steps=int(cfg.get("gradient_accumulation_steps", 8)),
            logging_steps=int(cfg.get("logging_steps", 5)),
            save_steps=int(cfg.get("save_steps", 50)),
            save_total_limit=int(cfg.get("save_total_limit", 2)),
            bf16=use_bf16,
            fp16=use_fp16,
            gradient_checkpointing=bool(cfg.get("gradient_checkpointing", True)),
            remove_unused_columns=False,
            report_to=report_to,
            seed=seed,
            dataloader_pin_memory=use_cuda,
        )

        trainer = Trainer(
            model=model,
            args=t_args,
            train_dataset=train_records,
            eval_dataset=val_records if val_records else None,
            data_collator=collate_fn,
        )

        trainer.train(resume_from_checkpoint=cfg.get("resume_from_checkpoint") or None)

        adapter_dir.mkdir(parents=True, exist_ok=True)
        model.save_pretrained(str(adapter_dir))
        processor.save_pretrained(str(adapter_dir))

        metrics_csv = run_dir / "metrics.csv"
        _write_csv_metrics(trainer.state.log_history, metrics_csv)

        meta = {
            "run_name": run_name,
            "base_model_id": base_model_id,
            "adapter_path": str(adapter_dir),
            "dataset_hash": _file_sha256_short(train_path),
            "train_examples": len(train_records),
            "val_examples": len(val_records),
            "lora_r": int(cfg.get("lora_r", 16)),
            "lora_alpha": int(cfg.get("lora_alpha", 32)),
            "use_4bit": use_4bit,
            "trained_at": datetime.now(timezone.utc).isoformat(),
            "config": cfg,
        }
        (run_dir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        _fill_model_card(run_dir, meta)

        print(f"\nTraining complete! Adapter saved to: {adapter_dir}")
        print(f"Metrics CSV: {metrics_csv}")
        print(f"To use it in VoiceDesk, set VOICEDESK_LOCAL_ADAPTER_PATH={adapter_dir}")
    except RuntimeError as exc:
        if "out of memory" in str(exc).lower():
            _print_oom_help()
        raise


if __name__ == "__main__":
    main()
