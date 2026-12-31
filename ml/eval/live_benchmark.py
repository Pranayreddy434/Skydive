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
    if "est_cost_usd" in before_data or "est_cost_usd" in after_data:
        row("Est. cost (USD)", float(before_data.get("est_cost_usd", 0.0)), float(after_data.get("est_cost_usd", 0.0)), "${:.4f}")
    b_stages = before_data.get("avg_stage_ms") or {}
    a_stages = after_data.get("avg_stage_ms") or {}
    for stage in ("screenshot", "control_list", "masking", "inspection", "model_call", "action"):
        if stage in b_stages or stage in a_stages:
            row(f"Stage {stage}", float(b_stages.get(stage, 0.0)), float(a_stages.get(stage, 0.0)), "{:.0f}", "ms")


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
    parser.add_argument("--tasks-file", default="", help="Optional JSON file of tasks (e.g. ml/eval/tasks_30.json).")
    parser.add_argument("--input-cost-per-m", type=float, default=0.0, help="Input token price per 1M tokens (USD).")
    parser.add_argument("--output-cost-per-m", type=float, default=0.0, help="Output token price per 1M tokens (USD).")
    args = parser.parse_args(argv)

    tasks_list = list(BENCHMARK_TASKS)
    if args.tasks_file:
        tf = Path(args.tasks_file)
        if tf.is_file():
            raw_tasks = json.loads(tf.read_text(encoding="utf-8"))
            tasks_list = [t["task"] if isinstance(t, dict) else str(t) for t in raw_tasks]
        else:
            raise FileNotFoundError(f"Tasks file not found: {tf}")

    token = _load_auth_token(args.token)
    headers = {"X-VoiceDesk-Token": token} if token else {}

    results: list[dict] = []
    total_tasks = len(tasks_list)
    print(f"=== Running {total_tasks}-Task Live Benchmark ({args.provider}) ===")

    with httpx.Client(base_url=args.api_url, timeout=30.0, headers=headers) as client:
        for idx, task_text in enumerate(tasks_list, start=1):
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
            stage_totals: dict[str, list[float]] = {}
            for s in step_rows:
                st = s.get("stage_timings_ms") or {}
                if isinstance(st, dict):
                    for k, v in st.items():
                        stage_totals.setdefault(str(k), []).append(float(v or 0.0))
            task_stage_avg = {k: round(sum(vs) / len(vs), 1) for k, vs in stage_totals.items() if vs}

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
                    "avg_stage_ms": task_stage_avg,
                }
            )

    passed = sum(1 for r in results if r["status"] == "completed")
    avg_steps = round(sum(r["steps"] for r in results) / max(1, len(results)), 1)
    avg_time = round(sum(r["seconds"] for r in results) / max(1, len(results)), 1)
    total_tokens = sum(r["total_tokens"] for r in results)
    avg_tokens = round(total_tokens / max(1, len(results)), 1)
    total_in_tokens = sum(r["input_tokens"] for r in results)
    total_out_tokens = sum(r["output_tokens"] for r in results)
    est_cost_usd = round(
        (total_in_tokens / 1_000_000.0) * args.input_cost_per_m
        + (total_out_tokens / 1_000_000.0) * args.output_cost_per_m,
        6,
    )
    all_stages: dict[str, list[float]] = {}
    for r in results:
        for k, v in (r.get("avg_stage_ms") or {}).items():
            all_stages.setdefault(k, []).append(float(v))
    avg_stage_ms = {k: round(sum(vs) / len(vs), 1) for k, vs in all_stages.items() if vs}

    summary_data = {
        "provider": args.provider,
        "model": args.model,
        "completed": passed,
        "total": len(results),
        "success_rate_pct": round((passed / max(1, len(results))) * 100.0, 1),
        "avg_steps": avg_steps,
        "avg_seconds": avg_time,
        "total_tokens": total_tokens,
        "total_input_tokens": total_in_tokens,
        "total_output_tokens": total_out_tokens,
        "avg_tokens": avg_tokens,
        "est_cost_usd": est_cost_usd,
        "avg_stage_ms": avg_stage_ms,
        "results": results,
    }

    print("\n=== Summary ===")
    print(
        f"Completed: {passed}/{len(results)} ({summary_data['success_rate_pct']}%) | "
        f"Avg steps: {avg_steps} | Avg time: {avg_time}s | "
        f"Total tokens: {total_tokens} (avg {avg_tokens}/task) | Est cost: ${est_cost_usd:.4f}"
    )
    if avg_stage_ms:
        print("Avg stage timings (ms): " + ", ".join(f"{k}={v:.1f}ms" for k, v in sorted(avg_stage_ms.items())))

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
