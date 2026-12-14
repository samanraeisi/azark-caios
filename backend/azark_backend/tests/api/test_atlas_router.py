"""
API & Zero-Trust PolicyGate Integration Tests for /api/v1/atlas/* (Phase 2).
"""

from __future__ import annotations

# Credential-shaped values in this test module are DUMMY/TEST fixtures only.

import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

os.environ.setdefault("AZARK_VIEWER_KEY", "test-viewer-key-2026")
os.environ.setdefault("AZARK_API_KEY", "test-operator-key-2026")  # DUMMY/TEST fixture
os.environ.setdefault("AZARK_ADMIN_KEY", "test-admin-key-2026")

from api.server import app
from core.llm.rahc_schemas import HardwareSnapshot
from core.resource_manager.governor import ResourceGovernor
from nexus.application.gateway import NexusGateway

VIEWER_HEADERS = {"X-AZARK-API-KEY": os.environ["AZARK_VIEWER_KEY"]}
OPERATOR_HEADERS = {"X-AZARK-API-KEY": os.environ["AZARK_API_KEY"]}


@pytest.fixture(autouse=True)
def _ensure_app_nexus(tmp_path: Path, monkeypatch):
    if not hasattr(app.state, "nexus") or app.state.nexus is None:
        app.state.nexus = NexusGateway()
        app.state.active_components = ["NexusGateway", "AtlasTabularWorkflow"]

    # Point ATLAS workspace root to isolated tmp_path during API test
    monkeypatch.setattr("api.v1.atlas_router._workspace_root", lambda _req: tmp_path)
    monkeypatch.setattr(
        ResourceGovernor,
        "get_hardware_snapshot",
        MagicMock(
            return_value=HardwareSnapshot(
                vram_used_mib=400,
                vram_free_mib=3600,
                ram_available_mib=10240,
                swap_used_mib=128,
                gpu_lease_locked=False,
            )
        ),
    )
    yield tmp_path


@pytest.mark.asyncio
async def test_atlas_status_and_auth_boundary():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        unauth = await client.get("/api/v1/atlas/status")
        assert unauth.status_code == 401

        resp = await client.get("/api/v1/atlas/status", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["sandbox_image"] == "azark-tabular-sandbox:v1"
        assert len(data["models"]) >= 3


@pytest.mark.asyncio
async def test_atlas_upload_profile_and_policy_gated_experiment_request():
    transport = ASGITransport(app=app)
    csv_text = "f1,f2,cat,label\n1.0,2.5,A,0\n2.0,3.1,B,1\n3.5,1.2,A,0\n4.2,5.0,B,1\n"

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Upload dataset
        up = await client.post(
            "/api/v1/atlas/datasets/upload",
            headers=OPERATOR_HEADERS,
            json={"filename": "api_smoke.csv", "content": csv_text, "target_column": "label"},
        )
        assert up.status_code == 200, up.text
        up_data = up.json()
        assert up_data["dataset_path"] == "datasets/api_smoke.csv"
        assert up_data["profile"]["row_count"] == 4
        assert up_data["profile"]["inferred_problem_type"] == "binary"

        # 2. List datasets
        ls = await client.get("/api/v1/atlas/datasets", headers=VIEWER_HEADERS)
        assert ls.status_code == 200
        assert any(d["dataset_path"] == "datasets/api_smoke.csv" for d in ls.json()["datasets"])

        # 3. Request experiment -> MUST pause at PolicyGate (PAUSED_FOR_APPROVAL)
        req = await client.post(
            "/api/v1/atlas/experiments",
            headers=OPERATOR_HEADERS,
            json={
                "dataset_path": "datasets/api_smoke.csv",
                "target_column": "label",
                "engine_mode": "autogluon_cpu",
                "time_limit_seconds": 30,
                "max_ram_mib": 3072,
            },
        )
        assert req.status_code == 200, req.text
        req_data = req.json()
        assert req_data["status"] == "PAUSED_FOR_APPROVAL"
        assert req_data["pending_approval_id"] is not None
        assert req_data["task"]["state"] == "PAUSED_FOR_APPROVAL"


@pytest.mark.asyncio
async def test_atlas_experiment_detail_and_controlled_memory_promotion(_ensure_app_nexus: Path):
    exp_dir = _ensure_app_nexus / "artifacts" / "atlas" / "atlas-demo-01"
    exp_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "experiment_id": "atlas-demo-01",
        "engine_mode": "autogluon_cpu",
        "dataset_path": "datasets/api_smoke.csv",
        "dataset_sha256": "deadbeef1234",
        "target_column": "label",
        "problem_type": "binary",
        "eval_metric": "accuracy",
        "best_model": "LightGBM",
        "best_score": 0.915,
        "leaderboard": [
            {"model_name": "LightGBM", "engine": "autogluon", "score_val": 0.915, "fit_time": 0.42},
            {"model_name": "CatBoost", "engine": "autogluon", "score_val": 0.901, "fit_time": 0.65},
        ],
        "completed_at": "2026-11-19T19:00:00+00:00",
    }
    (exp_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        detail = await client.get("/api/v1/atlas/experiments/atlas-demo-01", headers=VIEWER_HEADERS)
        assert detail.status_code == 200
        assert detail.json()["manifest"]["best_model"] == "LightGBM"

        promo = await client.post(
            "/api/v1/atlas/experiments/atlas-demo-01/promote",
            headers=OPERATOR_HEADERS,
            json={"sensitivity": "internal", "note": "Verified on local validation split"},
        )
        assert promo.status_code == 200, promo.text
        assert promo.json()["status"] == "promoted"
