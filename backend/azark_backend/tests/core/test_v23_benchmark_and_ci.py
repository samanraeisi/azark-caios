from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from scripts.benchmark_edge_4b_live import (
    collect_gpu_metrics,
    main,
    parse_contexts,
    parse_nvidia_smi_csv,
    parse_ollama_ps,
    run_benchmark,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
REQUIRED_OFFLINE_SUITES = (
    "backend/azark_backend/tests/core/test_v12_durable_loop.py",
    "backend/azark_backend/tests/core/test_v15_learning_skill_compiler.py",
    "backend/azark_backend/tests/core/test_v15_nightly_evolution.py",
    "backend/azark_backend/tests/core/test_v20_live_wiring.py",
    "backend/azark_backend/tests/core/test_v20_distillation_4b.py",
    "backend/azark_backend/tests/core/test_v20_edge_4b_routing.py",
    "backend/azark_backend/tests/core/test_azark_cli_v2.py",
    "backend/azark_backend/tests/core/test_v21_audit_p1_remediation.py",
    "backend/azark_backend/tests/core/test_v21_frontend_redesign_pipeline.py",
    "backend/azark_backend/tests/core/test_v21_redesign_api.py",
    "backend/azark_backend/tests/core/test_v22_unified_gpu_governor.py",
    "backend/azark_backend/tests/core/test_v23_benchmark_and_ci.py",
    "backend/azark_backend/tests/security/test_v12_privacy_gate.py",
    "backend/azark_backend/tests/security/test_v12_founder_sandbox.py",
    "backend/azark_backend/tests/security/test_v15_living_memory.py",
    "backend/azark_backend/tests/security/test_v20_ifc_policy_gate.py",
    "backend/azark_backend/tests/security/test_v20_flowsh_shell_ifc.py",
    "backend/azark_backend/tests/security/test_v20_amemguard.py",
    "backend/azark_backend/tests/security/test_v21_mcp_colab_and_memory_gateway.py",
    "backend/azark_backend/tests/security/test_v22_bitemporal_persistence.py",
)


def test_ci_workflow_has_all_offline_suites_on_ubuntu_and_windows():
    workflow = yaml.safe_load(
        (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    backend_job = workflow["jobs"]["backend-cross-platform"]
    assert backend_job["strategy"]["matrix"]["os"] == ["ubuntu-latest", "windows-latest"]
    run_step = next(
        step for step in backend_job["steps"] if step.get("name") == "Run offline backend and voice tests"
    )
    for relative_path in REQUIRED_OFFLINE_SUITES:
        assert relative_path in run_step["run"]
        assert (REPOSITORY_ROOT / relative_path).is_file()
    assert "check_oss_hygiene.py" in str(backend_job["steps"])
    assert "frontend-check" in workflow["jobs"]


def test_nvidia_smi_parser_and_portable_fallback():
    metrics = parse_nvidia_smi_csv("NVIDIA GeForce RTX 2050, 3072, 67, 42.5\n")
    assert metrics == {
        "available": True,
        "gpu_name": "NVIDIA GeForce RTX 2050",
        "memory_used_mib": 3072.0,
        "temperature_c": 67.0,
        "power_draw_w": 42.5,
    }

    called = []

    def command_runner(command, **kwargs):
        called.append(command)
        return SimpleNamespace(stdout="RTX 2050, 1024, 55, 20.0\n")

    probed = collect_gpu_metrics(
        command_runner=command_runner,
        executable_lookup=lambda _name: "nvidia-smi",
    )
    assert probed["memory_used_mib"] == 1024
    assert called[0][1] == "--query-gpu=name,memory.used,temperature.gpu,power.draw"
    assert collect_gpu_metrics(executable_lookup=lambda _name: None)["available"] is False


def test_ollama_ps_parser_reports_full_gpu_and_cpu_offload():
    parsed = parse_ollama_ps(
        "NAME ID SIZE PROCESSOR CONTEXT UNTIL\n"
        "azark-4b-artemis-textonly:latest abc 2.5 GB 100% GPU 32768 4m\n"
        "partial-model def 1.0 GB 35%/65% CPU/GPU 8192 3m\n"
        "cpu-model ghi 1.0 GB 100% CPU 4096 2m\n"
    )
    entries = parsed["entries"]
    assert entries[0]["gpu_percent"] == 100
    assert entries[0]["cpu_percent"] == 0
    assert entries[1]["gpu_percent"] == 65
    assert entries[1]["cpu_percent"] == 35
    assert entries[2]["gpu_percent"] == 0
    assert entries[2]["cpu_percent"] == 100


def _mocked_benchmark(*, gpu_samples=None, ps_output=None, responses=None):
    gpu_values = list(
        gpu_samples
        or [
            {"available": True, "gpu_name": "Test GPU", "memory_used_mib": 1600, "temperature_c": 55, "power_draw_w": 20},
            {"available": True, "memory_used_mib": 1800, "temperature_c": 61, "power_draw_w": 35},
            {"available": True, "memory_used_mib": 1900, "temperature_c": 63, "power_draw_w": 40},
            {"available": True, "memory_used_mib": 2000, "temperature_c": 65, "power_draw_w": 42},
            {"available": True, "memory_used_mib": 2100, "temperature_c": 66, "power_draw_w": 44},
            {"available": True, "memory_used_mib": 2200, "temperature_c": 68, "power_draw_w": 45},
        ]
    )
    response_values = list(
        responses
        or [
            {"response": '{"tool_calls":[{"name":"lookup_weather","arguments":{"city":"Tehran"}}]}', "eval_count": 8, "eval_duration": 1_000_000_000},
            {"response": '{"language":"fa"}', "eval_count": 2, "eval_duration": 1_000_000_000},
            {"response": '{"language":"en"}', "eval_count": 2, "eval_duration": 1_000_000_000},
            {"response": "context ok", "prompt_eval_count": 8192, "eval_count": 8, "eval_duration": 2_000_000_000},
            {"response": "context ok", "prompt_eval_count": 32768, "eval_count": 8, "eval_duration": 2_000_000_000},
        ]
    )
    payloads = []

    def post_json(url, payload, timeout_s):
        assert url == "http://127.0.0.1:11434/api/generate"
        assert timeout_s > 0
        payloads.append(payload)
        return response_values.pop(0)

    def gpu_probe():
        return gpu_values.pop(0)

    ps_report = parse_ollama_ps(
        ps_output
        or "NAME ID SIZE PROCESSOR CONTEXT UNTIL\n"
        "azark-4b-artemis-textonly:latest abc 2.5 GB 100% GPU 32768 4m\n"
    )
    report = run_benchmark(
        model="azark-4b-artemis-textonly:latest",
        contexts=(8192, 32768),
        gpu_probe=gpu_probe,
        ollama_ps_reader=lambda: ps_report,
        post_json=post_json,
        clock=iter(range(100)).__next__,
    )
    return report, payloads


def test_live_benchmark_verdicts_json_thermal_vram_and_cpu_split():
    report, payloads = _mocked_benchmark()
    assert report["hardware_fit_verdict"] == "PASS_4GB_GPU"
    assert report["gpu"]["baseline_vram_mib"] == 1600
    assert report["gpu"]["peak_vram_mib"] == 2200
    assert report["gpu"]["peak_temperature_c"] == 68
    assert report["thermal_status"] == "IDEAL"
    assert report["gpu_split"]["gpu_percent"] == 100
    assert all(probe["passed"] for probe in report["probes"])
    assert payloads[0]["think"] is False
    assert payloads[0]["format"]["required"] == ["tool_calls"]
    assert [payload["options"]["num_ctx"] for payload in payloads[-2:]] == [8192, 32768]
    assert report["probes"][-1]["tokens_per_second"] == 4

    offloaded, _ = _mocked_benchmark(
        ps_output=(
            "NAME ID SIZE PROCESSOR CONTEXT UNTIL\n"
            "azark-4b-artemis-textonly:latest abc 2.5 GB 40%/60% CPU/GPU 32768 4m\n"
        )
    )
    assert offloaded["hardware_fit_verdict"] == "WARN_CPU_OFFLOAD"
    assert offloaded["gpu_split"]["cpu_percent"] == 40

    warm, _ = _mocked_benchmark(
        gpu_samples=[
            {"available": True, "gpu_name": "Test GPU", "memory_used_mib": 1600, "temperature_c": 75, "power_draw_w": 20},
            *[
                {"available": True, "memory_used_mib": 1800, "temperature_c": 75, "power_draw_w": 35}
                for _ in range(5)
            ],
        ]
    )
    assert warm["hardware_fit_verdict"] == "PASS_4GB_GPU"
    assert warm["thermal_status"] == "PASS"

    hot, _ = _mocked_benchmark(
        gpu_samples=[
            {"available": True, "gpu_name": "Test GPU", "memory_used_mib": 1600, "temperature_c": 80, "power_draw_w": 20},
            *[
                {"available": True, "memory_used_mib": 1800, "temperature_c": 70, "power_draw_w": 35}
                for _ in range(5)
            ],
        ]
    )
    assert hot["hardware_fit_verdict"] == "FAIL_THERMAL_OR_SCHEMA"
    assert hot["thermal_status"] == "FAIL"

    over_vram, _ = _mocked_benchmark(
        gpu_samples=[
            {"available": True, "gpu_name": "Test GPU", "memory_used_mib": 1600, "temperature_c": 60, "power_draw_w": 20},
            *[
                {"available": True, "memory_used_mib": 4200, "temperature_c": 65, "power_draw_w": 35}
                for _ in range(5)
            ],
        ]
    )
    assert over_vram["hardware_fit_verdict"] == "FAIL_THERMAL_OR_SCHEMA"
    assert over_vram["gpu"]["peak_vram_mib"] == 4200

    at_vram_limit, _ = _mocked_benchmark(
        gpu_samples=[
            {"available": True, "gpu_name": "Test GPU", "memory_used_mib": 1600, "temperature_c": 60, "power_draw_w": 20},
            *[
                {"available": True, "memory_used_mib": 4096, "temperature_c": 65, "power_draw_w": 35}
                for _ in range(5)
            ],
        ]
    )
    assert at_vram_limit["hardware_fit_verdict"] == "PASS_4GB_GPU"

    invalid_json, _ = _mocked_benchmark(
        responses=[
            {"response": '{"tool_calls":[]}', "eval_count": 1, "eval_duration": 1_000_000_000},
            {"response": '{"language":"fa"}', "eval_count": 1, "eval_duration": 1_000_000_000},
            {"response": '{"language":"en"}', "eval_count": 1, "eval_duration": 1_000_000_000},
            {"response": "context ok", "prompt_eval_count": 8192, "eval_count": 1, "eval_duration": 1_000_000_000},
            {"response": "context ok", "prompt_eval_count": 32768, "eval_count": 1, "eval_duration": 1_000_000_000},
        ]
    )
    assert invalid_json["hardware_fit_verdict"] == "FAIL_THERMAL_OR_SCHEMA"
    assert invalid_json["probes"][0]["passed"] is False


def test_dry_run_writes_valid_json_and_markdown_without_live_calls(tmp_path: Path):
    calls = []

    def should_not_run(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("dry-run attempted a hardware or Ollama call")

    json_path = tmp_path / "reports" / "benchmark.json"
    markdown_path = tmp_path / "reports" / "benchmark.md"
    result = main(
        [
            "--dry-run",
            "--contexts",
            "4096,8192",
            "--output-json",
            str(json_path),
            "--output-md",
            str(markdown_path),
        ],
        dependencies={
            "gpu_probe": should_not_run,
            "ollama_ps_reader": should_not_run,
            "post_json": should_not_run,
        },
    )
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    markdown = markdown_path.read_text(encoding="utf-8")
    assert result == 0
    assert calls == []
    assert payload["dry_run"] is True
    assert payload["hardware_fit_verdict"] == "DRY_RUN"
    assert payload["contexts"] == [4096, 8192]
    assert "structured_tool_call" in markdown
    assert "DRY_RUN" in markdown


def test_context_argument_validation():
    assert parse_contexts("8192,32768") == (8192, 32768)
    with pytest.raises(argparse.ArgumentTypeError):
        parse_contexts("8192,0")
