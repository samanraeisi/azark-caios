"""Phase 4C Tiered PolicyGate / WebAuthn / TOTP audit tests (Agent 03).

Independent, offline, CPU-only verification of:
  * tier classification (Tier 1 read-only, Tier 2 standard write,
    Tier 3 high-impact step-up, Tier 4 permanently denied),
  * deterministic action fingerprints,
  * Tier 3 WebAuthn-style ECDSA P-256 assertion flow (ephemeral keys
    generated in-test, never hardcoded) incl. replay/tamper/expiry,
  * Tier 3 TOTP + typed-confirmation fallback incl. replay,
  * Tier 4 absolute deny, and Tier 2 backwards compatibility,
  * frontend/backend step-up contract alignment (incl. the BFF hop).

HTTP-level tests mount only ``permissions_router`` on a minimal
FastAPI app with a real PolicyGate/PendingApprovalStore and real
API-key auth. No live service is contacted.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from api.v1.permissions_router import router as permissions_router
from core.security.approval_tiers import (
    RiskTier,
    classify_action_risk,
    compute_action_fingerprint,
)
from core.security.execution_context import (
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.policy_gate import (
    PendingApprovalStore,
    PolicyGate,
    StoredApprovalRequest,
)
from core.security.webauthn_gate import (
    StepUpChallengeStore,
    verify_totp_typed,
    verify_webauthn_assertion,
)


REPO_ROOT = Path(__file__).resolve().parents[4]
FRONTEND_ROOT = REPO_ROOT / "frontend" / "azark_frontend"

OPERATOR_KEY = "test-operator-key-strong-2026-beta"
VIEWER_KEY = "test-viewer-key-strong-2026-alpha"
ADMIN_KEY = "test-admin-key-strong-2026-gamma"
EDGE_TOKEN = "test-edge-token-strong-2026-delta"
CREDENTIAL_ID = "phase4c-test-credential"


@pytest.fixture
def auth_env(monkeypatch):
    monkeypatch.setenv("AZARK_API_KEY", OPERATOR_KEY)
    monkeypatch.setenv("AZARK_VIEWER_KEY", VIEWER_KEY)
    monkeypatch.setenv("AZARK_ADMIN_KEY", ADMIN_KEY)
    monkeypatch.setenv("EDGE_AUTH_TOKEN", EDGE_TOKEN)
    monkeypatch.delenv("AZARK_STEP_UP_TOTP_SECRET", raising=False)
    return {"Authorization": f"Bearer {OPERATOR_KEY}"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _totp_code(secret_b32: str, now: float | None = None) -> str:
    secret_bytes = base64.b32decode(secret_b32)
    counter = int((time.time() if now is None else now) // 30)
    digest = hmac.new(secret_bytes, struct.pack(">Q", counter), hashlib.sha1).digest()
    index = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[index : index + 4])[0] & 0x7FFFFFFF
    return f"{binary % 1_000_000:06d}"


def _wrong_code(actual: str) -> str:
    return f"{(int(actual) + 1) % 1_000_000:06d}"


def _fresh_totp_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode("ascii")


def _make_runtime(tmp_path: Path):
    db_path = str(tmp_path / "phase4c-policy.sqlite3")
    registry = TrustedExecutionRegistry(storage_path=db_path)
    store = PendingApprovalStore(storage_path=db_path)
    gate = PolicyGate(registry=registry, store=store)
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    gate.register_webauthn_credential(CREDENTIAL_ID, public_pem)
    app = FastAPI()
    app.include_router(permissions_router)
    app.state.nexus = SimpleNamespace(
        approval_store=store, policy_gate=gate, permission_bridge=None
    )
    return registry, store, gate, app, private_key


def _close_runtime(registry, store) -> None:
    try:
        store.close()
    finally:
        registry.close()


async def _make_request(
    store,
    server_id: str,
    tool_name: str,
    arguments: dict | None = None,
    *,
    read_only: bool = False,
    task_id: str = "phase4c-task",
) -> StoredApprovalRequest:
    request_id = f"req-{uuid4().hex[:12]}"
    args = dict(arguments or {})
    req = StoredApprovalRequest(
        request_id=request_id,
        task_id=task_id,
        session_id="phase4c-session",
        tool_name=tool_name,
        tool_arguments=args,
        action_fingerprint=generate_action_fingerprint(
            task_id, request_id, tool_name, args
        ),
        metadata={"server_id": server_id, "read_only": read_only},
    )
    await store.add_request(req)
    return req


def _webauthn_proof(
    private_key,
    challenge: dict,
    action_fingerprint: str,
    *,
    signing_key=None,
    submitted_fingerprint: str | None = None,
    challenge_override: str | None = None,
    signature_override: bytes | None = None,
) -> dict:
    client_data = {
        "type": "webauthn.get",
        "challenge": challenge_override or challenge["challenge"],
        "origin": "http://localhost:3000",
        "crossOrigin": False,
    }
    client_bytes = json.dumps(client_data, separators=(",", ":")).encode("utf-8")
    authenticator = (
        hashlib.sha256(b"localhost").digest() + bytes([0x01]) + (0).to_bytes(4, "big")
    )
    if signature_override is not None:
        signature = signature_override
    else:
        key = signing_key or private_key
        signature = key.sign(
            authenticator + hashlib.sha256(client_bytes).digest(),
            ec.ECDSA(hashes.SHA256()),
        )
    return {
        "method": "webauthn",
        "challenge_id": challenge["challenge_id"],
        "action_fingerprint": submitted_fingerprint or action_fingerprint,
        "credential_id": CREDENTIAL_ID,
        "authenticator_data": _b64u(authenticator),
        "client_data_json": _b64u(client_bytes),
        "signature": _b64u(signature),
    }


def _totp_proof(
    challenge: dict,
    secret_b32: str,
    *,
    code_override: str | None = None,
    phrase_override: str | None = None,
) -> dict:
    return {
        "method": "totp_typed",
        "challenge_id": challenge["challenge_id"],
        "action_fingerprint": challenge["action_fingerprint"],
        "totp_code": code_override or _totp_code(secret_b32),
        "typed_confirmation": phrase_override
        or f"CONFIRM {challenge['short_fingerprint']}",
    }


async def _http_challenge(client, headers, request_id: str):
    res = await client.post(
        f"/api/v1/security/permissions/{request_id}/challenge", headers=headers
    )
    assert res.status_code == 200, res.text
    return res.json()


async def _http_decide(client, headers, request_id: str, step_up=None):
    payload: dict = {"request_id": request_id, "decision": "approve"}
    if step_up is not None:
        payload["step_up"] = step_up
    return await client.post(
        "/api/v1/security/permissions/decision", json=payload, headers=headers
    )


def _client(app, headers) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=headers,
    )


TIER3_SERVER = "postgres_rw"
TIER3_TOOL = "mcp:postgres_rw:query"
TIER3_ARGS = {"query": "DROP TABLE phase4c_probe"}


# ---------------------------------------------------------------------------
# Tier classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "server_id,tool_name",
    [
        ("filesystem_ro", "mcp:filesystem_ro:read_file"),
        ("serena_ro", "mcp:serena_ro:find_symbol"),
        ("git_rw", "mcp:git_rw:git_status"),
    ],
)
def test_readonly_tools_are_tier1(server_id, tool_name) -> None:
    tier, _ = classify_action_risk(server_id, tool_name, {}, read_only=True)
    assert tier == RiskTier.READ_ONLY


@pytest.mark.parametrize(
    "server_id,tool_name,arguments",
    [
        ("git_rw", "mcp:git_rw:git_commit", {"message": "x"}),
        ("git_rw", "mcp:git_rw:git_branch", {"branch_name": "feature/x"}),
        ("git_rw", "mcp:git_rw:git_add", {"paths": ["."]}),
        ("automation_rw", "mcp:automation_rw:n8n_create_workflow", {"name": "draft"}),
        ("postgres_rw", "mcp:postgres_rw:query", {"query": "SELECT 1"}),
        ("postgres_rw", "mcp:postgres_rw:query", {"query": "DELETE FROM t WHERE id = 1"}),
    ],
)
def test_standard_write_tools_are_tier2(server_id, tool_name, arguments) -> None:
    tier, _ = classify_action_risk(server_id, tool_name, arguments, read_only=False)
    assert tier == RiskTier.STANDARD_WRITE


@pytest.mark.parametrize(
    "server_id,tool_name,arguments",
    [
        ("desktop_commander_rw", "mcp:desktop_commander_rw:start_process", {"command": "echo hi"}),
        ("desktop_commander_rw", "mcp:desktop_commander_rw:execute_command", {"command": "echo hi"}),
        ("postgres_rw", "mcp:postgres_rw:query", {"query": "DROP TABLE t"}),
        ("postgres_rw", "mcp:postgres_rw:query", {"query": "TRUNCATE TABLE t"}),
        ("postgres_rw", "mcp:postgres_rw:query", {"query": "ALTER TABLE t ADD COLUMN c INT"}),
        ("postgres_rw", "mcp:postgres_rw:query", {"query": "DELETE FROM t"}),
        ("automation_rw", "mcp:automation_rw:n8n_update_full_workflow", {"id": "1"}),
        ("automation_rw", "mcp:automation_rw:n8n_executions", {"workflowId": "1"}),
    ],
)
def test_high_impact_tools_are_tier3(server_id, tool_name, arguments) -> None:
    tier, _ = classify_action_risk(server_id, tool_name, arguments, read_only=False)
    assert tier == RiskTier.HIGH_IMPACT


@pytest.mark.parametrize(
    "denied_tool",
    ["git_reset", "set_config_value", "delete_workflow", "kill_process", "force_terminate"],
)
@pytest.mark.parametrize("read_only", [False, True])
def test_permanently_denied_tools_are_tier4(denied_tool, read_only) -> None:
    for tool_name in (denied_tool, f"mcp:some_rw:{denied_tool}"):
        tier, _ = classify_action_risk(
            "some_rw", tool_name, {}, read_only=read_only
        )
        assert tier == RiskTier.PERMANENTLY_DENIED, tool_name


# ---------------------------------------------------------------------------
# Deterministic fingerprints
# ---------------------------------------------------------------------------


def test_action_fingerprint_is_key_order_invariant() -> None:
    left = {"a": 1, "b": {"x": 1, "y": [3, {"p": 1, "q": 2}]}}
    right = {"b": {"y": [3, {"q": 2, "p": 1}], "x": 1}, "a": 1}
    assert compute_action_fingerprint("git_rw", "mcp:git_rw:git_commit", left) == (
        compute_action_fingerprint("git_rw", "mcp:git_rw:git_commit", right)
    )
    assert generate_action_fingerprint("task", "act", "tool", left) == (
        generate_action_fingerprint("task", "act", "tool", right)
    )
    # SHA-256 hex shape.
    fingerprint = compute_action_fingerprint("s", "t", left)
    assert len(fingerprint) == 64 and all(c in "0123456789abcdef" for c in fingerprint)


def test_action_fingerprint_changes_with_single_character() -> None:
    base = compute_action_fingerprint("git_rw", "git_commit", {"message": "hello"})
    tampered = compute_action_fingerprint("git_rw", "git_commit", {"message": "hellp"})
    assert base != tampered
    assert compute_action_fingerprint("git_rw", "git_commit", {"message": "hello"}) != (
        compute_action_fingerprint("git_rw", "git_branch", {"message": "hello"})
    )


# ---------------------------------------------------------------------------
# WebAuthn assertion unit verification (ephemeral keys, never hardcoded)
# ---------------------------------------------------------------------------


def test_verify_webauthn_assertion_unit_valid_and_tampered() -> None:
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    challenge = {"challenge_id": "cid-unit", "challenge": _b64u(os.urandom(32))}
    fingerprint = compute_action_fingerprint("postgres_rw", TIER3_TOOL, TIER3_ARGS)
    proof = _webauthn_proof(private_key, challenge, fingerprint)

    assert verify_webauthn_assertion(
        expected_challenge=challenge["challenge"],
        expected_action_fingerprint=fingerprint,
        submitted_action_fingerprint=fingerprint,
        client_data_json=proof["client_data_json"],
        authenticator_data=proof["authenticator_data"],
        signature=proof["signature"],
        public_key=public_pem,
    )

    # Tampered submitted fingerprint -> False before any crypto.
    assert not verify_webauthn_assertion(
        expected_challenge=challenge["challenge"],
        expected_action_fingerprint=fingerprint,
        submitted_action_fingerprint="0" * 64,
        client_data_json=proof["client_data_json"],
        authenticator_data=proof["authenticator_data"],
        signature=proof["signature"],
        public_key=public_pem,
    )
    # Signature from a different (unregistered) key -> False.
    other_key = ec.generate_private_key(ec.SECP256R1())
    bad_proof = _webauthn_proof(other_key, challenge, fingerprint)
    assert not verify_webauthn_assertion(
        expected_challenge=challenge["challenge"],
        expected_action_fingerprint=fingerprint,
        submitted_action_fingerprint=fingerprint,
        client_data_json=bad_proof["client_data_json"],
        authenticator_data=bad_proof["authenticator_data"],
        signature=bad_proof["signature"],
        public_key=public_pem,
    )
    # Garbage signature bytes -> False (fail-closed, no exception escapes).
    assert not verify_webauthn_assertion(
        expected_challenge=challenge["challenge"],
        expected_action_fingerprint=fingerprint,
        submitted_action_fingerprint=fingerprint,
        client_data_json=proof["client_data_json"],
        authenticator_data=proof["authenticator_data"],
        signature=_b64u(b"not-a-real-signature"),
        public_key=public_pem,
    )


def test_verify_totp_typed_unit_deterministic(monkeypatch) -> None:
    secret = _fresh_totp_secret()
    now = 1_700_000_000.0
    code = _totp_code(secret, now=now)
    assert verify_totp_typed(
        code=code, typed_confirmation="CONFIRM ABCD1234",
        short_fingerprint="ABCD1234", secret=secret, now=now,
    )
    assert not verify_totp_typed(
        code=code, typed_confirmation="CONFIRM WRONG999",
        short_fingerprint="ABCD1234", secret=secret, now=now,
    )
    assert not verify_totp_typed(
        code=_wrong_code(code), typed_confirmation="CONFIRM ABCD1234",
        short_fingerprint="ABCD1234", secret=secret, now=now,
    )
    assert not verify_totp_typed(
        code=code, typed_confirmation="CONFIRM ABCD1234",
        short_fingerprint="ABCD1234", secret="", now=now,
    )
    # Unset env-backed secret -> fail closed for any code.
    monkeypatch.delenv("AZARK_STEP_UP_TOTP_SECRET", raising=False)
    assert not verify_totp_typed(
        code=code, typed_confirmation="CONFIRM ABCD1234",
        short_fingerprint="ABCD1234", secret=None, now=now,
    )


def test_step_up_challenge_store_expiry_and_single_consume() -> None:
    fake_now = [1_000_000.0]
    store = StepUpChallengeStore(clock=lambda: fake_now[0])
    challenge = store.create("req-x", "fp-x")
    assert store.consume(challenge.challenge_id) is not None
    assert store.consume(challenge.challenge_id) is None  # single use

    challenge2 = store.create("req-y", "fp-y")
    fake_now[0] += 61
    assert store.consume(challenge2.challenge_id) is None  # expired after 61s


# ---------------------------------------------------------------------------
# Tier 3 WebAuthn over HTTP (permissions_router + real PolicyGate)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tier3_missing_step_up_http_403(tmp_path, auth_env) -> None:
    registry, store, gate, app, _ = _make_runtime(tmp_path)
    try:
        async with _client(app, auth_env) as client:
            req = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            res = await _http_decide(client, auth_env, req.request_id)
            assert res.status_code == 403, res.text
            stored = await store.get_request(req.request_id)
            assert stored.status.value == "PENDING"
    finally:
        _close_runtime(registry, store)


@pytest.mark.asyncio
async def test_tier3_valid_webauthn_succeeds_once_then_replay_rejected(
    tmp_path, auth_env
) -> None:
    registry, store, gate, app, private_key = _make_runtime(tmp_path)
    try:
        async with _client(app, auth_env) as client:
            req = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            challenge = await _http_challenge(client, auth_env, req.request_id)
            proof = _webauthn_proof(
                private_key, challenge, challenge["action_fingerprint"]
            )
            res = await _http_decide(client, auth_env, req.request_id, proof)
            assert res.status_code == 200, res.text
            assert res.json()["status"] == "APPROVED"
            assert res.json()["grant_id"]

            # Replay on the same (now decided) request is rejected.
            replay_same = await _http_decide(client, auth_env, req.request_id, proof)
            assert replay_same.status_code in (403, 409), replay_same.text

            # Replay of the exact consumed challenge/assertion on a fresh
            # identical request -> 403, fail-closed.
            req2 = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            assert gate.get_action_risk(req2)[3] == challenge["action_fingerprint"]
            replay_new = await _http_decide(client, auth_env, req2.request_id, proof)
            assert replay_new.status_code == 403, replay_new.text
    finally:
        _close_runtime(registry, store)


@pytest.mark.asyncio
async def test_tier3_webauthn_tampered_fingerprint_http_403(tmp_path, auth_env) -> None:
    registry, store, gate, app, private_key = _make_runtime(tmp_path)
    try:
        async with _client(app, auth_env) as client:
            req = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            challenge = await _http_challenge(client, auth_env, req.request_id)
            tampered = ("0" if challenge["action_fingerprint"][0] != "0" else "1") + (
                challenge["action_fingerprint"][1:]
            )
            proof = _webauthn_proof(
                private_key,
                challenge,
                challenge["action_fingerprint"],
                submitted_fingerprint=tampered,
            )
            res = await _http_decide(client, auth_env, req.request_id, proof)
            assert res.status_code == 403, res.text
            # Challenge was consumed by the failed attempt (anti-replay).
            assert gate.verify_step_up(req, proof) is False
    finally:
        _close_runtime(registry, store)


@pytest.mark.asyncio
async def test_tier3_webauthn_invalid_signature_http_403(tmp_path, auth_env) -> None:
    registry, store, gate, app, private_key = _make_runtime(tmp_path)
    try:
        async with _client(app, auth_env) as client:
            # Signature from an unregistered key.
            req = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            challenge = await _http_challenge(client, auth_env, req.request_id)
            other_key = ec.generate_private_key(ec.SECP256R1())
            proof = _webauthn_proof(
                private_key,
                challenge,
                challenge["action_fingerprint"],
                signing_key=other_key,
            )
            res = await _http_decide(client, auth_env, req.request_id, proof)
            assert res.status_code == 403, res.text

            # Garbage signature bytes.
            req2 = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            challenge2 = await _http_challenge(client, auth_env, req2.request_id)
            proof2 = _webauthn_proof(
                private_key,
                challenge2,
                challenge2["action_fingerprint"],
                signature_override=b"not-a-real-signature",
            )
            res2 = await _http_decide(client, auth_env, req2.request_id, proof2)
            assert res2.status_code == 403, res2.text
    finally:
        _close_runtime(registry, store)


@pytest.mark.asyncio
async def test_tier3_expired_challenge_http_403(tmp_path, auth_env) -> None:
    registry, store, gate, app, private_key = _make_runtime(tmp_path)
    try:
        fake_now = [time.time()]
        gate.step_up_challenges = StepUpChallengeStore(clock=lambda: fake_now[0])
        async with _client(app, auth_env) as client:
            req = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            challenge = await _http_challenge(client, auth_env, req.request_id)
            proof = _webauthn_proof(
                private_key, challenge, challenge["action_fingerprint"]
            )
            fake_now[0] += 61  # advance injectable clock past 60s TTL
            res = await _http_decide(client, auth_env, req.request_id, proof)
            assert res.status_code == 403, res.text
    finally:
        _close_runtime(registry, store)


# ---------------------------------------------------------------------------
# Tier 3 TOTP + typed confirmation over HTTP
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tier3_totp_unset_secret_fails_closed(tmp_path, auth_env, monkeypatch) -> None:
    monkeypatch.delenv("AZARK_STEP_UP_TOTP_SECRET", raising=False)
    registry, store, gate, app, _ = _make_runtime(tmp_path)
    try:
        secret = _fresh_totp_secret()
        async with _client(app, auth_env) as client:
            req = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            challenge = await _http_challenge(client, auth_env, req.request_id)
            proof = _totp_proof(challenge, secret)  # valid code, correct phrase
            res = await _http_decide(client, auth_env, req.request_id, proof)
            assert res.status_code == 403, res.text
    finally:
        _close_runtime(registry, store)


@pytest.mark.asyncio
async def test_tier3_totp_valid_succeeds_once_then_replay_rejected(
    tmp_path, auth_env, monkeypatch
) -> None:
    secret = _fresh_totp_secret()
    monkeypatch.setenv("AZARK_STEP_UP_TOTP_SECRET", secret)
    registry, store, gate, app, _ = _make_runtime(tmp_path)
    try:
        async with _client(app, auth_env) as client:
            req = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            challenge = await _http_challenge(client, auth_env, req.request_id)
            proof = _totp_proof(challenge, secret)
            res = await _http_decide(client, auth_env, req.request_id, proof)
            assert res.status_code == 200, res.text
            assert res.json()["status"] == "APPROVED"

            # Replay consumed challenge on a fresh identical request -> 403.
            req2 = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            replay = await _http_decide(client, auth_env, req2.request_id, proof)
            assert replay.status_code == 403, replay.text
            # Replay on the decided request itself is also rejected.
            replay_same = await _http_decide(client, auth_env, req.request_id, proof)
            assert replay_same.status_code in (403, 409), replay_same.text
    finally:
        _close_runtime(registry, store)


@pytest.mark.asyncio
async def test_tier3_totp_wrong_phrase_or_wrong_code_rejected(
    tmp_path, auth_env, monkeypatch
) -> None:
    secret = _fresh_totp_secret()
    monkeypatch.setenv("AZARK_STEP_UP_TOTP_SECRET", secret)
    registry, store, gate, app, _ = _make_runtime(tmp_path)
    try:
        async with _client(app, auth_env) as client:
            # Valid code, wrong typed phrase.
            req = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            challenge = await _http_challenge(client, auth_env, req.request_id)
            proof = _totp_proof(
                challenge, secret, phrase_override="CONFIRM WRONGFP"
            )
            res = await _http_decide(client, auth_env, req.request_id, proof)
            assert res.status_code == 403, res.text

            # Right typed phrase, wrong code.
            req2 = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
            challenge2 = await _http_challenge(client, auth_env, req2.request_id)
            proof2 = _totp_proof(
                challenge2,
                secret,
                code_override=_wrong_code(_totp_code(secret)),
            )
            res2 = await _http_decide(client, auth_env, req2.request_id, proof2)
            assert res2.status_code == 403, res2.text
    finally:
        _close_runtime(registry, store)


# ---------------------------------------------------------------------------
# Tier 4 absolute deny (HTTP + gate verify) and gate-layer defence in depth
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tier4_http_always_denied_even_with_valid_proofs(
    tmp_path, auth_env, monkeypatch
) -> None:
    secret = _fresh_totp_secret()
    monkeypatch.setenv("AZARK_STEP_UP_TOTP_SECRET", secret)
    registry, store, gate, app, private_key = _make_runtime(tmp_path)
    try:
        async with _client(app, auth_env) as client:
            req = await _make_request(
                store, "git_rw", "mcp:git_rw:git_reset", {}
            )
            _, _, _, fingerprint = gate.get_action_risk(req)
            short = fingerprint[:8].upper()

            # No challenge can ever be created for Tier 4.
            chal_res = await client.post(
                f"/api/v1/security/permissions/{req.request_id}/challenge",
                headers=auth_env,
            )
            assert chal_res.status_code == 403, chal_res.text

            # Fabricated-but-cryptographically-valid TOTP proof -> 403.
            totp_proof = {
                "method": "totp_typed",
                "challenge_id": "fabricated-challenge",
                "action_fingerprint": fingerprint,
                "totp_code": _totp_code(secret),
                "typed_confirmation": f"CONFIRM {short}",
            }
            res = await _http_decide(client, auth_env, req.request_id, totp_proof)
            assert res.status_code == 403, res.text

            # Fabricated-but-valid WebAuthn assertion -> 403.
            req2 = await _make_request(
                store, "git_rw", "mcp:git_rw:git_reset", {}
            )
            _, _, _, fingerprint2 = gate.get_action_risk(req2)
            fake_challenge = {
                "challenge_id": "fabricated-challenge",
                "challenge": _b64u(os.urandom(32)),
            }
            wa_proof = _webauthn_proof(private_key, fake_challenge, fingerprint2)
            res2 = await _http_decide(client, auth_env, req2.request_id, wa_proof)
            assert res2.status_code == 403, res2.text

            # No proof at all -> 403.
            req3 = await _make_request(
                store, "git_rw", "mcp:git_rw:git_reset", {}
            )
            res3 = await _http_decide(client, auth_env, req3.request_id)
            assert res3.status_code == 403, res3.text
    finally:
        _close_runtime(registry, store)


@pytest.mark.asyncio
async def test_tier4_step_up_verification_always_false(tmp_path, auth_env, monkeypatch) -> None:
    secret = _fresh_totp_secret()
    monkeypatch.setenv("AZARK_STEP_UP_TOTP_SECRET", secret)
    registry, store, gate, app, private_key = _make_runtime(tmp_path)
    try:
        req = await _make_request(store, "git_rw", "mcp:git_rw:git_reset", {})
        assert gate.create_step_up_challenge(req) is None
        _, _, _, fingerprint = gate.get_action_risk(req)

        # Even a manually-created challenge + valid WebAuthn proof fails:
        # verify_step_up only ever accepts Tier 3.
        challenge = gate.step_up_challenges.create(req.request_id, fingerprint)
        proof = _webauthn_proof(
            private_key,
            {"challenge_id": challenge.challenge_id, "challenge": challenge.challenge},
            fingerprint,
        )
        assert gate.verify_step_up(req, proof) is False

        challenge2 = gate.step_up_challenges.create(req.request_id, fingerprint)
        totp_proof = {
            "method": "totp_typed",
            "challenge_id": challenge2.challenge_id,
            "action_fingerprint": fingerprint,
            "totp_code": _totp_code(secret),
            "typed_confirmation": f"CONFIRM {fingerprint[:8].upper()}",
        }
        assert gate.verify_step_up(req, totp_proof) is False
    finally:
        _close_runtime(registry, store)


@pytest.mark.asyncio
async def test_tier4_denied_at_policy_gate_layer(tmp_path, auth_env) -> None:
    """Defence in depth: the authoritative gate itself must deny Tier 4.

    Calling ``process_dashboard_decision`` directly (as internal callers
    and the legacy Django permission view do) must never issue a grant
    for a permanently-denied tool, even though the FastAPI router also
    blocks it. Currently policy_gate.py only special-cases Tier 3
    step-up, so this expectation fails against the shipped gate.
    """
    registry, store, gate, app, _ = _make_runtime(tmp_path)
    try:
        req = await _make_request(store, "git_rw", "mcp:git_rw:git_reset", {})
        grant = await gate.process_dashboard_decision(
            req.request_id, "approve", decided_by="operator"
        )
        assert grant is None, "Tier 4 must be denied at the PolicyGate layer"
        stored = await store.get_request(req.request_id)
        assert stored.status.value != "APPROVED"
    finally:
        _close_runtime(registry, store)


# ---------------------------------------------------------------------------
# Tier 2 backwards compatibility
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tier2_http_and_gate_approve_without_step_up(tmp_path, auth_env) -> None:
    registry, store, gate, app, _ = _make_runtime(tmp_path)
    try:
        async with _client(app, auth_env) as client:
            req = await _make_request(
                store, "git_rw", "mcp:git_rw:git_commit", {"message": "phase4c"}
            )
            res = await _http_decide(client, auth_env, req.request_id)
            assert res.status_code == 200, res.text
            assert res.json()["status"] == "APPROVED"
            # Single-use at the HTTP layer: a second decision is rejected.
            replay = await _http_decide(client, auth_env, req.request_id)
            assert replay.status_code in (403, 409), replay.text

        req2 = await _make_request(
            store, "automation_rw", "mcp:automation_rw:n8n_create_workflow",
            {"name": "draft"},
        )
        grant = await gate.process_dashboard_decision(
            req2.request_id, "approve", decided_by="operator"
        )
        assert grant is not None
    finally:
        _close_runtime(registry, store)


@pytest.mark.asyncio
async def test_tier3_gate_without_step_up_ticket_denied(tmp_path, auth_env) -> None:
    registry, store, gate, app, _ = _make_runtime(tmp_path)
    try:
        req = await _make_request(store, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
        grant = await gate.process_dashboard_decision(
            req.request_id, "approve", decided_by="operator"
        )
        assert grant is None
        stored = await store.get_request(req.request_id)
        assert stored.status.value == "PENDING"
    finally:
        _close_runtime(registry, store)


# ---------------------------------------------------------------------------
# Frontend / backend contract alignment (static, offline)
# ---------------------------------------------------------------------------


def test_frontend_step_up_payload_matches_backend_proof_contract() -> None:
    webauthn_ts = (FRONTEND_ROOT / "lib" / "webauthn.ts").read_text(encoding="utf-8")
    card_tsx = (
        FRONTEND_ROOT / "components" / "chat" / "ApprovalActionCard.tsx"
    ).read_text(encoding="utf-8")
    router_text = (
        REPO_ROOT / "backend" / "azark_backend" / "api" / "v1" / "permissions_router.py"
    ).read_text(encoding="utf-8")
    # The router forwards body.step_up opaquely; the proof field names
    # are consumed in policy_gate.py / webauthn_gate.py.
    backend_text = router_text + (
        REPO_ROOT / "backend" / "azark_backend" / "core" / "security" / "policy_gate.py"
    ).read_text(encoding="utf-8") + (
        REPO_ROOT / "backend" / "azark_backend" / "core" / "security" / "webauthn_gate.py"
    ).read_text(encoding="utf-8")

    # StepUpPayload fields (frontend) == proof fields consumed by the gate.
    for field in (
        "challenge_id", "action_fingerprint", "credential_id",
        "authenticator_data", "client_data_json", "signature",
        "totp_code", "typed_confirmation",
    ):
        assert field in webauthn_ts, field
        assert field in backend_text, field
    assert 'buildStepUpPayload("webauthn"' in card_tsx
    assert 'buildStepUpPayload("totp_typed"' in card_tsx
    assert "$PSScriptRoot" not in webauthn_ts  # sanity: TS source, not a script

    # Challenge response fields line up on both sides.
    for field in (
        "challenge_id", "challenge", "action_fingerprint",
        "short_fingerprint", "allowed_methods", "typed_prompt",
    ):
        assert field in webauthn_ts, field
        assert field in router_text, field

    # Tier 3/4 presentation contract in the shipped frontend helpers.
    assert 'label: "Tier 3' in webauthn_ts or "Tier 3 · High-Impact" in webauthn_ts
    assert "Tier 4 · Permanently Denied" in webauthn_ts
    assert "locked: true" in webauthn_ts


def test_bff_decision_route_forwards_step_up() -> None:
    """End-to-end contract: the Next BFF decision route must forward the
    ``step_up`` proof to the backend, otherwise Tier 3 approvals through
    the shipped UI can never succeed (backend correctly 403s without it).
    Currently the BFF rebuilds the body with only request_id/decision/
    reason, dropping step_up entirely.
    """
    route = FRONTEND_ROOT / "app" / "api" / "permissions" / "decision" / "route.ts"
    text = route.read_text(encoding="utf-8")
    assert "step_up" in text, (
        "BFF decision route does not forward step_up to the backend"
    )
