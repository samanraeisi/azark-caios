import os
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.operator_router import router as operator_router
from core.operator.proactive_observer import ProactiveObserverEngine
from core.tabular.reflex_ranker import AtlasReflexRanker


def _load_real_operator_key() -> str:
    env_file = Path(__file__).resolve().parents[2] / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, _, v = s.partition("=")
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    key = os.environ.get("AZARK_API_KEY") or os.environ.get("AZARK_ADMIN_KEY") or ""
    assert key, "AZARK_API_KEY must be configured in .env for real auth verification"
    return key


def test_proactive_scenarios_api_real_auth_cycle_rotation_and_feedback(tmp_path):
    api_key = _load_real_operator_key()
    headers = {"X-AZARK-API-KEY": api_key}

    app = FastAPI()
    app.include_router(operator_router)
    ranker = AtlasReflexRanker(csv_path=tmp_path / "isolated_feedback.csv", min_rows_for_ml=10)
    app.state.proactive_observer = ProactiveObserverEngine(reflex_ranker=ranker)

    client = TestClient(app)

    # 1) Fail-closed: unauthenticated request must be rejected (401/403)
    unauth = client.get("/api/v1/operator/scenarios?limit=4")
    assert unauth.status_code in (401, 403)

    # 2) Authenticated real cycle 1
    r1 = client.get("/api/v1/operator/scenarios?limit=4", headers=headers)
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert len(d1["scenarios"]) == 4
    assert d1["atlas_reflex"]["engine_mode"] == "cold_start_system1"
    assert d1["atlas_reflex"]["labeled_rows"] == 0
    ids1 = [s["id"] for s in d1["scenarios"]]

    # 3) Authenticated cycle 2 excluding cycle 1 rotates to fresh real signals
    r2 = client.get(f"/api/v1/operator/scenarios?limit=4&exclude={','.join(ids1)}", headers=headers)
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    ids2 = [s["id"] for s in d2["scenarios"]]
    assert set(ids2) != set(ids1)

    # 4) Dismiss feedback persists to CSV and hides dismissed scenario on next cycle
    target = d1["scenarios"][0]
    fb = client.post(
        "/api/v1/operator/scenarios/feedback",
        headers=headers,
        json={
            "scenario_id": target["id"],
            "accepted": False,
            "card_source": target["card_source"],
            "card_type": target["card_type"],
            "route_tier": target["route"],
            "features": target["features"],
        },
    )
    assert fb.status_code == 200, fb.text
    fb_data = fb.json()
    assert fb_data["recorded"] is True
    assert fb_data["labeled_rows"] == 1

    r3 = client.get("/api/v1/operator/scenarios?limit=4", headers=headers)
    assert r3.status_code == 200
    assert target["id"] not in [s["id"] for s in r3.json()["scenarios"]]
