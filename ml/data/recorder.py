"""Opt-in local step recorder for building fine-tuning datasets from VoiceDesk runs.

Disabled by default (`VOICEDESK_RECORD_TRAINING_DATA=false`).
Raw recordings stay strictly on local disk and are NEVER uploaded anywhere.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class TrainingRecorder:
    """Saves per-step screenshots, task text, history, and executed actions locally."""

    def __init__(self, base_dir: str | Path) -> None:
        self.base_dir = Path(base_dir)
        self._lock = threading.Lock()

    def record_step(
        self,
        *,
        task_id: str,
        task_text: str,
        executor: str,
        step: int,
        screenshot_bytes: bytes,
        width: int,
        height: int,
        active_window: str,
        history_summary: list[dict[str, Any]],
        action_name: str,
        action_args: dict[str, Any],
        result_text: str,
        status: str,
    ) -> Path:
        """Persist one screenshot PNG and append one metadata line for `task_id`."""
        run_dir = self.base_dir / task_id
        img_dir = run_dir / "images"
        img_name = f"step_{step:03d}.png"
        img_path = img_dir / img_name

        row = {
            "task_id": task_id,
            "task_text": task_text,
            "executor": executor,
            "step": step,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "image_path": str(img_path.relative_to(self.base_dir)),
            "width": width,
            "height": height,
            "active_window": active_window,
            "history": history_summary,
            "action": action_name,
            "args": action_args,
            "result": result_text,
            "status": status,
        }

        with self._lock:
            img_dir.mkdir(parents=True, exist_ok=True)
            img_path.write_bytes(screenshot_bytes)
            steps_file = run_dir / "steps.jsonl"
            with steps_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        return img_path

    def finalize_run(
        self,
        *,
        task_id: str,
        task_text: str,
        executor: str,
        status: str,
        summary: str,
        steps_count: int,
    ) -> None:
        """Write run summary metadata (defaults `review_status` to `pending`)."""
        run_dir = self.base_dir / task_id
        meta = {
            "task_id": task_id,
            "task_text": task_text,
            "executor": executor,
            "status": status,
            "summary": summary,
            "steps_count": steps_count,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "review_status": "pending",  # Mark "good" or "bad" via ml/data/review.py
        }
        with self._lock:
            run_dir.mkdir(parents=True, exist_ok=True)
            meta_file = run_dir / "meta.json"
            meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
