"""Offline evaluation comparing base vs fine-tuned local HF models on val.jsonl.

Reports side-by-side:
  - valid-output rate (parsed into a legal VoiceDesk action)
  - action-type accuracy
  - click accuracy (inside target_box if present, else within click_radius_px)

Usage:
    python ml/eval/evaluate.py --config ml/configs/eval.yaml
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path
from typing import Any

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_BACKEND_ROOT = _REPO_ROOT / "backend"
for p in (_REPO_ROOT, _BACKEND_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from app.agent.llm.local_hf_parser import parse_local_model_output
from app.agent.llm.local_hf_provider import LocalHFProvider


def is_click_correct(
    pred_x: int,
    pred_y: int,
    gt_action: dict[str, Any],
    target_box: list[float] | None,
    radius_px: float,
) -> bool:
    """True if `(pred_x, pred_y)` lands inside `target_box` or within `radius_px`."""
    if target_box and len(target_box) == 4:
        x1, y1, x2, y2 = target_box
        return x1 <= pred_x <= x2 and y1 <= pred_y <= y2
    if "x" in gt_action and "y" in gt_action:
        dist = math.hypot(pred_x - float(gt_action["x"]), pred_y - float(gt_action["y"]))
        return dist <= radius_px
    return False


def score_predictions(
    records: list[dict[str, Any]],
    raw_outputs: list[str],
    *,
    click_radius_px: float = 40.0,
) -> dict[str, Any]:
    """Compute valid-output rate, action accuracy, and click accuracy."""
    total = len(records)
    if total == 0:
        return {"total": 0, "valid_rate": 0.0, "action_acc": 0.0, "click_acc": 0.0, "click_total": 0}

    valid = 0
    action_ok = 0
    click_total = 0
    click_ok = 0

    for rec, raw in zip(records, raw_outputs):
        w, h = int(rec["width"]), int(rec["height"])
        gt = rec.get("action") or {}
        gt_name = str(gt.get("action", "")).lower()
        is_click = gt_name in {"click", "double_click"}
        if is_click:
            click_total += 1

        tc, _ = parse_local_model_output(raw, w, h)
        if tc is not None:
            valid += 1
            if tc.name == gt_name:
                action_ok += 1
                if is_click and "x" in tc.arguments and "y" in tc.arguments:
                    if is_click_correct(
                        int(tc.arguments["x"]),
                        int(tc.arguments["y"]),
                        gt,
                        rec.get("target_box"),
                        click_radius_px,
                    ):
                        click_ok += 1

    return {
        "total": total,
        "valid_rate": round((valid / total) * 100.0, 1),
        "action_acc": round((action_ok / total) * 100.0, 1),
        "click_total": click_total,
        "click_acc": round((click_ok / click_total) * 100.0, 1) if click_total else 0.0,
    }


async def _run_model(
    provider: LocalHFProvider,
    records: list[dict[str, Any]],
    dataset_dir: Path,
) -> list[str]:
    outputs: list[str] = []
    for rec in records:
        img_bytes = (dataset_dir / rec["image"]).read_bytes()
        user_msg = rec["messages"][1]["content"]
        task_text = ""
        if isinstance(user_msg, list):
            task_text = " ".join(part.get("text", "") for part in user_msg if part.get("type") == "text")
        else:
            task_text = str(user_msg)
        turn = await provider.next_action(
            system_prompt=str(rec["messages"][0]["content"]),
            task=task_text,
            latest_screenshot=img_bytes,
            history=[],
        )
        outputs.append(turn.text)
    return outputs


def print_comparison_table(base_metrics: dict[str, Any], ft_metrics: dict[str, Any] | None) -> None:
    print("\n=== Offline Evaluation: Base vs Fine-Tuned ===")
    if ft_metrics is None:
        print(f"{'Metric':<22} {'Base Model':>14}")
        print("-" * 38)
        print(f"{'Valid-output rate':<22} {base_metrics['valid_rate']:>13.1f}%")
        print(f"{'Action-type accuracy':<22} {base_metrics['action_acc']:>13.1f}%")
        print(f"{'Click accuracy':<22} {base_metrics['click_acc']:>13.1f}%  (n={base_metrics['click_total']})")
    else:
        print(f"{'Metric':<22} {'Base Model':>14} {'Fine-Tuned':>14}")
        print("-" * 52)
        print(f"{'Valid-output rate':<22} {base_metrics['valid_rate']:>13.1f}% {ft_metrics['valid_rate']:>13.1f}%")
        print(f"{'Action-type accuracy':<22} {base_metrics['action_acc']:>13.1f}% {ft_metrics['action_acc']:>13.1f}%")
        print(
            f"{'Click accuracy':<22} {base_metrics['click_acc']:>13.1f}% {ft_metrics['click_acc']:>13.1f}%  "
            f"(n={base_metrics['click_total']})"
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Evaluate base vs fine-tuned VoiceDesk local model")
    parser.add_argument("--config", default="ml/configs/eval.yaml")
    args = parser.parse_args(argv)

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    dataset_dir = Path(cfg["dataset_dir"])
    val_path = dataset_dir / cfg.get("val_split", "val.jsonl")
    if not val_path.exists():
        raise FileNotFoundError(f"Validation split not found: {val_path}. Run ml/data/collect.py first.")

    records = [
        json.loads(line)
        for line in val_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    max_n = int(cfg.get("max_eval_samples", 100) or 100)
    records = records[:max_n]

    if not records:
        print("Validation set is empty. Record and export more tasks before evaluating.")
        return

    threshold = int(cfg.get("small_val_threshold", 50))
    if len(records) < threshold:
        print(
            f"WARNING: Validation set has only {len(records)} examples (< {threshold}). "
            "Metrics will be noisy — collect more held-out tasks for reliable comparisons."
        )

    radius = float(cfg.get("click_radius_px", 40))
    base_provider = LocalHFProvider(
        model=str(cfg["base_model_id"]),
        quant=str(cfg.get("quant", "none")),
        device=str(cfg.get("device", "auto")),
        max_new_tokens=int(cfg.get("max_new_tokens", 256)),
    )
    base_outputs = asyncio.run(_run_model(base_provider, records, dataset_dir))
    base_metrics = score_predictions(records, base_outputs, click_radius_px=radius)

    ft_metrics = None
    adapter_path = str(cfg.get("adapter_path", "") or "").strip()
    if adapter_path and Path(adapter_path).exists():
        ft_provider = LocalHFProvider(
            model=str(cfg["base_model_id"]),
            adapter_path=adapter_path,
            quant=str(cfg.get("quant", "none")),
            device=str(cfg.get("device", "auto")),
            max_new_tokens=int(cfg.get("max_new_tokens", 256)),
        )
        ft_outputs = asyncio.run(_run_model(ft_provider, records, dataset_dir))
        ft_metrics = score_predictions(records, ft_outputs, click_radius_px=radius)
    else:
        print(f"Note: adapter not found at '{adapter_path}'; evaluated base model only.")

    print_comparison_table(base_metrics, ft_metrics)

    report = {"base": base_metrics, "fine_tuned": ft_metrics, "val_examples": len(records)}
    out_file = Path(cfg.get("report_out", "ml/outputs/eval_report.json"))
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nSaved report to {out_file}")


if __name__ == "__main__":
    main()
