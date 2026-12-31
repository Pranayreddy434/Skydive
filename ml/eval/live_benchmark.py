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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="VoiceDesk 10-task live provider benchmark")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--provider", required=True, choices=["openrouter", "local_hf"])
    parser.add_argument("--model", default="", help="Optional model ID override.")
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--timeout", type=int, default=120, help="Max seconds per task.")
    parser.add_argument("--out", default="ml/outputs/live_benchmark.json")
    args = parser.parse_args(argv)

    results: list[dict] = []
    print(f"=== Running 10-Task Live Benchmark ({args.provider}) ===")

    with httpx.Client(base_url=args.api_url, timeout=30.0) as client:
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
                results.append({"task": task_text, "status": "start_error", "steps": 0, "seconds": 0.0})
                continue

            task_id = resp.json()["task_id"]
            status = "running"
            steps = 0
            while time.monotonic() - t0 < args.timeout:
                detail = client.get(f"/tasks/{task_id}").json()
                status = detail["status"]
                steps = len(detail.get("steps", []))
                if status in {"completed", "failed", "stopped"}:
                    break
                time.sleep(1.0)
            else:
                client.post(f"/tasks/{task_id}/stop")
                status = "timeout"

            elapsed = round(time.monotonic() - t0, 1)
            print(f"[{idx:02d}/10] {status:<10} steps={steps:<3} time={elapsed:>5.1f}s  {task_text}")
            results.append({"task": task_text, "status": status, "steps": steps, "seconds": elapsed})

    passed = sum(1 for r in results if r["status"] == "completed")
    avg_steps = round(sum(r["steps"] for r in results) / max(1, len(results)), 1)
    avg_time = round(sum(r["seconds"] for r in results) / max(1, len(results)), 1)

    print("\n=== Summary ===")
    print(f"Completed: {passed}/10 | Avg steps: {avg_steps} | Avg time: {avg_time}s")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "provider": args.provider,
                "model": args.model,
                "completed": passed,
                "total": len(results),
                "avg_steps": avg_steps,
                "avg_seconds": avg_time,
                "results": results,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Saved to {out_path}")


if __name__ == "__main__":
    main()
