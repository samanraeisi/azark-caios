"""Cross-platform offline tests for Phase 4A GA gates (backup + bootstrap).

Covers, fully offline (no Docker/Postgres/Qdrant/network):
1. Backup manifest generation with SHA-256 checksums, fail-closed tamper
   detection, and dry-run + real restore of SQLite + pin store.
2. Postgres DSN resolution/redaction hygiene (passwords never surface).
3. Clean-bootstrap config generation from ``.env.example`` only — no real
   ``.env`` reads, no personal home paths — plus fresh FounderGate keypair
   and owner-auth record generation inside an isolated state dir.
4. ``run_24x7_worker.py`` bounded Postgres connect retry: success on
   attempt #2 and fail-closed after exhausting retries.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_DIR = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _load_module(module_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_backup_tool():
    return _load_module("azark_backup_restore_p4_test", SCRIPTS_DIR / "azark_backup_restore.py")


def _load_bootstrap_tool():
    return _load_module(
        "verify_phase4_clean_bootstrap_p4_test",
        SCRIPTS_DIR / "verify_phase4_clean_bootstrap.py",
    )


def _load_worker_script():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    return _load_module(
        "run_24x7_worker_p4_test", BACKEND_DIR / "scripts" / "run_24x7_worker.py"
    )


# -- backup fixtures -----------------------------------------------------------


def _seed_state_root(root: Path) -> Dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "distillation" / "traces.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE traces (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute("INSERT INTO traces (note) VALUES ('row-one'), ('row-two')")
        conn.commit()
    pins_path = root / "mcp_tool_pins.json"
    pins_path.write_text(json.dumps({"pins": {"srv": {"tool": "abc123"}}}), encoding="utf-8")
    public_path = root / "founder_public_key.pem"
    public_path.write_text("PUBLIC-KEY-FIXTURE\n", encoding="utf-8")
    private_path = root / "founder_private_key.pem"
    private_path.write_text("PRIVATE-KEY-FIXTURE\n", encoding="utf-8")
    return {"db": db_path, "pins": pins_path, "public": public_path, "private": private_path}


def _fake_pg_dumper(_dsn: str, out_path: Path) -> Tuple[bool, str]:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b"-- fake logical dump\nCREATE TABLE t (id int);\n")
    return True, ""


def _fake_qdrant_get(url: str) -> Any:
    if url.endswith("/collections"):
        return {"result": {"collections": [{"name": "azark_memory"}]}}
    return {"result": {"points_count": 3, "status": "green"}}


def _make_bundle(tmp_path: Path, *, include_keys: bool = False):
    backup = _load_backup_tool()
    seeded = _seed_state_root(tmp_path / "state")
    bundle_dir = tmp_path / "bundle"
    manifest = backup.create_backup(
        bundle_dir,
        include_keys=include_keys,
        state_roots=[("test_root", tmp_path / "state")],
        env={"AZARK_POSTGRES_DSN": "postgresql://u:pw@127.0.0.1:15432/db"},
        postgres_dumper=_fake_pg_dumper,
        qdrant_http_get=_fake_qdrant_get,
    )
    return backup, seeded, bundle_dir, manifest


# -- 1. Backup manifest / verify / restore -------------------------------------


def test_backup_manifest_checksums_and_sections(tmp_path: Path) -> None:
    backup, _seeded, bundle_dir, manifest = _make_bundle(tmp_path)

    assert manifest["format"] == "azark-backup-bundle"
    kinds = {entry["kind"] for entry in manifest["files"]}
    assert {"sqlite", "mcp_tool_pins", "founder_public_key", "postgres_dump", "qdrant_inventory"} <= kinds
    # Private key is never copied without --include-keys.
    assert "founder_private_key" not in kinds
    assert manifest["sections"]["founder"]["private"] == "present_not_copied"
    assert manifest["sections"]["postgres"]["status"] == "captured"
    assert manifest["sections"]["qdrant"]["status"] == "captured"
    assert manifest["sections"]["qdrant"]["collections"] == 1

    for entry in manifest["files"]:
        path = bundle_dir / entry["path"]
        assert path.is_file()
        assert entry["sha256"] == backup.sha256_file(path)
        assert entry["size_bytes"] == path.stat().st_size
        # Manifest labels are bundle-relative, never absolute home paths.
        assert str(Path.home()) not in entry["label"]

    result = backup.verify_bundle(bundle_dir)
    assert result["ok"] is True
    assert result["checked"] == len(manifest["files"])


def test_backup_include_keys_copies_private_key(tmp_path: Path) -> None:
    _backup, _seeded, bundle_dir, manifest = _make_bundle(tmp_path, include_keys=True)
    kinds = {entry["kind"] for entry in manifest["files"]}
    assert "founder_private_key" in kinds
    assert manifest["sections"]["founder"]["private"] == "captured"
    private_copy = bundle_dir / "founder" / "founder_private_key.pem"
    assert private_copy.is_file()
    if os.name != "nt":
        assert (private_copy.stat().st_mode & 0o777) == 0o600


def test_verify_tamper_detection_fails_closed(tmp_path: Path) -> None:
    backup, _seeded, bundle_dir, manifest = _make_bundle(tmp_path)
    sqlite_entry = next(e for e in manifest["files"] if e["kind"] == "sqlite")

    tampered = tmp_path / "tampered"
    shutil.copytree(bundle_dir, tampered)
    victim = tampered / sqlite_entry["path"]
    data = bytearray(victim.read_bytes())
    data[len(data) // 2] ^= 0xFF
    victim.write_bytes(bytes(data))

    result = backup.verify_bundle(tampered)
    assert result["ok"] is False
    assert any("sha256 mismatch" in f for f in result["failures"]) or any(
        "size mismatch" in f for f in result["failures"]
    )

    # Restore of a tampered bundle must write nothing.
    target = tmp_path / "restore_tampered"
    report = backup.restore_bundle(tampered, target)
    assert report["ok"] is False
    assert not target.exists()


def test_restore_dry_run_and_real_restore_integrity(tmp_path: Path) -> None:
    backup, _seeded, bundle_dir, manifest = _make_bundle(tmp_path)
    target = tmp_path / "restore_target"

    dry = backup.restore_bundle(bundle_dir, target, dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert len(dry["actions"]) == len(manifest["files"])
    assert not target.exists()  # dry-run writes nothing

    real = backup.restore_bundle(bundle_dir, target)
    assert real["ok"] is True
    assert real["failures"] == []

    sqlite_entry = next(e for e in manifest["files"] if e["kind"] == "sqlite")
    restored_db = target / sqlite_entry["path"]
    with sqlite3.connect(f"file:{restored_db.resolve()}?mode=ro", uri=True) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM traces").fetchone()[0] == 2

    pins_entry = next(e for e in manifest["files"] if e["kind"] == "mcp_tool_pins")
    pins_data = json.loads((target / pins_entry["path"]).read_text(encoding="utf-8"))
    assert pins_data["pins"]["srv"]["tool"] == "abc123"

    # Second restore refuses to overwrite existing files.
    again = backup.restore_bundle(bundle_dir, target)
    assert again["ok"] is False
    assert any("refusing overwrite" in f for f in again["failures"])


def test_backup_refuses_nonempty_output(tmp_path: Path) -> None:
    backup = _load_backup_tool()
    out_dir = tmp_path / "occupied"
    out_dir.mkdir()
    (out_dir / "existing.txt").write_text("keep me", encoding="utf-8")
    with pytest.raises(FileExistsError):
        backup.create_backup(out_dir, state_roots=[], env={})
    assert (out_dir / "existing.txt").read_text(encoding="utf-8") == "keep me"


def test_pg_dsn_resolution_and_redaction_never_leaks_password(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    backup = _load_backup_tool()
    assert (
        backup.resolve_postgres_dsn_from_env(
            {"AZARK_POSTGRES_DSN": "postgresql://u:p@h:1/db", "DATABASE_URL": "x://y"}
        )
        == "postgresql://u:p@h:1/db"
    )
    parts_dsn = backup.resolve_postgres_dsn_from_env(
        {
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": "15432",
            "POSTGRES_USER": "azark",
            "POSTGRES_PASSWORD": "pw-test",
            "POSTGRES_DB": "azarkdb",
        }
    )
    assert parts_dsn == "postgresql://azark:pw-test@127.0.0.1:15432/azarkdb"
    assert backup.resolve_postgres_dsn_from_env({}) == ""

    redacted = backup._redact("connect postgresql://azark:pw-test@127.0.0.1:15432/azarkdb failed")
    assert "pw-test" not in redacted
    assert "***" in redacted

    # With no docker/pg_dump available the dump detail stays password-free.
    monkeypatch.setattr(backup.shutil, "which", lambda _name: None)
    ok, detail = backup.dump_postgres(parts_dsn, tmp_path / "dump.sql")
    assert ok is False
    assert "pw-test" not in detail
    assert not (tmp_path / "dump.sql").exists()


# -- 2. Clean bootstrap config / keypair / owner auth --------------------------


def test_clean_bootstrap_config_from_example_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bootstrap = _load_module(
        "verify_phase4_clean_bootstrap_cfg_test",
        SCRIPTS_DIR / "verify_phase4_clean_bootstrap.py",
    )
    state_dir = tmp_path / "clean-state"
    sentinel = "real-secret-sentinel-from-process-env"
    monkeypatch.setenv("AZARK_API_KEY", sentinel + "-viewer-padding-0123456789")
    monkeypatch.setenv("AZARK_ADMIN_KEY", sentinel + "-admin-padding-0123456789")

    backend_env = BACKEND_DIR / ".env"
    backend_env_before = backend_env.read_bytes() if backend_env.is_file() else None

    config = bootstrap.build_clean_bootstrap_config(REPO_ROOT / ".env.example", state_dir)

    # Generated, distinct, long secrets — never the process-env sentinel.
    for key in ("AZARK_VIEWER_KEY", "AZARK_API_KEY", "AZARK_ADMIN_KEY", "EDGE_AUTH_TOKEN"):
        assert len(config[key]) >= 32
        assert sentinel not in config[key]
    secret_values = [config[k] for k in ("AZARK_VIEWER_KEY", "AZARK_API_KEY", "AZARK_ADMIN_KEY", "EDGE_AUTH_TOKEN")]
    assert len(set(secret_values)) == 4

    # All state paths redirected into the isolated state dir.
    assert config["AZARK_STATE_DIR"] == str(state_dir)
    assert config["AZARK_SECURITY_STATE_DB"].startswith(str(state_dir))
    assert config["AZARK_MISSION_QUEUE_PATH"].startswith(str(state_dir))
    assert config["AZARK_MCP_TOOL_PINS_PATH"].startswith(str(state_dir))
    assert config["AZARK_OWNER_AUTH_FILE"].startswith(str(state_dir))
    assert config["USE_DOCKER_DBS"] == "false"
    assert "POSTGRES_URL" not in config
    assert "DUMMY_TEST" not in json.dumps(config)

    # The real backend .env is never read or modified by config generation.
    backend_env_after = backend_env.read_bytes() if backend_env.is_file() else None
    assert backend_env_after == backend_env_before


def test_clean_bootstrap_config_drops_home_path_values(tmp_path: Path) -> None:
    bootstrap = _load_module(
        "verify_phase4_clean_bootstrap_drop_test",
        SCRIPTS_DIR / "verify_phase4_clean_bootstrap.py",
    )
    example = tmp_path / "example.env"
    example.write_text(
        "SAFE_KEY=kept\n"
        f"LEAKY_KEY={Path.home()}/secret-value\n"
        "TEMPLATE_KEY=/absolute/path/to/thing\n",
        encoding="utf-8",
    )
    config = bootstrap.build_clean_bootstrap_config(example, tmp_path / "state")
    assert config["SAFE_KEY"] == "kept"
    assert "LEAKY_KEY" not in config
    assert "TEMPLATE_KEY" not in config


def test_clean_founder_keypair_and_owner_auth(tmp_path: Path) -> None:
    bootstrap = _load_module(
        "verify_phase4_clean_bootstrap_keys_test",
        SCRIPTS_DIR / "verify_phase4_clean_bootstrap.py",
    )
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    state_dir = tmp_path / "state"
    info = bootstrap.generate_founder_keypair(state_dir)
    public_pem = Path(info["public_key_file"]).read_bytes()
    loaded = serialization.load_pem_public_key(public_pem)
    assert isinstance(loaded, Ed25519PublicKey)
    if os.name != "nt":
        private_path = Path(info["private_key_file"])
        assert (private_path.stat().st_mode & 0o777) == 0o600

    passphrase = "correct-horse-battery-staple-42!"
    owner_path = bootstrap.write_clean_owner_auth(state_dir, passphrase=passphrase)
    record = json.loads(owner_path.read_text(encoding="utf-8"))
    assert record["version"] == 1
    assert record["principalId"] == "clean-bootstrap-owner"
    assert passphrase not in json.dumps(record)
    scheme, n, r, p, salt_hex, derived_hex = record["passphraseHash"].split("$")
    assert (scheme, n, r, p) == ("scrypt", "16384", "8", "1")
    recomputed = hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=bytes.fromhex(salt_hex),
        n=16384, r=8, p=1, dklen=64,
    )
    assert recomputed.hex() == derived_hex
    assert len(record["signingSecret"]) >= 32


def test_clean_env_file_written_without_placeholders(tmp_path: Path) -> None:
    bootstrap = _load_module(
        "verify_phase4_clean_bootstrap_envfile_test",
        SCRIPTS_DIR / "verify_phase4_clean_bootstrap.py",
    )
    state_dir = tmp_path / "state"
    config = bootstrap.build_clean_bootstrap_config(REPO_ROOT / ".env.example", state_dir)
    env_path = bootstrap.write_clean_env_file(config, state_dir / ".env")
    text = env_path.read_text(encoding="utf-8")
    assert "AZARK_STATE_DIR=" in text
    assert "DUMMY_TEST" not in text
    assert "real-secret" not in text


# -- 3. Worker bounded connect retry -------------------------------------------


class _StubStore:
    """Connect stub: fails ``failures`` times (or raises), then succeeds."""

    def __init__(self, failures: int, *, raise_first: bool = False) -> None:
        self.failures = failures
        self.raise_first = raise_first
        self.calls = 0

    async def connect(self) -> bool:
        self.calls += 1
        if self.raise_first and self.calls == 1:
            raise RuntimeError("connection refused (stub)")
        return self.calls > self.failures


@pytest.mark.asyncio
async def test_worker_connect_retry_succeeds_on_second_attempt() -> None:
    script = _load_worker_script()
    store = _StubStore(failures=1)
    sleeps: List[float] = []

    async def _record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    connected = await script._connect_store_with_retry(
        store, attempts=3, delay_s=0.01, sleep=_record_sleep
    )
    assert connected is True
    assert store.calls == 2
    assert sleeps == [0.01]


@pytest.mark.asyncio
async def test_worker_connect_retry_treats_exception_as_failed_attempt() -> None:
    script = _load_worker_script()
    store = _StubStore(failures=0, raise_first=True)

    async def _noop_sleep(_seconds: float) -> None:
        return None

    connected = await script._connect_store_with_retry(
        store, attempts=2, delay_s=0.01, sleep=_noop_sleep
    )
    assert connected is True
    assert store.calls == 2


@pytest.mark.asyncio
async def test_worker_connect_retry_fails_closed_after_exhausting() -> None:
    script = _load_worker_script()
    store = _StubStore(failures=99)
    sleeps: List[float] = []

    async def _record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    connected = await script._connect_store_with_retry(
        store, attempts=3, delay_s=0.01, sleep=_record_sleep
    )
    assert connected is False
    assert store.calls == 3
    assert len(sleeps) == 2
    assert sleeps[1] > sleeps[0]  # exponential backoff


def test_worker_connect_retry_config_env(monkeypatch: pytest.MonkeyPatch) -> None:
    script = _load_worker_script()
    monkeypatch.setenv("AZARK_WORKER_DB_CONNECT_RETRIES", "2")
    monkeypatch.setenv("AZARK_WORKER_DB_CONNECT_DELAY_S", "0.25")
    assert script._db_connect_retry_config() == (2, 0.25)

    monkeypatch.setenv("AZARK_WORKER_DB_CONNECT_RETRIES", "not-a-number")
    monkeypatch.setenv("AZARK_WORKER_DB_CONNECT_DELAY_S", "bogus")
    assert script._db_connect_retry_config() == (5, 1.5)

    monkeypatch.setenv("AZARK_WORKER_DB_CONNECT_RETRIES", "999")
    assert script._db_connect_retry_config()[0] == 20
