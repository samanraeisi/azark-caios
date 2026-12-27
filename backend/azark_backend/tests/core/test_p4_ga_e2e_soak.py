"""Offline regression coverage for Phase 4B production GA gates."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def soak():
    return _load_module("verify_phase4_soak_offline_test", SCRIPTS_DIR / "verify_phase4_soak.py")


@pytest.fixture()
def stable_samples() -> List[Dict[str, Any]]:
    samples = []
    for tick in range(2):
        samples.append(
            {
                "unauth_overview_status": 401,
                "requests": {
                    "overview": {"status": 200, "latency_ms": 12 + tick},
                    "voice_status": {"status": 200, "latency_ms": 14 + tick},
                    "mcp_ping": {"status": 200, "latency_ms": 9 + tick},
                },
                "services": {
                    "azark-backend.service": {
                        "active_state": "active",
                        "n_restarts": 0,
                        "rss_mib": 100.0 + tick,
                        "fd_count": 30,
                    },
                    "azark-frontend.service": {
                        "active_state": "active",
                        "n_restarts": 0,
                        "rss_mib": 200.0 + tick,
                        "fd_count": 40,
                    },
                    "azark-worker.service": {
                        "active_state": "active",
                        "n_restarts": 4,
                        "rss_mib": 80.0 + tick,
                        "fd_count": 20,
                    },
                },
                "db_active_connections": 5 + tick,
            }
        )
    return samples


def test_soak_evaluator_accepts_stable_stack(soak, stable_samples) -> None:
    result = soak.evaluate_soak_samples(stable_samples)

    assert result["ok"] is True
    assert result["authenticated_error_rate"] == 0
    assert result["service_metrics"]["azark-worker.service"]["restart_count_start"] == 4
    assert result["request_metrics"]["overview"]["p50_ms"] is not None
    assert result["request_metrics"]["overview"]["p95_ms"] is not None


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda sample: sample["services"]["azark-backend.service"].update(rss_mib=400), "RSS growth"),
        (lambda sample: sample["services"]["azark-frontend.service"].update(fd_count=200), "FD growth"),
        (lambda sample: sample["services"]["azark-worker.service"].update(n_restarts=5), "restarted"),
        (lambda sample: sample.update(db_active_connections=20), "connection"),
        (lambda sample: sample["requests"]["overview"].update(status=503), "unhealthy status"),
    ],
)
def test_soak_evaluator_fails_closed_on_resource_or_request_regression(
    soak, stable_samples, mutation, expected
) -> None:
    mutation(stable_samples[-1])

    result = soak.evaluate_soak_samples(stable_samples)

    assert result["ok"] is False
    assert any(expected in failure for failure in result["failures"])


@pytest.mark.parametrize(
    ("filename", "gate_env", "module_name"),
    [
        ("verify_phase4_playwright_e2e.py", "AZARK_RUN_PHASE4_E2E", "phase4_e2e_skip_test"),
        ("verify_phase4_soak.py", "AZARK_RUN_PHASE4_SOAK", "phase4_soak_skip_test"),
    ],
)
def test_phase4_gate_unset_writes_skipped_report_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    filename: str,
    gate_env: str,
    module_name: str,
) -> None:
    monkeypatch.delenv(gate_env, raising=False)
    module = _load_module(module_name, SCRIPTS_DIR / filename)
    report_path = tmp_path / "report.json"
    monkeypatch.setattr(module, "REPORT_PATH", report_path)

    assert module.main() == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "SKIPPED"
    assert gate_env in json.dumps(report)


def test_release_docs_separate_linux_ga_windows_beta_and_experimental() -> None:
    evidence = (REPO_ROOT / "docs/status/SYSTEM_TOPOLOGY_EVIDENCE.md").read_text(
        encoding="utf-8"
    )
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for text in (evidence, readme):
        assert "Production GA Core (Linux)" in text
        assert "Beta (Windows" in text
        assert "Experimental / Optional" in text

