"""Token cost estimation and daily spending limit tracker for VoiceDesk."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path


def estimate_cost_usd(
    input_tokens: int,
    output_tokens: int,
    *,
    input_cost_per_m: float = 0.0,
    output_cost_per_m: float = 0.0,
) -> float:
    """Calculate estimated API spend in USD from token counts and per-1M prices."""
    in_cost = (max(0, int(input_tokens)) / 1_000_000.0) * max(0.0, float(input_cost_per_m))
    out_cost = (max(0, int(output_tokens)) / 1_000_000.0) * max(0.0, float(output_cost_per_m))
    return round(in_cost + out_cost, 6)


class DailySpendTracker:
    """Thread-safe daily API spending tracker persisted to a local JSON file."""

    def __init__(self, path: str | Path, daily_limit_usd: float = 0.0) -> None:
        self.path = Path(path)
        self.daily_limit_usd = max(0.0, float(daily_limit_usd))
        self._lock = threading.Lock()

    @staticmethod
    def _today_key() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _read_unlocked(self) -> dict[str, float]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): float(v) for k, v in data.items()}
        except Exception:
            pass
        return {}

    def _write_unlocked(self, data: dict[str, float]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def spent_today(self) -> float:
        with self._lock:
            return round(self._read_unlocked().get(self._today_key(), 0.0), 6)

    def add_spend(self, amount_usd: float) -> float:
        if amount_usd <= 0:
            return self.spent_today()
        key = self._today_key()
        with self._lock:
            data = self._read_unlocked()
            new_total = round(data.get(key, 0.0) + float(amount_usd), 6)
            data[key] = new_total
            self._write_unlocked(data)
            return new_total

    def is_limit_reached(self, *, daily_limit_usd: float | None = None) -> bool:
        limit = self.daily_limit_usd if daily_limit_usd is None else max(0.0, float(daily_limit_usd))
        if limit <= 0.0:
            return False
        return self.spent_today() >= limit

    def summary(self, *, daily_limit_usd: float | None = None) -> dict[str, float | bool]:
        limit = self.daily_limit_usd if daily_limit_usd is None else max(0.0, float(daily_limit_usd))
        spent = self.spent_today()
        return {
            "spent_today_usd": spent,
            "daily_limit_usd": limit,
            "limit_reached": bool(limit > 0.0 and spent >= limit),
        }
