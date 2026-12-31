"""Append-only JSON Lines (JSONL) audit logger for all VoiceDesk actions."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .policy import PolicyDecision


class AuditLogger:
    """Thread-safe JSONL action logger."""

    def __init__(self, log_path: str | Path) -> None:
        self.log_path = Path(log_path)
        self._lock = threading.Lock()

    def record(
        self,
        *,
        source: str,
        executor: str,
        action: str,
        params: dict[str, Any] | None = None,
        active_window: str = "",
        decision: PolicyDecision | None = None,
        status: str = "ok",
        error: str = "",
        task_id: str = "",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one structured JSON event line to disk."""
        entry: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "executor": executor,
            "task_id": task_id,
            "action": action,
            "params": params or {},
            "active_window": active_window,
            "decision": {
                "allowed": decision.allowed,
                "blocked": decision.blocked,
                "requires_confirmation": decision.requires_confirmation,
                "category": decision.category,
                "reason": decision.reason,
            }
            if decision is not None
            else None,
            "status": status,
            "error": error,
        }
        if extra:
            entry["extra"] = extra

        line = json.dumps(entry, ensure_ascii=False, default=str)
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return entry

