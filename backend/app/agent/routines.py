"""Saved routines for zero-LLM replay with target-control verification and safety checks."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_NON_REPLAYABLE_ACTIONS = {"done", "invalid_output"}
_REPLAYABLE_STATUSES = {"ok"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class RoutineStep:
    """Single replayable step inside a saved Routine."""

    action: str
    args: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    target_control_name: str = ""
    target_control_type: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RoutineStep":
        return cls(
            action=str(data.get("action", "")),
            args=dict(data.get("args") or {}),
            reason=str(data.get("reason", "")),
            target_control_name=str(data.get("target_control_name", "")),
            target_control_type=str(data.get("target_control_type", "")),
        )


@dataclass
class Routine:
    """Named macro recorded from a successful VoiceDesk task."""

    name: str
    task_text: str
    executor: str
    steps: list[RoutineStep]
    created_at: str = field(default_factory=_utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "task_text": self.task_text,
            "executor": self.executor,
            "created_at": self.created_at,
            "steps": [s.to_dict() for s in self.steps],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Routine":
        return cls(
            name=str(data.get("name", "")),
            task_text=str(data.get("task_text", "")),
            executor=str(data.get("executor", "windows")),
            created_at=str(data.get("created_at") or _utc_now()),
            steps=[RoutineStep.from_dict(s) for s in (data.get("steps") or [])],
        )


def build_routine_from_task_dict(name: str, task_dict: dict[str, Any]) -> Routine:
    """Convert a completed task dictionary into a replayable `Routine`."""
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ValueError("Routine name cannot be empty.")
    if task_dict.get("status") != "completed":
        raise ValueError("Only completed tasks can be saved as routines.")

    steps: list[RoutineStep] = []
    for raw_step in task_dict.get("steps") or []:
        action = str(raw_step.get("action", "")).strip().lower()
        status = str(raw_step.get("status", "")).strip().lower()
        if action in _NON_REPLAYABLE_ACTIONS or status not in _REPLAYABLE_STATUSES:
            continue
        args = dict(raw_step.get("args") or {})
        ctrl_name = str(raw_step.get("target_control_name") or args.get("element_name") or "")
        ctrl_type = str(raw_step.get("target_control_type") or "")
        steps.append(
            RoutineStep(
                action=action,
                args=args,
                reason=str(raw_step.get("reason", "")),
                target_control_name=ctrl_name,
                target_control_type=ctrl_type,
            )
        )
    if not steps:
        raise ValueError("Task has no replayable steps.")

    return Routine(
        name=cleaned_name,
        task_text=str(task_dict.get("task_text", "")),
        executor=str(task_dict.get("executor", "windows")),
        steps=steps,
    )


class RoutineStore:
    """Thread-safe JSON file store for saved VoiceDesk routines."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load_unlocked(self) -> dict[str, Routine]:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return {}
            return {k: Routine.from_dict(v) for k, v in raw.items() if isinstance(v, dict)}
        except Exception:
            return {}

    def _save_unlocked(self, items: dict[str, Routine]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {k: v.to_dict() for k, v in items.items()}
        self.path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def list_all(self) -> list[Routine]:
        with self._lock:
            items = list(self._load_unlocked().values())
        return sorted(items, key=lambda r: r.created_at, reverse=True)

    def get(self, name: str) -> Routine | None:
        key = name.strip().lower()
        with self._lock:
            return self._load_unlocked().get(key)

    def save(self, routine: Routine) -> Routine:
        key = routine.name.strip().lower()
        if not key:
            raise ValueError("Routine name cannot be empty.")
        with self._lock:
            items = self._load_unlocked()
            items[key] = routine
            self._save_unlocked(items)
        return routine

    def delete(self, name: str) -> bool:
        key = name.strip().lower()
        with self._lock:
            items = self._load_unlocked()
            if key not in items:
                return False
            del items[key]
            self._save_unlocked(items)
            return True


class TaskHistoryStore:
    """Append-only JSONL task history persistence so completed tasks survive restarts."""

    def __init__(self, path: str | Path, max_entries: int = 100) -> None:
        self.path = Path(path)
        self.max_entries = max_entries
        self._lock = threading.Lock()

    def append(self, task_dict: dict[str, Any]) -> None:
        # Strip base64 thumbnails to keep disk history tiny & fast
        compact = dict(task_dict)
        compact_steps = []
        for s in task_dict.get("steps") or []:
            sd = dict(s)
            sd["thumbnail"] = ""
            compact_steps.append(sd)
        compact["steps"] = compact_steps
        line = json.dumps(compact, ensure_ascii=False, default=str)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def load_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        with self._lock:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        out: list[dict[str, Any]] = []
        for line in reversed(lines):
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
            if len(out) >= min(limit, self.max_entries):
                break
        return out
