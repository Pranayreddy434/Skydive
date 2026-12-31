"""CLI to review recorded VoiceDesk runs and mark them `good` or `bad` before export.

Usage:
    python ml/data/review.py list
    python ml/data/review.py mark <task_id> good
    python ml/data/review.py mark <task_id> bad
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _iter_runs(raw_dir: Path) -> list[tuple[Path, dict]]:
    runs: list[tuple[Path, dict]] = []
    if not raw_dir.exists():
        return runs
    for meta_file in sorted(raw_dir.glob("*/meta.json")):
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            runs.append((meta_file, meta))
        except Exception:
            continue
    return runs


def mark_run(raw_dir: Path, task_id: str, review_status: str) -> dict:
    """Update `review_status` (`good` or `bad`) in `<raw_dir>/<task_id>/meta.json`."""
    status = review_status.strip().lower()
    if status not in {"good", "bad", "pending"}:
        raise ValueError("review_status must be 'good', 'bad', or 'pending'.")
    meta_file = raw_dir / task_id / "meta.json"
    if not meta_file.exists():
        raise FileNotFoundError(f"No recorded run found at {meta_file}")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    meta["review_status"] = status
    meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    return meta


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Review recorded VoiceDesk runs")
    parser.add_argument("--raw-dir", default="ml/data/raw", help="Directory containing recorded runs.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List recorded runs and their review status.")

    p_mark = sub.add_parser("mark", help="Mark a recorded run as good or bad.")
    p_mark.add_argument("task_id", help="Task ID directory name.")
    p_mark.add_argument("status", choices=["good", "bad", "pending"])

    args = parser.parse_args(argv)
    raw_dir = Path(args.raw_dir)

    if args.cmd == "list":
        runs = _iter_runs(raw_dir)
        if not runs:
            print(f"No recorded runs found in {raw_dir}.")
            print("Enable VOICEDESK_RECORD_TRAINING_DATA=true in .env to record runs.")
            return
        print(f"{'TASK ID':<14} {'STATUS':<11} {'REVIEW':<9} {'STEPS':<6} TASK")
        print("-" * 78)
        for _, meta in runs:
            print(
                f"{meta.get('task_id',''):<14} "
                f"{meta.get('status',''):<11} "
                f"{meta.get('review_status','pending'):<9} "
                f"{meta.get('steps_count',0):<6} "
                f"{meta.get('task_text','')}"
            )
    elif args.cmd == "mark":
        updated = mark_run(raw_dir, args.task_id, args.status)
        print(f"Marked {updated['task_id']} as '{updated['review_status']}'.")


if __name__ == "__main__":
    main()
