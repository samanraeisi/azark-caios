"""Offline Phase P3.5 integration tests for azark-cogd client, API, systemd unit, and verifier."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest
import yaml
from api.v1.cognitive_router import router as cognitive_router
from core.cognitive import (
    DIGEST256_LEN,
    ENV_COGD_SOCKET,
    ENV_COGD_TCP_ADDR,
    SESSION_ID_LEN,
    CogdClient,
    CogdUnavailableError,
    CogdValidationError,
    reset_cogd_client,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS_DIR = REPO_ROOT / "scripts"
SERVICE_UNIT_PATH = REPO_ROOT / "deploy" / "systemd" / "azark-cogd.service"
CI_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"

VIEWER_KEY = "viewer-key-for-p35-cogd-test-01"
OPERATOR_KEY = "operator-key-for-p35-cogd-test-01"
ADMIN_KEY = "admin-key-for-p35-cogd-test-01"
EDGE_KEY = "edge-token-for-p35-cogd-test-01"

VALID_SESSION = b"\x01" * SESSION_ID_LEN
VALID_SESSION_HEX = VALID_SESSION.hex()
VALID_DIGEST = hashlib.sha256(b"p35-valid-evidence").digest()
VALID_DIGEST_HEX = VALID_DIGEST.hex()
ZERO_DIGEST = b"\x00" * DIGEST256_LEN
ZERO_DIGEST_HEX = ZERO_DIGEST.hex()

_PERSONAL_POSIX_RE = re.compile(r"/" + r"home/[A-Za-z0-9_.-]+", re.IGNORECASE)
_PERSONAL_WIN_RE = re.compile(r"(?i)\b[A-Z]:\\Users\\[^\\/\s\"']+")


def _load_verifier_module():
    path = SCRIPTS_DIR / "verify_p35_cogd_live_bridge.py"
    spec = importlib.util.spec_from_file_location("verify_p35_cogd_live_bridge_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _make_client() -> TestClient:
    app = FastAPI()
    app.include_router(cognitive_router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture()
def offline_cogd_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    missing_sock = tmp_path / "missing-azark-cogd.sock"
    monkeypatch.delenv(ENV_COGD_TCP_ADDR, raising=False)
    monkeypatch.setenv(ENV_COGD_SOCKET, str(missing_sock))
    reset_cogd_client()
    try:
        yield missing_sock
    finally:
        reset_cogd_client()


@pytest.fixture()
def configured_auth(monkeypatch: pytest.MonkeyPatch):
    env_values = {
        "AZARK_VIEWER_KEY": VIEWER_KEY,
        "AZARK_API_KEY": OPERATOR_KEY,
        "AZARK_ADMIN_KEY": ADMIN_KEY,
        "EDGE_AUTH_TOKEN": EDGE_KEY,
        "AZARK_VIEWER_PRINCIPAL_ID": "cogd-viewer",
        "AZARK_OPERATOR_PRINCIPAL_ID": "cogd-operator",
        "AZARK_ADMIN_PRINCIPAL_ID": "cogd-admin",
    }
    for key, value in env_values.items():
        monkeypatch.setenv(key, value)
    return env_values


def test_cogd_client_fails_closed_when_offline(tmp_path: Path) -> None:
    missing_sock = tmp_path / "offline.sock"
    client = CogdClient(socket_path=missing_sock, read_timeout_s=0.1, write_timeout_s=0.1)
    try:
        status = client.health_check()
        assert status.available is False
        assert status.graph_version is None
        assert status.graph_digest is None
        assert status.read_only_advisory is True
        assert status.baseline_vram_mb == 0
        assert status.reason

        with pytest.raises(CogdUnavailableError):
            client.execute_wave(session_id=VALID_SESSION, trace_id="offline-wave")

        with pytest.raises(CogdUnavailableError):
            client.query_memory_prior(session_id=VALID_SESSION, query_text="offline-prior")

        with pytest.raises(CogdUnavailableError):
            client.reset_session_memory(session_id=VALID_SESSION, reason="offline-reset")

        with pytest.raises(CogdUnavailableError):
            client.commit_verified_outcome(
                receipt_id="r-offline",
                session_id=VALID_SESSION,
                trace_id="t-offline",
                reward_signal=0.5,
                verifier_id="verifier-1",
                evidence_sha256=VALID_DIGEST,
                policy_clearance_id="clearance-1",
            )

        with pytest.raises(CogdUnavailableError):
            client.create_snapshot("offline-snap")

        with pytest.raises(CogdUnavailableError):
            client.rollback_snapshot("version:1")
    finally:
        client.close()


@pytest.mark.parametrize("bad_addr", ["0.0.0.0:50051", "8.8.8.8:50051", "example.com:50051"])
def test_cogd_client_rejects_non_loopback_tcp_addr(bad_addr: str) -> None:
    with pytest.raises(CogdValidationError):
        CogdClient(tcp_addr=bad_addr)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"verifier_id": ""}, "verifier_id"),
        ({"verifier_id": "   "}, "verifier_id"),
        ({"policy_clearance_id": ""}, "policy_clearance_id"),
        ({"policy_clearance_id": "   "}, "policy_clearance_id"),
        ({"evidence_sha256": ZERO_DIGEST}, "all zeros"),
        ({"evidence_sha256": b"\x01" * 16}, "32 bytes"),
        ({"session_id": b"\x01" * 8}, "16 bytes"),
        ({"reward_signal": -1.01}, "reward_signal"),
        ({"reward_signal": 1.01}, "reward_signal"),
        ({"reward_signal": float("nan")}, "finite"),
        ({"reward_signal": float("inf")}, "finite"),
    ],
)
def test_commit_verified_outcome_prevalidation_rejects_invalid_receipts(
    tmp_path: Path,
    overrides: dict,
    match: str,
) -> None:
    kwargs = {
        "receipt_id": "receipt-001",
        "session_id": VALID_SESSION,
        "trace_id": "trace-001",
        "reward_signal": 0.5,
        "verifier_id": "verifier-001",
        "evidence_sha256": VALID_DIGEST,
        "policy_clearance_id": "clearance-001",
    }
    kwargs.update(overrides)
    client = CogdClient(socket_path=tmp_path / "never-touched.sock")
    try:
        with pytest.raises(CogdValidationError, match=match):
            client.commit_verified_outcome(**kwargs)
    finally:
        client.close()


def test_cognitive_routes_auth_and_fail_closed_tiers(
    offline_cogd_env,
    configured_auth,
) -> None:
    client = _make_client()

    wave_body = {"session_id": VALID_SESSION_HEX, "trace_id": "trace-api-1"}
    query_body = {"session_id": VALID_SESSION_HEX, "query_text": "hello"}
    reset_body = {"session_id": VALID_SESSION_HEX, "reason": "test"}
    outcome_body = {
        "receipt_id": "receipt-api-1",
        "session_id": VALID_SESSION_HEX,
        "trace_id": "trace-api-1",
        "reward_signal": 0.75,
        "verifier_id": "verifier-api",
        "evidence_sha256": VALID_DIGEST_HEX,
        "policy_clearance_id": "clearance-api",
    }
    snap_body = {"snapshot_label": "snap-api-1", "reason": "test"}
    rollback_body = {"snapshot_id": "version:1", "reason": "test"}

    # Unauthenticated requests must fail closed with 401.
    assert client.get("/api/v1/cognitive/status").status_code == 401
    assert client.post("/api/v1/cognitive/wave", json=wave_body).status_code == 401
    assert client.post("/api/v1/cognitive/memory/query", json=query_body).status_code == 401
    assert client.post("/api/v1/cognitive/memory/reset", json=reset_body).status_code == 401
    assert client.post("/api/v1/cognitive/outcome", json=outcome_body).status_code == 401
    assert client.post("/api/v1/cognitive/snapshot", json=snap_body).status_code == 401
    assert client.post("/api/v1/cognitive/rollback", json=rollback_body).status_code == 401

    # Viewer (READ) receives honest available=False when daemon is offline.
    viewer_headers = {"X-AZARK-API-KEY": VIEWER_KEY}
    status_resp = client.get("/api/v1/cognitive/status", headers=viewer_headers)
    assert status_resp.status_code == 200
    payload = status_resp.json()
    assert payload["available"] is False
    assert payload["read_only_advisory"] is True
    assert payload["baseline_vram_mb"] == 0
    assert payload["graph_version"] is None
    assert payload["graph_digest"] is None

    # Viewer cannot call OPERATOR or ADMIN mutating endpoints.
    assert client.post("/api/v1/cognitive/wave", headers=viewer_headers, json=wave_body).status_code == 403
    assert client.post("/api/v1/cognitive/memory/reset", headers=viewer_headers, json=reset_body).status_code == 403
    assert client.post("/api/v1/cognitive/outcome", headers=viewer_headers, json=outcome_body).status_code == 403
    assert client.post("/api/v1/cognitive/snapshot", headers=viewer_headers, json=snap_body).status_code == 403
    assert client.post("/api/v1/cognitive/rollback", headers=viewer_headers, json=rollback_body).status_code == 403

    # Operator can reach wave/reset (503 fail-closed offline) but not ADMIN routes (403).
    op_headers = {"X-AZARK-API-KEY": OPERATOR_KEY}
    assert client.post("/api/v1/cognitive/wave", headers=op_headers, json=wave_body).status_code == 503
    assert client.post("/api/v1/cognitive/memory/reset", headers=op_headers, json=reset_body).status_code == 503
    assert client.post("/api/v1/cognitive/outcome", headers=op_headers, json=outcome_body).status_code == 403
    assert client.post("/api/v1/cognitive/snapshot", headers=op_headers, json=snap_body).status_code == 403
    assert client.post("/api/v1/cognitive/rollback", headers=op_headers, json=rollback_body).status_code == 403

    # Admin gets 400 on invalid receipt and 503 fail-closed offline on valid mutations.
    admin_headers = {"X-AZARK-API-KEY": ADMIN_KEY}
    bad_outcome = dict(outcome_body, evidence_sha256=ZERO_DIGEST_HEX)
    assert client.post("/api/v1/cognitive/outcome", headers=admin_headers, json=bad_outcome).status_code == 400
    assert client.post("/api/v1/cognitive/outcome", headers=admin_headers, json=outcome_body).status_code == 503
    assert client.post("/api/v1/cognitive/snapshot", headers=admin_headers, json=snap_body).status_code == 503
    assert client.post("/api/v1/cognitive/rollback", headers=admin_headers, json=rollback_body).status_code == 503


def test_systemd_unit_enforces_memory_cpu_only_and_portability() -> None:
    assert SERVICE_UNIT_PATH.is_file()
    unit_text = SERVICE_UNIT_PATH.read_text(encoding="utf-8")

    assert "MemoryHigh=512M" in unit_text
    assert "Environment=CUDA_VISIBLE_DEVICES=" in unit_text
    assert "UMask=0077" in unit_text
    assert "RuntimeDirectoryMode=0700" in unit_text
    assert "NoNewPrivileges=yes" in unit_text
    assert not _PERSONAL_POSIX_RE.search(unit_text), "Hardcoded personal POSIX home path in unit"
    assert not _PERSONAL_WIN_RE.search(unit_text), "Hardcoded personal Windows home path in unit"


def test_verify_p35_live_bridge_skips_cleanly_when_gate_unset(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("AZARK_RUN_P35_COGD_LIVE", raising=False)
    module = _load_verifier_module()
    report_path = tmp_path / "p35_report.json"
    monkeypatch.setattr(module, "REPORT_PATH", report_path)

    assert module.main() == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "SKIPPED"
    assert report["gate"] == "p35_cogd_live_bridge"
    assert "AZARK_RUN_P35_COGD_LIVE" in json.dumps(report)


def test_ci_workflow_wires_p35_integration_suite() -> None:
    workflow = yaml.safe_load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"))
    backend_job = workflow["jobs"]["backend-cross-platform"]
    run_step = next(
        step
        for step in backend_job["steps"]
        if step.get("name") == "Run offline backend and voice tests"
    )
    assert "backend/azark_backend/tests/core/test_p35_cogd_integration.py" in run_step["run"]
