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
import os
import re
import signal
import sys
from pathlib import Path
from typing import Dict, List, Tuple

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.operator.durable_queue import (  # noqa: E402
    PostgresMissionStore,
    resolve_postgres_dsn,
)
from core.operator.mission_worker import (  # noqa: E402
    MissionWorker,
    worker_enabled_from_env,
)

BACKEND_ENV_FILE = BACKEND_ROOT / ".env"


_DOTENV_REF_RE = re.compile(
    r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}|([A-Za-z_][A-Za-z0-9_]*))"
)
_DOTENV_ESCAPE_SENTINEL = "\x00AZARK_DOLLAR\x00"


def _expand_dotenv_refs(
    value: str,
    file_values: Dict[str, str],
    *,
    _stack: Tuple[str, ...] = (),
) -> str:
    """Expands ${VAR} / $VAR / ${VAR:-default} references in a dotenv value.

    Lookup order mirrors dotenv setdefault semantics: the process
    environment wins, then values defined in the same file (including
    forward references). ``\\$`` is a literal dollar. Unknown names expand
    to empty (or their ``:-default``), matching python-dotenv behavior, so
    a DSN like ``postgresql://user:${POSTGRES_PASSWORD}@host/db`` resolves
    cleanly instead of passing the literal reference to asyncpg. Cyclic
    references expand deterministically to empty instead of recursing.
    """
    protected = value.replace("\\$", _DOTENV_ESCAPE_SENTINEL)

    def _resolve(name: str, default: str, stack: Tuple[str, ...]) -> str:
        if name in stack:
            return default
        if name in os.environ:
            return os.environ[name]
        raw = file_values.get(name)
        if raw is None:
            return default
        return _expand_dotenv_refs(raw, file_values, _stack=stack + (name,))

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(3) or ""
        default = match.group(2) or ""
        return _resolve(name, default, _stack)

    expanded = _DOTENV_REF_RE.sub(_replace, protected)
    return expanded.replace(_DOTENV_ESCAPE_SENTINEL, "$")


def _load_backend_dotenv(env_file: Path | None = None) -> List[str]:
    """Loads backend .env into the process environment (setdefault semantics).

    The systemd unit only optionally loads ~/.config/azark/azark.env, so
    without this the worker never saw the backend .env's Postgres DSN
    (AZARK_POSTGRES_DSN / DATABASE_URL / POSTGRES_URL / POSTGRES_* parts)
    and silently booted on the atomic JSON store. Already-set variables
    (systemd Environment=, CLI, tests) always win; values are never printed.

    ``${VAR}`` references are interpolated (process env first, then
    same-file values) for unquoted and double-quoted values, matching
    python-dotenv ``interpolate=True`` semantics; single-quoted values stay
    literal. Returns the keys that were actually loaded.
    """
    path = BACKEND_ENV_FILE if env_file is None else Path(env_file)
    if not path.is_file():
        return []

    entries: List[Tuple[str, str, bool]] = []  # (key, raw_value, interpolate)
    file_values: Dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        interpolate = True
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            interpolate = value[0] == '"'
            value = value[1:-1]
        if key:
            entries.append((key, value, interpolate))
            file_values[key] = value

    loaded: List[str] = []
    for key, value, interpolate in entries:
        resolved = _expand_dotenv_refs(value, file_values) if interpolate else value
        if key not in os.environ:
            os.environ[key] = resolved
            loaded.append(key)
    return loaded


def _build_worker(args: argparse.Namespace) -> MissionWorker:
    # Load backend .env first (setdefault): AZARK_DURABLE_STORE /
    # AZARK_POSTGRES_DSN / DATABASE_URL / POSTGRES_* resolve from there when
    # the/systemd environment did not already provide them.
    _load_backend_dotenv()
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
    store = worker.store
    connected_here = False
    try:
        if (
            isinstance(store, PostgresMissionStore)
            and store.pool is None
            and getattr(store, "_connection", None) is None
        ):
            connected_here = await store.connect()
            if not connected_here:
                print(
                    "[24x7 worker] Failed to connect to PostgreSQL durable mission store.",
                    file=sys.stderr,
                    flush=True,
                )
                return 1
        print(
            f"[24x7 worker] store_backend={worker.store_backend} "
            f"queue={worker.queue_path} listener_active={worker.listener_active} "
            f"postgres_dsn_configured={bool(resolve_postgres_dsn())}",
            flush=True,
        )
        await worker.recover_incomplete_async(await worker.load_state_async())

        if args.status:
            print(json.dumps(await worker.status_async(), indent=2, sort_keys=True), flush=True)
            return 0

        if args.once:
            summary = await worker.tick_once()
            print(
                json.dumps({"tick": summary, "worker": await worker.status_async()}, indent=2, sort_keys=True),
                flush=True,
            )
            return 0

        if not (args.enable or worker_enabled_from_env()):
            print(
                "[24x7 worker] Disabled (fail-closed): pass --enable or set "
                "AZARK_24X7_WORKER_ENABLED=true to start the loop. Use --once for a single tick.",
                flush=True,
            )
            print(json.dumps(await worker.status_async(), indent=2, sort_keys=True), flush=True)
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
    finally:
        if connected_here:
            disconnect = getattr(store, "disconnect", None)
            if callable(disconnect):
                await disconnect()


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
