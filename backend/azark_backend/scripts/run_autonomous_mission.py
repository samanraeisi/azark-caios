"""
AZARK OS — Flexible Autonomous Mission & Queue CLI.
Supports single mission (--goal + --target) OR multi-task queue (--queue mission_queue.json)
with --duration (e.g. 45m, 2h) or --until (e.g. 04:30), OS flock, ruff+pytest gate, and atomic rollback.
"""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.operator.mission_runner import (
    AutonomousMissionRunner,
    DEFAULT_CODER_MODEL,
    MissionSpec,
    compute_deadline,
    load_mission_queue,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="AZARK OS Flexible Autonomous Mission & Queue Runner")
    parser.add_argument("--queue", default=None, help="Path to mission_queue.json for sequential multi-task execution")
    parser.add_argument("--persist-queue", action="store_true", help="Atomically persist task statuses back to --queue file")
    parser.add_argument("--goal", default=None, help="Concise English mission goal (single-mission mode)")
    parser.add_argument("--target", default=None, help="Target Python file relative to backend/repo root")
    parser.add_argument("--tests", nargs="*", default=[], help="Pytest targets relative to backend root")
    parser.add_argument("--constraints", default="Keep all public signatures backward-compatible. No external dependencies.")
    parser.add_argument("--model", default=DEFAULT_CODER_MODEL, help="Local Ollama model name")
    parser.add_argument("--duration", default=None, help="Run budget duration, e.g. 30m, 2h, 90s")
    parser.add_argument("--until", default=None, help="Local 24h stop time, e.g. 04:30")
    parser.add_argument("--max-retries", type=int, default=2, help="Self-healing retry attempts after failure")
    parser.add_argument("--max-gpu-temp", type=float, default=82.0, help="Thermal guard ceiling in Celsius")
    parser.add_argument("--dry-run", action="store_true", help="Verify patch with ruff+pytest then restore without committing")
    args = parser.parse_args()

    if not args.queue and not (args.goal and args.target):
        parser.error("Provide either --queue <mission_queue.json> OR both --goal and --target.")

    deadline_utc = compute_deadline(duration=args.duration, until=args.until)
    runner = AutonomousMissionRunner(repo_root=REPO_ROOT, backend_root=BACKEND_ROOT)

    def _handle_sig(signum, _frame):
        print(f"\n[SIGNAL {signum}] Graceful stop requested; finishing current step cleanly...", flush=True)
        runner.request_stop()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    out_dir = BACKEND_ROOT / "azark_data" / "missions"
    out_dir.mkdir(parents=True, exist_ok=True)

    # --- Queue Mode ---
    if args.queue:
        q_path = Path(args.queue)
        queue_spec = load_mission_queue(q_path)
        print("=" * 76, flush=True)
        print(f"  AZARK AUTONOMOUS QUEUE | Name: {queue_spec.queue_name} | Tasks: {len(queue_spec.tasks)}", flush=True)
        print(f"  Deadline UTC: {deadline_utc.isoformat()} | Dry-Run: {args.dry_run or queue_spec.default_dry_run}", flush=True)
        print("=" * 76, flush=True)

        q_report = runner.execute_queue(
            queue=queue_spec,
            deadline_utc=deadline_utc,
            dry_run_override=args.dry_run,
            persist_queue_path=q_path if args.persist_queue else None,
        )
        out_file = out_dir / f"{q_report.queue_run_id}.json"
        out_file.write_text(q_report.model_dump_json(indent=2), encoding="utf-8")

        for r in q_report.results:
            print(
                f"  - [{r.task_id or r.mission_id}] {r.status:14s} | {r.target_file} | "
                f"commit={r.commit_sha or '-':7s} | attempts={len(r.attempts)} | {r.total_elapsed_s}s",
                flush=True,
            )
        print("-" * 76, flush=True)
        print(
            f"[QUEUE VERDICT] status={q_report.status} | ok={q_report.succeeded_tasks}/{q_report.executed_tasks} "
            f"| failed={q_report.failed_tasks} | skipped={q_report.skipped_tasks} | elapsed={q_report.total_elapsed_s}s",
            flush=True,
        )
        print(f"  Reason: {q_report.reason}", flush=True)
        print(f"  Report: {out_file}", flush=True)

        if q_report.status in ("completed", "empty"):
            return 0
        if q_report.status == "locked":
            return 2
        return 1

    # --- Single Mission Mode ---
    spec = MissionSpec(
        goal=args.goal,
        target_file=args.target,
        pytest_targets=args.tests,
        constraints=args.constraints,
        model_name=args.model,
        max_retries=args.max_retries,
        max_gpu_temp_c=args.max_gpu_temp,
        dry_run=args.dry_run,
    )
    print("=" * 72, flush=True)
    print(f"  AZARK AUTONOMOUS MISSION | Target: {spec.target_file} | Model: {spec.model_name}", flush=True)
    print(f"  Deadline UTC: {deadline_utc.isoformat()} | Dry-Run: {spec.dry_run}", flush=True)
    print("=" * 72, flush=True)

    report = runner.execute_mission(spec=spec, deadline_utc=deadline_utc)
    out_file = out_dir / f"{report.mission_id}.json"
    out_file.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    print(f"\n[VERDICT] status={report.status} | commit={report.commit_sha or '-'} | elapsed={report.total_elapsed_s}s", flush=True)
    print(f"  Reason  : {report.reason}", flush=True)
    print(f"  Attempts: {len(report.attempts)} | Report: {out_file}", flush=True)

    if report.status in ("committed", "dry_run_passed"):
        return 0
    if report.status == "locked":
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
