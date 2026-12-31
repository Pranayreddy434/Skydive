"""Validate a processed VoiceDesk dataset and print summary statistics.

Usage:
    python ml/data/validate.py --dataset-dir ml/data/processed
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

VALID_ACTIONS = {
    "click",
    "double_click",
    "move",
    "drag",
    "type_text",
    "press_key",
    "scroll",
    "wait",
    "done",
}


def validate_dataset(dataset_dir: str | Path) -> dict[str, Any]:
    """Validate `train.jsonl` and `val.jsonl` inside `dataset_dir`."""
    root = Path(dataset_dir)
    errors: list[str] = []
    action_counts: Counter[str] = Counter()
    app_counts: Counter[str] = Counter()
    split_sizes: dict[str, int] = {}
    split_tasks: dict[str, set[str]] = {}

    for split in ("train", "val"):
        split_file = root / f"{split}.jsonl"
        split_sizes[split] = 0
        split_tasks[split] = set()
        if not split_file.exists():
            errors.append(f"Missing split file: {split_file}")
            continue

        lines = [ln for ln in split_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        split_sizes[split] = len(lines)

        for idx, line in enumerate(lines, start=1):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as exc:
                errors.append(f"{split}.jsonl:{idx}: invalid JSON ({exc})")
                continue

            rec_id = rec.get("id", f"{split}:{idx}")
            task_id = str(rec.get("task_id", ""))
            if not task_id:
                errors.append(f"{rec_id}: missing task_id")
            else:
                split_tasks[split].add(task_id)

            img_rel = rec.get("image", "")
            img_path = root / img_rel
            if not img_rel or not img_path.exists():
                errors.append(f"{rec_id}: missing image file '{img_rel}'")

            w = int(rec.get("width", 0) or 0)
            h = int(rec.get("height", 0) or 0)
            if w <= 0 or h <= 0:
                errors.append(f"{rec_id}: invalid dimensions {w}x{h}")

            action_obj = rec.get("action") or {}
            act_name = str(action_obj.get("action", "")).lower()
            if act_name not in VALID_ACTIONS:
                errors.append(f"{rec_id}: invalid action '{act_name}'")
            action_counts[act_name] += 1

            # Coordinate bounds check
            for xk, yk in (("x", "y"), ("x1", "y1"), ("x2", "y2")):
                if xk in action_obj and yk in action_obj:
                    x, y = float(action_obj[xk]), float(action_obj[yk])
                    if w > 0 and h > 0 and not (0 <= x < w and 0 <= y < h):
                        errors.append(f"{rec_id}: ({x}, {y}) out of bounds for {w}x{h}")

            app_label = str(rec.get("active_window") or rec.get("executor") or "unknown")
            app_counts[app_label] += 1

            if not isinstance(rec.get("messages"), list) or len(rec["messages"]) < 2:
                errors.append(f"{rec_id}: missing chat-style 'messages' list")

    # Verify zero task leakage between train and val
    overlap = split_tasks["train"] & split_tasks["val"]
    if overlap:
        errors.append(f"Task leakage detected across train/val: {sorted(overlap)}")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "split_sizes": split_sizes,
        "train_tasks": len(split_tasks["train"]),
        "val_tasks": len(split_tasks["val"]),
        "action_counts": dict(action_counts.most_common()),
        "app_counts": dict(app_counts.most_common(15)),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Validate VoiceDesk vision SFT dataset")
    parser.add_argument("--dataset-dir", default="ml/data/processed")
    args = parser.parse_args(argv)

    report = validate_dataset(args.dataset_dir)
    print("=== VoiceDesk Dataset Validation ===")
    print(f"Valid:         {report['valid']}")
    print(f"Split sizes:   train={report['split_sizes'].get('train', 0)} ({report['train_tasks']} tasks), "
          f"val={report['split_sizes'].get('val', 0)} ({report['val_tasks']} tasks)")
    print(f"Action counts: {report['action_counts']}")
    print(f"App counts:    {report['app_counts']}")
    if report["errors"]:
        print("\nErrors:")
        for err in report["errors"]:
            print(f"  - {err}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
