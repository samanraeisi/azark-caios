"""Offline FastAPI wiring tests for Phase 3 Bi-Temporal Live Memory endpoints."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.memory_router import (
    ENV_BITEMPORAL_MEMORY_SQLITE_PATH,
    get_bitemporal_memory_store,
    reset_bitemporal_memory_store,
    router as memory_router,
    set_bitemporal_memory_store,
)
from core.memory.bitemporal import BiTemporalMemoryStore

VIEWER_KEY = "viewer-token-bitemporal-p3-0001"
OPERATOR_KEY = "operator-token-bitemporal-p3-0002"
ADMIN_KEY = "admin-token-bitemporal-p3-0003"
EDGE_TOKEN = "edge-token-bitemporal-p3-0004"


def _auth(key: str) -> dict[str, str]:
    return {"X-AZARK-API-KEY": key}


def _sample_acl(
    *,
    owner_id: str = "owner",
    tenant_or_scope: str = "workspace",
    classification: str = "INTERNAL",
    allowed_principals: list[str] | None = None,
    allowed_purposes: list[str] | None = None,
) -> dict[str, object]:
    return {
        "owner_id": owner_id,
        "tenant_or_scope": tenant_or_scope,
        "classification": classification,
        "allowed_principals": (
            allowed_principals if allowed_principals is not None else ["owner", "agent-a"]
        ),
        "allowed_purposes": (
            allowed_purposes if allowed_purposes is not None else ["chat", "operator", "audit"]
        ),
    }


@pytest.fixture()
def bitemporal_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[tuple[TestClient, Path]]:
    db_path = tmp_path / "bitemporal_api_test.sqlite3"
    monkeypatch.setenv("AZARK_VIEWER_KEY", VIEWER_KEY)
    monkeypatch.setenv("AZARK_API_KEY", OPERATOR_KEY)
    monkeypatch.setenv("AZARK_ADMIN_KEY", ADMIN_KEY)
    monkeypatch.setenv("EDGE_AUTH_TOKEN", EDGE_TOKEN)
    monkeypatch.setenv("AZARK_TENANT_ID", "test-tenant")
    monkeypatch.setenv(ENV_BITEMPORAL_MEMORY_SQLITE_PATH, str(db_path))

    reset_bitemporal_memory_store()
    app = FastAPI()
    app.include_router(memory_router)
    with TestClient(app) as client:
        yield client, db_path
    reset_bitemporal_memory_store()


def test_auth_fail_closed_and_rbac(bitemporal_env: tuple[TestClient, Path]) -> None:
    client, _ = bitemporal_env
    ingest_body = {
        "fact_key": "user.city",
        "content": "Tokyo",
        "valid_from": "2026-01-01T00:00:00Z",
        "acl": _sample_acl(),
    }
    retract_body = {"fact_key": "user.city", "as_of": "2026-02-01T00:00:00Z"}
    query_body = {
        "valid_at": "2026-01-10T00:00:00Z",
        "known_at": "2026-01-10T00:00:00Z",
        "caller_principal": "agent-a",
        "caller_clearance": "INTERNAL",
        "purpose": "chat",
    }
    history_params = {
        "caller_principal": "agent-a",
        "caller_clearance": "INTERNAL",
        "purpose": "chat",
    }

    # Unauthenticated -> 401 on all 5 endpoints
    assert client.post("/api/v1/memory/bitemporal/ingest", json=ingest_body).status_code == 401
    assert client.post("/api/v1/memory/bitemporal/retract", json=retract_body).status_code == 401
    assert client.post("/api/v1/memory/bitemporal/query", json=query_body).status_code == 401
    assert (
        client.get("/api/v1/memory/bitemporal/history/user.city", params=history_params).status_code
        == 401
    )
    assert client.get("/api/v1/memory/bitemporal/status").status_code == 401

    # Edge telemetry token forbidden on HTTP -> 401
    assert (
        client.get("/api/v1/memory/bitemporal/status", headers=_auth(EDGE_TOKEN)).status_code == 401
    )
    # Weak placeholder token rejected -> 401
    assert (
        client.get("/api/v1/memory/bitemporal/status", headers=_auth("short")).status_code == 401
    )

    # Viewer (READ) can read, cannot write
    assert (
        client.post(
            "/api/v1/memory/bitemporal/ingest", json=ingest_body, headers=_auth(VIEWER_KEY)
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/memory/bitemporal/retract", json=retract_body, headers=_auth(VIEWER_KEY)
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/memory/bitemporal/query", json=query_body, headers=_auth(VIEWER_KEY)
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/v1/memory/bitemporal/history/user.city",
            params=history_params,
            headers=_auth(VIEWER_KEY),
        ).status_code
        == 200
    )
    assert (
        client.get("/api/v1/memory/bitemporal/status", headers=_auth(VIEWER_KEY)).status_code == 200
    )

    # Operator and Admin can ingest and retract
    assert (
        client.post(
            "/api/v1/memory/bitemporal/ingest", json=ingest_body, headers=_auth(OPERATOR_KEY)
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/memory/bitemporal/retract", json=retract_body, headers=_auth(ADMIN_KEY)
        ).status_code
        == 200
    )


def test_store_accessor_seam_and_persistence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reset_bitemporal_memory_store()
    with pytest.raises(TypeError):
        set_bitemporal_memory_store("not-a-store")  # type: ignore[arg-type]

    # Env ":memory:" selects non-persistent in-memory store
    monkeypatch.setenv(ENV_BITEMPORAL_MEMORY_SQLITE_PATH, ":memory:")
    mem_store = get_bitemporal_memory_store()
    assert mem_store.backend_mode == "memory"
    assert mem_store.is_persistent is False

    # Caller-injected store is NOT closed by reset_bitemporal_memory_store()
    injected_db = tmp_path / "injected.sqlite3"
    injected = BiTemporalMemoryStore(db_path=injected_db)
    set_bitemporal_memory_store(injected)
    assert get_bitemporal_memory_store() is injected
    reset_bitemporal_memory_store()
    assert injected._conn is not None
    injected.close()

    # Env path persists across reset
    monkeypatch.setenv(ENV_BITEMPORAL_MEMORY_SQLITE_PATH, str(tmp_path / "persist.sqlite3"))
    monkeypatch.setenv("AZARK_API_KEY", OPERATOR_KEY)
    monkeypatch.setenv("AZARK_VIEWER_KEY", VIEWER_KEY)
    app = FastAPI()
    app.include_router(memory_router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/memory/bitemporal/ingest",
            json={
                "fact_key": "runtime.mode",
                "content": "sovereign",
                "valid_from": "2026-01-01T00:00:00Z",
                "ingested_at": "2026-01-01T00:00:00Z",
                "acl": _sample_acl(),
            },
            headers=_auth(OPERATOR_KEY),
        )
        assert resp.status_code == 200
        reset_bitemporal_memory_store()

        q = client.post(
            "/api/v1/memory/bitemporal/query",
            json={
                "valid_at": "2026-01-02T00:00:00Z",
                "known_at": "2026-01-02T00:00:00Z",
                "caller_principal": "agent-a",
                "caller_clearance": "INTERNAL",
                "purpose": "chat",
            },
            headers=_auth(VIEWER_KEY),
        )
        assert q.status_code == 200
        data = q.json()
        assert data["returned"] == 1
        assert data["records"][0]["content"] == "sovereign"
    reset_bitemporal_memory_store()


def test_ingest_supersede_point_in_time_retract_and_history(
    bitemporal_env: tuple[TestClient, Path],
) -> None:
    client, db_path = bitemporal_env

    # Ingest v1
    r1 = client.post(
        "/api/v1/memory/bitemporal/ingest",
        json={
            "fact_key": "user.city",
            "content": "Tokyo",
            "valid_from": "2026-01-01T00:00:00Z",
            "ingested_at": "2026-01-01T00:00:00Z",
            "metadata": {"source": "profile"},
            "source_ref": "chat:1",
            "confidence": 0.8,
            "acl": _sample_acl(),
        },
        headers=_auth(OPERATOR_KEY),
    )
    assert r1.status_code == 200
    v1 = r1.json()["record"]
    assert v1["version"] == 1

    # Retroactive correction v2
    r2 = client.post(
        "/api/v1/memory/bitemporal/ingest",
        json={
            "fact_key": "user.city",
            "content": "Kyoto",
            "valid_from": "2026-01-01T00:00:00Z",
            "ingested_at": "2026-02-01T00:00:00Z",
            "source_ref": "chat:2",
            "confidence": 0.95,
            "acl": _sample_acl(),
        },
        headers=_auth(OPERATOR_KEY),
    )
    assert r2.status_code == 200
    v2 = r2.json()["record"]
    assert v2["version"] == 2
    assert v2["supersedes_id"] == v1["record_id"]

    # Query before correction was known
    before = client.post(
        "/api/v1/memory/bitemporal/query",
        json={
            "valid_at": "2026-01-10T00:00:00Z",
            "known_at": "2026-01-15T00:00:00Z",
            "caller_principal": "agent-a",
            "caller_clearance": "INTERNAL",
            "purpose": "chat",
            "fact_key": "user.city",
        },
        headers=_auth(VIEWER_KEY),
    ).json()
    assert before["returned"] == 1
    assert before["filtered_by_time"] == 1
    assert before["denied_by_acl"] == 0
    assert [r["content"] for r in before["records"]] == ["Tokyo"]

    # Query after correction was known
    after = client.post(
        "/api/v1/memory/bitemporal/query",
        json={
            "valid_at": "2026-01-10T00:00:00Z",
            "known_at": "2026-02-05T00:00:00Z",
            "caller_principal": "agent-a",
            "caller_clearance": "INTERNAL",
            "purpose": "chat",
            "fact_key": "user.city",
        },
        headers=_auth(VIEWER_KEY),
    ).json()
    assert after["returned"] == 1
    assert after["filtered_by_time"] == 1
    assert after["denied_by_acl"] == 0
    assert [r["content"] for r in after["records"]] == ["Kyoto"]

    # Retract nonexistent key -> honest noop
    noop = client.post(
        "/api/v1/memory/bitemporal/retract",
        json={"fact_key": "missing.key", "as_of": "2026-03-01T00:00:00Z"},
        headers=_auth(OPERATOR_KEY),
    )
    assert noop.status_code == 200
    assert noop.json()["status"] == "no_matching_records"
    assert noop.json()["count"] == 0

    # Retract user.city non-destructively (actor defaults to principal when omitted)
    ret = client.post(
        "/api/v1/memory/bitemporal/retract",
        json={
            "fact_key": "user.city",
            "as_of": "2026-03-01T00:00:00Z",
            "retracted_at": "2026-03-05T00:00:00Z",
            "reason": "relocated",
        },
        headers=_auth(OPERATOR_KEY),
    )
    assert ret.status_code == 200
    ret_data = ret.json()
    assert ret_data["status"] == "retracted"
    assert ret_data["count"] == 1
    assert ret_data["records"][0]["retracted"] is True
    assert ret_data["records"][0]["retraction_reason"] == "relocated"
    assert ret_data["records"][0]["retracted_by"] == "operator"

    # After retraction, Mar 10 resolves empty
    after_retract = client.post(
        "/api/v1/memory/bitemporal/query",
        json={
            "valid_at": "2026-03-10T00:00:00Z",
            "known_at": "2026-03-10T00:00:00Z",
            "caller_principal": "agent-a",
            "caller_clearance": "INTERNAL",
            "purpose": "chat",
            "fact_key": "user.city",
        },
        headers=_auth(VIEWER_KEY),
    ).json()
    assert after_retract["returned"] == 0
    assert after_retract["records"] == []

    # History preserves full chronological chain
    hist = client.get(
        "/api/v1/memory/bitemporal/history/user.city",
        params={
            "caller_principal": "owner",
            "caller_clearance": "INTERNAL",
            "purpose": "audit",
        },
        headers=_auth(VIEWER_KEY),
    )
    assert hist.status_code == 200
    hist_data = hist.json()
    assert hist_data["fact_key"] == "user.city"
    assert hist_data["count"] == 2
    assert hist_data["records"][0]["record_id"] == v1["record_id"]
    assert hist_data["records"][0]["superseded_by_id"] == v2["record_id"]
    assert hist_data["records"][1]["record_id"] == v2["record_id"]
    assert hist_data["records"][1]["retracted"] is True

    # Status reports counts and backend metadata without leaking content, keys, or paths
    status_resp = client.get("/api/v1/memory/bitemporal/status", headers=_auth(VIEWER_KEY))
    assert status_resp.status_code == 200
    status_text = status_resp.text
    status_data = status_resp.json()
    assert status_data["ready"] is True
    assert status_data["status"] == "online"
    assert status_data["backend_mode"] == "sqlite"
    assert status_data["is_persistent"] is True
    assert status_data["counts"]["records"] == 2
    assert status_data["counts"]["retracted_records"] == 1
    assert status_data["counts"]["malformed_records"] == 0
    assert status_data["counts"]["distinct_fact_keys"] == 1
    assert "Tokyo" not in status_text
    assert "Kyoto" not in status_text
    assert "user.city" not in status_text
    assert str(db_path) not in status_text


def test_acl_validation_and_zero_leakage(bitemporal_env: tuple[TestClient, Path]) -> None:
    client, db_path = bitemporal_env
    secret_payload = "TOP_SECRET_MARKER_VALUE_778899"

    # Missing ACL -> 422
    assert (
        client.post(
            "/api/v1/memory/bitemporal/ingest",
            json={
                "fact_key": "vault.key",
                "content": secret_payload,
                "valid_from": "2026-01-01T00:00:00Z",
            },
            headers=_auth(OPERATOR_KEY),
        ).status_code
        == 422
    )

    # Bare string allowed_principals -> 422
    assert (
        client.post(
            "/api/v1/memory/bitemporal/ingest",
            json={
                "fact_key": "vault.key",
                "content": secret_payload,
                "valid_from": "2026-01-01T00:00:00Z",
                "acl": {
                    "owner_id": "alice",
                    "tenant_or_scope": "owner_private",
                    "classification": "SECRET",
                    "allowed_principals": "security-agent",
                    "allowed_purposes": ["audit"],
                },
            },
            headers=_auth(OPERATOR_KEY),
        ).status_code
        == 422
    )

    # valid_to < valid_from -> 400
    assert (
        client.post(
            "/api/v1/memory/bitemporal/ingest",
            json={
                "fact_key": "vault.key",
                "content": "bad-window",
                "valid_from": "2026-02-01T00:00:00Z",
                "valid_to": "2026-01-01T00:00:00Z",
                "acl": _sample_acl(),
            },
            headers=_auth(OPERATOR_KEY),
        ).status_code
        == 400
    )

    # Extra unknown field -> 422
    assert (
        client.post(
            "/api/v1/memory/bitemporal/ingest",
            json={
                "fact_key": "vault.key",
                "content": "extra",
                "valid_from": "2026-01-01T00:00:00Z",
                "acl": _sample_acl(),
                "unexpected": True,
            },
            headers=_auth(OPERATOR_KEY),
        ).status_code
        == 422
    )

    # Valid SECRET ingest
    ing = client.post(
        "/api/v1/memory/bitemporal/ingest",
        json={
            "fact_key": "vault.key",
            "content": secret_payload,
            "valid_from": "2026-01-01T00:00:00Z",
            "ingested_at": "2026-01-01T00:00:00Z",
            "acl": _sample_acl(
                owner_id="alice",
                tenant_or_scope="owner_private",
                classification="SECRET",
                allowed_principals=["security-agent"],
                allowed_purposes=["audit"],
            ),
        },
        headers=_auth(OPERATOR_KEY),
    )
    assert ing.status_code == 200
    rec_id = ing.json()["record"]["record_id"]

    # 1. Insufficient clearance
    d1 = client.post(
        "/api/v1/memory/bitemporal/query",
        json={
            "valid_at": "2026-01-10T00:00:00Z",
            "known_at": "2026-01-10T00:00:00Z",
            "caller_principal": "security-agent",
            "caller_clearance": "INTERNAL",
            "purpose": "audit",
            "fact_key": "vault.key",
        },
        headers=_auth(VIEWER_KEY),
    )
    assert d1.status_code == 200
    assert d1.json()["returned"] == 0
    assert d1.json()["denied_by_acl"] == 1
    assert d1.json()["denial_reasons"] == {"insufficient_clearance": 1}
    assert secret_payload not in d1.text

    # 2. Disallowed principal (even owner without owner_clearance flag)
    d2 = client.post(
        "/api/v1/memory/bitemporal/query",
        json={
            "valid_at": "2026-01-10T00:00:00Z",
            "known_at": "2026-01-10T00:00:00Z",
            "caller_principal": "alice",
            "caller_clearance": "SECRET",
            "purpose": "audit",
            "fact_key": "vault.key",
        },
        headers=_auth(VIEWER_KEY),
    )
    assert d2.json()["returned"] == 0
    assert d2.json()["denied_by_acl"] == 1
    assert d2.json()["denial_reasons"] == {"principal_not_allowed": 1}
    assert secret_payload not in d2.text

    # 3. Owner with explicit owner_clearance=True succeeds
    ok_owner = client.post(
        "/api/v1/memory/bitemporal/query",
        json={
            "valid_at": "2026-01-10T00:00:00Z",
            "known_at": "2026-01-10T00:00:00Z",
            "caller_principal": "alice",
            "caller_clearance": "SECRET",
            "purpose": "audit",
            "fact_key": "vault.key",
            "owner_clearance": True,
        },
        headers=_auth(VIEWER_KEY),
    )
    assert ok_owner.json()["returned"] == 1
    assert ok_owner.json()["records"][0]["content"] == secret_payload

    # 4. Disallowed purpose
    d3 = client.post(
        "/api/v1/memory/bitemporal/query",
        json={
            "valid_at": "2026-01-10T00:00:00Z",
            "known_at": "2026-01-10T00:00:00Z",
            "caller_principal": "security-agent",
            "caller_clearance": "SECRET",
            "purpose": "chat",
            "fact_key": "vault.key",
        },
        headers=_auth(VIEWER_KEY),
    )
    assert d3.json()["returned"] == 0
    assert d3.json()["denial_reasons"] == {"purpose_not_allowed": 1}
    assert secret_payload not in d3.text

    # 5. Invalid caller_clearance fails closed
    d4 = client.post(
        "/api/v1/memory/bitemporal/query",
        json={
            "valid_at": "2026-01-10T00:00:00Z",
            "known_at": "2026-01-10T00:00:00Z",
            "caller_principal": "security-agent",
            "caller_clearance": "UNKNOWN_LEVEL",
            "purpose": "audit",
            "fact_key": "vault.key",
        },
        headers=_auth(VIEWER_KEY),
    )
    assert d4.json()["returned"] == 0
    assert d4.json()["denial_reasons"] == {"invalid_caller_clearance": 1}
    assert secret_payload not in d4.text

    # 6. History denies unauthorized caller with zero content leakage
    hist_denied = client.get(
        "/api/v1/memory/bitemporal/history/vault.key",
        params={
            "caller_principal": "agent-a",
            "caller_clearance": "INTERNAL",
            "purpose": "chat",
        },
        headers=_auth(VIEWER_KEY),
    )
    assert hist_denied.status_code == 200
    assert hist_denied.json()["count"] == 0
    assert hist_denied.json()["records"] == []
    assert secret_payload not in hist_denied.text

    # 7. Tampered ACL in SQLite fails closed on reload
    reset_bitemporal_memory_store()
    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT payload FROM bitemporal_records WHERE record_id = ?", (rec_id,)
    ).fetchone()
    corrupted = json.loads(row[0])
    corrupted["acl"]["classification"] = "CORRUPT_LEVEL"
    conn.execute(
        "UPDATE bitemporal_records SET payload = ? WHERE record_id = ?",
        (json.dumps(corrupted), rec_id),
    )
    conn.commit()
    conn.close()

    tampered_q = client.post(
        "/api/v1/memory/bitemporal/query",
        json={
            "valid_at": "2026-01-10T00:00:00Z",
            "known_at": "2026-01-10T00:00:00Z",
            "caller_principal": "security-agent",
            "caller_clearance": "SECRET",
            "purpose": "audit",
            "fact_key": "vault.key",
        },
        headers=_auth(VIEWER_KEY),
    )
    assert tampered_q.status_code == 200
    assert tampered_q.json()["returned"] == 0
    assert tampered_q.json()["denied_by_acl"] == 1
    assert tampered_q.json()["denial_reasons"] == {"malformed_acl": 1}
    assert secret_payload not in tampered_q.text

    tampered_hist = client.get(
        "/api/v1/memory/bitemporal/history/vault.key",
        params={
            "caller_principal": "security-agent",
            "caller_clearance": "SECRET",
            "purpose": "audit",
        },
        headers=_auth(VIEWER_KEY),
    )
    assert tampered_hist.status_code == 200
    assert tampered_hist.json()["count"] == 0
    assert secret_payload not in tampered_hist.text

    st = client.get("/api/v1/memory/bitemporal/status", headers=_auth(VIEWER_KEY)).json()
    assert st["counts"]["malformed_records"] == 1
