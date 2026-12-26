#!/usr/bin/env python3
"""Opt-in Phase 4A live backup/restore drill (GA Gate 1).

Gated by ``AZARK_RUN_PHASE4_BACKUP_DRILL=1``. Without the gate this runner
writes a SKIPPED report and exits 0 without touching anything.

With the gate it proves, against the live host (no production mocks):

  1. A real bundle is created in a temporary directory (Postgres dump via
     ``docker exec azark_postgres pg_dump``, Qdrant inventory, consistent
     SQLite copies, pin store, FounderGate public metadata).
  2. Every manifest SHA-256 verifies, and a tampered copy fails closed.
  3. The dump restores NON-destructively into an isolated temporary
     database (``azark_restore_drill_<rand>``) inside ``azark_postgres``;
     table/row counts are compared, then the drill DB is dropped in
     ``finally``. Live production tables are never mutated.
  4. SQLite + pins restore into a fresh temp directory with byte/row
     integrity verified per database.

All temporary artifacts are removed; the JSON report lands at
``data/verification/phase4_backup_restore_report.json`` and contains no
secrets (DSNs/passwords/keys are never printed).

Usage:
  AZARK_RUN_PHASE4_BACKUP_DRILL=1 python scripts/verify_phase4_backup_restore.py
Exit code: 0 when every stage PASSes (or SKIPPED), 1 otherwise.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import azark_backup_restore as backup_mod  # noqa: E402

REPORT_PATH = REPO_ROOT / "data" / "verification" / "phase4_backup_restore_report.json"
GATE_ENV = "AZARK_RUN_PHASE4_BACKUP_DRILL"
PASS, FAIL, SKIPPED = "PASS", "FAIL", "SKIPPED"
_DRILL_DB_RE = re.compile(r"^azark_restore_drill_[0-9a-f]{4,16}$")


def _load_backend_env_dict() -> Dict[str, str]:
    """backend/.env values (file only; process env already applied by caller)."""
    values: Dict[str, str] = {}
    env_file = BACKEND_DIR / ".env"
    if env_file.is_file():
        for raw_line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _resolved_env() -> Dict[str, str]:
    """Process env wins over backend/.env file values (setdefault semantics)."""
    merged = _load_backend_env_dict()
    merged.update(os.environ)
    return merged


def _docker_psql(
    database: str,
    sql: str,
    *,
    input_bytes: Optional[bytes] = None,
    timeout: int = 120,
) -> Tuple[int, str, str]:
    """Runs SQL inside the azark_postgres container; password never leaves it."""
    base = (
        'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$1" '
        '-v ON_ERROR_STOP=1 -At'
    )
    if input_bytes is not None:
        argv = [
            "docker", "exec", "-i", backup_mod.POSTGRES_CONTAINER,
            "sh", "-c", base, "sh", database,
        ]
        result = subprocess.run(
            argv, input=input_bytes, capture_output=True, timeout=timeout
        )
    else:
        argv = [
            "docker", "exec", "-i", backup_mod.POSTGRES_CONTAINER,
            "sh", "-c", f'{base} -c "$2"', "sh", database, sql,
        ]
        result = subprocess.run(argv, capture_output=True, timeout=timeout)
    stdout = result.stdout.decode("utf-8", errors="replace")
    stderr = result.stderr.decode("utf-8", errors="replace")
    return result.returncode, stdout.strip(), backup_mod._redact(stderr.strip())[:300]


def _psql_scalar(database: str, sql: str) -> str:
    rc, out, err = _docker_psql(database, sql)
    if rc != 0:
        raise RuntimeError(f"psql failed: {err or sql}")
    return out.splitlines()[-1].strip() if out else ""


def _sqlite_table_counts(path: Path) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    with sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        for table in tables:
            counts[table] = int(
                conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            )
    return counts


def _run_drill() -> Dict[str, Any]:
    stages: List[Dict[str, str]] = []

    def stage(name: str, status: str, detail: str = "") -> None:
        stages.append({"stage": name, "status": status, "detail": detail[:400]})

    env = _resolved_env()
    dsn = backup_mod.resolve_postgres_dsn_from_env(env)
    source_db = backup_mod.parse_postgres_dsn(dsn)["database"] if dsn else ""
    drill_db = f"azark_restore_drill_{secrets.token_hex(4)}"
    assert _DRILL_DB_RE.match(drill_db)

    with tempfile.TemporaryDirectory(prefix="azark-phase4-drill-") as tmp:
        tmp_root = Path(tmp)
        bundle_dir = tmp_root / "bundle"
        try:
            manifest = backup_mod.create_backup(bundle_dir, env=env)
            pg_ok = manifest["sections"]["postgres"]["status"] == "captured"
            stage(
                "backup_create",
                PASS if pg_ok else FAIL,
                f"files={len(manifest['files'])} postgres={manifest['sections']['postgres']['status']} "
                f"qdrant={manifest['sections']['qdrant']['status']} "
                f"sqlite={manifest['sections']['sqlite']['count']} pins={manifest['sections']['pins']['status']}",
            )
        except Exception as exc:
            stage("backup_create", FAIL, backup_mod._redact(str(exc)))
            return {"stages": stages, "source_database": source_db}

        verification = backup_mod.verify_bundle(bundle_dir)
        stage(
            "checksum_verify",
            PASS if verification["ok"] else FAIL,
            f"checked={verification['checked']} failures={len(verification['failures'])}",
        )

        # Tamper detection: flip one byte in a copied sqlite bundle file.
        tamper_ok = False
        tamper_detail = "no sqlite file in bundle to tamper"
        sqlite_entries = [f for f in manifest["files"] if f["kind"] == "sqlite"]
        if sqlite_entries:
            tampered_dir = tmp_root / "bundle_tampered"
            shutil.copytree(bundle_dir, tampered_dir)
            victim = tampered_dir / sqlite_entries[0]["path"]
            data = bytearray(victim.read_bytes())
            if data:
                data[len(data) // 2] ^= 0xFF
                victim.write_bytes(bytes(data))
            tamper_result = backup_mod.verify_bundle(tampered_dir)
            tamper_ok = not tamper_result["ok"] and any(
                "mismatch" in f or "size mismatch" in f for f in tamper_result["failures"]
            )
            tamper_detail = f"failures={tamper_result['failures'][:2]}"
        stage("tamper_detection", PASS if tamper_ok else FAIL, tamper_detail)

        # Non-destructive Postgres restore drill (drop drill DB in finally).
        pg_detail = ""
        pg_pass = False
        dump_path = bundle_dir / "postgres" / "postgres.sql"
        try:
            if not dsn or not dump_path.is_file():
                raise RuntimeError("no captured postgres dump to restore")
            rc, _out, err = _docker_psql(
                "postgres", f'CREATE DATABASE "{drill_db}"'
            )
            if rc != 0:
                raise RuntimeError(f"create drill db failed: {err}")
            rc, _out, err = _docker_psql(
                drill_db, "", input_bytes=dump_path.read_bytes(), timeout=600
            )
            if rc != 0:
                raise RuntimeError(f"restore into drill db failed: {err}")
            src_tables = _psql_scalar(
                source_db,
                "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'",
            )
            drill_tables = _psql_scalar(
                drill_db,
                "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'",
            )
            src_missions = _psql_scalar(
                source_db,
                "SELECT CASE WHEN to_regclass('public.azark_missions') IS NULL "
                "THEN -1 ELSE (SELECT count(*) FROM azark_missions) END",
            )
            drill_missions = _psql_scalar(
                drill_db,
                "SELECT CASE WHEN to_regclass('public.azark_missions') IS NULL "
                "THEN -1 ELSE (SELECT count(*) FROM azark_missions) END",
            )
            pg_pass = src_tables == drill_tables and src_missions == drill_missions and int(drill_tables) > 0
            pg_detail = (
                f"tables src={src_tables} drill={drill_tables}; "
                f"azark_missions src={src_missions} drill={drill_missions}"
            )
        except Exception as exc:
            pg_detail = backup_mod._redact(str(exc))[:300]
        finally:
            if dsn:
                try:
                    _docker_psql(
                        "postgres",
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        f"WHERE datname = '{drill_db}' AND pid <> pg_backend_pid()",
                    )
                    _docker_psql("postgres", f'DROP DATABASE IF EXISTS "{drill_db}"')
                except Exception:
                    pass
        # Confirm the drill DB is gone.
        if dsn:
            try:
                remaining = _psql_scalar(
                    "postgres",
                    f"SELECT count(*) FROM pg_database WHERE datname = '{drill_db}'",
                )
                if remaining != "0":
                    pg_pass = False
                    pg_detail += f"; drill db still present (count={remaining})"
            except Exception as exc:
                pg_pass = False
                pg_detail += f"; cleanup check failed: {backup_mod._redact(str(exc))[:120]}"
        stage("postgres_restore_drill", PASS if pg_pass else FAIL, pg_detail)

        # SQLite + pins restore into a fresh temp target.
        restore_dir = tmp_root / "restore_target"
        restore_report = backup_mod.restore_bundle(bundle_dir, restore_dir)
        sqlite_pass = bool(restore_report["ok"])
        sqlite_detail = f"actions={len(restore_report['actions'])}"
        if restore_report["ok"]:
            sources = {
                label: path
                for label, path in backup_mod.discover_sqlite_dbs(
                    backup_mod.default_state_roots(env)
                )
            }
            for entry in sqlite_entries:
                restored_path = restore_dir / entry["path"]
                source_path = sources.get(entry["label"])
                if source_path is None or not restored_path.is_file():
                    sqlite_pass = False
                    sqlite_detail += f"; missing restored {entry['path']}"
                    continue
                with sqlite3.connect(
                    f"file:{restored_path.resolve()}?mode=ro", uri=True
                ) as conn:
                    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    sqlite_pass = False
                    sqlite_detail += f"; integrity={integrity} for {entry['path']}"
                    continue
                if _sqlite_table_counts(restored_path) != _sqlite_table_counts(source_path):
                    sqlite_pass = False
                    sqlite_detail += f"; row-count mismatch for {entry['path']}"
            pins_entry = [f for f in manifest["files"] if f["kind"] == "mcp_tool_pins"]
            if pins_entry:
                pins_restored = restore_dir / pins_entry[0]["path"]
                try:
                    json.loads(pins_restored.read_text(encoding="utf-8"))
                except Exception as exc:
                    sqlite_pass = False
                    sqlite_detail += f"; pins json invalid: {backup_mod._redact(str(exc))[:120]}"
        else:
            sqlite_detail += f"; failures={restore_report['failures'][:2]}"
        stage("sqlite_restore_drill", PASS if sqlite_pass else FAIL, sqlite_detail)

    return {
        "stages": stages,
        "source_database": source_db,
        "drill_database": drill_db,
        "cleaned_up": True,
    }


def main() -> int:
    enabled = os.getenv(GATE_ENV, "").strip() == "1"
    if not enabled:
        report: Dict[str, Any] = {
            "gate": "phase4_backup_restore",
            "status": SKIPPED,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "stages": [
                {
                    "stage": "live_drill",
                    "status": SKIPPED,
                    "detail": f"set {GATE_ENV}=1 to run the live drill",
                }
            ],
        }
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"[phase4-backup-drill] SKIPPED (set {GATE_ENV}=1); report={REPORT_PATH}")
        return 0

    result = _run_drill()
    failed = [s for s in result["stages"] if s["status"] == FAIL]
    overall = FAIL if failed else PASS
    report = {
        "gate": "phase4_backup_restore",
        "status": overall,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **result,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for item in result["stages"]:
        print(f"[phase4-backup-drill] {item['status']} {item['stage']}: {item['detail']}")
    print(f"[phase4-backup-drill] overall={overall} report={REPORT_PATH}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
