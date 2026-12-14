"""
Offline tests for Agent 02's ``azark doctor`` engine (core/cli/doctor.py).

Hardware tiers are driven by mocked ``nvidia-smi`` output, MCP fail-closed
audits run against temporary synthetic registries, and the
zero-secret-leakage / --no-network invariants are asserted with sentinel
values and exploding network stubs. CPU-only; no live service is contacted
(check_network=False everywhere except where probes are stubbed to explode).
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

import core.cli.doctor as doctor
from core.cli.doctor import format_doctor_report, run_doctor

SENTINEL_SK = "sk-sentinel-999999"
SENTINEL_PG = "super-secret-pg-pass-777"

CLEAN_SERVER = {
    "server_id": "clean_ro",
    "enabled": True,
    "command": ["python"],
    "args": [],
    "allowed_tools": ["read_status"],
}


def _fake_repo(tmp_path: Path, *, servers=None, env_text: str = "") -> Path:
    app_root = tmp_path / "backend" / "azark_backend"
    (app_root / "core" / "mcp").mkdir(parents=True, exist_ok=True)
    (app_root / "core" / "skills" / "catalog").mkdir(parents=True, exist_ok=True)
    (app_root / "core" / "skills" / "catalog" / "skill.md").write_text(
        "# dummy skill\n", encoding="utf-8"
    )
    (app_root / "core" / "mcp" / "mcp_servers.json").write_text(
        json.dumps({"servers": servers if servers is not None else [CLEAN_SERVER]}),
        encoding="utf-8",
    )
    (app_root / ".env").write_text(env_text, encoding="utf-8")
    voice = tmp_path / "clients" / "voice"
    voice.mkdir(parents=True, exist_ok=True)
    (voice / "azark_voice_daemon.py").write_text("# dummy voice client\n", encoding="utf-8")
    return tmp_path


def _patch_gpu(monkeypatch, *, vram_mb=None, error=False, returncode=0):
    def fake_run(cmd, **kwargs):
        if error:
            raise FileNotFoundError("nvidia-smi not found (simulated)")
        stdout = f"FakeGPU, {vram_mb}\n" if vram_mb is not None else ""
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(doctor.subprocess, "run", fake_run)


def _check(report, check_id):
    matches = [c for c in report["checks"] if c["id"] == check_id]
    assert matches, f"check {check_id} missing from {[c['id'] for c in report['checks']]}"
    return matches[0]


# ---------------------------------------------------------------------------
# Hardware tier recommendations (mocked nvidia-smi)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "vram_mb,expected_tier",
    [
        (4096, "edge-4gb"),
        (12288, "mid-8gb"),
        (24576, "workstation-16gb+"),
    ],
)
def test_gpu_tier_recommendations(monkeypatch, tmp_path, vram_mb, expected_tier):
    _patch_gpu(monkeypatch, vram_mb=vram_mb)
    name, detected_mb = doctor._gpu_info()
    assert name == "FakeGPU"
    assert detected_mb == vram_mb
    assert doctor._recommended_tier(detected_mb).startswith(expected_tier)

    report = run_doctor(repo_root=_fake_repo(tmp_path), check_network=False)
    assert report["hardware"]["vram_mb"] == vram_mb
    assert report["hardware"]["gpu_name"] == "FakeGPU"
    assert report["hardware"]["recommended_tier"].startswith(expected_tier)


def test_gpu_missing_or_error_falls_back_to_cpu_only(monkeypatch, tmp_path):
    _patch_gpu(monkeypatch, error=True)
    assert doctor._gpu_info() == (None, None)
    assert doctor._recommended_tier(None) == "cpu-only-quantized"
    report = run_doctor(repo_root=_fake_repo(tmp_path), check_network=False)
    assert report["hardware"]["vram_mb"] is None
    assert report["hardware"]["recommended_tier"] == "cpu-only-quantized"

    _patch_gpu(monkeypatch, vram_mb=8192, returncode=1)
    assert doctor._gpu_info() == (None, None)
    report2 = run_doctor(repo_root=_fake_repo(tmp_path / "again"), check_network=False)
    assert report2["hardware"]["recommended_tier"] == "cpu-only-quantized"


# ---------------------------------------------------------------------------
# Simulated Windows 11 platform
# ---------------------------------------------------------------------------


def test_simulated_windows_platform_runs_without_proc_meminfo_crash(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    # Global sys.platform="win32" makes stdlib shutil.which take its Windows
    # branch (_winapi is None on this POSIX host), so stub `which` here;
    # on a real Windows host the stdlib path works natively.
    monkeypatch.setattr(
        doctor.shutil,
        "which",
        lambda cmd, path=None: f"/fake/{cmd}" if cmd in {"git", "node", "powershell"} else None,
    )
    # _ram_gb takes the win32 branch, never /proc/meminfo. On a POSIX host
    # ctypes.windll is absent (AttributeError path -> None); on a real
    # Windows host it returns the actual RAM size.
    ram_gb = doctor._ram_gb()
    if os.name == "nt":
        assert ram_gb is None or ram_gb > 0
    else:
        assert ram_gb is None

    report = run_doctor(repo_root=_fake_repo(tmp_path), check_network=False)
    assert report["platform"]["is_windows"] is True
    windows_check = _check(report, "runtime_windows_readiness")
    assert windows_check["status"] in {"PASS", "WARN"}
    # Report still conforms to the frozen contract shape.
    assert report["overall_status"] in {"PASS", "WARN", "FAIL"}
    assert isinstance(report["checks"], list)


# ---------------------------------------------------------------------------
# Fail-closed MCP audit on synthetic registries
# ---------------------------------------------------------------------------


def test_mcp_wildcard_allowlist_fails_closed(tmp_path):
    servers = [{**CLEAN_SERVER, "server_id": "wild_ro", "allowed_tools": ["*"]}]
    report = run_doctor(repo_root=_fake_repo(tmp_path, servers=servers), check_network=False)
    assert _check(report, "mcp_fail_closed")["status"] == "FAIL"
    assert report["overall_status"] == "FAIL"
    assert report["exit_code"] == 1


@pytest.mark.parametrize("dangerous_tool", ["git_reset", "set_config_value", "delete_workflow"])
def test_mcp_excluded_dangerous_tool_fails_closed(tmp_path, dangerous_tool):
    servers = [
        {
            **CLEAN_SERVER,
            "server_id": "danger_ro",
            "allowed_tools": ["read_status", dangerous_tool],
        }
    ]
    report = run_doctor(repo_root=_fake_repo(tmp_path, servers=servers), check_network=False)
    assert _check(report, "mcp_fail_closed")["status"] == "FAIL"
    assert report["overall_status"] == "FAIL"
    assert report["exit_code"] == 1


def test_mcp_hardcoded_posix_path_produces_windows_portability_warn(tmp_path):
    servers = [
        {
            **CLEAN_SERVER,
            "server_id": "posix_path_ro",
            "command": ["python"],
            "args": ["/home/user/tools/server.py"],
        }
    ]
    report = run_doctor(repo_root=_fake_repo(tmp_path, servers=servers), check_network=False)
    assert _check(report, "mcp_windows_portability")["status"] == "WARN"
    assert _check(report, "mcp_fail_closed")["status"] == "PASS"
    assert report["exit_code"] == 0  # WARN does not fail the run


def test_mcp_clean_registry_passes_fail_closed_audit(tmp_path):
    report = run_doctor(repo_root=_fake_repo(tmp_path), check_network=False)
    assert _check(report, "mcp_fail_closed")["status"] == "PASS"


# ---------------------------------------------------------------------------
# Zero-secret-leakage invariant
# ---------------------------------------------------------------------------


def test_doctor_never_leaks_secret_values(monkeypatch, tmp_path):
    env_text = (
        f"AZARK_API_KEY={SENTINEL_SK}\n"
        f"AZARK_ADMIN_KEY=dummy-admin-sentinel\n"
        f"POSTGRES_PASSWORD={SENTINEL_PG}\n"
    )
    monkeypatch.setenv("AZARK_API_KEY", SENTINEL_SK)
    monkeypatch.setenv("POSTGRES_PASSWORD", SENTINEL_PG)
    _patch_gpu(monkeypatch, vram_mb=4096)

    report = run_doctor(
        repo_root=_fake_repo(tmp_path, env_text=env_text), check_network=False
    )
    serialized = json.dumps(report)
    formatted = format_doctor_report(report)

    assert SENTINEL_SK not in serialized
    assert SENTINEL_PG not in serialized
    assert SENTINEL_SK not in formatted
    assert SENTINEL_PG not in formatted
    # Presence (not value) is still reported truthfully.
    assert "present" in _check(report, "env_critical_keys")["summary"]


# ---------------------------------------------------------------------------
# --no-network guarantee
# ---------------------------------------------------------------------------


def test_no_network_skips_all_probes(monkeypatch, tmp_path):
    calls: list = []

    def _boom(*args, **kwargs):
        calls.append(args)
        raise AssertionError("network access attempted during run_doctor(check_network=False)")

    monkeypatch.setattr(socket, "create_connection", _boom)
    monkeypatch.setattr(urllib.request, "urlopen", _boom)

    report = run_doctor(repo_root=_fake_repo(tmp_path), check_network=False)
    assert calls == []
    skipped = _check(report, "services_skipped")
    assert skipped["status"] == "SKIP"
    assert skipped["category"] == "services"
    assert not [c for c in report["checks"] if c["id"].startswith("service_")]


def test_report_shape_matches_frozen_contract(tmp_path):
    report = run_doctor(repo_root=_fake_repo(tmp_path), check_network=False)
    assert set(report) >= {"overall_status", "exit_code", "platform", "hardware", "checks"}
    assert report["overall_status"] in {"PASS", "WARN", "FAIL"}
    assert report["exit_code"] in {0, 1}
    assert isinstance(report["platform"], dict)
    assert isinstance(report["hardware"], dict)
    assert all(
        {"id", "category", "status", "summary"} <= set(check) for check in report["checks"]
    )
    formatted = format_doctor_report(report)
    assert "AZARK Doctor" in formatted
    assert report["overall_status"] in formatted
