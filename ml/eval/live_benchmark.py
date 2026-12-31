"""Live 10-task sandbox benchmark comparing providers through the real VoiceDesk API.

Make sure VoiceDesk backend is running on http://127.0.0.1:8000 first!
Only run in a safe desktop environment (closes/opens simple apps like Notepad & Calculator).

Usage:
    python ml/eval/live_benchmark.py --provider local_hf --model showlab/ShowUI-2B
    python ml/eval/live_benchmark.py --provider openrouter --model openai/gpt-4o-mini
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import httpx

BENCHMARK_TASKS: list[str] = [
    "Open Notepad and type hello",
    "Open Calculator",
    "Open Calculator and compute 12*7",
    "Open Notepad and type good morning",
    "Press Win+R to open the Run dialog",
    "Open Chrome",
    "Open File Explorer",
    "Minimize the active window",
    "Open Notepad and type test 123",
    "Close Notepad without saving",
]


def _load_auth_token(cli_token: str) -> str:
    """Resolve the local VoiceDesk auth token from CLI flag, env var, or token file."""
    if cli_token.strip():
        return cli_token.strip()
    env_token = os.environ.get("VOICEDESK_AUTH_TOKEN", "").strip()
    if env_token:
        return env_token
    repo_root = Path(__file__).resolve().parents[2]
    for candidate in (
        repo_root / "backend" / "logs" / ".auth_token",
        Path("backend/logs/.auth_token"),
        Path("logs/.auth_token"),
    ):
        if candidate.is_file():
            token = candidate.read_text(encoding="utf-8").strip()
            if token:
                return token
    return ""


def _print_comparison(before_data: dict, after_data: dict) -> None:
    """Print a side-by-side before vs after benchmark summary table."""
    print("\n=== Before vs After Comparison ===")
    print(f"{'Metric':<22} {'Before':>14} {'After':>14} {'Delta':>14}")
    print("-" * 66)

    def row(label: str, b_val: float, a_val: float, fmt: str = "{:.1f}", unit: str = "") -> None:
        delta = a_val - b_val
        sign = "+" if delta > 0 else ""
        b_s = fmt.format(b_val) + unit
        a_s = fmt.format(a_val) + unit
        d_s = f"{sign}{fmt.format(delta)}{unit}"
        print(f"{label:<22} {b_s:>14} {a_s:>14} {d_s:>14}")

    row("Completed tasks", float(before_data.get("completed", 0)), float(after_data.get("completed", 0)), "{:.0f}", "/10")
    row("Avg steps/task", float(before_data.get("avg_steps", 0.0)), float(after_data.get("avg_steps", 0.0)))
    row("Avg time/task", float(before_data.get("avg_seconds", 0.0)), float(after_data.get("avg_seconds", 0.0)), "{:.1f}", "s")
    row("Avg tokens/task", float(before_data.get("avg_tokens", 0.0)), float(after_data.get("avg_tokens", 0.0)), "{:.0f}")
    row("Total tokens", float(before_data.get("total_tokens", 0)), float(after_data.get("total_tokens", 0)), "{:.0f}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="VoiceDesk 10-task live provider benchmark")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--token", default="", help="Optional VoiceDesk local auth token.")
    parser.add_argument("--provider", required=True, choices=["openrouter", "local_hf"])
    parser.add_argument("--model", default="", help="Optional model ID override.")
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--timeout", type=int, default=120, help="Max seconds per task.")
    parser.add_argument("--out", default="ml/outputs/live_benchmark.json")
    parser.add_argument("--compare", default="", help="Optional earlier benchmark JSON to compare against.")
    args = parser.parse_args(argv)

    token = _load_auth_token(args.token)
    headers = {"X-VoiceDesk-Token": token} if token else {}

    results: list[dict] = []
    print(f"=== Running 10-Task Live Benchmark ({args.provider}) ===")

    with httpx.Client(base_url=args.api_url, timeout=30.0, headers=headers) as client:
        for idx, task_text in enumerate(BENCHMARK_TASKS, start=1):
            t0 = time.monotonic()
            payload = {
                "task": task_text,
                "provider": args.provider,
                "max_steps": args.max_steps,
            }
            if args.model:
                payload["model"] = args.model

            resp = client.post("/tasks", json=payload)
            if resp.status_code != 202:
                print(f"[{idx:02d}/10] ERROR starting '{task_text}': {resp.status_code} {resp.text}")
                results.append(
                    {
                        "task": task_text,
                        "status": "start_error",
                        "steps": 0,
                        "seconds": 0.0,
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "total_tokens": 0,
                        "avg_step_ms": 0.0,
                        "step_durations_ms": [],
                    }
                )
                continue

            task_id = resp.json()["task_id"]
            status = "running"
            detail: dict = {}
            while time.monotonic() - t0 < args.timeout:
                detail = client.get(f"/tasks/{task_id}").json()
                status = detail.get("status", "running")
                if status in {"completed", "failed", "stopped"}:
                    break
                time.sleep(1.0)
            else:
                client.post(f"/tasks/{task_id}/stop")
                status = "timeout"

            step_rows = detail.get("steps", [])
            steps = len(step_rows)
            usage = detail.get("token_usage") or {}
            in_tok = int(usage.get("input_tokens", 0) or 0)
            out_tok = int(usage.get("output_tokens", 0) or 0)
            tot_tok = int(usage.get("total_tokens", in_tok + out_tok) or 0)
            durations = [float(s.get("duration_ms", 0.0) or 0.0) for s in step_rows]
            avg_step_ms = round(sum(durations) / max(1, len(durations)), 1) if durations else 0.0

            elapsed = round(time.monotonic() - t0, 1)
            print(
                f"[{idx:02d}/10] {status:<10} steps={steps:<3} time={elapsed:>5.1f}s "
                f"tokens={tot_tok:<6} avg_step={avg_step_ms:>6.0f}ms  {task_text}"
            )
            results.append(
                {
                    "task": task_text,
                    "status": status,
                    "steps": steps,
                    "seconds": elapsed,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "total_tokens": tot_tok,
                    "avg_step_ms": avg_step_ms,
                    "step_durations_ms": durations,
                }
            )

    passed = sum(1 for r in results if r["status"] == "completed")
    avg_steps = round(sum(r["steps"] for r in results) / max(1, len(results)), 1)
    avg_time = round(sum(r["seconds"] for r in results) / max(1, len(results)), 1)
    total_tokens = sum(r["total_tokens"] for r in results)
    avg_tokens = round(total_tokens / max(1, len(results)), 1)

    summary_data = {
        "provider": args.provider,
        "model": args.model,
        "completed": passed,
        "total": len(results),
        "avg_steps": avg_steps,
        "avg_seconds": avg_time,
        "total_tokens": total_tokens,
        "avg_tokens": avg_tokens,
        "results": results,
    }

    print("\n=== Summary ===")
    print(
        f"Completed: {passed}/10 | Avg steps: {avg_steps} | "
        f"Avg time: {avg_time}s | Total tokens: {total_tokens} (avg {avg_tokens}/task)"
    )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary_data, indent=2), encoding="utf-8")
    print(f"Saved to {out_path}")

    if args.compare:
        before_path = Path(args.compare)
        if before_path.is_file():
            before_data = json.loads(before_path.read_text(encoding="utf-8"))
            _print_comparison(before_data, summary_data)
        else:
            print(f"Warning: comparison file not found: {before_path}")


if __name__ == "__main__":
    main()
