"""Offline tests for the v2.0 AZARK CLI (systemd lifecycle, defense matrix,
doctor, mission/nightly/skills/memory/code, clean REPL + shutdown).

All host interactions (systemctl/docker/ollama/nvidia-smi/tailscale) are
mocked through the CLI module's ``_run_process`` seam; no live service,
container, or daemon is touched.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
CLI_PATH = BACKEND_ROOT / "azark_cli.py"


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("azark_cli_under_test", CLI_PATH)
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


def _fake_defense_status() -> dict:
    return {
        "version": "2.0.0-mit",
        "defenses": {
            "mcp_hash_pinning": {"enabled": True, "mode": "tofu", "pinned_count": 0},
            "privacy_gate": {"enabled": True, "d3_egress_blocked": True, "egress_mode": "LOCAL_ONLY"},
            "ifc_policy_gate": {"enabled": True, "active_engine": "FlowEngine"},
            "flowsh_sandbox": {"enabled": True, "bwrap_available": True},
            "living_memory": {
                "bitemporal_enabled": True,
                "amemguard_enabled": True,
                "retrieval_acl_enabled": True,
            },
            "skill_router": {"enabled": True, "max_active_skills": 3, "meta_skill_compiler": True},
            "nightly_evolution": {"enabled": False, "mode": "dry_run", "sleep_gate_ready": True},
        },
    }


def _status_runner_handler(argv):
    if argv[:2] == ["systemctl", "--user"] and "show" in argv:
        return _proc("ActiveState=active\nSubState=running\nMainPID=4242\nLoadState=loaded\n")
    if argv[0] == "docker":
        return _proc("azark-postgres\nazark-qdrant\n")
    if argv[:2] == ["ollama", "list"]:
        return _proc(
            "NAME                          ID    SIZE\n"
            "azark-4b-artemis-textonly:latest abc 2.5 GB\n"
            "qwen2.5-coder:2b            def 1.4 GB\n"
        )
    if argv[:2] == ["ollama", "ps"]:
        return _proc("NAME                          ID    SIZE\nazark-4b-artemis-textonly:latest abc 2.5 GB\n")
    if argv[0] == "nvidia-smi":
        return _proc("NVIDIA Test GPU, 1024 MiB, 8192 MiB\n")
    if argv[0] == "tailscale":
        return _proc("{}")
    return _proc("")


# -- systemd detection + lifecycle delegation ---------------------------------


def test_detect_systemd_user_linux_windows_and_missing(cli) -> None:
    runner = _fake_runner(lambda argv: _proc("running\n"))
    assert (
        cli.detect_systemd_user(
            platform_name="linux", runner=runner, which=lambda name: "/usr/bin/systemctl"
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
    degraded = _fake_runner(lambda argv: _proc("degraded\n", returncode=1))
    assert (
        cli.detect_systemd_user(
            platform_name="linux",
            runner=degraded,
            which=lambda name: "/usr/bin/systemctl",
        )
        is True
    )


def test_lifecycle_command_generation_battery_and_resume(cli) -> None:
    down = cli.lifecycle_commands("down")
    assert down == [cli.build_systemctl_argv("stop", cli.SYSTEMD_ALL_UNITS)]
    assert "azark-worker.service" in down[0]
    assert "azark-nightly.timer" in down[0]

    battery = cli.battery_save_commands()
    assert battery[0][:3] == ["systemctl", "--user", "stop"]
    assert "azark-worker.service" in battery[0]
    assert battery[1][:4] == ["docker", "compose", "-f", battery[1][3]]
    assert "stop" in battery[1] and "postgres" in battery[1]

    resume = cli.resume_commands()
    assert resume[0][:3] == ["systemctl", "--user", "start"]
    assert "up" in resume[1] and "-d" in resume[1]


def test_main_up_down_delegate_to_systemd_user(cli, monkeypatch, capsys) -> None:
    runner = _fake_runner(lambda argv: _proc(""))
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: True)

    def _boom(*args, **kwargs):  # raw PID killing must not happen under systemd
        raise AssertionError("raw PID stop path used despite systemd delegation")

    monkeypatch.setattr(cli, "_stop_stack_detailed", _boom)

    assert _run_main(cli, monkeypatch, ["down"]) == 0
    flat = [arg for call in runner.calls for arg in call]
    assert "systemctl" in flat and "stop" in flat
    assert "azark-worker.service" in flat and "azark-nightly.timer" in flat

    runner.calls.clear()
    assert _run_main(cli, monkeypatch, ["up"]) == 0
    flat = [arg for call in runner.calls for arg in call]
    assert "start" in flat and "azark-backend.service" in flat

    runner.calls.clear()
    assert _run_main(cli, monkeypatch, ["down", "--battery-save"]) == 0
    flat = [arg for call in runner.calls for arg in call]
    assert "azark-worker.service" in flat and "docker" in flat and "postgres" in flat

    runner.calls.clear()
    assert _run_main(cli, monkeypatch, ["up", "--resume"]) == 0
    flat = [arg for call in runner.calls for arg in call]
    assert "start" in flat and "up" in flat


def test_main_up_falls_back_without_systemd(cli, monkeypatch) -> None:
    runner = _fake_runner(lambda argv: _proc(""))
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: False)
    seen: dict = {}

    def fake_fullstack(background=False):
        seen["background"] = background
        return 0

    monkeypatch.setattr(cli, "run_fullstack_stack", fake_fullstack)
    assert _run_main(cli, monkeypatch, ["up"]) == 0
    assert seen == {"background": False}
    assert not any(call and call[0] == "systemctl" for call in runner.calls)


# -- status --json / human matrix ----------------------------------------------


def test_status_json_and_human_matrix(cli, monkeypatch, capsys) -> None:
    runner = _fake_runner(_status_runner_handler)
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(cli, "detect_systemd_user", lambda: True)
    monkeypatch.setattr(cli, "_v2_defense_status", _fake_defense_status)
    monkeypatch.setattr(cli, "_is_port_open", lambda *a, **k: True)
    monkeypatch.setattr(
        cli.shutil, "which", lambda name: f"/usr/bin/{name}" if name in {"docker", "ollama"} else None
    )

    assert _run_main(cli, monkeypatch, ["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    for unit in (*cli.SYSTEMD_USER_SERVICES, *cli.SYSTEMD_TIMER_UNITS):
        assert payload["services"][unit]["state"] == "active", unit
    assert payload["services"]["azark-worker.service"]["main_pid"] == 4242
    assert payload["defenses"] == _fake_defense_status()["defenses"]
    assert payload["defense_status"]["version"] == "2.0.0-mit"
    assert payload["ollama"]["has_artemis_4b"] is True
    assert payload["ollama"]["active_4b"] is True
    assert payload["gpu"]["available"] is True
    assert payload["gpu"]["used_mib"] == 1024
    assert "azark-postgres" in payload["docker"]["running"]

    assert _run_main(cli, monkeypatch, ["status"]) == 0
    human = capsys.readouterr().out
    assert "azark-worker.service" in human
    assert "azark-nightly.timer" in human
    assert "Defense Matrix" in human


# -- doctor --json ---------------------------------------------------------------


def test_doctor_json_checks(cli, monkeypatch, tmp_path, capsys) -> None:
    runner = _fake_runner(_status_runner_handler)
    monkeypatch.setattr(cli, "_run_process", runner)
    monkeypatch.setattr(
        cli.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in {"bwrap", "tailscale", "ollama", "docker"} else None,
    )
    monkeypatch.setenv("OLLAMA_FLASH_ATTENTION", "1")
    monkeypatch.setenv("OLLAMA_KV_CACHE_TYPE", "q8_0")
    monkeypatch.setenv("OLLAMA_NUM_PARALLEL", "1")
    monkeypatch.setenv("AZARK_MCP_TOOL_PINS_PATH", str(tmp_path / "missing-pins.json"))

    assert _run_main(cli, monkeypatch, ["doctor", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    by_id = {item["id"]: item for item in payload["checks"]}
    assert by_id["bwrap"]["status"] == "PASS"
    assert by_id["ollama_env"]["status"] == "PASS"
    assert by_id["artemis_4b_model"]["status"] == "PASS"
    assert by_id["mcp_pins"]["status"] == "WARN"  # missing file: TOFU creates on first use
    assert by_id["tailscale"]["status"] == "PASS"
    assert "disk" in by_id and "ram" in by_id
    for item in payload["checks"]:
        if item["status"] != "PASS":
            assert item["hint"] or item["id"] in {"ram", "disk"}, item

    monkeypatch.delenv("OLLAMA_KV_CACHE_TYPE")
    degraded = cli.collect_doctor_payload()
    degraded_by_id = {item["id"]: item for item in degraded["checks"]}
    assert degraded_by_id["ollama_env"]["status"] == "WARN"
    assert degraded_by_id["ollama_env"]["hint"]


# -- defense status / repin -------------------------------------------------------


def test_defense_status_json_and_repin_requires_explicit_yes(
    cli, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(cli, "_v2_defense_status", _fake_defense_status)

    class _FakeStore:
        def __init__(self):
            self._pins = {}
            self.saved = False
            self.removed = []

        def list_pins(self):
            return {}

        def get_pin(self, server, tool):
            return self._pins.get((server, tool))

        def remove_pin(self, server, tool):
            self.removed.append((server, tool))
            return self._pins.pop((server, tool), None) is not None

        def _save_locked(self):
            self.saved = True

    store = _FakeStore()
    monkeypatch.setattr(cli, "_mcp_pin_store", lambda: store)

    assert _run_main(cli, monkeypatch, ["defense", "status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ifc_policy_gate"]["active_engine"] == "FlowEngine"
    assert payload["privacy_gate"]["d3_egress_blocked"] is True
    assert payload["living_memory"]["amemguard_enabled"] is True

    assert cli.cmd_defense(["repin", "srv", "tool"]) == 2
    assert store._pins == {} and store.saved is False

    assert cli.cmd_defense(["repin", "srv", "tool", "--yes", "--digest", "a" * 64]) == 0
    assert store._pins[("srv", "tool")].digest == "a" * 64
    assert store.saved is True


# -- nightly / mission / skills / memory / code ----------------------------------


def test_nightly_dry_run_preview_and_refusal(cli, monkeypatch, capsys) -> None:
    fake_gate = SimpleNamespace(
        evaluate=lambda: SimpleNamespace(allowed=False, reasons=["on_battery_power"])
    )
    monkeypatch.delenv("AZARK_NIGHTLY_EVOLUTION_ENABLED", raising=False)
    assert cli.cmd_nightly(["--dry-run", "--json"], sleep_gate=fake_gate) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["sleep_gate"]["allowed"] is False
    assert payload["sleep_gate"]["reasons"] == ["on_battery_power"]

    # Executing without the enable env is refused fail-closed.
    assert cli.cmd_nightly([], sleep_gate=fake_gate) == 2
    capsys.readouterr()  # drain human preview before the JSON main() run

    monkeypatch.setattr(
        cli,
        "_nightly_preview",
        lambda sleep_gate=None: {
            "dry_run": True,
            "enabled": False,
            "mode": "dry_run",
            "sleep_gate": {"ready": True, "allowed": True, "reasons": []},
        },
    )
    assert _run_main(cli, monkeypatch, ["nightly", "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["sleep_gate"]["allowed"] is True


def test_mission_list_enqueue_status_json(cli, monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setenv("AZARK_MISSION_QUEUE_PATH", str(tmp_path / "mission_queue.json"))
    assert _run_main(cli, monkeypatch, ["mission", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 0

    assert (
        _run_main(
            cli,
            monkeypatch,
            ["mission", "enqueue", "--json", "--target", "math_ops.py", "Add", "helper"],
        )
        == 0
    )
    enqueued = json.loads(capsys.readouterr().out)
    assert enqueued["state"] == "QUEUED"
    assert enqueued["goal"] == "Add helper"

    assert _run_main(cli, monkeypatch, ["mission", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["count"] == 1
    assert listed["tasks"][0]["id"] == enqueued["id"]


def test_skills_memory_and_code_surface(cli, monkeypatch, capsys) -> None:
    from core.skills.loader import SkillDefinition, SkillRegistry

    registry = SkillRegistry([])
    registry._skills = {
        "demo_skill": SkillDefinition(
            name="demo_skill",
            description="demo",
            tiers=["agent"],
            domains=["general"],
            triggers=["needle"],
            priority=80,
            phase="implementation",
            conflict_group="demo-group",
            body="needle guidance",
        )
    }
    monkeypatch.setattr(cli, "_default_skill_registry", lambda: registry)
    assert cli.cmd_skills(["list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["skills"][0]["phase"] == "implementation"
    assert listed["skills"][0]["conflict_group"] == "demo-group"
    assert listed["max_active"] == 3

    assert cli.cmd_skills(["compile", "--json", "needle"]) == 0
    compiled = json.loads(capsys.readouterr().out)
    assert compiled["skill_names"] == ["demo_skill"]
    assert len(compiled["cache_key"]) == 64

    monkeypatch.setattr(cli, "_v2_defense_status", _fake_defense_status)
    assert cli.cmd_memory(["status", "--json"]) == 0
    memory = json.loads(capsys.readouterr().out)
    assert memory["living_memory"]["bitemporal_enabled"] is True
    assert memory["retrieval_acl_enabled"] is True

    monkeypatch.setattr(
        cli.shutil,
        "which",
        lambda name: "/fake/opencode" if name == "opencode" else None,
    )
    assert cli.cmd_code(["--dry-run"]) == 0
    assert "/fake/opencode" in capsys.readouterr().out


# -- REPL: clean replies, raw route inspection, clean shutdown --------------------


def test_extract_human_reply_never_dumps_routing_json(cli) -> None:
    assert cli._extract_human_reply({"response": "  hello there  "}) == "hello there"
    assert cli._extract_human_reply({"summary": "done"}) == "done"
    rawish = {"intent_classification": "browse", "recommended_model_tier": "deep"}
    clean = cli._extract_human_reply(rawish)
    assert "{" not in clean
    assert "intent_classification" not in clean
    assert "route" in clean
    assert cli._extract_human_reply(None).startswith("I received")


def test_execute_instruction_clean_vs_raw(cli, capsys) -> None:
    class _FakeGateway:
        async def submit(self, instruction, context_data=None):
            return {
                "status": "ok",
                "results": [
                    {
                        "output": {
                            "intent_classification": "browse",
                            "recommended_model_tier": "deep",
                        }
                    }
                ],
            }

    fake_cli = cli.AzarkCLI.__new__(cli.AzarkCLI)
    fake_cli.gateway = _FakeGateway()

    asyncio.run(fake_cli.execute_instruction("hi"))
    clean_out = capsys.readouterr().out
    assert "intent_classification" not in clean_out
    assert "route" in clean_out

    asyncio.run(fake_cli.execute_instruction("hi", raw=True))
    raw_out = capsys.readouterr().out
    assert "intent_classification" in raw_out


def test_clean_shutdown_closes_transports_without_loop_errors(cli, capsys) -> None:
    class _FakeTransport:
        def __init__(self):
            self.closed = False

        async def close(self):
            self.closed = True

    transport = _FakeTransport()
    gateway = SimpleNamespace(
        transport=transport,
        providers=[SimpleNamespace(transport=transport)],
    )
    fake_cli = SimpleNamespace(gateway=gateway)

    async def _noop() -> None:
        return None

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        asyncio.run(cli._run_cli_coro(_noop(), fake_cli))

    assert transport.closed is True
    loop_errors = [str(w.message) for w in caught if "Event loop is closed" in str(w.message)]
    assert loop_errors == []
    captured = capsys.readouterr()
    assert "Event loop is closed" not in captured.out
    assert "Event loop is closed" not in captured.err
