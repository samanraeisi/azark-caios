from __future__ import annotations

# Credential-shaped values in this test module are DUMMY/TEST fixtures only.

import pytest
from httpx import ASGITransport, AsyncClient

from core.playbooks.engine import PlaybookEngine
from core.playbooks.registry import PlaybookRegistry
from core.playbooks.schemas import PlaybookRule

from api.server import app

VIEWER_KEY = "trainer-test-viewer-key-2026"
OPERATOR_KEY = "trainer-test-operator-key-2026"  # DUMMY/TEST fixture
ADMIN_KEY = "trainer-test-administrator-key-2026"
VIEWER_HEADERS = {"X-AZARK-API-KEY": VIEWER_KEY}
OPERATOR_HEADERS = {"X-AZARK-API-KEY": OPERATOR_KEY}
ADMIN_HEADERS = {"X-AZARK-API-KEY": ADMIN_KEY}


@pytest.fixture(autouse=True)
def configure_api_auth(monkeypatch):
    monkeypatch.setenv("AZARK_VIEWER_KEY", VIEWER_KEY)
    monkeypatch.setenv("AZARK_API_KEY", OPERATOR_KEY)
    monkeypatch.setenv("AZARK_ADMIN_KEY", ADMIN_KEY)
    monkeypatch.setenv("EDGE_AUTH_TOKEN", "trainer-test-edge-token-2026")


def test_registry_loads_read_only_seed_playbooks_and_toolbox_assets(tmp_path):
    registry = PlaybookRegistry(tmp_path / "playbooks")

    playbook_ids = {playbook.playbook_id for playbook in registry.list_playbooks()}
    assets = registry.list_toolbox_assets()

    assert {
        "persian_response_qa",
        "safe_code_patch",
        "distillation_cycle",
    } <= playbook_ids
    assert all(registry.get_playbook(playbook_id).read_only for playbook_id in playbook_ids)
    assert {asset.asset_id for asset in assets} >= {
        "distillation_trace_collector",
        "safe_patch_tool",
        "distillation_pipeline_tests",
    }


def test_toolbox_manifest_persists_atomically_without_changing_seed_assets(tmp_path):
    registry = PlaybookRegistry(tmp_path / "playbooks")
    assets = registry.list_toolbox_assets()
    registry.save_toolbox_manifest(assets)

    assert registry.toolbox_manifest_path.is_file()
    assert registry.list_toolbox_assets() == assets
    assert not list((tmp_path / "playbooks").rglob("*.tmp"))


def test_self_review_deterministically_blocks_hidden_reasoning_and_secrets(tmp_path):
    engine = PlaybookEngine(PlaybookRegistry(tmp_path / "playbooks"))

    review = engine.run_self_review(
        "safe_code_patch",
        "<think>private reasoning</think>\n"
        'Patch metadata contains {"api_key": "visible-secret"}.\n'
        "Verify with pytest tests/core/test_safe_patch.py.",
    )

    assert not review.passed
    assert review.checks["no_hidden_reasoning"] is False
    assert review.checks["no_embedded_secrets"] is False
    assert len(review.blockers) == 2


def test_failure_proposal_is_pending_without_mutating_active_playbook(tmp_path):
    registry = PlaybookRegistry(tmp_path / "playbooks")
    engine = PlaybookEngine(registry)
    original = registry.get_playbook("safe_code_patch")

    proposal = engine.propose_patch_from_failure(
        "safe_code_patch",
        "A patch reached handoff without a verified regression test.",
        PlaybookRule(
            rule_id="require_regression_test",
            description="Require a concrete regression test for behavior changes.",
            check="has_verification",
        ),
    )

    assert proposal.status == "pending_owner_approval"
    assert proposal.approval_policy == "AZK-R15"
    assert registry.get_proposal(proposal.proposal_id) == proposal
    assert registry.get_playbook("safe_code_patch") == original


def test_patch_approval_fails_closed_when_owner_has_not_approved(tmp_path):
    engine = PlaybookEngine(PlaybookRegistry(tmp_path / "playbooks"))
    proposal = engine.propose_patch_from_failure(
        "safe_code_patch",
        "The review missed a test requirement.",
        {
            "rule_id": "require_test_command",
            "description": "Include a reproducible test command.",
            "check": "has_verification",
        },
    )

    with pytest.raises(PermissionError, match="AZK-R15"):
        engine.approve_patch(proposal.proposal_id, owner_approved=False)


def test_owner_approval_atomically_bumps_playbook_version(tmp_path):
    registry = PlaybookRegistry(tmp_path / "playbooks")
    engine = PlaybookEngine(registry)
    proposal = engine.propose_patch_from_failure(
        "safe_code_patch",
        "A prior patch did not include a validation command.",
        {
            "rule_id": "require_test_command",
            "description": "Include a reproducible test command.",
            "check": "has_verification",
        },
    )

    updated = engine.approve_patch(proposal.proposal_id, owner_approved=True)

    assert updated.version == proposal.base_version + 1
    assert updated.read_only is False
    assert registry.get_playbook("safe_code_patch").version == updated.version
    assert registry.get_proposal(proposal.proposal_id).status == "approved"
    assert not list((tmp_path / "playbooks").rglob("*.tmp"))


@pytest.mark.asyncio
async def test_playbooks_list_requires_auth():
    """Tests that GET /api/v1/playbooks/ requires authentication."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/playbooks/")
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_playbooks_list_with_viewer():
    """Tests that GET /api/v1/playbooks/ works with viewer role."""
    transport = ASGITransport(app=app)
    app.state.playbook_engine = PlaybookEngine()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/playbooks/", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) >= 3
        playbook_ids = {pb["playbook_id"] for pb in data}
        assert {"persian_response_qa", "safe_code_patch", "distillation_cycle"} <= playbook_ids


@pytest.mark.asyncio
async def test_playbooks_toolbox_requires_auth():
    """Tests that GET /api/v1/playbooks/toolbox requires authentication."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/playbooks/toolbox")
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_playbooks_toolbox_with_viewer():
    """Tests that GET /api/v1/playbooks/toolbox works with viewer role."""
    transport = ASGITransport(app=app)
    app.state.playbook_engine = PlaybookEngine()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/playbooks/toolbox", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        asset_ids = {asset["asset_id"] for asset in data}
        assert {"distillation_trace_collector", "safe_patch_tool", "distillation_pipeline_tests"} <= asset_ids


@pytest.mark.asyncio
async def test_playbooks_self_review_requires_operator():
    """Tests that POST /api/v1/playbooks/{id}/self-review requires OPERATOR role."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Viewer should be forbidden (needs OPERATOR)
        resp = await client.post(
            "/api/v1/playbooks/safe_code_patch/self-review",
            headers=VIEWER_HEADERS,
            json={"artifact_text": "test", "metadata": {}},
        )
        assert resp.status_code == 403


@pytest.mark.asyncio
async def test_playbooks_self_review_with_operator():
    """Tests that POST /api/v1/playbooks/{id}/self-review works with operator role."""
    transport = ASGITransport(app=app)
    app.state.playbook_engine = PlaybookEngine()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/playbooks/safe_code_patch/self-review",
            headers=OPERATOR_HEADERS,
            json={
                "artifact_text": (
                    "--- a/core/tools/safe_patch.py\n"
                    "+++ b/core/tools/safe_patch.py\n"
                    "@@ -1 +1 @@\n"
                    "-value = 1\n"
                    "+value = 2\n"
                    "Verify with pytest tests/core/test_safe_patch.py."
                ),
                "metadata": {},
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["playbook_id"] == "safe_code_patch"
        assert data["passed"] is True
        assert "required_verification" in data["checks"]


@pytest.mark.asyncio
async def test_playbooks_self_review_blocks_hidden_reasoning():
    """Tests that self-review blocks hidden reasoning."""
    transport = ASGITransport(app=app)
    app.state.playbook_engine = PlaybookEngine()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/playbooks/safe_code_patch/self-review",
            headers=OPERATOR_HEADERS,
            json={
                "artifact_text": "<think>hidden reasoning</think>\nPatch content.",
                "metadata": {},
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["passed"] is False
        assert data["checks"]["no_hidden_reasoning"] is False


@pytest.mark.asyncio
async def test_playbooks_patches_list_requires_auth():
    """Tests that GET /api/v1/playbooks/patches requires authentication."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/playbooks/patches")
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_playbooks_patches_list_with_viewer():
    """Tests that GET /api/v1/playbooks/patches works with viewer role."""
    transport = ASGITransport(app=app)
    app.state.playbook_engine = PlaybookEngine()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/playbooks/patches", headers=VIEWER_HEADERS)
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)


@pytest.mark.asyncio
async def test_playbooks_patch_approve_requires_admin():
    """Tests that POST /api/v1/playbooks/patches/{id}/approve requires ADMIN role."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Viewer should be forbidden
        resp = await client.post(
            "/api/v1/playbooks/patches/test_proposal/approve",
            headers=VIEWER_HEADERS,
            json={"owner_approved": True},
        )
        assert resp.status_code == 403
        # Operator should be forbidden (needs ADMIN)
        resp = await client.post(
            "/api/v1/playbooks/patches/test_proposal/approve",
            headers=OPERATOR_HEADERS,
            json={"owner_approved": True},
        )
        assert resp.status_code == 403


@pytest.mark.asyncio
async def test_playbooks_patch_approve_fails_closed_without_owner_approved():
    """Tests that approve endpoint returns 403 when owner_approved is not True (AZK-R15)."""
    transport = ASGITransport(app=app)
    app.state.playbook_engine = PlaybookEngine()
    # First create a proposal
    engine = app.state.playbook_engine
    proposal = engine.propose_patch_from_failure(
        "safe_code_patch",
        "Test failure",
        {"rule_id": "test_rule", "description": "Test", "check": "has_verification"},
    )
    proposal_id = proposal.proposal_id

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Missing owner_approved
        resp = await client.post(
            f"/api/v1/playbooks/patches/{proposal_id}/approve",
            headers=ADMIN_HEADERS,
            json={},
        )
        assert resp.status_code == 403
        assert "AZK-R15" in resp.text

        # owner_approved=false
        resp = await client.post(
            f"/api/v1/playbooks/patches/{proposal_id}/approve",
            headers=ADMIN_HEADERS,
            json={"owner_approved": False},
        )
        assert resp.status_code == 403
        assert "AZK-R15" in resp.text


@pytest.mark.asyncio
async def test_playbooks_patch_approve_with_owner_approved():
    """Tests that POST /api/v1/playbooks/patches/{id}/approve works with owner_approved=True."""
    transport = ASGITransport(app=app)
    app.state.playbook_engine = PlaybookEngine()
    engine = app.state.playbook_engine
    proposal = engine.propose_patch_from_failure(
        "safe_code_patch",
        "Test failure for approval",
        {"rule_id": "require_test_command", "description": "Include a reproducible test command.", "check": "has_verification"},
    )
    proposal_id = proposal.proposal_id

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            f"/api/v1/playbooks/patches/{proposal_id}/approve",
            headers=ADMIN_HEADERS,
            json={"owner_approved": True},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["playbook_id"] == "safe_code_patch"
        assert data["version"] == proposal.base_version + 1
        assert data["read_only"] is False


@pytest.mark.asyncio
async def test_playbooks_patch_approve_not_found():
    """Tests that approve returns 404 for non-existent proposal."""
    transport = ASGITransport(app=app)
    app.state.playbook_engine = PlaybookEngine()
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/playbooks/patches/nonexistent/approve",
            headers=ADMIN_HEADERS,
            json={"owner_approved": True},
        )
        assert resp.status_code == 404
