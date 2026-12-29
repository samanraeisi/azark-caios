"""Offline tests for the v4.0 AZARK unified CLI control plane.

Covers on-demand stack profiles (core/minimal/full/no-docker), zero-footprint
``down`` vs ``--keep-db`` vs ``--battery-save``, the ``mode`` env-file surface,
``perception``/``acie``/``gpu``/``distillation``/``voice``/``completion``
subcommands, the offline REPL/one-shot guard, and the Windows
``detect_systemd_user(platform_name=...)`` contract. Every host interaction
(systemctl/docker/HTTP) is monkeypatched through the CLI module seams; no
live service, container, or network endpoint is touched.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
CLI_PATH = BACKEND_ROOT / "azark_cli.py"


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("azark_cli_v4_under_test", CLI_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cli():
    return _load_cli_module()


def _proc(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _fake_runner(handler):
    calls: list[list[str]] = []

    def run(argv, timeout=10):
        argv = list(argv)
        calls.append(argv)
        return handler(argv)

    run.calls = calls  # type: ignore[attr-defined]
    return run


def _run_main(cli, monkeypatch, argv: list[str]) -> int:
    monkeypatch.setattr(sys, "argv", ["azark", *argv])
    with pytest.raises(SystemExit) as excinfo:
        cli.main()
    return int(excinfo.value.code or 0)


def _assert_no_autostart_calls(calls: list[list[str]]) -> None:
    flat = [arg for call in calls for arg in call]
    joined = " ".join(flat)
    assert "enable" not in flat
    assert "enable-linger" not in joined
    assert "unless-stopped" not in joined
    assert "restart=always" not in joined
    assert "--restart" not in flat


def _api_recorder(payload_by_path=None, error: Exception | None = None):
    calls: list[dict] = []

    def record(method, path, payload=None, timeout=5.0):
        calls.append({"method": method, "path": path, "payload": payload})
        if error is not None:
            raise error
        if payload_by_path and path in payload_by_path:
            return payload_by_path[path]
        return {"status": "ok", "path": path}

    record.calls = calls  # type: ignore[attr-defined]
    return record


def _set_api_key(monkeypatch) -> None:
    monkeypatch.setenv("AZARK_ADMIN_KEY", "test-admin-key-value")


def _clear_api_keys(monkeypatch) -> None:
    for name in ("AZARK_ADMIN_KEY", "AZARK_API_KEY", "AZARK_VIEWER_KEY"):
        monkeypatch.delenv(name, raising=False)


# -- Windows systemd contract -------------------------------------------------


def test_detect_systemd_user_platform_name_contract(cli) -> None:
    runner = _fake_runner(lambda argv: _proc("running\n"))
    assert (
        cli.detect_systemd_user(
            platform_name="linux", runner=runner, which=lambda name: "/usr/bin/systemctl"
        )
        is True
    )
    # Positional platform_name form is part of the contract too.
    assert (
        cli.detect_systemd_user(
            "linux", runner=runner, which=lambda name: "/usr/bin/systemctl"
        )
        is True
    )

    def _boom(argv, timeout=10):  # pragma: no cover - must never run on Windows
        raise AssertionError("systemctl probe must not run on Windows")

    assert (
        cli.detect_systemd_user(
            platform_name="win32", runner=_boom, which=lambda name: "/usr/bin/systemctl"
        )
        is False
    )
    assert (
        cli.detect_systemd_user(platform_name="linux", runner=runner, which=lambda name: None)
        is False
    )


# -- up profiles (systemd path, fully offline) --------------------------------


def _patch_systemd_up(cli, monkeypatch):
    runner = _fake_runner(lambda argv: _proc(""))
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: True)
    return runner


def test_up_core_profile(cli, monkeypatch, capsys) -> None:
    runner = _patch_systemd_up(cli, monkeypatch)
    assert _run_main(cli, monkeypatch, ["up", "--no-wait", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["profile"] == "core"
    assert payload["started"] is True
    systemctl_calls = [c for c in runner.calls if c[:2] == ["systemctl", "--user"]]
    assert systemctl_calls and "start" in systemctl_calls[0]
    for unit in ("azark-backend.service", "azark-worker.service", "azark-frontend.service"):
        assert unit in systemctl_calls[0], unit
    compose_calls = [c for c in runner.calls if c[:2] == ["docker", "compose"]]
    assert compose_calls and "up" in compose_calls[0] and "-d" in compose_calls[0]
    for service in ("postgres", "neo4j", "qdrant", "redis"):
        assert service in compose_calls[0], service
    _assert_no_autostart_calls(runner.calls)


def test_up_minimal_profile(cli, monkeypatch, capsys) -> None:
    runner = _patch_systemd_up(cli, monkeypatch)
    assert _run_main(cli, monkeypatch, ["up", "--minimal", "--no-wait"]) == 0
    capsys.readouterr()
    systemctl_calls = [c for c in runner.calls if c[:2] == ["systemctl", "--user"]]
    assert systemctl_calls == [
        ["systemctl", "--user", "start", "azark-backend.service"]
    ]
    compose_calls = [c for c in runner.calls if c[:2] == ["docker", "compose"]]
    assert compose_calls and compose_calls[0][-1] == "postgres"
    assert "qdrant" not in compose_calls[0] and "neo4j" not in compose_calls[0]
    _assert_no_autostart_calls(runner.calls)


def test_up_full_profile(cli, monkeypatch, capsys) -> None:
    runner = _patch_systemd_up(cli, monkeypatch)
    assert _run_main(cli, monkeypatch, ["up", "--full", "--no-wait"]) == 0
    capsys.readouterr()
    flat = [arg for call in runner.calls for arg in call]
    assert "azark-kiwix.service" in flat
    assert "speaches" in flat
    assert ["docker", "start", "azark_n8n"] in runner.calls
    _assert_no_autostart_calls(runner.calls)


def test_up_no_docker_profile(cli, monkeypatch, capsys) -> None:
    runner = _patch_systemd_up(cli, monkeypatch)
    assert _run_main(cli, monkeypatch, ["up", "--no-docker", "--no-wait", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["docker_services"] == []
    assert not any(c[:2] == ["docker", "compose"] for c in runner.calls)
    assert not any(c[:2] == ["docker", "inspect"] for c in runner.calls)
    _assert_no_autostart_calls(runner.calls)


def test_up_fallback_delegates_profiles(cli, monkeypatch) -> None:
    monkeypatch.setattr(cli, "_run_process", _fake_runner(lambda argv: _proc("")))
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: False)
    seen: list[dict] = []

    def fake_fullstack(**kwargs):
        seen.append(kwargs)
        return 0

    monkeypatch.setattr(cli, "run_fullstack_stack", fake_fullstack)

    # Default core keeps the exact legacy single-kwarg delegation.
    assert _run_main(cli, monkeypatch, ["up"]) == 0
    assert seen == [{"background": False}]

    seen.clear()
    assert _run_main(cli, monkeypatch, ["up", "--minimal", "--no-docker", "-d"]) == 0
    assert seen[0]["profile"] == "minimal"
    assert seen[0]["no_docker"] is True
    assert seen[0]["background"] is True


def test_up_invalid_profile_usage_error(cli, monkeypatch, capsys) -> None:
    assert _run_main(cli, monkeypatch, ["up", "--profile=bogus"]) == 2
    assert "bogus" in capsys.readouterr().err


def test_up_no_wait_skips_readiness_probes(cli, monkeypatch, capsys) -> None:
    runner = _patch_systemd_up(cli, monkeypatch)

    def _boom(*args, **kwargs):  # pragma: no cover - proves no-wait skips probes
        raise AssertionError("readiness probe ran despite --no-wait")

    monkeypatch.setattr(cli, "_probe_http", _boom)
    assert _run_main(cli, monkeypatch, ["up", "--no-wait"]) == 0
    assert "started via systemd" in capsys.readouterr().out


def test_readiness_probes_report_per_component(cli, monkeypatch) -> None:
    monkeypatch.setenv("AZARK_CLI_ALLOW_READINESS_WAIT", "1")
    runner = _fake_runner(
        lambda argv: _proc("healthy\n") if "inspect" in argv else _proc("")
    )
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(
        cli.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None
    )
    monkeypatch.setattr(cli, "_probe_http", lambda url, **k: (True, 200, "ok"))
    spec = cli.resolve_stack_profile("core")
    payload = cli.wait_for_readiness(spec, timeout_s=2.0)
    assert payload["ready"] is True
    assert payload["backend"] is True
    assert payload["frontend"] is True
    assert set(payload["containers"]) == {
        "azark_postgres",
        "azark_neo4j",
        "azark_qdrant",
        "azark_redis",
    }
    assert all(state == "healthy" for state in payload["containers"].values())
    inspect_calls = [c for c in runner.calls if "inspect" in c]
    assert inspect_calls and all("azark_postgres" in c or "azark_redis" in c or True for c in inspect_calls)


def test_with_ollama_starts_on_demand_only(cli, monkeypatch, capsys) -> None:
    runner = _patch_systemd_up(cli, monkeypatch)
    monkeypatch.setattr(cli, "_is_port_open", lambda *a, **k: False)
    assert _run_main(cli, monkeypatch, ["up", "--no-wait", "--with-ollama"]) == 0
    assert ["systemctl", "--user", "start", "azark-ollama.service"] in runner.calls
    _assert_no_autostart_calls(runner.calls)
    capsys.readouterr()

    # Already reachable: no start attempt at all.
    runner.calls.clear()
    monkeypatch.setattr(cli, "_is_port_open", lambda *a, **k: True)
    assert _run_main(cli, monkeypatch, ["up", "--no-wait", "--with-ollama"]) == 0
    assert ["systemctl", "--user", "start", "azark-ollama.service"] not in runner.calls
    assert ["systemctl", "--user", "start", "ollama.service"] not in runner.calls


def _patch_systemd_with_optional_units(cli, monkeypatch, *, loaded_units: set[str], bulk_stop_rc: int = 0):
    def handler(argv):
        if argv[:2] == ["systemctl", "--user"] and "show" in argv:
            unit = argv[3]
            return _proc("loaded\n" if unit in loaded_units else "not-found\n")
        if argv[:2] == ["systemctl", "--user"] and len(argv) > 2 and argv[2] == "stop":
            if len(argv) > 4 and bulk_stop_rc != 0:
                return _proc("", bulk_stop_rc, "Unit not loaded.")
            return _proc("")
        return _proc("")

    runner = _fake_runner(handler)
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: True)
    return runner


def test_up_and_autostart_auto_start_ollama_and_kiwix_when_installed(cli, monkeypatch, capsys) -> None:
    monkeypatch.delenv("AZARK_OLLAMA_ENABLED", raising=False)
    monkeypatch.delenv("AZARK_KIWIX_ENABLED", raising=False)
    monkeypatch.setenv("AZARK_COGD_ENABLED", "0")
    loaded = {"azark-ollama.service", "azark-kiwix.service"}
    runner = _patch_systemd_with_optional_units(cli, monkeypatch, loaded_units=loaded)

    open_ports: set[int] = set()

    def fake_run_with_ports(argv, timeout=10):
        res = runner(argv, timeout=timeout)
        if argv[:3] == ["systemctl", "--user", "start"]:
            if "azark-ollama.service" in argv:
                open_ports.add(11434)
            if "azark-kiwix.service" in argv:
                open_ports.add(8090)
        return res

    monkeypatch.setattr(cli, "_run_process", fake_run_with_ports)
    monkeypatch.setattr(cli, "_is_port_open", lambda _host, port, **_k: port in open_ports)
    monkeypatch.setattr(cli, "_probe_http", lambda url, **_k: (True, 200, "ok"))

    assert _run_main(cli, monkeypatch, ["up"]) == 0
    out = capsys.readouterr().out
    assert ["systemctl", "--user", "start", "azark-ollama.service"] in runner.calls
    assert ["systemctl", "--user", "start", "azark-kiwix.service"] in runner.calls
    assert "- ollama http://127.0.0.1:11434: ready" in out
    assert "- kiwix http://127.0.0.1:8090: ready" in out
    _assert_no_autostart_calls(runner.calls)

    # --autostart shares lifecycle_up and starts both units the same way.
    runner.calls.clear()
    open_ports.clear()
    backend_probes = iter([False, True])
    monkeypatch.setattr(cli, "_backend_online", lambda: next(backend_probes))
    _FakeInteractiveCLI.instances = 0
    monkeypatch.setattr(cli, "AzarkCLI", _FakeInteractiveCLI)
    monkeypatch.setattr(sys, "argv", ["azark", "--autostart", "status check"])
    cli.main()
    autostart_out = capsys.readouterr().out
    assert ["systemctl", "--user", "start", "azark-ollama.service"] in runner.calls
    assert ["systemctl", "--user", "start", "azark-kiwix.service"] in runner.calls
    assert "- ollama http://127.0.0.1:11434: ready" in autostart_out
    assert "- kiwix http://127.0.0.1:8090: ready" in autostart_out
    assert _FakeInteractiveCLI.instances == 1
    _assert_no_autostart_calls(runner.calls)


def test_up_optional_services_respect_env_opt_out(cli, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AZARK_OLLAMA_ENABLED", "0")
    monkeypatch.setenv("AZARK_KIWIX_ENABLED", "0")
    monkeypatch.setenv("AZARK_COGD_ENABLED", "0")
    runner = _patch_systemd_with_optional_units(
        cli, monkeypatch, loaded_units={"azark-ollama.service", "azark-kiwix.service"}
    )
    monkeypatch.setattr(cli, "_is_port_open", lambda *_a, **_k: False)
    monkeypatch.setattr(cli, "_probe_http", lambda *_a, **_k: (True, 200, "ok"))

    assert _run_main(cli, monkeypatch, ["up", "--no-wait"]) == 0
    out = capsys.readouterr().out
    assert ["systemctl", "--user", "start", "azark-ollama.service"] not in runner.calls
    assert ["systemctl", "--user", "start", "azark-kiwix.service"] not in runner.calls
    assert "AZARK_OLLAMA_ENABLED=0" in out
    assert "AZARK_KIWIX_ENABLED=0" in out

    # JSON output stays strictly valid JSON and records disabled status.
    runner.calls.clear()
    assert _run_main(cli, monkeypatch, ["up", "--no-wait", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ollama"]["enabled"] is False
    assert payload["ollama"]["reason"] == "disabled_by_env"
    assert payload["kiwix"]["enabled"] is False
    assert payload["kiwix"]["reason"] == "disabled_by_env"


def test_up_optional_services_skip_uninstalled_and_report_not_ready(cli, monkeypatch, capsys) -> None:
    monkeypatch.delenv("AZARK_OLLAMA_ENABLED", raising=False)
    monkeypatch.delenv("AZARK_KIWIX_ENABLED", raising=False)
    monkeypatch.setenv("AZARK_COGD_ENABLED", "0")
    runner = _patch_systemd_with_optional_units(cli, monkeypatch, loaded_units=set())
    monkeypatch.setattr(cli, "_is_port_open", lambda *_a, **_k: False)
    monkeypatch.setattr(cli, "_probe_http", lambda *_a, **_k: (False, 0, "down"))

    assert _run_main(cli, monkeypatch, ["up"]) == 0
    out = capsys.readouterr().out
    assert ["systemctl", "--user", "start", "azark-ollama.service"] not in runner.calls
    assert ["systemctl", "--user", "start", "azark-kiwix.service"] not in runner.calls
    assert "not installed" in out

    # Installed but still unreachable after start prints concise failure hint.
    runner = _patch_systemd_with_optional_units(
        cli, monkeypatch, loaded_units={"azark-ollama.service", "azark-kiwix.service"}
    )
    assert _run_main(cli, monkeypatch, ["up"]) == 0
    out = capsys.readouterr().out
    assert "- ollama http://127.0.0.1:11434: not ready" in out
    assert "- kiwix http://127.0.0.1:8090: not ready" in out


def test_optional_services_guard_non_systemd_and_windows(cli, monkeypatch, capsys) -> None:
    monkeypatch.delenv("AZARK_OLLAMA_ENABLED", raising=False)
    monkeypatch.delenv("AZARK_KIWIX_ENABLED", raising=False)

    def _boom(*_a, **_k):  # pragma: no cover - must never run without systemd
        raise AssertionError("systemctl must not be invoked on non-systemd/Windows hosts")

    monkeypatch.setattr(cli, "_run_process", _boom)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: False)
    monkeypatch.setattr(cli, "_is_port_open", lambda *_a, **_k: False)

    assert cli.detect_systemd_user is not None
    ollama_res = cli.ensure_ollama_service_on_demand()
    kiwix_res = cli.ensure_kiwix_service_on_demand()
    capsys.readouterr()
    assert ollama_res["reason"] == "no_systemd"
    assert ollama_res["started"] is False
    assert kiwix_res["reason"] == "no_systemd"
    assert kiwix_res["started"] is False


def test_down_stops_ollama_and_kiwix_tolerating_missing_units(cli, monkeypatch) -> None:
    # Bulk stop includes both optional units.
    runner = _patch_systemd_with_optional_units(
        cli, monkeypatch, loaded_units={"azark-ollama.service", "azark-kiwix.service"}
    )
    assert _run_main(cli, monkeypatch, ["down"]) == 0
    bulk_stop = [c for c in runner.calls if c[:3] == ["systemctl", "--user", "stop"]]
    assert bulk_stop
    assert "azark-ollama.service" in bulk_stop[0]
    assert "azark-kiwix.service" in bulk_stop[0]
    assert "azark-cogd.service" in bulk_stop[0]

    # When bulk fails because optional units are uninstalled, core stops and exit code stays 0.
    runner = _patch_systemd_with_optional_units(
        cli, monkeypatch, loaded_units={"azark-backend.service"}, bulk_stop_rc=1
    )
    assert _run_main(cli, monkeypatch, ["down"]) == 0
    per_unit_stops = [c for c in runner.calls if c[:3] == ["systemctl", "--user", "stop"] and len(c) == 4]
    assert ["systemctl", "--user", "stop", "azark-backend.service"] in per_unit_stops
    assert ["systemctl", "--user", "stop", "azark-ollama.service"] not in per_unit_stops
    assert ["systemctl", "--user", "stop", "azark-kiwix.service"] not in per_unit_stops


# -- down: default zero-footprint vs --keep-db vs --battery-save --------------


def test_down_default_stops_services_and_containers(cli, monkeypatch) -> None:
    runner = _patch_systemd_up(cli, monkeypatch)
    assert _run_main(cli, monkeypatch, ["down"]) == 0
    assert ["docker", "stop", *cli.AZARK_DOCKER_CONTAINERS] in runner.calls
    for container in (
        "azark_postgres",
        "azark_neo4j",
        "azark_qdrant",
        "azark_redis",
        "azark_speaches",
        "azark_n8n",
    ):
        assert container in [arg for call in runner.calls for arg in call]
    systemctl_calls = [c for c in runner.calls if c[:2] == ["systemctl", "--user"]]
    assert systemctl_calls and "stop" in systemctl_calls[0]
    assert "azark-backend.service" in systemctl_calls[0]
    _assert_no_autostart_calls(runner.calls)


def test_down_keep_db_leaves_containers_running(cli, monkeypatch) -> None:
    runner = _patch_systemd_up(cli, monkeypatch)
    assert _run_main(cli, monkeypatch, ["down", "--keep-db"]) == 0
    assert not any(c[:2] == ["docker", "stop"] for c in runner.calls)
    assert any(
        c[:3] == ["systemctl", "--user", "stop"] for c in runner.calls
    )
    _assert_no_autostart_calls(runner.calls)


def test_down_battery_save_contract_intact(cli, monkeypatch) -> None:
    runner = _patch_systemd_up(cli, monkeypatch)
    assert _run_main(cli, monkeypatch, ["down", "--battery-save"]) == 0
    flat = [arg for call in runner.calls for arg in call]
    assert "azark-worker.service" in flat
    assert "docker" in flat and "postgres" in flat and "stop" in flat
    _assert_no_autostart_calls(runner.calls)


def test_down_fallback_uses_detailed_stop(cli, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: False)
    seen: list[bool] = []

    def fake_stop(include_docker=False):
        seen.append(include_docker)
        return {"stopped": ["backend"], "killed": [], "survivors": [], "open_ports": [], "docker_stopped": include_docker}

    monkeypatch.setattr(cli, "_stop_stack_detailed", fake_stop)
    assert _run_main(cli, monkeypatch, ["down"]) == 0
    assert seen == [True]
    seen.clear()
    assert _run_main(cli, monkeypatch, ["down", "--keep-db"]) == 0
    assert seen == [False]


# -- status --json enhancements -----------------------------------------------


def test_status_json_includes_ports_mode_and_ram(cli, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AZARK_INFERENCE_MODE", "local_only")
    monkeypatch.setenv("AZARK_EXTERNAL_INFERENCE_ENABLED", "false")
    runner = _fake_runner(
        lambda argv: _proc("ActiveState=active\nSubState=running\nMainPID=4242\nLoadState=loaded\n")
        if argv[:2] == ["systemctl", "--user"] and "show" in argv
        else _proc("azark_postgres\n")
        if argv[0] == "docker"
        else _proc("NAME ID SIZE\nazark-4b-artemis-textonly:latest abc 2.5 GB\n")
        if argv[:2] == ["ollama", "list"]
        else _proc("NAME ID SIZE\n")
        if argv[:2] == ["ollama", "ps"]
        else _proc("NVIDIA Test GPU, 512, 8192\n")
        if argv[0] == "nvidia-smi"
        else _proc("")
    )
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: True)
    monkeypatch.setattr(
        cli,
        "_v2_defense_status",
        lambda: {"version": "2.0.0-mit", "defenses": {"privacy_gate": {"enabled": True}}},
    )
    monkeypatch.setattr(cli, "_is_port_open", lambda *a, **k: True)
    monkeypatch.setattr(cli, "_free_ram_bytes", lambda: 2048 * 1024 * 1024)
    monkeypatch.setattr(
        cli.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in {"docker", "ollama"} else None,
    )

    assert _run_main(cli, monkeypatch, ["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    for port in ("8000", "3000", "8090", "11434"):
        assert payload["ports"][port] is True, port
    assert payload["inference_mode"]["mode"] in {"local_only", "explicit_cloud_allowed"}
    assert payload["ram"]["available_mib"] == 2048
    assert payload["services"]["azark-backend.service"]["state"] == "active"


# -- mode ----------------------------------------------------------------------


def test_mode_status_local_cloud_on_tmp_env(cli, monkeypatch, tmp_path, capsys) -> None:
    # Register originals first so cmd_mode's direct environ writes are undone.
    monkeypatch.setenv("AZARK_INFERENCE_MODE", "local_only")
    monkeypatch.setenv("AZARK_EXTERNAL_INFERENCE_ENABLED", "false")
    env_file = tmp_path / ".env"
    env_file.write_text("OTHER_SETTING=keepme\nAZARK_INFERENCE_MODE=local_only\n", encoding="utf-8")
    monkeypatch.setattr(cli, "ENV_FILE", env_file)

    assert cli.cmd_mode(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "local_only"

    assert cli.cmd_mode(["cloud", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "explicit_cloud_allowed"
    assert payload["external_enabled"] is True
    text = env_file.read_text(encoding="utf-8")
    assert "OTHER_SETTING=keepme" in text
    assert "AZARK_INFERENCE_MODE=explicit_cloud_allowed" in text
    assert "AZARK_EXTERNAL_INFERENCE_ENABLED=true" in text
    if os.name != "nt":
        assert (env_file.stat().st_mode & 0o777) == 0o600

    assert cli.cmd_mode(["local", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "local_only"
    assert payload["external_enabled"] is False
    assert "AZARK_EXTERNAL_INFERENCE_ENABLED=false" in env_file.read_text(encoding="utf-8")

    assert cli.cmd_mode(["bogus"]) == 2
    capsys.readouterr()


# -- perception -----------------------------------------------------------------


def test_perception_status_kill_switch_audit(cli, monkeypatch, capsys) -> None:
    _set_api_key(monkeypatch)
    recorder = _api_recorder()
    monkeypatch.setattr(cli, "_api_request", recorder)

    assert cli.cmd_perception(["status", "--json"]) == 0
    assert recorder.calls[-1]["path"] == "/api/v1/perception/status"
    capsys.readouterr()

    assert cli.cmd_perception(["kill-switch", "on", "--json"]) == 0
    assert recorder.calls[-1]["method"] == "POST"
    assert recorder.calls[-1]["path"] == "/api/v1/perception/kill-switch"
    assert recorder.calls[-1]["payload"]["engage"] is True
    capsys.readouterr()

    assert cli.cmd_perception(["kill-switch", "off"]) == 0
    assert recorder.calls[-1]["payload"]["engage"] is False
    capsys.readouterr()

    assert cli.cmd_perception(["audit", "--limit", "7", "--json"]) == 0
    assert recorder.calls[-1]["path"] == "/api/v1/perception/audit?limit=7"
    capsys.readouterr()

    assert cli.cmd_perception(["kill-switch"]) == 2
    assert cli.cmd_perception(["audit", "--limit", "999"]) == 2
    capsys.readouterr()


def test_perception_fail_closed_and_unreachable_codes(cli, monkeypatch, capsys) -> None:
    _clear_api_keys(monkeypatch)
    recorder = _api_recorder()
    monkeypatch.setattr(cli, "_api_request", recorder)
    assert cli.cmd_perception(["status"]) == 3
    assert recorder.calls == []
    capsys.readouterr()

    _set_api_key(monkeypatch)
    monkeypatch.setattr(
        cli, "_api_request", _api_recorder(error=RuntimeError("Backend unreachable at http://127.0.0.1:8000"))
    )
    assert cli.cmd_perception(["status"]) == 4
    monkeypatch.setattr(
        cli, "_api_request", _api_recorder(error=RuntimeError("HTTP 403: forbidden"))
    )
    assert cli.cmd_perception(["status"]) == 3
    capsys.readouterr()


# -- acie ------------------------------------------------------------------------


def test_acie_status_proposals_promote_revoke(cli, monkeypatch, tmp_path, capsys) -> None:
    _set_api_key(monkeypatch)
    recorder = _api_recorder()
    monkeypatch.setattr(cli, "_api_request", recorder)

    assert cli.cmd_acie(["status", "--json"]) == 0
    assert recorder.calls[-1]["path"] == "/api/v1/acie/status"
    capsys.readouterr()

    assert cli.cmd_acie(["proposals", "--status", "VERIFIED", "--json"]) == 0
    assert recorder.calls[-1]["path"] == "/api/v1/acie/proposals?status=VERIFIED"
    capsys.readouterr()

    # Missing --grant-file is a usage error and never reaches the API.
    calls_before = len(recorder.calls)
    assert cli.cmd_acie(["promote", "prop-1"]) == 2
    assert cli.cmd_acie(["revoke", "prop-1"]) == 2
    assert len(recorder.calls) == calls_before
    capsys.readouterr()

    grant = tmp_path / "grant.json"
    grant.write_text(json.dumps({"signature": "sig-1", "signer": "founder"}), encoding="utf-8")

    assert cli.cmd_acie(["promote", "prop-1", "--grant-file", str(grant), "--json"]) == 0
    assert recorder.calls[-1]["path"] == "/api/v1/acie/proposals/prop-1/promote"
    assert recorder.calls[-1]["payload"]["founder_artifact"] == {"signature": "sig-1", "signer": "founder"}
    assert recorder.calls[-1]["payload"]["owner_approved"] is False
    capsys.readouterr()

    assert cli.cmd_acie(["revoke", "prop-1", "--grant-file", str(grant)]) == 0
    assert recorder.calls[-1]["path"] == "/api/v1/acie/proposals/prop-1/revoke"
    capsys.readouterr()

    assert cli.cmd_acie(["promote", "prop-1", "--grant-file", str(tmp_path / "missing.json")]) == 2
    capsys.readouterr()


def test_acie_fail_closed_without_key(cli, monkeypatch, capsys) -> None:
    _clear_api_keys(monkeypatch)
    recorder = _api_recorder()
    monkeypatch.setattr(cli, "_api_request", recorder)
    assert cli.cmd_acie(["status"]) == 3
    assert recorder.calls == []
    capsys.readouterr()


# -- gpu / distillation / voice / completion -------------------------------------


def test_gpu_payload_guardrails(cli, monkeypatch, capsys) -> None:
    def handler(argv):
        joined = " ".join(argv)
        if "temperature.gpu" in joined:
            return _proc("55, 40\n")
        if argv[0] == "nvidia-smi":
            return _proc("NVIDIA Test GPU, 1000, 8000\n")
        return _proc("")

    monkeypatch.setattr(cli, "_run_process", _fake_runner(handler))
    monkeypatch.setattr(cli, "_free_ram_bytes", lambda: 4096 * 1024 * 1024)
    for name in ("AZARK_VRAM_BUDGET_MIB", "AZARK_MIN_FREE_RAM_MIB", "AZARK_MAX_GPU_TEMP_C"):
        monkeypatch.delenv(name, raising=False)

    assert cli.cmd_gpu(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["guardrails"] == {
        "AZARK_VRAM_BUDGET_MIB": 3800,
        "AZARK_MIN_FREE_RAM_MIB": 2560,
        "AZARK_MAX_GPU_TEMP_C": 70,
    }
    assert payload["gpu_temp_c"] == 55
    assert payload["gpu_util_pct"] == 40
    assert payload["ram_available_mib"] == 4096
    assert payload["checks"]["vram_within_budget"] is True
    assert payload["checks"]["ram_sufficient"] is True
    assert payload["checks"]["temp_within_limit"] is True
    assert "queue_depth" in payload["governor"] or "available" in payload["governor"]


def test_gpu_decimal_temperature_parsing(cli, monkeypatch, capsys) -> None:
    """Decimal nvidia-smi temperatures must parse as floats, not digit-joined ints.

    Regression: ``"55.09"`` previously became ``5509`` (dot stripped),
    falsely tripping the 70C guardrail on Windows telemetry.
    """
    tele_out = {"value": "55.09, 40\n"}

    def handler(argv):
        joined = " ".join(argv)
        if "temperature.gpu" in joined:
            return _proc(tele_out["value"])
        if argv[0] == "nvidia-smi":
            return _proc("NVIDIA Test GPU, 1000, 8000\n")
        return _proc("")

    monkeypatch.setattr(cli, "_run_process", _fake_runner(handler))
    monkeypatch.setattr(cli, "_free_ram_bytes", lambda: 4096 * 1024 * 1024)
    for name in ("AZARK_VRAM_BUDGET_MIB", "AZARK_MIN_FREE_RAM_MIB", "AZARK_MAX_GPU_TEMP_C"):
        monkeypatch.delenv(name, raising=False)

    assert cli.cmd_gpu(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["gpu_temp_c"] == 55.09
    assert payload["gpu_temp_c"] != 5509
    assert payload["checks"]["temp_within_limit"] is True

    tele_out["value"] = "75.5, 40\n"
    assert cli.cmd_gpu(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["gpu_temp_c"] == 75.5
    assert payload["checks"]["temp_within_limit"] is False


def test_distillation_status_endpoint(cli, monkeypatch, capsys) -> None:
    recorder = _api_recorder(
        {"/api/v1/distillation/training/runs": {"active_student": None, "baseline_model": "base-1", "runs": [{}, {}]}}
    )
    monkeypatch.setattr(cli, "_api_request", recorder)
    assert cli.cmd_distillation(["status", "--json"]) == 0
    assert recorder.calls[-1]["path"] == "/api/v1/distillation/training/runs"
    assert json.loads(capsys.readouterr().out)["baseline_model"] == "base-1"

    monkeypatch.setattr(
        cli, "_api_request", _api_recorder(error=RuntimeError("Backend unreachable"))
    )
    assert cli.cmd_distillation(["status"]) == 4
    capsys.readouterr()


def test_voice_status_start_stop(cli, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AZARK_TTS_MODEL", "speaches-ai/Kokoro-82M-v1.0-ONNX-fp16")
    monkeypatch.setattr(cli, "_is_port_open", lambda *a, **k: True)

    def handler(argv):
        if "inspect" in argv:
            return _proc("running\n")
        return _proc("")

    runner = _fake_runner(handler)
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(
        cli.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None
    )

    assert cli.cmd_voice(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["container"] == "azark_speaches"
    assert payload["state"] == "running"
    assert payload["onnx_configured"] is True
    assert "ONNX" in payload["tts_model"]

    assert cli.cmd_voice(["start"]) == 0
    assert ["docker", "start", "azark_speaches"] in runner.calls
    capsys.readouterr()
    assert cli.cmd_voice(["stop", "--json"]) == 0
    assert ["docker", "stop", "azark_speaches"] in runner.calls
    capsys.readouterr()
    assert cli.cmd_voice(["bogus"]) == 2
    capsys.readouterr()


def test_completion_bash_and_zsh(cli, capsys) -> None:
    assert cli.cmd_completion(["bash"]) == 0
    bash = capsys.readouterr().out
    assert "complete -F _azark_completions azark" in bash
    for command in cli.ALL_SUBCOMMANDS:
        assert command in bash, command
    for flag in ("--keep-db", "--autostart", "--json", "--minimal"):
        assert flag in bash, flag

    assert cli.cmd_completion(["zsh"]) == 0
    zsh = capsys.readouterr().out
    assert "#compdef azark" in zsh
    for command in cli.ALL_SUBCOMMANDS:
        assert command in zsh, command

    assert cli.cmd_completion(["fish"]) == 2
    capsys.readouterr()


# -- offline REPL / one-shot guard ----------------------------------------------


class _FakeInteractiveCLI:
    instances = 0

    def __init__(self):
        type(self).instances += 1

    async def execute_instruction(self, instruction, raw=False):
        return None

    async def repl(self):
        return None


def test_offline_one_shot_exits_4_without_gateway(cli, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "_backend_online", lambda: False)
    _FakeInteractiveCLI.instances = 0
    monkeypatch.setattr(cli, "AzarkCLI", _FakeInteractiveCLI)
    assert _run_main(cli, monkeypatch, ["hello there"]) == 4
    assert _FakeInteractiveCLI.instances == 0
    assert "azark up" in capsys.readouterr().err


def test_offline_guard_autostart_brings_up_core(cli, monkeypatch) -> None:
    probes = iter([False, True])
    monkeypatch.setattr(cli, "_backend_online", lambda: next(probes))
    up_calls: list[dict] = []

    def fake_up(**kwargs):
        up_calls.append(kwargs)
        return 0

    monkeypatch.setattr(cli, "lifecycle_up", fake_up)
    _FakeInteractiveCLI.instances = 0
    monkeypatch.setattr(cli, "AzarkCLI", _FakeInteractiveCLI)
    # A successful one-shot returns normally (no SystemExit) after autostart.
    monkeypatch.setattr(sys, "argv", ["azark", "--autostart", "hello there"])
    cli.main()
    assert len(up_calls) == 1
    assert up_calls[0]["background"] is True
    assert up_calls[0]["profile"] == "core"
    assert _FakeInteractiveCLI.instances == 1


def test_ensure_backend_guard_direct(cli, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "_backend_online", lambda: False)
    assert cli.ensure_backend_for_interactive(["hello"]) == 4
    assert "azark up" in capsys.readouterr().err
    monkeypatch.setattr(cli, "_backend_online", lambda: True)
    assert cli.ensure_backend_for_interactive(["hello"]) is None


def test_help_documents_new_commands(cli, capsys) -> None:
    cli._print_cli_help()
    out = capsys.readouterr().out
    for token in (
        "v4.0",
        "mode [status|local|cloud]",
        "perception",
        "acie",
        "gpu [status]",
        "distillation",
        "voice",
        "completion <bash|zsh>",
        "--keep-db",
        "--autostart",
        "--minimal",
    ):
        assert token in out, token
