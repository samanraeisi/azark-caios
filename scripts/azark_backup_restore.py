#!/usr/bin/env python3
"""AZARK OS — Production backup / verify / restore tooling (Phase 4A GA Gate 1).

Creates a portable, checksummed backup bundle containing:

  1. PostgreSQL logical dump (``docker exec azark_postgres pg_dump`` when the
     container exists, else a local ``pg_dump`` against the resolved DSN).
     Passwords are passed via environment only and are never printed.
  2. Qdrant collection inventory + snapshot metadata (HTTP API).
  3. SQLite / local state (consistent copies via the sqlite3 backup API):
     memory/learning/distillation/security DBs under the state roots.
  4. ``mcp_tool_pins.json`` pin store.
  5. FounderGate public-key metadata. Private key material is copied ONLY
     with ``--include-keys`` and written with ``0600`` POSIX permissions.

Every file in the bundle is listed in ``manifest.json`` with its SHA-256
checksum. ``verify`` recomputes checksums and fails closed on any tamper;
``restore`` verifies first and never overwrites existing target files;
``--dry-run`` performs verification + planning only and writes nothing.

Usage:
  python scripts/azark_backup_restore.py backup --out <dir> [--include-keys]
  python scripts/azark_backup_restore.py verify <bundle_dir>
  python scripts/azark_backup_restore.py restore --from <bundle_dir> \
      --target-dir <dir> [--dry-run]

Exit codes: 0 ok, 1 verification/restore failure, 2 usage error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"
MANIFEST_NAME = "manifest.json"
BUNDLE_FORMAT = "azark-backup-bundle"
BUNDLE_FORMAT_VERSION = 1
POSTGRES_CONTAINER = "azark_postgres"
DEFAULT_QDRANT_URL = "http://127.0.0.1:16333"
SQLITE_SUFFIXES = (".sqlite3", ".sqlite", ".db")
_DSN_PASSWORD_RE = re.compile(r"(://[^:/@]+:)[^@]*@")


def _redact(text: str) -> str:
    """Strips DSN passwords from any text destined for logs/reports."""
    return _DSN_PASSWORD_RE.sub(r"\1***@", str(text or ""))


_ENV_REF_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


def load_backend_env(
    env_file: Optional[Path] = None,
    *,
    base_env: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """backend/.env values merged under the process env, ${VAR}-expanded.

    Process variables win (setdefault semantics); file values may reference
    each other or the process env via ${VAR}. Values are never printed.
    """
    merged: Dict[str, str] = {}
    path = (BACKEND_DIR / ".env") if env_file is None else Path(env_file)
    if path.is_file():
        for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):].lstrip()
            key, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            if key.strip():
                merged[key.strip()] = value
    environ = dict(os.environ) if base_env is None else dict(base_env)
    lookup = {**merged, **environ}

    def _expand(value: str) -> str:
        return _ENV_REF_RE.sub(lambda m: lookup.get(m.group(1) or m.group(2) or "", ""), value)

    resolved = {key: _expand(value) for key, value in merged.items()}
    resolved.update(environ)
    return resolved


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _chmod_private(path: Path) -> None:
    """Best-effort 0600 on POSIX (no-op on Windows)."""
    if os.name != "nt":
        try:
            path.chmod(0o600)
        except OSError:
            pass


# -- configuration discovery ---------------------------------------------------


def resolve_postgres_dsn_from_env(env: Optional[Dict[str, str]] = None) -> str:
    """Resolves the Postgres DSN (never returns/logs the password itself).

    Priority mirrors the durable-queue factory: explicit DSN vars first,
    then discrete POSTGRES_* parts. Returns "" when nothing is configured.
    """
    source = os.environ if env is None else env
    for name in (
        "AZARK_POSTGRES_DSN",
        "DATABASE_URL",
        "AZARK_DATABASE_URL",
        "POSTGRES_URL",
        "AZARK_POSTGRES_URL",
    ):
        value = str(source.get(name, "") or "").strip()
        if value:
            return value
    host = str(source.get("POSTGRES_HOST") or source.get("AZARK_POSTGRES_HOST") or "").strip()
    database = str(
        source.get("POSTGRES_DB")
        or source.get("POSTGRES_DATABASE")
        or source.get("AZARK_POSTGRES_DB")
        or ""
    ).strip()
    if not host or not database or "://" in host:
        return ""
    raw_port = str(source.get("POSTGRES_PORT") or source.get("AZARK_POSTGRES_PORT") or "5432").strip()
    port = int(raw_port) if raw_port.isdigit() else 5432
    user = urllib.parse.quote(
        str(source.get("POSTGRES_USER") or source.get("AZARK_POSTGRES_USER") or "postgres"),
        safe="",
    )
    password = str(source.get("POSTGRES_PASSWORD") or source.get("AZARK_POSTGRES_PASSWORD") or "")
    authority = user + ((":" + urllib.parse.quote(password, safe="")) if password else "")
    return f"postgresql://{authority}@{host}:{port}/{urllib.parse.quote(database, safe='')}"


def parse_postgres_dsn(dsn: str) -> Dict[str, str]:
    """Parses a DSN into parts (password retained in memory only, never logged)."""
    parsed = urllib.parse.urlparse(dsn)
    return {
        "user": urllib.parse.unquote(parsed.username or "postgres"),
        "password": urllib.parse.unquote(parsed.password or ""),
        "host": parsed.hostname or "127.0.0.1",
        "port": str(parsed.port or 5432),
        "database": (parsed.path or "").lstrip("/") or "postgres",
    }


def default_state_roots(env: Optional[Dict[str, str]] = None) -> List[Tuple[str, Path]]:
    """Default local-state roots (label, path); only existing dirs are used."""
    source = os.environ if env is None else env
    roots: List[Tuple[str, Path]] = []
    state_dir = str(source.get("AZARK_STATE_DIR", "") or "").strip()
    if state_dir:
        roots.append(("state_dir", Path(state_dir).expanduser()))
    home_state = Path.home() / ".local" / "share" / "azark-core"
    if os.name == "nt":
        local_app_data = str(source.get("LOCALAPPDATA", "") or "").strip()
        home_state = (
            Path(local_app_data) / "azark-core"
            if local_app_data
            else Path.home() / "AppData" / "Local" / "azark-core"
        )
    roots.append(("home_state", home_state))
    roots.append(("backend_azark_data", BACKEND_DIR / "azark_data"))
    roots.append(("security_state", BACKEND_DIR / ".azark_security_state"))
    roots.append(("repo_data", REPO_ROOT / "data"))
    return roots


def discover_sqlite_dbs(
    roots: List[Tuple[str, Path]],
) -> List[Tuple[str, Path]]:
    """Finds SQLite DBs under state roots. Returns (label, path) pairs."""
    found: List[Tuple[str, Path]] = []
    seen: set[Path] = set()
    for label, root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.name.endswith(("-wal", "-shm", "-journal")):
                continue
            if path.suffix.lower() not in SQLITE_SUFFIXES:
                continue
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            found.append((f"{label}/{path.relative_to(root).as_posix()}", path))
    return found


def discover_tool_pins_path(
    env: Optional[Dict[str, str]] = None,
    roots: Optional[List[Tuple[str, Path]]] = None,
) -> Optional[Path]:
    """Locates mcp_tool_pins.json (env override, state roots, then OS default)."""
    source = os.environ if env is None else env
    override = str(source.get("AZARK_MCP_TOOL_PINS_PATH", "") or "").strip()
    if override:
        candidate = Path(override).expanduser()
        return candidate if candidate.is_file() else None
    for _label, root in roots or []:
        candidate = root / "mcp_tool_pins.json"
        if candidate.is_file():
            return candidate
    if os.name == "nt":
        local_app_data = str(source.get("LOCALAPPDATA", "") or "").strip()
        candidate = (
            Path(local_app_data) / "azark-core" / "mcp_tool_pins.json"
            if local_app_data
            else Path.home() / "AppData" / "Local" / "azark-core" / "mcp_tool_pins.json"
        )
    else:
        candidate = Path.home() / ".local" / "share" / "azark-core" / "mcp_tool_pins.json"
    if candidate.is_file():
        return candidate
    repo_pins = REPO_ROOT / "data" / "mcp_tool_pins.json"
    return repo_pins if repo_pins.is_file() else None


def discover_founder_files(
    roots: List[Tuple[str, Path]],
    env: Optional[Dict[str, str]] = None,
) -> Dict[str, Optional[Path]]:
    """Locates FounderGate public/private key files without printing contents."""
    source = os.environ if env is None else env

    def _first_existing(explicit: str, names: Tuple[str, ...]) -> Optional[Path]:
        if explicit:
            candidate = Path(explicit).expanduser()
            return candidate if candidate.is_file() else None
        for _label, root in roots:
            for name in names:
                candidate = root / name
                if candidate.is_file():
                    return candidate
        return None

    public = _first_existing(
        str(source.get("AZARK_FOUNDER_PUBLIC_KEY_FILE", "") or "").strip(),
        ("founder_public_key.pem", "founder_public.pem"),
    )
    private = _first_existing(
        str(source.get("AZARK_FOUNDER_PRIVATE_KEY_FILE", "") or "").strip(),
        ("founder_private_key.pem", "founder_private.pem", "founder_key.pem"),
    )
    return {"public": public, "private": private}


# -- section capture -----------------------------------------------------------


def _urllib_get_json(url: str, timeout: float = 5.0) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def fetch_qdrant_inventory(
    base_url: str,
    *,
    timeout: float = 5.0,
    http_get: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Best-effort Qdrant collection inventory (never raises)."""
    getter = http_get or (lambda url: _urllib_get_json(url, timeout=timeout))
    base = base_url.rstrip("/")
    try:
        listing = getter(f"{base}/collections")
        names: List[str] = []
        if isinstance(listing, dict):
            result = listing.get("result") or {}
            for item in result.get("collections") or []:
                if isinstance(item, dict) and item.get("name"):
                    names.append(str(item["name"]))
        collections: List[Dict[str, Any]] = []
        for name in sorted(names):
            entry: Dict[str, Any] = {"name": name, "points_count": None, "status": None}
            try:
                detail = getter(f"{base}/collections/{urllib.parse.quote(name, safe='')}")
                if isinstance(detail, dict):
                    result = detail.get("result") or {}
                    entry["points_count"] = result.get("points_count")
                    entry["status"] = result.get("status")
            except Exception as exc:  # per-collection detail is best-effort
                entry["status"] = f"detail_error: {_redact(str(exc))[:160]}"
            collections.append(entry)
        return {"reachable": True, "base_url": base, "collections": collections}
    except Exception as exc:
        return {
            "reachable": False,
            "base_url": base,
            "collections": [],
            "error": _redact(str(exc))[:240],
        }


def _docker_container_exists(binary: str, container: str) -> bool:
    try:
        result = subprocess.run(
            [binary, "inspect", container, "--format", "{{.Id}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return result.returncode == 0 and bool(result.stdout.strip())
    except Exception:
        return False


def dump_postgres(
    dsn: str,
    out_path: Path,
    *,
    command_runner: Optional[Callable[..., Any]] = None,
) -> Tuple[bool, str]:
    """Dumps Postgres to ``out_path``. Returns (ok, sanitized_detail).

    Prefers ``docker exec -i azark_postgres pg_dump``; falls back to a local
    ``pg_dump`` binary. The password is passed via the child environment
    only and never appears in the returned detail or logs.
    """
    if not dsn:
        return False, "no Postgres DSN configured"
    parts = parse_postgres_dsn(dsn)
    runner = command_runner or subprocess.run
    child_env = dict(os.environ)
    if parts["password"]:
        child_env["PGPASSWORD"] = parts["password"]

    docker_bin = shutil.which("docker")
    argv: Optional[List[str]] = None
    if docker_bin and _docker_container_exists(docker_bin, POSTGRES_CONTAINER):
        argv = [
            docker_bin, "exec", "-i", POSTGRES_CONTAINER,
            "pg_dump", "-U", parts["user"], "-d", parts["database"],
        ]
    else:
        pg_dump_bin = shutil.which("pg_dump")
        if pg_dump_bin:
            argv = [
                pg_dump_bin,
                "-h", parts["host"], "-p", parts["port"],
                "-U", parts["user"], "-d", parts["database"],
            ]
    if argv is None:
        return False, "neither azark_postgres container nor pg_dump binary available"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with out_path.open("wb") as handle:
            result = runner(
                argv, stdout=handle, stderr=subprocess.PIPE, env=child_env, timeout=300,
            )
    except Exception as exc:
        out_path.unlink(missing_ok=True)
        return False, _redact(str(exc))[:300]
    if getattr(result, "returncode", 1) != 0:
        out_path.unlink(missing_ok=True)
        stderr = getattr(result, "stderr", b"") or b""
        detail = stderr.decode("utf-8", errors="replace").strip()[:300]
        return False, _redact(detail) or f"pg_dump exited {result.returncode}"
    return True, ""


def _copy_sqlite_consistent(source: Path, destination: Path) -> None:
    """Consistent SQLite copy via the backup API (WAL-safe, read-only source)."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    uri = source.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as src_conn, sqlite3.connect(destination) as dst_conn:
        src_conn.backup(dst_conn)


# -- bundle operations ---------------------------------------------------------


def create_backup(
    out_dir: Path,
    *,
    include_keys: bool = False,
    state_roots: Optional[List[Tuple[str, Path]]] = None,
    env: Optional[Dict[str, str]] = None,
    postgres_dumper: Optional[Callable[[str, Path], Tuple[bool, str]]] = None,
    qdrant_http_get: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Creates a backup bundle under ``out_dir`` and returns the manifest.

    Refuses non-empty output dirs (fail-closed). Postgres/Qdrant sections
    degrade to recorded ``unavailable`` states; SQLite/pin capture errors
    are recorded per-file. Secret values are never printed or returned.
    """
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise FileExistsError(f"backup output directory is not empty: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    source_env = load_backend_env() if env is None else env
    roots = state_roots if state_roots is not None else default_state_roots(source_env)

    files: List[Dict[str, Any]] = []
    sections: Dict[str, Any] = {}

    def _record(kind: str, label: str, bundle_rel: str) -> None:
        path = out_dir / bundle_rel
        files.append(
            {
                "path": bundle_rel,
                "kind": kind,
                "label": label,
                "size_bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        )

    # PostgreSQL logical dump.
    dsn = resolve_postgres_dsn_from_env(source_env)
    pg_section: Dict[str, Any] = {"status": "unavailable", "file": None, "database": None}
    if dsn:
        pg_parts = parse_postgres_dsn(dsn)
        pg_section["database"] = pg_parts["database"]
        dumper = postgres_dumper or (lambda d, p: dump_postgres(d, p))
        ok, detail = dumper(dsn, out_dir / "postgres" / "postgres.sql")
        if ok:
            pg_section["status"] = "captured"
            pg_section["file"] = "postgres/postgres.sql"
            _record("postgres_dump", "postgres/postgres.sql", "postgres/postgres.sql")
        else:
            pg_section["detail"] = _redact(detail)[:300]
    else:
        pg_section["detail"] = "no Postgres DSN configured"
    sections["postgres"] = pg_section

    # Qdrant inventory snapshot metadata.
    qdrant_url = str(source_env.get("AZARK_QDRANT_URL", "") or DEFAULT_QDRANT_URL).rstrip("/")
    inventory = fetch_qdrant_inventory(qdrant_url, http_get=qdrant_http_get)
    inventory_rel = "qdrant/qdrant_inventory.json"
    inventory_path = out_dir / inventory_rel
    inventory_path.parent.mkdir(parents=True, exist_ok=True)
    inventory_path.write_text(
        json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    _record("qdrant_inventory", "qdrant/qdrant_inventory.json", inventory_rel)
    sections["qdrant"] = {
        "status": "captured" if inventory.get("reachable") else "unavailable",
        "reachable": bool(inventory.get("reachable")),
        "collections": len(inventory.get("collections") or []),
        "file": inventory_rel,
    }

    # SQLite local state (consistent copies).
    sqlite_errors: List[str] = []
    sqlite_count = 0
    for label, source_path in discover_sqlite_dbs(roots):
        bundle_rel = f"sqlite/{sqlite_count:03d}_{source_path.name}"
        try:
            _copy_sqlite_consistent(source_path, out_dir / bundle_rel)
        except Exception as exc:
            sqlite_errors.append(f"{label}: {_redact(str(exc))[:160]}")
            continue
        _record("sqlite", label, bundle_rel)
        sqlite_count += 1
    sections["sqlite"] = {"count": sqlite_count, "errors": sqlite_errors}

    # MCP tool pins.
    pins_path = discover_tool_pins_path(source_env, roots)
    if pins_path is not None:
        pins_rel = "pins/mcp_tool_pins.json"
        destination = out_dir / pins_rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pins_path, destination)
        _record("mcp_tool_pins", "pins/mcp_tool_pins.json", pins_rel)
        sections["pins"] = {"status": "captured", "file": pins_rel}
    else:
        sections["pins"] = {"status": "absent", "file": None}

    # FounderGate key metadata (private key only with --include-keys).
    founder = discover_founder_files(roots, source_env)
    founder_section: Dict[str, Any] = {"public": "absent", "private": "absent"}
    public_path = founder.get("public")
    if public_path is not None:
        public_rel = "founder/founder_public_key.pem"
        destination = out_dir / public_rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(public_path, destination)
        _record("founder_public_key", "founder/founder_public_key.pem", public_rel)
        founder_section["public"] = "captured"
    private_path = founder.get("private")
    if private_path is not None and include_keys:
        private_rel = "founder/founder_private_key.pem"
        destination = out_dir / private_rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(private_path, destination)
        _chmod_private(destination)
        _record("founder_private_key", "founder/founder_private_key.pem", private_rel)
        founder_section["private"] = "captured"
    elif private_path is not None:
        founder_section["private"] = "present_not_copied"
    sections["founder"] = founder_section

    manifest: Dict[str, Any] = {
        "format": BUNDLE_FORMAT,
        "format_version": BUNDLE_FORMAT_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "include_keys": bool(include_keys),
        "files": sorted(files, key=lambda entry: entry["path"]),
        "sections": sections,
    }
    (out_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def load_manifest(bundle_dir: Path) -> Dict[str, Any]:
    manifest_path = Path(bundle_dir) / MANIFEST_NAME
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != BUNDLE_FORMAT:
        raise ValueError("not an AZARK backup bundle manifest")
    if not isinstance(data.get("files"), list):
        raise ValueError("backup manifest has no file entries")
    return data


def verify_bundle(bundle_dir: Path) -> Dict[str, Any]:
    """Recomputes every manifest SHA-256. Fails closed on any mismatch."""
    bundle_dir = Path(bundle_dir)
    result: Dict[str, Any] = {"ok": False, "checked": 0, "failures": []}
    try:
        manifest = load_manifest(bundle_dir)
    except Exception as exc:
        result["failures"].append(f"manifest: unreadable ({_redact(str(exc))[:160]})")
        return result
    for entry in manifest["files"]:
        rel = str(entry.get("path") or "")
        expected = str(entry.get("sha256") or "")
        target = bundle_dir / rel
        if not rel or ".." in Path(rel).parts:
            result["failures"].append(f"{rel or '<empty>'}: unsafe manifest path")
            continue
        if not target.is_file():
            result["failures"].append(f"{rel}: missing")
            continue
        result["checked"] += 1
        actual = sha256_file(target)
        if actual != expected:
            result["failures"].append(f"{rel}: sha256 mismatch (tamper detected)")
        expected_size = entry.get("size_bytes")
        if isinstance(expected_size, int) and target.stat().st_size != expected_size:
            result["failures"].append(f"{rel}: size mismatch")
    result["ok"] = not result["failures"]
    return result


def restore_bundle(
    bundle_dir: Path,
    target_dir: Path,
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Restores bundle files into ``target_dir`` (verifies first, never overwrites).

    With ``dry_run=True`` performs verification + planning only: nothing is
    written and the target directory is not created.
    """
    bundle_dir = Path(bundle_dir)
    target_dir = Path(target_dir)
    verification = verify_bundle(bundle_dir)
    report: Dict[str, Any] = {
        "ok": False,
        "dry_run": bool(dry_run),
        "verified": bool(verification["ok"]),
        "actions": [],
        "failures": list(verification["failures"]),
    }
    if not verification["ok"]:
        return report

    manifest = load_manifest(bundle_dir)
    for entry in manifest["files"]:
        rel = str(entry["path"])
        destination = target_dir / rel
        action = f"copy {rel} -> {rel}"
        if destination.exists():
            report["failures"].append(f"{rel}: destination exists (refusing overwrite)")
            continue
        report["actions"].append(action)
        if not dry_run:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(bundle_dir / rel, destination)
            if entry.get("kind") == "founder_private_key":
                _chmod_private(destination)
    report["ok"] = not report["failures"]
    return report


# -- CLI -----------------------------------------------------------------------


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AZARK OS backup / verify / restore")
    sub = parser.add_subparsers(dest="command", required=True)

    backup_parser = sub.add_parser("backup", help="create a backup bundle")
    backup_parser.add_argument("--out", required=True, help="output bundle directory")
    backup_parser.add_argument(
        "--include-keys", action="store_true",
        help="also copy FounderGate private key material (0600)",
    )
    backup_parser.add_argument(
        "--state-root", action="append", default=[],
        help="extra state root to scan for SQLite DBs (repeatable)",
    )

    verify_parser = sub.add_parser("verify", help="verify bundle checksums")
    verify_parser.add_argument("bundle_dir")

    restore_parser = sub.add_parser("restore", help="restore bundle files")
    restore_parser.add_argument("--from", dest="bundle_dir", required=True)
    restore_parser.add_argument("--target-dir", required=True)
    restore_parser.add_argument("--dry-run", action="store_true")

    args = parser.parse_args(argv)

    try:
        if args.command == "backup":
            roots = None
            if args.state_root:
                roots = [("state_dir", Path(p).expanduser()) for p in args.state_root]
            manifest = create_backup(
                Path(args.out), include_keys=bool(args.include_keys), state_roots=roots
            )
            sections = manifest["sections"]
            print(
                f"[backup] bundle={args.out} files={len(manifest['files'])} "
                f"postgres={sections['postgres']['status']} "
                f"qdrant={sections['qdrant']['status']} "
                f"sqlite={sections['sqlite']['count']} pins={sections['pins']['status']}"
            )
            return 0
        if args.command == "verify":
            result = verify_bundle(Path(args.bundle_dir))
            print(
                f"[verify] ok={result['ok']} checked={result['checked']} "
                f"failures={len(result['failures'])}"
            )
            for failure in result["failures"]:
                print(f"  FAIL {failure}")
            return 0 if result["ok"] else 1
        if args.command == "restore":
            report = restore_bundle(
                Path(args.bundle_dir), Path(args.target_dir), dry_run=bool(args.dry_run)
            )
            print(
                f"[restore] ok={report['ok']} dry_run={report['dry_run']} "
                f"actions={len(report['actions'])} failures={len(report['failures'])}"
            )
            for failure in report["failures"]:
                print(f"  FAIL {failure}")
            return 0 if report["ok"] else 1
    except FileExistsError as exc:
        print(f"[backup] error: {_redact(str(exc))}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"[azark-backup] error: {_redact(str(exc))[:300]}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
