"""Offline unit tests for ``scripts/verify_phase1_runtime_acceptance.py``.

Cross-platform (Ubuntu + Windows CI): validates report schema, redaction,
and fail-closed stage behavior through the script's injectable seams
(``_load_*`` factories, ``run_process``, ``http_request``). No live Ollama,
database, Docker daemon, or GPU is touched.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = REPO_ROOT / "scripts" / "verify_phase1_runtime_acceptance.py"
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"


def _load_module():
    spec = importlib.util.spec_from_file_location("verify_phase1_acceptance", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def phase1():
    return _load_module()


@pytest.fixture()
def ctx(phase1, tmp_path):
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    return phase1.Phase1Context(
        tmp_root=tmp_path, poll_interval_s=0.01, startup_timeout_s=2.0
    )


def _proc(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


def _resp(status: int, body: dict | None = None):
    return {"status": status, "headers": {}, "body": json.dumps(body or {}).encode("utf-8")}


# -- schema / redaction --------------------------------------------------------


def test_redact_masks_secrets_and_dsn_values(phase1) -> None:
    payload = {
        "AZARK_ADMIN_KEY": "super-secret-value",
        "dsn": "postgresql://user:hunter2@127.0.0.1:15432/db",
        "note": "Bearer abcdefgh12345678",
        "count": 2,
        "ollama_reachable": True,
    }
    redacted = phase1.redact(payload)
    assert redacted["AZARK_ADMIN_KEY"] == "<redacted>"
    assert "hunter2" not in json.dumps(redacted)
    assert "abcdefgh12345678" not in json.dumps(redacted)
    assert redacted["count"] == 2
    assert redacted["ollama_reachable"] is True


def test_report_schema_and_overall_fail_closed(phase1) -> None:
    stages = [
        phase1.StageResult(phase1.STAGE_STARTUP, phase1.PASS, 9, {"ok": True}),
        phase1.StageResult(phase1.STAGE_SHUTDOWN, phase1.SKIPPED, 0, {}),
    ]
    report = phase1.build_report(stages, "t0", "t1")
    assert report["tool"] == "verify_phase1_runtime_acceptance"
    assert report["overall"] == phase1.PASS
    for stage in report["stages"]:
        assert set(stage) == {"name", "status", "elapsed_ms", "evidence", "error"}

    stages.append(phase1.StageResult(phase1.STAGE_GPU, phase1.FAIL, 1, {}))
    assert phase1.build_report(stages, "t0", "t1")["overall"] == phase1.FAIL


def test_stage_names_cover_five_paths_and_shutdown(phase1) -> None:
    stage_names = [fn.__name__ for fn in phase1.STAGE_FUNCTIONS]
    assert stage_names[:1] == ["stage_stack_startup"]
    assert "stage_nexus_ollama_inference" in stage_names
    assert "stage_neo4j_qdrant_persistence" in stage_names
    assert "stage_mission_worker_restart" in stage_names
    assert "stage_hardened_docker_sandbox" in stage_names
    assert "stage_gpu_governor" in stage_names
    assert "stage_clean_shutdown" in stage_names


# -- stage 0: startup ------------------------------------------------------------


def test_stage_startup_requires_ollama_and_keyed_overview(phase1, ctx, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv, timeout=180.0, cwd=None, env=None):
        calls.append(list(argv))
        return _proc("")

    monkeypatch.setattr(phase1, "run_process", fake_run)
    monkeypatch.setattr(phase1, "backend_api_key", lambda values: "test-key")
    monkeypatch.setattr(phase1, "port_open", lambda *a, **k: True)

    def fake_http(method, url, headers=None, json_body=None, timeout=5.0):
        if "11434" in url:
            return _resp(200, {"models": [{"name": "azark-4b-artemis-textonly:latest"}]})
        return _resp(200, {"ai_core": {"state": "RUNNING"}})

    monkeypatch.setattr(phase1, "http_request", fake_http)
    ctx.skip_start = False
    result = phase1.stage_stack_startup(ctx)
    assert result.status == phase1.PASS
    assert calls and "up" in calls[0]

    def dead_http(method, url, headers=None, json_body=None, timeout=5.0):
        return _resp(0)

    monkeypatch.setattr(phase1, "http_request", dead_http)
    ctx.skip_start = True
    ctx._env_values = {}
    result = phase1.stage_stack_startup(ctx)
    assert result.status == phase1.FAIL


# -- stage 1: NexusGateway -> Ollama (fake gateway, real seam shape) ------------


def test_stage_inference_pass_and_fail_closed(phase1, ctx, monkeypatch) -> None:
    import os as _os

    security_db_before = _os.environ.get("AZARK_SECURITY_STATE_DB")

    class _FakeProvider:
        model = "azark-4b-artemis-textonly:latest"
        host = "http://127.0.0.1:11434"

        async def generate_unified(self, request):
            return SimpleNamespace(
                text="PHASE1_OK", status="success", model=self.model,
                provider="ollama", metadata={"eval_count": 3},
            )

    class _FakeGateway:
        def __init__(self):
            self.fast_provider = _FakeProvider()

        async def submit(self, instruction, context_data=None):
            return {"status": "COMPLETED", "route": "D1", "provider": "ollama"}

    monkeypatch.setattr(phase1, "_load_gateway_class", lambda: _FakeGateway)
    monkeypatch.setattr(
        phase1,
        "http_request",
        lambda *a, **k: _resp(200, {"models": [{"name": "azark-4b-artemis-textonly:latest"}]}),
    )
    ctx._env_values = {
        "AZARK_INFERENCE_MODE": "local_only",
        "AZARK_EXTERNAL_INFERENCE_ENABLED": "false",
    }
    result = phase1.stage_nexus_ollama_inference(ctx)
    assert result.status == phase1.PASS, result.evidence
    assert result.evidence["response_contains_token"] is True
    assert result.evidence["provider_host_loopback"] is True
    assert result.evidence["submit_provider"] == "ollama"

    class _EmptyGateway:
        def __init__(self):
            self.fast_provider = SimpleNamespace(
                model="missing-model:latest", host="http://127.0.0.1:11434"
            )

        async def submit(self, instruction, context_data=None):
            return {}

    monkeypatch.setattr(phase1, "_load_gateway_class", lambda: _EmptyGateway)
    result = phase1.stage_nexus_ollama_inference(ctx)
    assert result.status == phase1.FAIL
    assert result.evidence["model_installed_in_ollama"] is False
    # Security-state env override must be restored after each call.
    assert _os.environ.get("AZARK_SECURITY_STATE_DB") == security_db_before


# -- stage 2: Neo4j + Qdrant (fake stores, real stage logic) ---------------------


def test_stage_persistence_roundtrip_and_cleanup(phase1, ctx, monkeypatch) -> None:
    deleted_scopes: list[str] = []

    class _FakeFact:
        def __init__(self, **kwargs):
            self.fact_id = kwargs.get("fact_id", "fact-1")
            self.__dict__.update(kwargs)

    store_rows: dict[str, list] = {}

    class _FakeBiStore:
        backend_mode = "neo4j"

        def __init__(self):
            self.backend = SimpleNamespace(
                driver=SimpleNamespace(
                    execute_query=lambda q, p: deleted_scopes.append(p["scope"])
                )
            )

        def insert_fact(self, fact):
            store_rows.setdefault(fact.project_scope, []).append(fact)
            return fact

        def query_facts(self, *, project_scope):
            return list(store_rows.get(project_scope, []))

        def close(self):
            pass

    class _FakeQdrant:
        def __init__(self, host=None, port=None):
            self.client = SimpleNamespace(
                delete_collection=lambda collection_name=None: deleted_scopes.append(collection_name)
            )

        async def init_collection(self, name, vector_size=None):
            pass

        async def upsert_memory(self, collection, agent_id, vector, payload):
            self._payload = dict(payload)
            return "point-1"

        async def search_similar(self, collection, vector, agent_id=None, limit=5, score_threshold=0.0):
            return [SimpleNamespace(payload=dict(self._payload))]

        async def disconnect(self):
            pass

    # Qdrant delete_collection is awaited by the stage.
    async def _fake_delete(**kwargs):
        deleted_scopes.append(kwargs.get("collection_name"))

    monkeypatch.setattr(
        phase1,
        "_load_bitemporal_components",
        lambda: (_FakeFact, lambda mode=None, env=None: _FakeBiStore(), object),
    )
    monkeypatch.setattr(phase1, "_load_qdrant_class", lambda: _FakeQdrant)
    # Patch the instance-level delete to be awaitable.
    orig_init = _FakeQdrant.__init__

    def _patched_init(self, host=None, port=None):
        orig_init(self, host=host, port=port)
        self.client.delete_collection = _fake_delete

    _FakeQdrant.__init__ = _patched_init  # type: ignore[assignment]

    ctx._env_values = {"NEO4J_PASSWORD": "test-neo4j-pass", "NEO4J_USER": "neo4j"}
    result = phase1.stage_neo4j_qdrant_persistence(ctx)
    assert result.status == phase1.PASS, result.evidence
    assert result.evidence["neo4j_persisted_across_reopen"] is True
    assert result.evidence["qdrant_collection_deleted"] is True
    assert deleted_scopes  # Neo4j scope delete (+ Qdrant collection) executed


# -- stage 3: worker restart exactly-once (fake store/worker seams) --------------


def test_mission_worker_restart_check_exactly_once(phase1) -> None:
    def _make_task(spec):
        return SimpleNamespace(id="phase1-test1", state="QUEUED", attempts=0, spec=spec)

    task = _make_task(SimpleNamespace(goal="phase1-smoke-x"))

    class _FakeState:
        def __init__(self):
            self.tasks = []

    state_holder = {"state": _FakeState()}
    executor_calls: list[str] = []

    class _FakeStore:
        def __init__(self):
            self.connected = False

        async def connect(self):
            self.connected = True
            return True

        async def disconnect(self):
            self.connected = False

        async def load_state_async(self, model=None):
            return state_holder["state"]

        async def save_state_async(self, state):
            state_holder["state"] = state

    class _FakeWorker:
        def __init__(self, store, executor):
            self._store = store
            self._executor = executor

        async def tick_once(self):
            queued = [t for t in state_holder["state"].tasks if t.state == "QUEUED"]
            if not queued:
                return {"dispatched_task_id": None, "dispatched_state": None}
            claimed = queued[0]
            claimed.state = "RUNNING"
            claimed.attempts += 1
            self._executor(claimed.spec)
            claimed.state = "COMPLETED"
            return {"dispatched_task_id": claimed.id, "dispatched_state": "COMPLETED"}

    def executor(spec):
        executor_calls.append(spec.goal)

    evidence = asyncio.run(
        phase1._mission_worker_restart_check(
            store_factory=_FakeStore,
            worker_factory=lambda store, exec_fn: _FakeWorker(store, exec_fn),
            executor=executor,
            spec_factory=lambda: SimpleNamespace(goal="phase1-smoke-x"),
            task_record_factory=_make_task,
            queue_state_factory=_FakeState,
            cleanup_task_id=task.id,
            delete_task=lambda store, tid: asyncio.sleep(0),
        )
    )
    assert evidence["first_tick_dispatched"] is True
    assert evidence["second_tick_dispatched_none"] is True
    assert evidence["final_state"] == "COMPLETED"
    assert evidence["worker_killed_pool_closed"] is True
    assert evidence["worker_pool_close_timed_out"] is False
    assert evidence["worker_b_pool_closed"] is True
    assert evidence["cleanup_pool_closed"] is True
    assert isinstance(evidence["worker_pool_close_ms"], int)
    assert executor_calls == ["phase1-smoke-x"]


def test_stage_mission_worker_restart_fails_closed_on_pool_close_timeout(
    phase1, ctx, monkeypatch
) -> None:
    async def _timed_out_check(**_kwargs):
        return {
            "postgres_connected": True,
            "postgres_reconnected": True,
            "worker_killed_pool_closed": False,
            "worker_pool_close_timed_out": True,
            "worker_b_pool_closed": True,
            "cleanup_pool_closed": True,
            "first_tick_dispatched": True,
            "second_tick_dispatched_none": True,
            "final_state": "COMPLETED",
            "postgres_rows_deleted": True,
        }

    monkeypatch.setattr(phase1, "_mission_worker_restart_check", _timed_out_check)
    result = phase1.stage_mission_worker_restart(ctx)
    assert result.status == phase1.FAIL
    assert result.evidence["worker_pool_close_timed_out"] is True


# -- stage 4: hardened Docker sandbox (fake controller, real guard) --------------


def test_stage_docker_sandbox_with_fake_controller(phase1, ctx, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv, timeout=180.0, cwd=None, env=None):
        calls.append(list(argv))
        if argv[:2] == ["docker", "inspect"]:
            return _proc("", returncode=1, stderr="not found")
        # warm fallback path returns success
        return _proc("")

    monkeypatch.setattr(phase1, "run_process", fake_run)
    monkeypatch.setattr(phase1.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)

    class _FakeController:
        def __init__(self, repo_root=None, **kwargs):
            from core.agents.sandbox.hardening import WorkspaceMountGuard

            self.mount_guard = WorkspaceMountGuard(repo_root)
            self._repo = repo_root

        def prepare_hardened_docker_command(self, command, mount_path=None, container_name=None, **kw):
            # Enforce sensitive-mount rejection through the real guard.
            self.mount_guard.validate(mount_path)
            return [
                "docker", "create", "--user", "1000:1000", "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true", "--read-only",
                "--network=none", "-v", f"{self._repo}:/workspace:ro", "img",
            ]

        def run_in_hardened_sandbox(self, command, mount_path=None, container_name=None, **kw):
            return _proc("AZARK_SMOKE_OK\nprobe\nWRITE_BLOCKED\n")

    monkeypatch.setattr(phase1, "_load_docker_controller_class", lambda: _FakeController)
    result = phase1.stage_hardened_docker_sandbox(ctx)
    assert result.status == phase1.PASS, result.evidence
    assert result.evidence["guard_blocked_env"] is True
    assert result.evidence["prepare_blocked_sensitive_mount"] is True
    assert result.evidence["container_removed"] is True


# -- stage 5: GPU governor contention (fake governor) ------------------------------


def test_stage_gpu_governor_contention_with_fake(phase1, ctx, monkeypatch) -> None:
    import threading as _threading

    class _FakeGovernor:
        def __init__(self):
            self._lock = _threading.Lock()
            self._active = None
            self._queue = 0

        @contextmanager
        def sync_acquire(self, *, priority=None, caller_id=None, backend_kind=None, timeout_s=10.0):
            acquired = self._lock.acquire(timeout=float(timeout_s))
            if not acquired:
                raise TimeoutError("gpu lease timeout")
            self._active = caller_id
            try:
                yield SimpleNamespace(caller_id=caller_id)
            finally:
                self._active = None
                self._lock.release()

        def snapshot(self):
            return {
                "active_lease": {"caller_id": self._active} if self._active else None,
                "queue_depth": self._queue,
                "queue_depth_by_priority": {},
            }

    fake_gov = _FakeGovernor()

    # Wrap acquire to expose queue depth while the waiter blocks.
    orig_acquire = _FakeGovernor.sync_acquire

    @contextmanager
    def tracking_acquire(self, **kwargs):
        caller = kwargs.get("caller_id")
        if caller == "phase1-waiter":
            self._queue = 1
        try:
            with orig_acquire(self, **kwargs) as lease:
                yield lease
        finally:
            if caller == "phase1-waiter":
                self._queue = 0

    _FakeGovernor.sync_acquire = tracking_acquire  # type: ignore[assignment]

    monkeypatch.setattr(phase1, "_get_governor", lambda: fake_gov)
    monkeypatch.setattr(
        phase1,
        "_hardware_snapshot",
        lambda: {"ram_available_mib": 8192, "vram_used_mib": 512},
    )
    monkeypatch.setattr(phase1, "run_process", lambda argv, timeout=180.0, cwd=None, env=None: _proc("54.75\n"))
    ctx._env_values = {}
    result = phase1.stage_gpu_governor(ctx)
    assert result.status == phase1.PASS, result.evidence
    assert result.evidence["waiter_blocked_while_held"] is True
    assert result.evidence["waiter_acquired_after_release"] is True
    assert result.evidence["gpu_temp_c"] == 54.75
    assert result.evidence["temp_within_limit"] is True


# -- run_acceptance integration ----------------------------------------------------


def test_run_acceptance_schema_tmp_cleanup_and_main_json(phase1, monkeypatch, capsys) -> None:
    captured: dict = {}

    def fake_stage(name):
        def run(ctx):
            captured["tmp_root"] = ctx.tmp_root
            return phase1.StageResult(name, phase1.PASS, 1, {"ok": True})

        run.__name__ = f"fake_{name}"
        return run

    for fn in phase1.STAGE_FUNCTIONS:
        monkeypatch.setattr(phase1, fn.__name__, fake_stage(fn.__name__))

    report = phase1.run_acceptance(skip_start=True, shutdown=True)
    assert report["overall"] == phase1.PASS
    assert len(report["stages"]) == len(phase1.STAGE_FUNCTIONS)
    assert not captured["tmp_root"].exists()

    canned = {
        "tool": "verify_phase1_runtime_acceptance",
        "overall": "PASS",
        "started_at": "t0",
        "finished_at": "t1",
        "stages": [{"name": "x", "status": "PASS", "elapsed_ms": 1, "evidence": {}, "error": None}],
    }
    monkeypatch.setattr(phase1, "run_acceptance", lambda **kwargs: canned)
    assert phase1.main(["--json", "--shutdown"]) == 0
    assert json.loads(capsys.readouterr().out)["overall"] == "PASS"
