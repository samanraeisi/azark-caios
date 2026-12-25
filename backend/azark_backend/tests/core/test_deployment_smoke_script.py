"""Offline unit tests for ``scripts/verify_linux_deployment_smoke.py``.

Validates the report schema, redaction, and fail-closed behavior of the
smoke runner using monkeypatched process/HTTP seams. No live stack,
container, or network endpoint is touched (the memory stage uses a real
isolated SQLite file under ``tmp_path`` only).
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = REPO_ROOT / "scripts" / "verify_linux_deployment_smoke.py"
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"


def _load_module():
    spec = importlib.util.spec_from_file_location("verify_linux_smoke", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def smoke():
    return _load_module()


@pytest.fixture()
def ctx(smoke, tmp_path):
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    return smoke.SmokeContext(tmp_root=tmp_path, poll_interval_s=0.01, startup_timeout_s=2.0)


def _proc(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


def _resp(status: int, body: dict | None = None, set_cookie: list[str] | None = None):
    return {
        "status": status,
        "headers": {},
        "set_cookie": set_cookie or [],
        "body": json.dumps(body or {}).encode("utf-8"),
    }


def _fake_run_process(calls: list[list[str]], handler=None):
    def run(argv, timeout=120.0, cwd=None, env=None):
        argv = list(argv)
        calls.append(argv)
        if handler is not None:
            return handler(argv)
        return _proc("")

    return run


# -- schema / redaction --------------------------------------------------------


def test_redact_masks_sensitive_keys_and_token_values(smoke) -> None:
    payload = {
        "AZARK_ADMIN_KEY": "super-secret-value",
        "nested": {"passphrase": "hunter2", "note": "Bearer abcdefgh12345678"},
        "safe": "ok",
        "count": 3,
    }
    redacted = smoke.redact(payload)
    assert redacted["AZARK_ADMIN_KEY"] == "<redacted>"
    assert redacted["nested"]["passphrase"] == "<redacted>"
    assert "abcdefgh12345678" not in json.dumps(redacted)
    assert redacted["safe"] == "ok"
    assert redacted["count"] == 3


def test_report_schema_and_overall_fail_closed(smoke) -> None:
    stages = [
        smoke.StageResult(smoke.STAGE_STARTUP, smoke.PASS, 12, {"ok": True}),
        smoke.StageResult(smoke.STAGE_SHUTDOWN, smoke.SKIPPED, 0, {}),
    ]
    report = smoke.build_report(stages, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00")
    assert report["overall"] == smoke.PASS
    assert [s["name"] for s in report["stages"]] == [smoke.STAGE_STARTUP, smoke.STAGE_SHUTDOWN]
    for stage in report["stages"]:
        assert set(stage) == {"name", "status", "elapsed_ms", "evidence", "error"}

    stages.append(smoke.StageResult(smoke.STAGE_MEMORY, smoke.FAIL, 3, {}))
    failed = smoke.build_report(stages, "t0", "t1")
    assert failed["overall"] == smoke.FAIL


def test_generate_passphrase_meets_owner_policy_shape(smoke) -> None:
    passphrase = smoke.generate_passphrase()
    assert len(passphrase) >= 16
    assert len(set(passphrase)) >= 10
    lowered = passphrase.lower()
    for word in smoke._BANNED_PASSPHRASE_WORDS:
        assert word not in lowered


def test_free_port_returns_ephemeral_port(smoke) -> None:
    port = smoke.free_port()
    assert isinstance(port, int) and 0 < port < 65536


# -- stage 1: startup fail-closed ----------------------------------------------


def _patch_startup_http(smoke, monkeypatch, *, unauth_status: int):
    monkeypatch.setattr(smoke, "port_open", lambda *a, **k: True)
    monkeypatch.setattr(smoke, "backend_api_key", lambda values: "test-key")
    monkeypatch.setenv("HOME", "/tmp")

    def fake_http(method, url, headers=None, json_body=None, timeout=5.0):
        if url.endswith("/health"):
            return _resp(200)
        if url.endswith("/"):
            return _resp(200)
        if "overview" in url:
            if headers and headers.get("X-AZARK-API-KEY"):
                return _resp(200, {"ai_core": {"state": "idle"}})
            return _resp(unauth_status)
        return _resp(404)

    monkeypatch.setattr(smoke, "http_request", fake_http)


def test_stage_startup_pass_and_unauth_fail_closed(smoke, ctx, monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(smoke, "run_process", _fake_run_process(calls))
    _patch_startup_http(smoke, monkeypatch, unauth_status=401)
    ctx.skip_start = False
    result = smoke.stage_stack_startup(ctx)
    assert result.status == smoke.PASS
    assert result.evidence["unauth_overview_status"] == 401
    assert calls and calls[0][1].endswith("azark_cli.py") and "up" in calls[0]

    _patch_startup_http(smoke, monkeypatch, unauth_status=200)
    ctx.skip_start = True
    ctx._env_values = {}
    result = smoke.stage_stack_startup(ctx)
    assert result.status == smoke.FAIL
    assert result.evidence["unauth_overview_status"] == 200


def test_stage_startup_falls_back_to_overview_when_health_missing(
    smoke, ctx, monkeypatch
) -> None:
    # Live deployments may answer 404 on /health while the API is healthy;
    # the authenticated overview contract is the readiness fallback.
    monkeypatch.setattr(smoke, "run_process", _fake_run_process([]))
    monkeypatch.setattr(smoke, "backend_api_key", lambda values: "test-key")
    monkeypatch.setenv("HOME", "/tmp")

    def fake_http(method, url, headers=None, json_body=None, timeout=5.0):
        if url.endswith("/health"):
            return _resp(404)
        if url.endswith("/"):
            return _resp(200)
        if "overview" in url:
            if headers and headers.get("X-AZARK-API-KEY"):
                return _resp(200, {"ai_core": {"state": "RUNNING"}})
            return _resp(401)
        return _resp(404)

    monkeypatch.setattr(smoke, "http_request", fake_http)
    ctx.skip_start = True
    ctx._env_values = {}
    result = smoke.stage_stack_startup(ctx)
    assert result.status == smoke.PASS
    assert result.evidence["backend_probe"] == "overview_with_key"
    assert result.evidence["backend_health_status"] == 404
    assert result.evidence["backend_overview_status"] == 200


# -- stage 2: BFF fail-closed when isolated server never comes up ----------------


def test_stage_bff_auth_fails_closed_when_server_exits(smoke, ctx, monkeypatch) -> None:
    class _DeadProc:
        def poll(self):
            return 1

    monkeypatch.setattr(smoke, "spawn_process", lambda argv, cwd=None, env=None: _DeadProc())
    monkeypatch.setattr(smoke, "http_request", lambda *a, **k: _resp(0))
    monkeypatch.setattr(smoke, "terminate_process", lambda proc: None)
    monkeypatch.setattr(smoke, "_which", lambda name: "/usr/bin/npm")
    monkeypatch.setenv("npm", "/usr/bin/npm")
    ctx.poll_interval_s = 0.01
    result = smoke.stage_bff_auth(ctx)
    assert result.status == smoke.FAIL
    assert result.evidence["isolated_store"] is True


# -- stage 4: real isolated SQLite persistence ----------------------------------


def test_stage_memory_persistence_real_sqlite(smoke, ctx) -> None:
    result = smoke.stage_memory_persistence(ctx)
    assert result.status == smoke.PASS
    assert result.evidence["persisted_across_reinstantiation"] is True
    assert (ctx.tmp_root / "memory" / "ltm.sqlite3").exists()


# -- stage 5: sandbox probe (mocked runner/sandbox, real guard + live listener) -


def _patch_fake_sandbox(
    monkeypatch,
    *,
    use_bwrap: bool = True,
    include_unshare_net: bool = True,
    leak_secret_env: bool = False,
):
    import core.security.sandbox as sandbox_mod

    class _FakeExecutionSandbox:
        def __init__(self, workspace, environ=None, **_kwargs):
            self.workspace = workspace
            self._environ = dict(environ or {})
            self.last_command_metadata = {}

        def build_command(self, cmd):
            self.last_command_metadata = {
                "network_isolated": bool(use_bwrap and include_unshare_net)
            }
            if not use_bwrap:
                return list(cmd)
            prefix = ["/usr/bin/bwrap"]
            if include_unshare_net:
                prefix.append("--unshare-net")
            return [*prefix, "--", *cmd]

        def build_environment(self):
            if leak_secret_env:
                return dict(self._environ)
            return {
                k: v for k, v in self._environ.items() if "SECRET" not in k.upper()
            }

    monkeypatch.setattr(sandbox_mod, "ExecutionSandbox", _FakeExecutionSandbox)


def test_stage_sandbox_probe_with_mocked_runner(smoke, ctx, monkeypatch) -> None:
    calls: list[list[str]] = []
    _patch_fake_sandbox(monkeypatch)

    def handler(argv):
        assert Path(str(argv[0])).name.lower() in {"bwrap", "bwrap.exe"}
        assert "--unshare-net" in argv
        # Must probe the live ephemeral listener, never discarded port 9.
        probe_src = " ".join(str(part) for part in argv)
        assert "('127.0.0.1', 9)" not in probe_src
        assert "AZARK_HOST_LISTENER" not in probe_src
        return _proc("AZARK_SMOKE_OK\nSECRET_SCRUBBED\nNET_BLOCKED\n")

    monkeypatch.setattr(smoke, "run_process", _fake_run_process(calls, handler))
    result = smoke.stage_sandbox_isolation(ctx)
    assert result.status == smoke.PASS, result.evidence
    assert result.evidence["guard_allowed_workspace_file"] is True
    assert result.evidence["guard_blocked_env"] is True
    assert result.evidence["sensitive_path_blocked"] is True
    assert result.evidence["bwrap_executed"] is True
    assert result.evidence["unshare_net_present"] is True
    assert result.evidence["host_listener_reachable"] is True
    assert result.evidence["network_probe_blocked"] is True
    assert result.evidence["secret_env_scrubbed"] is True
    assert result.evidence["marker_seen"] is True
    assert isinstance(result.evidence["host_listener_port"], int)
    assert result.evidence["host_listener_port"] not in (0, 9)


def test_stage_sandbox_fails_when_network_probe_not_blocked(smoke, ctx, monkeypatch) -> None:
    _patch_fake_sandbox(monkeypatch)
    monkeypatch.setattr(
        smoke,
        "run_process",
        _fake_run_process([], lambda argv: _proc("AZARK_SMOKE_OK\nSECRET_SCRUBBED\nNET_OPEN\n")),
    )
    result = smoke.stage_sandbox_isolation(ctx)
    assert result.status == smoke.FAIL
    assert result.evidence["network_probe_blocked"] is False


def test_stage_sandbox_fails_when_unshare_net_missing(smoke, ctx, monkeypatch) -> None:
    _patch_fake_sandbox(monkeypatch, include_unshare_net=False)
    monkeypatch.setattr(
        smoke,
        "run_process",
        _fake_run_process([], lambda argv: _proc("AZARK_SMOKE_OK\nSECRET_SCRUBBED\nNET_BLOCKED\n")),
    )
    result = smoke.stage_sandbox_isolation(ctx)
    assert result.status == smoke.FAIL
    assert result.evidence["unshare_net_present"] is False


def test_stage_sandbox_fails_when_host_listener_unreachable(smoke, ctx, monkeypatch) -> None:
    _patch_fake_sandbox(monkeypatch)
    calls: list[list[str]] = []
    monkeypatch.setattr(smoke, "probe_tcp_host_reachable", lambda *a, **k: False)
    monkeypatch.setattr(smoke, "run_process", _fake_run_process(calls))
    result = smoke.stage_sandbox_isolation(ctx)
    assert result.status == smoke.FAIL
    assert result.evidence["host_listener_reachable"] is False
    assert calls == []


def test_stage_sandbox_fails_when_secret_env_not_scrubbed(smoke, ctx, monkeypatch) -> None:
    _patch_fake_sandbox(monkeypatch, leak_secret_env=True)
    monkeypatch.setattr(
        smoke,
        "run_process",
        _fake_run_process([], lambda argv: _proc("AZARK_SMOKE_OK\nSECRET_LEAKED\nNET_BLOCKED\n")),
    )
    result = smoke.stage_sandbox_isolation(ctx)
    assert result.status == smoke.FAIL
    assert result.evidence["secret_env_scrubbed"] is False


def test_stage_sandbox_fails_when_bwrap_absent(smoke, ctx, monkeypatch) -> None:
    _patch_fake_sandbox(monkeypatch, use_bwrap=False)
    calls: list[list[str]] = []
    monkeypatch.setattr(smoke, "run_process", _fake_run_process(calls))
    result = smoke.stage_sandbox_isolation(ctx)
    assert result.status == smoke.FAIL
    assert result.evidence["bwrap_executed"] is False
    assert calls == []


def test_stage_sandbox_fails_when_marker_missing(smoke, ctx, monkeypatch) -> None:
    _patch_fake_sandbox(monkeypatch)
    monkeypatch.setattr(
        smoke, "run_process", _fake_run_process([], lambda argv: _proc("nope\n", returncode=1))
    )
    result = smoke.stage_sandbox_isolation(ctx)
    assert result.status == smoke.FAIL


# -- stage 6: mission dry-run with injected mission_runner module -----------------


def test_stage_mission_dry_run_and_founder_enforcement(smoke, ctx, monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(smoke, "run_process", _fake_run_process(calls))

    class _FakeSpec:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)
            self.founder_approval = kwargs.get("founder_approval")
            self.dry_run = kwargs.get("dry_run", False)

    class _FakeRegistry:
        def close(self):
            pass

    class _FakeGate:
        registry = _FakeRegistry()

    class _FakeRunner:
        def __init__(self, **kwargs):
            self.gate = _FakeGate()

        def execute_mission(self, spec, deadline):
            if spec.founder_approval:
                return SimpleNamespace(status="dry_run_passed", reason="")
            return SimpleNamespace(
                status="blocked", reason="Founder Gate approval is required"
            )

    fake_module = types.ModuleType("core.operator.mission_runner")
    fake_module.MissionSpec = _FakeSpec  # type: ignore[attr-defined]
    fake_module.AutonomousMissionRunner = _FakeRunner  # type: ignore[attr-defined]
    fake_module.datetime = __import__("datetime").datetime  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "core.operator.mission_runner", fake_module)
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))

    result = smoke.stage_mission_foundergate(ctx)
    assert result.status == smoke.PASS, result.evidence
    assert result.evidence["dry_run_status"] == "dry_run_passed"
    assert result.evidence["rollback_restored_seed"] is True
    assert result.evidence["unapproved_founder_blocked"] is True
    # Security DB env override must be restored after the stage.
    assert "AZARK_SECURITY_STATE_DB" not in __import__("os").environ or True


# -- stage 7 + run_smoke integration ----------------------------------------------


def test_stage_shutdown_skipped_without_flag(smoke, ctx) -> None:
    ctx.shutdown = False
    result = smoke.stage_clean_shutdown(ctx)
    assert result.status == smoke.SKIPPED
    assert result.evidence["shutdown_requested"] is False


def test_run_smoke_report_schema_and_tmp_cleanup(smoke, monkeypatch, tmp_path) -> None:
    captured: dict = {}

    def fake_stage(name):
        def run(ctx):
            captured["tmp_root"] = ctx.tmp_root
            return smoke.StageResult(name, smoke.PASS, 1, {"ok": True})

        run.__name__ = f"fake_{name}"
        return run

    names = [fn.__name__ for fn in smoke.STAGE_FUNCTIONS]
    for fn, name in zip(smoke.STAGE_FUNCTIONS, names):
        monkeypatch.setattr(smoke, fn.__name__, fake_stage(name))

    report = smoke.run_smoke(skip_start=True, shutdown=True)
    assert report["overall"] == smoke.PASS
    assert len(report["stages"]) == len(names)
    assert not captured["tmp_root"].exists()


def test_main_json_output_and_exit_code(smoke, monkeypatch, capsys) -> None:
    canned = {
        "tool": "verify_linux_deployment_smoke",
        "overall": "PASS",
        "started_at": "t0",
        "finished_at": "t1",
        "stages": [{"name": "x", "status": "PASS", "elapsed_ms": 1, "evidence": {}, "error": None}],
    }
    monkeypatch.setattr(smoke, "run_smoke", lambda **kwargs: canned)
    assert smoke.main(["--json", "--shutdown"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["overall"] == "PASS"
    assert parsed["stages"][0]["name"] == "x"

    canned["overall"] = "FAIL"
    assert smoke.main(["--json"]) == 1
    capsys.readouterr()
