#!/usr/bin/env python3
"""Opt-in Phase 1 real-runtime acceptance verification for AZARK CAIOS.

Proves five real end-to-end runtime paths on the live host (no mock shortcuts
in the persistence/claim/container/lease mechanics):

  1. NexusGateway -> live Ollama inference (real model response + latency)
  2. Neo4j bi-temporal facts + Qdrant vectors (re-instantiation, cleanup)
  3. MissionWorker Postgres durability across a worker restart
     (enqueue -> pool/worker kill -> new worker claims exactly once)
  4. Hardened Docker sandbox container (real docker create/start/rm,
     read-only rootfs + mount, `--network none`, dropped caps)
  5. UnifiedGPUGovernor lease/priority contention during telemetry

Safety invariants:
  * Stack lifecycle is on-demand only (`azark up` / `azark down`); nothing
    is enabled for boot autostart and no restart policy is altered.
  * All test rows/nodes/collections/containers carry a unique Phase 1
    prefix and are deleted in ``finally`` blocks.
  * Secrets (API keys, DB passwords, `.env` values) are loaded into memory
    only and never printed; every report field passes recursive redaction.

Usage:
  verify_phase1_runtime_acceptance.py [--shutdown] [--skip-start]
      [--startup-timeout-s N] [--json] [--output PATH]
Exit code: 0 when no stage FAILs (SKIPPED allowed), 1 otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"
CLI_PATH = BACKEND_DIR / "azark_cli.py"
VENV_PYTHON = BACKEND_DIR / ".venv" / "bin" / "python"
BACKEND_ENV_FILE = BACKEND_DIR / ".env"

PASS = "PASS"
FAIL = "FAIL"
SKIPPED = "SKIPPED"

STAGE_STARTUP = "stack_startup"
STAGE_INFERENCE = "nexus_ollama_inference"
STAGE_PERSISTENCE = "neo4j_qdrant_persistence"
STAGE_WORKER = "mission_worker_postgres_restart"
STAGE_DOCKER = "hardened_docker_sandbox"
STAGE_GPU = "gpu_governor_lease"
STAGE_SHUTDOWN = "clean_shutdown"

_SENSITIVE_KEY_RE = re.compile(
    r"(key|token|secret|passphrase|password|cookie|authorization|credential)",
    re.IGNORECASE,
)
_SECRET_VALUE_RES = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"ghp_[A-Za-z0-9]{8,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{8,}"),
    re.compile(r"postgresql://[^\s'\"]+"),
    re.compile(r"bolt://[^\s'\"]+"),
)
_DECIMAL_RE = re.compile(r"-?\d+(?:\.\d+)?")


def redact_text(text: Any) -> str:
    out = str(text)
    for secret_path in (str(REPO_ROOT), str(Path.home())):
        if secret_path and secret_path != "/":
            out = out.replace(secret_path, "<repo>")
    for pattern in _SECRET_VALUE_RES:
        out = pattern.sub("<redacted>", out)
    return out[:500]


def redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for key, value in obj.items():
            key_text = str(key)
            if _SENSITIVE_KEY_RE.search(key_text) and isinstance(value, str) and value:
                out[key_text] = "<redacted>"
            else:
                out[key_text] = redact(value)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(value) for value in obj]
    if isinstance(obj, str):
        return redact_text(obj)
    return obj


def http_request(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: float = 5.0,
) -> Dict[str, Any]:
    body_bytes: Optional[bytes] = None
    req_headers = {"Accept": "application/json", **(headers or {})}
    if json_body is not None:
        req_headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(json_body).encode("utf-8")
    req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {
                "status": int(getattr(resp, "status", 200)),
                "headers": {str(k).lower(): str(v) for k, v in resp.headers.items()},
                "body": resp.read(),
            }
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        return {"status": int(exc.code), "headers": {}, "body": raw}
    except Exception as exc:
        return {"status": 0, "headers": {}, "body": b"", "error": f"{type(exc).__name__}: {exc}"}


def parse_json_body(resp: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        parsed = json.loads((resp.get("body") or b"").decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, UnicodeDecodeError):
        return None


def run_process(
    argv: List[str],
    *,
    timeout: float = 180.0,
    cwd: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env,
        shell=False, check=False,
    )


def port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return False


def load_env_values(path: Path = BACKEND_ENV_FILE) -> Dict[str, str]:
    values: Dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return values
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        values[key.strip()] = val.strip().strip('"').strip("'")
    return values


def backend_api_key(env_values: Dict[str, str]) -> str:
    for name in ("AZARK_VIEWER_KEY", "AZARK_API_KEY", "AZARK_ADMIN_KEY"):
        value = (env_values.get(name) or "").strip()
        if value:
            return value
    return ""


@dataclass
class StageResult:
    name: str
    status: str
    elapsed_ms: int
    evidence: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return redact(
            {
                "name": self.name,
                "status": self.status,
                "elapsed_ms": self.elapsed_ms,
                "evidence": self.evidence,
                "error": self.error,
            }
        )


@dataclass
class Phase1Context:
    tmp_root: Path
    backend_base: str = "http://127.0.0.1:8000"
    skip_start: bool = False
    shutdown: bool = False
    startup_timeout_s: float = 240.0
    poll_interval_s: float = 0.5
    _env_values: Optional[Dict[str, str]] = None
    _saved_environ: Dict[str, Optional[str]] = field(default_factory=dict)

    def env_values(self) -> Dict[str, str]:
        if self._env_values is None:
            self._env_values = load_env_values()
        return self._env_values

    def apply_env(self, updates: Dict[str, str]) -> None:
        """Set os.environ keys (saving originals) for in-process stages."""
        for key, value in updates.items():
            if key not in self._saved_environ:
                self._saved_environ[key] = os.environ.get(key)
            os.environ[key] = value

    def restore_env(self) -> None:
        for key, old_value in self._saved_environ.items():
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value
        self._saved_environ.clear()

    def ensure_backend_path(self) -> None:
        backend = str(BACKEND_DIR)
        if backend not in sys.path:
            sys.path.insert(0, backend)


def _timed(name: str):
    def decorator(fn):
        def wrapper(ctx: Phase1Context) -> StageResult:
            start = time.monotonic()
            try:
                result = fn(ctx)
            except Exception as exc:  # fail-closed
                result = StageResult(
                    name=name, status=FAIL, elapsed_ms=0,
                    error=redact_text(f"{type(exc).__name__}: {exc}"),
                )
            result.elapsed_ms = int((time.monotonic() - start) * 1000)
            result.evidence = redact(result.evidence)
            if result.error:
                result.error = redact_text(result.error)
            return result

        wrapper.__name__ = fn.__name__
        return wrapper

    return decorator


def _load_class(module_name: str, class_name: str) -> Any:
    """sys.modules-aware lazy loader (real import in production, fake in tests)."""
    module = sys.modules.get(module_name)
    if module is None:
        module = importlib.import_module(module_name)
    return getattr(module, class_name)


def _load_gateway_class() -> Any:
    return _load_class("nexus.application.gateway", "NexusGateway")


def _load_bitemporal_components() -> Tuple[Any, Any, Any]:
    module_name = "core.memory.bitemporal_graph"
    return (
        _load_class(module_name, "BiTemporalFact"),
        _load_class(module_name, "create_bitemporal_store"),
        _load_class(module_name, "BiTemporalGraphStore"),
    )


def _load_qdrant_class() -> Any:
    return _load_class("core.memory.semantic", "QdrantSemanticMemory")


def _load_docker_controller_class() -> Any:
    return _load_class("core.operator.nightly_sandbox", "AutonomousNightlyController")


def _get_governor() -> Any:
    from core.llm.gpu_arbiter import get_gpu_governor

    return get_gpu_governor()


def _hardware_snapshot() -> Dict[str, Any]:
    from core.resource_manager.governor import ResourceGovernor

    snap = ResourceGovernor().get_hardware_snapshot()
    if hasattr(snap, "model_dump"):
        return dict(snap.model_dump(mode="json"))
    return dict(vars(snap))


def _env_int(ctx: Phase1Context, name: str, default: int) -> int:
    raw = (ctx.env_values().get(name) or os.environ.get(name) or "").strip()
    try:
        return int(raw)
    except ValueError:
        return default


# ---------------------------------------------------------------------------
# Stage 0: stack startup (on-demand) + DB/Ollama reachability
# ---------------------------------------------------------------------------


@_timed(STAGE_STARTUP)
def stage_stack_startup(ctx: Phase1Context) -> StageResult:
    evidence: Dict[str, Any] = {"start_requested": not ctx.skip_start}
    if not ctx.skip_start:
        res = run_process([str(VENV_PYTHON), str(CLI_PATH), "up", "--no-wait"], timeout=300.0)
        evidence["up_returncode"] = int(getattr(res, "returncode", 1))

    key = backend_api_key(ctx.env_values())
    auth_headers = {"X-AZARK-API-KEY": key} if key else {}
    deadline = time.monotonic() + max(1.0, float(ctx.startup_timeout_s))
    backend_ok = False
    backend_status = 0
    ollama_status = 0
    while True:
        overview = http_request(
            "GET", f"{ctx.backend_base}/api/v1/overview", headers=auth_headers, timeout=5.0
        )
        backend_status = int(overview.get("status", 0))
        backend_ok = backend_status == 200
        tags = http_request("GET", "http://127.0.0.1:11434/api/tags", timeout=3.0)
        ollama_status = int(tags.get("status", 0))
        if backend_ok and time.monotonic() >= deadline:
            break
        if backend_ok and ollama_status == 200:
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(ctx.poll_interval_s)

    db_ports = {
        "postgres_15432": port_open("127.0.0.1", 15432),
        "qdrant_16333": port_open("127.0.0.1", 16333),
        "neo4j_17687": port_open("127.0.0.1", 17687),
    }
    evidence.update(
        {
            "backend_overview_status": backend_status,
            "ollama_tags_status": ollama_status,
            **db_ports,
        }
    )
    ok = backend_ok and ollama_status == 200 and all(db_ports.values())
    return StageResult(
        STAGE_STARTUP, PASS if ok else FAIL, 0, evidence,
        None if ok else "stack/Ollama/DB ports not ready within deadline",
    )


# ---------------------------------------------------------------------------
# Stage 1: NexusGateway -> live Ollama inference
# ---------------------------------------------------------------------------


@_timed(STAGE_INFERENCE)
def stage_nexus_ollama_inference(ctx: Phase1Context) -> StageResult:
    ctx.ensure_backend_path()
    env_values = ctx.env_values()
    # Gateway composition reads process env (DB passwords, security DB path).
    ctx.apply_env(
        {
            "AZARK_SECURITY_STATE_DB": str(ctx.tmp_root / "gateway-security.sqlite3"),
        }
    )
    gateway_keys = [
        "USE_DOCKER_DBS", "NEO4J_PASSWORD", "NEO4J_USER",
        "POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB",
    ]
    ctx.apply_env({k: env_values[k] for k in gateway_keys if env_values.get(k)})
    # Host-published endpoints (never container-internal hostnames).
    ctx.apply_env(
        {
            "NEO4J_URI": "bolt://127.0.0.1:17687",
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": "15432",
            "QDRANT_HOST": "127.0.0.1",
            "QDRANT_PORT": "16333",
        }
    )
    try:
        gateway_cls = _load_gateway_class()
        gateway = gateway_cls()
    finally:
        # Keep env applied only during construction; restore immediately.
        saved = dict(ctx._saved_environ)
        ctx.restore_env()
        ctx._saved_environ = saved

    provider = getattr(gateway, "fast_provider", None)
    model = str(getattr(provider, "model", "") or "")
    host = str(getattr(provider, "host", "") or "")
    loopback = "127.0.0.1" in host or "localhost" in host

    tags = http_request("GET", "http://127.0.0.1:11434/api/tags", timeout=5.0)
    tags_body = parse_json_body(tags) or {}
    installed = [
        str(m.get("name")) for m in (tags_body.get("models") or []) if isinstance(m, dict)
    ]
    model_installed = model in installed

    mode = (env_values.get("AZARK_INFERENCE_MODE") or "local_only").strip().lower()
    if mode not in {"local_only", "explicit_cloud_allowed"}:
        mode = "local_only"
    external = (env_values.get("AZARK_EXTERNAL_INFERENCE_ENABLED") or "false").strip().lower() in {
        "1", "true", "yes", "on",
    }
    evidence: Dict[str, Any] = {
        "provider_type": type(provider).__name__ if provider else None,
        "model": model,
        "provider_host_loopback": bool(loopback),
        "model_installed_in_ollama": bool(model_installed),
        "inference_mode": mode,
        "external_inference_enabled": external,
    }
    if provider is None or not loopback or not model_installed:
        return StageResult(
            STAGE_INFERENCE, FAIL, 0, evidence,
            "gateway fast provider is not a loopback Ollama provider with an installed model",
        )

    from core.llm.providers.contracts import InferenceRequest

    async def _run() -> Tuple[Any, Dict[str, Any], int]:
        started = time.monotonic()
        resp = await provider.generate_unified(
            InferenceRequest(
                prompt="Reply with exactly the token PHASE1_OK and nothing else.",
                model=model,
                timeout=240,
            )
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        submit_info: Dict[str, Any] = {}
        try:
            submit_res = await asyncio.wait_for(
                gateway.submit("Reply with exactly the token PHASE1_OK and nothing else."),
                timeout=150.0,
            )
            submit_info = {
                "submit_status": str(submit_res.get("status")) if isinstance(submit_res, dict) else None,
                "submit_route": str(submit_res.get("route")) if isinstance(submit_res, dict) else None,
                "submit_provider": str(submit_res.get("provider")) if isinstance(submit_res, dict) else None,
            }
        except Exception as exc:
            submit_info = {"submit_status": "error", "submit_error_type": type(exc).__name__}
        return resp, submit_info, latency_ms

    resp, submit_info, latency_ms = asyncio.run(_run())
    text = str(getattr(resp, "text", "") or "")
    evidence.update(
        {
            "response_status": str(getattr(resp, "status", "")),
            "response_contains_token": "PHASE1_OK" in text.upper(),
            "response_length": len(text),
            "latency_ms": latency_ms,
            "elapsed_eval_count": (getattr(resp, "metadata", {}) or {}).get("eval_count"),
            **submit_info,
        }
    )
    ok = (
        str(getattr(resp, "status", "")) == "success"
        and "PHASE1_OK" in text.upper()
        and loopback
    )
    return StageResult(
        STAGE_INFERENCE, PASS if ok else FAIL, 0, evidence,
        None if ok else "live Ollama response through NexusGateway provider failed",
    )


# ---------------------------------------------------------------------------
# Stage 2: Neo4j bi-temporal + Qdrant persistence (isolated prefixes)
# ---------------------------------------------------------------------------


@_timed(STAGE_PERSISTENCE)
def stage_neo4j_qdrant_persistence(ctx: Phase1Context) -> StageResult:
    ctx.ensure_backend_path()
    env_values = ctx.env_values()
    evidence: Dict[str, Any] = {}

    # --- Neo4j via BiTemporalGraphStore (write, close, reopen, query) ---
    BiTemporalFact, create_bitemporal_store, _store_cls = _load_bitemporal_components()
    neo_env = {
        "NEO4J_URI": "bolt://127.0.0.1:17687",
        "NEO4J_USER": env_values.get("NEO4J_USER") or "neo4j",
        "NEO4J_PASSWORD": env_values.get("NEO4J_PASSWORD") or "",
    }
    suffix = uuid.uuid4().hex[:12]
    scope = f"phase1-smoke-{suffix}"
    now = datetime.now(timezone.utc)
    fact = BiTemporalFact(
        subject=f"phase1-subject-{suffix}",
        predicate="phase1_probe",
        object_value="present",
        valid_from=now - timedelta(minutes=1),
        source_origin="phase1-acceptance",
        trust_tier="OWNER_VERIFIED",
        owner_id="phase1-smoke",
        project_scope=scope,
    )
    store2 = None
    neo_found = False
    try:
        store1 = create_bitemporal_store(mode="neo4j", env=neo_env)
        evidence["neo4j_backend_mode"] = str(store1.backend_mode)
        store1.insert_fact(fact)
        evidence["neo4j_inserted_fact_id_present"] = bool(getattr(fact, "fact_id", ""))
        store1.close()

        store2 = create_bitemporal_store(mode="neo4j", env=neo_env)
        rows = store2.query_facts(project_scope=scope)
        neo_found = any(str(getattr(row, "fact_id", "")) == str(fact.fact_id) for row in rows)
        evidence["neo4j_query_count"] = len(rows)
    finally:
        if store2 is not None:
            try:
                driver = getattr(getattr(store2, "backend", None), "driver", None)
                if driver is not None:
                    driver.execute_query(
                        "MATCH (n:MemoryFact {project_scope: $scope}) DELETE n",
                        {"scope": scope},
                    )
                    evidence["neo4j_cleanup_executed"] = True
            except Exception:
                evidence["neo4j_cleanup_executed"] = False
            try:
                store2.close()
            except Exception:
                pass
    evidence["neo4j_persisted_across_reopen"] = bool(neo_found)

    # --- Qdrant upsert + search + collection cleanup ---
    QdrantSemanticMemory = _load_qdrant_class()
    collection = f"phase1_smoke_{suffix}"
    agent_id = f"phase1-{suffix[:8]}"
    marker = f"phase1-marker-{suffix}"
    vector = [1.0, 0.25, 0.1, 0.0, 0.0, 0.0, 0.0, 0.0]

    async def _qdrant_roundtrip() -> bool:
        memory = QdrantSemanticMemory(host="127.0.0.1", port=16333)
        try:
            await memory.init_collection(collection, vector_size=8)
            point_id = await memory.upsert_memory(
                collection, agent_id, vector, {"marker": marker, "phase1": True}
            )
            records = await memory.search_similar(
                collection, vector, agent_id=agent_id, limit=5, score_threshold=0.0
            )
            evidence["qdrant_point_upserted"] = bool(point_id)
            evidence["qdrant_search_count"] = len(records)
            return any(
                (getattr(rec, "payload", {}) or {}).get("marker") == marker for rec in records
            )
        finally:
            try:
                await memory.client.delete_collection(collection_name=collection)
                evidence["qdrant_collection_deleted"] = True
            except Exception:
                evidence["qdrant_collection_deleted"] = False
            try:
                await memory.disconnect()
            except Exception:
                pass

    qdrant_found = asyncio.run(_qdrant_roundtrip())
    evidence["qdrant_persisted_and_found"] = bool(qdrant_found)

    ok = bool(neo_found and qdrant_found and evidence.get("neo4j_cleanup_executed"))
    return StageResult(
        STAGE_PERSISTENCE, PASS if ok else FAIL, 0, evidence,
        None if ok else "Neo4j/Qdrant isolated persistence round-trip failed",
    )


# ---------------------------------------------------------------------------
# Stage 3: MissionWorker Postgres durability across a real restart
# ---------------------------------------------------------------------------


def _postgres_dsn(ctx: Phase1Context) -> str:
    values = ctx.env_values()
    user = urllib.parse.quote((values.get("POSTGRES_USER") or "azark_user").strip(), safe="")
    password = urllib.parse.quote(values.get("POSTGRES_PASSWORD") or "", safe="")
    db = (values.get("POSTGRES_DB") or "azark_db").strip()
    return f"postgresql://{user}:{password}@127.0.0.1:15432/{db}"


async def _disconnect_store(store: Any, *, timeout_s: float = 5.0) -> bool:
    """Bounded store disconnect verifying clean pool shutdown (fail-closed)."""
    try:
        await asyncio.wait_for(store.disconnect(), timeout=timeout_s)
        return True
    except Exception:
        return False


async def _ensure_store_schema(store: Any) -> None:
    ensure_schema = getattr(store, "ensure_schema", None)
    if callable(ensure_schema):
        try:
            await ensure_schema()
        except Exception:
            pass


async def _mission_worker_restart_check(
    *,
    store_factory: Callable[[], Any],
    worker_factory: Callable[[Any, Callable[[Any], Any]], Any],
    executor: Callable[[Any], Any],
    spec_factory: Callable[[], Any],
    task_record_factory: Callable[[Any], Any],
    queue_state_factory: Callable[[], Any],
    cleanup_task_id: str,
    snapshot_queue_payload: Optional[Callable[[Any], Awaitable[Any]]] = None,
    restore_queue_payload: Optional[Callable[[Any, Any], Awaitable[None]]] = None,
    delete_task: Optional[Callable[[Any, str], Awaitable[None]]] = None,
) -> Dict[str, Any]:
    """Enqueue -> disconnect (kill) -> new store/worker -> claim exactly once."""
    evidence: Dict[str, Any] = {}
    store_a = store_factory()
    queue_snapshot: Any = None
    try:
        connected = await store_a.connect()
        evidence["postgres_connected"] = bool(connected)
        if not connected:
            return evidence
        await _ensure_store_schema(store_a)
        if snapshot_queue_payload is not None:
            try:
                queue_snapshot = await snapshot_queue_payload(store_a)
            except Exception:
                queue_snapshot = None

        spec = spec_factory()
        task = task_record_factory(spec)
        state_model = queue_state_factory()
        state = await store_a.load_state_async(type(state_model))
        state.tasks.append(task)
        await store_a.save_state_async(state)
        evidence["enqueued_task_id_present"] = bool(getattr(task, "id", ""))

        # Simulate a hard worker kill: disconnect must release/close the pool cleanly.
        close_started = time.monotonic()
        closed_cleanly = await _disconnect_store(store_a, timeout_s=5.0)
        evidence["worker_killed_pool_closed"] = bool(closed_cleanly)
        evidence["worker_pool_close_timed_out"] = not bool(closed_cleanly)
        evidence["worker_pool_close_ms"] = int((time.monotonic() - close_started) * 1000)

        store_b = store_factory()
        try:
            connected_b = await store_b.connect()
            evidence["postgres_reconnected"] = bool(connected_b)
            await _ensure_store_schema(store_b)
            worker_b = worker_factory(store_b, executor)
            first = await worker_b.tick_once()
            evidence["first_tick_dispatched"] = first.get("dispatched_task_id") == task.id
            evidence["first_tick_state"] = str(first.get("dispatched_state"))
            second = await worker_b.tick_once()
            evidence["second_tick_dispatched_none"] = second.get("dispatched_task_id") is None

            state_after = await store_b.load_state_async(type(state_model))
            final = next((t for t in state_after.tasks if t.id == task.id), None)
            evidence["final_state"] = str(getattr(final, "state", ""))
            evidence["final_attempts"] = int(getattr(final, "attempts", 0) or 0)
        finally:
            evidence["worker_b_pool_closed"] = await _disconnect_store(store_b, timeout_s=5.0)
            if delete_task is not None:
                store_c = store_factory()
                try:
                    await store_c.connect()
                    await _ensure_store_schema(store_c)
                    await delete_task(store_c, task.id)
                    evidence["postgres_rows_deleted"] = True
                    if restore_queue_payload is not None and queue_snapshot is not None:
                        await restore_queue_payload(store_c, queue_snapshot)
                except Exception:
                    evidence["postgres_rows_deleted"] = False
                finally:
                    evidence["cleanup_pool_closed"] = await _disconnect_store(store_c, timeout_s=5.0)
    except Exception:
        await _disconnect_store(store_a, timeout_s=5.0)
        raise
    return evidence


@_timed(STAGE_WORKER)
def stage_mission_worker_restart(ctx: Phase1Context) -> StageResult:
    ctx.ensure_backend_path()
    from core.operator.durable_queue import PostgresMissionStore
    from core.operator.mission_runner import MissionReport, MissionSpec
    from core.operator.mission_worker import MissionWorker, WorkerQueueState, WorkerTaskRecord

    dsn = _postgres_dsn(ctx)
    suffix = uuid.uuid4().hex[:8]
    executor_calls: List[str] = []

    def executor(spec: Any) -> Any:
        executor_calls.append(str(getattr(spec, "goal", "")))
        now_iso = datetime.now(timezone.utc).isoformat()
        return MissionReport(
            mission_id=f"phase1-{suffix}",
            branch="azark/mission-phase1",
            target_file=str(getattr(spec, "target_file", "")),
            model_name="phase1-acceptance-executor",
            status="dry_run_passed",
            reason="phase1 acceptance executor (worker seam)",
            dry_run=bool(getattr(spec, "dry_run", True)),
            started_at_utc=now_iso,
            finished_at_utc=now_iso,
            total_elapsed_s=0.01,
        )

    def worker_factory(store: Any, exec_fn: Callable[[Any], Any]) -> Any:
        return MissionWorker(
            durable_store=store,
            mission_executor=exec_fn,
            observer_tick=lambda: None,
            poll_seconds=0.05,
        )

    def spec_factory() -> Any:
        return MissionSpec(
            goal=f"phase1-smoke-{suffix}",
            target_file="phase1_smoke_target.py",
            dry_run=True,
        )

    def task_factory(spec: Any) -> Any:
        return WorkerTaskRecord(
            id=f"phase1-{suffix}", spec=spec, history=[{"state": "QUEUED", "at": datetime.now(timezone.utc).isoformat(), "reason": "Enqueued by Phase 1 acceptance."}]
        )

    async def snapshot_queue_payload(store: Any) -> Any:
        pool = getattr(store, "pool", None)
        if pool is None:
            return None
        async with pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT payload::text FROM azark_mission_queue_state WHERE id = 1"
            )

    async def restore_queue_payload(store: Any, snapshot: Any) -> None:
        pool = getattr(store, "pool", None)
        if pool is None or snapshot is None:
            return
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE azark_mission_queue_state SET payload = $1::jsonb WHERE id = 1",
                snapshot,
            )

    async def delete_task(store: Any, task_id: str) -> None:
        pool = getattr(store, "pool", None)
        if pool is None:
            raise RuntimeError("PostgresMissionStore pool unavailable for cleanup")
        async with pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM azark_mission_checkpoints WHERE task_id = $1", task_id
            )
            await conn.execute("DELETE FROM azark_missions WHERE task_id = $1", task_id)

    evidence = asyncio.run(
        _mission_worker_restart_check(
            store_factory=lambda: PostgresMissionStore(dsn=dsn),
            worker_factory=worker_factory,
            executor=executor,
            spec_factory=spec_factory,
            task_record_factory=task_factory,
            queue_state_factory=WorkerQueueState,
            cleanup_task_id=f"phase1-{suffix}",
            snapshot_queue_payload=snapshot_queue_payload,
            restore_queue_payload=restore_queue_payload,
            delete_task=delete_task,
        )
    )
    evidence["executor_call_count"] = len(executor_calls)
    evidence["store_backend"] = "postgres"
    ok = (
        evidence.get("postgres_connected") is True
        and evidence.get("postgres_reconnected") is True
        and evidence.get("worker_killed_pool_closed") is True
        and evidence.get("worker_pool_close_timed_out") is False
        and evidence.get("worker_b_pool_closed") is True
        and evidence.get("cleanup_pool_closed") is True
        and evidence.get("first_tick_dispatched") is True
        and evidence.get("second_tick_dispatched_none") is True
        and evidence.get("final_state") == "COMPLETED"
        and evidence.get("executor_call_count") == 1
        and evidence.get("postgres_rows_deleted") is True
    )
    return StageResult(
        STAGE_WORKER, PASS if ok else FAIL, 0, evidence,
        None if ok else "mission worker Postgres restart/exact-once check failed",
    )


# ---------------------------------------------------------------------------
# Stage 4: hardened Docker sandbox (real docker create/start/rm)
# ---------------------------------------------------------------------------


@_timed(STAGE_DOCKER)
def stage_hardened_docker_sandbox(ctx: Phase1Context) -> StageResult:
    ctx.ensure_backend_path()
    from core.agents.sandbox.hardening import SandboxPolicyError, WorkspaceMountGuard

    ws = ctx.tmp_root / "docker-ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "probe.txt").write_text("probe\n", encoding="utf-8")
    (ws / ".env").write_text("SECRET=phase1\n", encoding="utf-8")

    guard = WorkspaceMountGuard(ws)
    guard_allowed = False
    guard_blocked = False
    try:
        guard.validate(str(ws / "probe.txt"))
        guard_allowed = True
    except SandboxPolicyError:
        guard_allowed = False
    try:
        guard.validate(str(ws / ".env"))
    except SandboxPolicyError:
        guard_blocked = True

    docker_bin = shutil.which("docker") or ""
    evidence: Dict[str, Any] = {
        "docker_found": bool(docker_bin),
        "guard_allowed_workspace_file": bool(guard_allowed),
        "guard_blocked_env": bool(guard_blocked),
        "image": "postgres:16-alpine",
    }
    if not docker_bin:
        return StageResult(STAGE_DOCKER, FAIL, 0, evidence, "docker CLI not found")

    controller_cls = _load_docker_controller_class()
    controller = controller_cls(repo_root=ws, container_image="postgres:16-alpine", docker_bin=docker_bin)
    container_name = f"azark-phase1-smoke-{uuid.uuid4().hex[:12]}"
    probe_code = (
        "echo AZARK_SMOKE_OK; cat /workspace/probe.txt; "
        "touch /workspace/probe.txt 2>/dev/null && echo WRITE_OPEN || echo WRITE_BLOCKED"
    )
    command = ["sh", "-c", probe_code]
    prepared = controller.prepare_hardened_docker_command(
        command, mount_path=ws, container_name=container_name
    )
    mount_ok = any(
        str(part).endswith(":/workspace:ro") for part in prepared
    )
    evidence.update(
        {
            "cap_drop_all": "--cap-drop=ALL" in prepared,
            "no_new_privileges": "--security-opt=no-new-privileges:true" in prepared,
            "read_only_root": "--read-only" in prepared,
            "network_none": "--network=none" in prepared,
            "workspace_mount_ro": bool(mount_ok),
            "non_root_user": "--user" in prepared and "0:0" not in prepared,
        }
    )

    # Mounting the sensitive file itself must be rejected before any container.
    sensitive_prepare_blocked = False
    try:
        controller.prepare_hardened_docker_command(command, mount_path=str(ws / ".env"))
    except SandboxPolicyError:
        sensitive_prepare_blocked = True
    evidence["prepare_blocked_sensitive_mount"] = bool(sensitive_prepare_blocked)

    removed = False
    result = None
    try:
        result = controller.run_in_hardened_sandbox(
            command, mount_path=ws, container_name=container_name, timeout_sec=90
        )
    finally:
        inspect_res = run_process(["docker", "inspect", container_name], timeout=15.0)
        removed = int(getattr(inspect_res, "returncode", 1)) != 0
        if not removed:
            run_process(["docker", "rm", "-f", container_name], timeout=30.0)
            inspect_res2 = run_process(["docker", "inspect", container_name], timeout=15.0)
            removed = int(getattr(inspect_res2, "returncode", 1)) != 0
    stdout = str(getattr(result, "stdout", "") or "") if result is not None else ""
    evidence.update(
        {
            "run_returncode": int(getattr(result, "returncode", 1)) if result is not None else None,
            "marker_seen": "AZARK_SMOKE_OK" in stdout,
            "write_blocked_readonly_mount": "WRITE_BLOCKED" in stdout,
            "container_removed": bool(removed),
        }
    )
    ok = (
        evidence["guard_allowed_workspace_file"]
        and evidence["guard_blocked_env"]
        and evidence["prepare_blocked_sensitive_mount"]
        and evidence["cap_drop_all"]
        and evidence["read_only_root"]
        and evidence["network_none"]
        and evidence["workspace_mount_ro"]
        and evidence["marker_seen"]
        and evidence["write_blocked_readonly_mount"]
        and evidence["container_removed"]
        and evidence["run_returncode"] == 0
    )
    return StageResult(
        STAGE_DOCKER, PASS if ok else FAIL, 0, evidence,
        None if ok else "hardened Docker sandbox execution check failed",
    )


# ---------------------------------------------------------------------------
# Stage 5: UnifiedGPUGovernor lease / contention / telemetry guardrails
# ---------------------------------------------------------------------------


def _snapshot_queue_depth(snapshot: Dict[str, Any]) -> int:
    depths = snapshot.get("queue_depth_by_priority") or {}
    by_priority = 0
    if isinstance(depths, dict):
        try:
            by_priority = int(sum(int(v) for v in depths.values()))
        except (TypeError, ValueError):
            by_priority = 0
    try:
        total = int(snapshot.get("queue_depth", 0) or 0)
    except (TypeError, ValueError):
        total = 0
    return max(by_priority, total)


@_timed(STAGE_GPU)
def stage_gpu_governor(ctx: Phase1Context) -> StageResult:
    ctx.ensure_backend_path()
    from core.llm.gpu_arbiter import Priority

    governor = _get_governor()
    evidence: Dict[str, Any] = {}
    snapshot0 = dict(governor.snapshot())
    evidence["initial_queue_depth"] = _snapshot_queue_depth(snapshot0)

    holder_lease_seen = False
    waiter_outcome: Dict[str, Any] = {"phase": "not_run"}

    def waiter_attempt(outcome: Dict[str, Any], timeout_s: float) -> None:
        try:
            with governor.sync_acquire(
                priority=Priority.P3_BACKGROUND,
                caller_id="phase1-waiter",
                backend_kind="general",
                timeout_s=timeout_s,
            ):
                outcome["phase"] = "acquired"
        except Exception as exc:
            outcome["phase"] = "timeout_or_denied"
            outcome["error_type"] = type(exc).__name__

    with governor.sync_acquire(
        priority=Priority.P2_MISSION,
        caller_id="phase1-holder",
        backend_kind="ollama",
        timeout_s=15.0,
    ):
        active = (governor.snapshot() or {}).get("active_lease") or {}
        holder_lease_seen = isinstance(active, dict) and active.get("caller_id") == "phase1-holder"

        waiter_thread = threading.Thread(
            target=waiter_attempt, args=(waiter_outcome, 3.0), daemon=True
        )
        waiter_thread.start()
        queued_observed = False
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if _snapshot_queue_depth(dict(governor.snapshot())) > 0:
                queued_observed = True
                break
            time.sleep(0.05)
        waiter_thread.join(timeout=10.0)
        evidence["waiter_queued_while_held"] = bool(queued_observed)
        evidence["waiter_blocked_while_held"] = waiter_outcome.get("phase") == "timeout_or_denied"

    # After release, a background waiter must acquire promptly.
    second_outcome: Dict[str, Any] = {"phase": "not_run"}
    second_thread = threading.Thread(
        target=waiter_attempt, args=(second_outcome, 15.0), daemon=True
    )
    second_thread.start()
    second_thread.join(timeout=20.0)
    evidence["holder_lease_seen"] = bool(holder_lease_seen)
    evidence["waiter_acquired_after_release"] = second_outcome.get("phase") == "acquired"

    hardware = _hardware_snapshot()
    ram_mib = hardware.get("ram_available_mib")
    vram_used = hardware.get("vram_used_mib")
    budget = _env_int(ctx, "AZARK_VRAM_BUDGET_MIB", 3800)
    min_ram = _env_int(ctx, "AZARK_MIN_FREE_RAM_MIB", 2560)
    max_temp = _env_int(ctx, "AZARK_MAX_GPU_TEMP_C", 70)

    temp_c: Optional[float] = None
    tele = run_process(
        ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
        timeout=10.0,
    )
    tele_out = (getattr(tele, "stdout", "") or "").strip()
    if int(getattr(tele, "returncode", 1)) == 0 and tele_out:
        match = _DECIMAL_RE.search(tele_out.splitlines()[0])
        if match:
            temp_c = float(match.group(0))

    evidence.update(
        {
            "hardware_snapshot_present": bool(hardware),
            "ram_available_mib": ram_mib if isinstance(ram_mib, int) else None,
            "vram_used_mib": vram_used if isinstance(vram_used, int) else None,
            "gpu_temp_c": temp_c,
            "vram_within_budget": (vram_used <= budget) if isinstance(vram_used, int) else None,
            "ram_sufficient": (ram_mib >= min_ram) if isinstance(ram_mib, int) else None,
            "temp_within_limit": (temp_c <= float(max_temp)) if temp_c is not None else None,
        }
    )
    ok = (
        evidence["holder_lease_seen"]
        and evidence["waiter_queued_while_held"]
        and evidence["waiter_blocked_while_held"]
        and evidence["waiter_acquired_after_release"]
        and evidence["hardware_snapshot_present"]
        and isinstance(ram_mib, int)
        and ram_mib > 0
    )
    return StageResult(
        STAGE_GPU, PASS if ok else FAIL, 0, evidence,
        None if ok else "GPU governor lease/contention/telemetry check failed",
    )


# ---------------------------------------------------------------------------
# Stage 6: clean shutdown (only with --shutdown)
# ---------------------------------------------------------------------------


@_timed(STAGE_SHUTDOWN)
def stage_clean_shutdown(ctx: Phase1Context) -> StageResult:
    if not ctx.shutdown:
        return StageResult(STAGE_SHUTDOWN, SKIPPED, 0, {"shutdown_requested": False}, None)
    res = run_process([str(VENV_PYTHON), str(CLI_PATH), "down"], timeout=300.0)
    down_rc = int(getattr(res, "returncode", 1))
    deadline = time.monotonic() + 30.0
    ports_open: Dict[str, bool] = {}
    running_count: Optional[int] = None
    docker_status = 0
    while True:
        ports_open = {
            "8000": port_open("127.0.0.1", 8000),
            "3000": port_open("127.0.0.1", 3000),
        }
        docker_res = run_process(["docker", "ps", "--format", "{{.Names}}"], timeout=15.0)
        docker_status = int(getattr(docker_res, "returncode", 1))
        if docker_status == 0:
            names = [
                line.strip()
                for line in (getattr(docker_res, "stdout", "") or "").splitlines()
                if line.strip().startswith("azark")
            ]
            running_count = len(names)
        if (not any(ports_open.values()) and (docker_status != 0 or running_count == 0)) or (
            time.monotonic() >= deadline
        ):
            break
        time.sleep(ctx.poll_interval_s)
    evidence = {
        "down_returncode": down_rc,
        "ports_8000_open": ports_open.get("8000"),
        "ports_3000_open": ports_open.get("3000"),
        "docker_ps_status": docker_status,
        "running_azark_containers": running_count,
    }
    ok = not any(ports_open.values()) and (docker_status != 0 or running_count == 0)
    return StageResult(
        STAGE_SHUTDOWN, PASS if ok else FAIL, 0, evidence,
        None if ok else "AZARK processes/containers still running after down",
    )


STAGE_FUNCTIONS: List[Callable[[Phase1Context], StageResult]] = [
    stage_stack_startup,
    stage_nexus_ollama_inference,
    stage_neo4j_qdrant_persistence,
    stage_mission_worker_restart,
    stage_hardened_docker_sandbox,
    stage_gpu_governor,
    stage_clean_shutdown,
]


def compute_overall(stages: List[StageResult]) -> str:
    return FAIL if any(s.status == FAIL for s in stages) else PASS


def build_report(stages: List[StageResult], started_at: str, finished_at: str) -> Dict[str, Any]:
    return redact(
        {
            "tool": "verify_phase1_runtime_acceptance",
            "overall": compute_overall(stages),
            "started_at": started_at,
            "finished_at": finished_at,
            "stages": [s.to_dict() for s in stages],
        }
    )


def run_acceptance(
    *,
    skip_start: bool = False,
    shutdown: bool = False,
    startup_timeout_s: float = 240.0,
    poll_interval_s: float = 0.5,
) -> Dict[str, Any]:
    started_at = datetime.now(timezone.utc).isoformat()
    stages: List[StageResult] = []
    with tempfile.TemporaryDirectory(prefix="azark-phase1-") as tmp:
        ctx = Phase1Context(
            tmp_root=Path(tmp),
            skip_start=skip_start,
            shutdown=shutdown,
            startup_timeout_s=startup_timeout_s,
            poll_interval_s=poll_interval_s,
        )
        try:
            for stage_fn in STAGE_FUNCTIONS:
                resolved = globals().get(stage_fn.__name__, stage_fn)
                stages.append(resolved(ctx))
        finally:
            ctx.restore_env()
    finished_at = datetime.now(timezone.utc).isoformat()
    return build_report(stages, started_at, finished_at)


def _print_human(report: Dict[str, Any]) -> None:
    print(f"AZARK Phase 1 acceptance: {report.get('overall')}")
    for stage in report.get("stages") or []:
        suffix = json.dumps(stage.get("evidence") or {}, sort_keys=True, default=str)
        if len(suffix) > 700:
            suffix = suffix[:700] + "…"
        print(f"[{stage.get('status')}] {stage.get('name')} ({stage.get('elapsed_ms')}ms) {suffix}")
        if stage.get("error"):
            print(f"  error: {stage.get('error')}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Opt-in Phase 1 real-runtime acceptance (fail-closed, redacted)."
    )
    parser.add_argument("--shutdown", action="store_true", help="Run `azark down` and verify zero footprint at the end.")
    parser.add_argument("--skip-start", action="store_true", help="Assume the stack is already running; do not run `azark up`.")
    parser.add_argument("--startup-timeout-s", type=float, default=240.0, help="Stage-0 readiness deadline in seconds.")
    parser.add_argument("--json", action="store_true", help="Print the machine-readable report as JSON.")
    parser.add_argument("--output", default="", help="Also write the redacted JSON report to this path.")
    args = parser.parse_args(argv)

    report = run_acceptance(
        skip_start=bool(args.skip_start),
        shutdown=bool(args.shutdown),
        startup_timeout_s=float(args.startup_timeout_s),
    )
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        _print_human(report)
    return 0 if report.get("overall") == PASS else 1


if __name__ == "__main__":
    raise SystemExit(main())
