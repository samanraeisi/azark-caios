"""
AZARK OS — Durable 24/7 Mission Queue Worker CLI.

Runs the MissionWorker loop (``core.operator.mission_worker``) so queued
missions execute continuously on a single-laptop runtime, e.g. under
``systemd --user`` or in a tmux session. Fail-closed by default: the loop
only starts with ``--enable`` or ``AZARK_24X7_WORKER_ENABLED=true``;
``--once`` runs a single tick; ``--status`` only reports durable state.

Examples:
  python scripts/run_24x7_worker.py --status
  python scripts/run_24x7_worker.py --once
  AZARK_24X7_WORKER_ENABLED=true python scripts/run_24x7_worker.py --poll-seconds 30
"""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.operator.mission_worker import (  # noqa: E402
    MissionWorker,
    worker_enabled_from_env,
)


def _build_worker(args: argparse.Namespace) -> MissionWorker:
    # Only an explicit --queue pins the atomic JSON store. When --queue is
    # NOT supplied we pass queue_path=None explicitly so MissionWorker
    # selects via create_durable_store(): AZARK_DURABLE_STORE=postgres +
    # DATABASE_URL then genuinely selects PostgresMissionStore, and the
    # default JSON queue is only ever reached through that factory.
    queue_path = Path(args.queue) if args.queue else None
    return MissionWorker(
        queue_path=queue_path,
        poll_seconds=args.poll_seconds,
        observer_interval_seconds=args.observer_seconds,
    )


async def _run(args: argparse.Namespace) -> int:
    worker = _build_worker(args)
    print(
        f"[24x7 worker] store_backend={worker.store_backend} "
        f"queue={worker.queue_path} listener_active={worker.listener_active}",
        flush=True,
    )
    worker.recover_incomplete(worker.load_state())

    if args.status:
        print(json.dumps(worker.status(), indent=2, sort_keys=True), flush=True)
        return 0

    if args.once:
        summary = await worker.tick_once()
        print(json.dumps({"tick": summary, "worker": worker.status()}, indent=2, sort_keys=True), flush=True)
        return 0

    if not (args.enable or worker_enabled_from_env()):
        print(
            "[24x7 worker] Disabled (fail-closed): pass --enable or set "
            "AZARK_24X7_WORKER_ENABLED=true to start the loop. Use --once for a single tick.",
            flush=True,
        )
        print(json.dumps(worker.status(), indent=2, sort_keys=True), flush=True)
        return 0

    stop_event = asyncio.Event()

    def _request_stop(signum, _frame):  # noqa: ANN001 - signal handler signature
        print(f"\n[SIGNAL {signum}] Graceful 24x7 worker stop requested...", flush=True)
        stop_event.set()

    try:
        signal.signal(signal.SIGINT, _request_stop)
        signal.signal(signal.SIGTERM, _request_stop)
    except (ValueError, OSError):
        pass  # non-main-thread contexts: rely on cancellation

    ticks = await worker.run_forever(stop_event=stop_event)
    print(f"[24x7 worker] Stopped cleanly after {ticks} tick(s).", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="AZARK OS Durable 24/7 Mission Queue Worker")
    parser.add_argument("--queue", default=None, help="Durable mission queue JSON path (default: AZARK_MISSION_QUEUE_PATH or ~/.local/share/azark-core/mission_queue.json)")
    parser.add_argument("--poll-seconds", type=float, default=15.0, help="Seconds between worker ticks")
    parser.add_argument("--observer-seconds", type=float, default=300.0, help="Seconds between ProactiveObserver ticks")
    parser.add_argument("--enable", action="store_true", help="Explicitly enable the continuous loop (operator intent)")
    parser.add_argument("--once", action="store_true", help="Run exactly one tick and exit")
    parser.add_argument("--status", action="store_true", help="Print durable worker/queue status and exit")
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
