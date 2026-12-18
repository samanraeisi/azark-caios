from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from api.v1.redesign_router import router as redesign_router
from core.redesign.models import RedesignTaskSpec, VerificationResult
from core.redesign.pipeline import FrontendRedesignOrchestrator, SliceEditResult
from core.redesign.worktree_manager import WorktreeHandle
from fastapi import FastAPI
from fastapi.testclient import TestClient

VIEWER_KEY = "viewer-key-for-redesign-test-01"
OPERATOR_KEY = "operator-key-for-redesign-test-01"
ADMIN_KEY = "admin-key-for-redesign-test-01"
EDGE_KEY = "edge-token-for-redesign-test-01"
ADMIN_ID = "redesign-owner"
REPOSITORY_ROOT = Path(__file__).resolve().parents[4]


class FakeWorktreeManager:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir()
        self.handles: dict[str, WorktreeHandle] = {}
        self.rollback_ids: list[str] = []

    def create_worktree(self, *, base_ref: str = "HEAD") -> WorktreeHandle:
        worktree_id = f"api-worktree-{len(self.handles) + 1}"
        path = self.root / worktree_id
        path.mkdir()
        handle = WorktreeHandle(
            worktree_id=worktree_id,
            repo_root=self.root,
            worktree_path=path,
            base_ref=base_ref,
            preview_port=47000 + len(self.handles),
            env_path=path / ".env",
        )
        self.handles[worktree_id] = handle
        return handle

    def rollback_worktree(self, handle: WorktreeHandle) -> None:
        self.rollback_ids.append(handle.worktree_id)
        shutil.rmtree(handle.worktree_path)
        handle.state = "ROLLED_BACK"


class FakeSandbox:
    require_os_sandbox = False


def _client(tmp_path: Path) -> tuple[TestClient, FakeWorktreeManager]:
    manager = FakeWorktreeManager(tmp_path / "worktrees")

    def build_task(request) -> RedesignTaskSpec:
        return RedesignTaskSpec(
            domain_slice=request.target_slice,
            proposal=request.goal,
            design=request.goal,
            tasks=[request.goal],
            props_contracts={"OverviewCard": "status: string"},
            logic_contracts={"useOverview": "status: string"},
        )

    def edit(_task: str, _handle: WorktreeHandle, _contracts) -> SliceEditResult:
        return SliceEditResult(
            diff="diff --git a/card.tsx b/card.tsx\n+layout",
            props_contracts_after={"OverviewCard": "status: string"},
            logic_contracts_after={"useOverview": "status: string"},
        )

    orchestrator = FrontendRedesignOrchestrator(
        worktree_manager=manager,
        parallel_readers={
            "code_graph": lambda _context: {"read_only": True},
            "baseline_audit": lambda _context: {"read_only": True},
            "memory_context": lambda _context: {"read_only": True},
        },
        verifier=lambda _handle, _iteration: VerificationResult(
            tsc_passed=True,
            axe_core_ran=True,
            vlm_critique_ran=True,
        ),
        slice_redesigner=edit,
        contract_verifier=lambda _handle, _task: True,
        owner_authorizer=lambda owner_id: owner_id == ADMIN_ID,
        sandbox_factory=lambda _handle: FakeSandbox(),
        design_document=REPOSITORY_ROOT / "DESIGN.md",
    )
    app = FastAPI()
    app.state.frontend_redesign_orchestrator = orchestrator
    app.state.redesign_task_builder = build_task
    app.include_router(redesign_router)
    return TestClient(app, raise_server_exceptions=False), manager


@pytest.fixture
def configured_auth(monkeypatch: pytest.MonkeyPatch):
    env_values = {
        "AZARK_VIEWER_KEY": VIEWER_KEY,
        "AZARK_API_KEY": OPERATOR_KEY,
        "AZARK_ADMIN_KEY": ADMIN_KEY,
        "EDGE_AUTH_TOKEN": EDGE_KEY,
        "AZARK_VIEWER_PRINCIPAL_ID": "redesign-viewer",
        "AZARK_OPERATOR_PRINCIPAL_ID": "redesign-operator",
        "AZARK_ADMIN_PRINCIPAL_ID": ADMIN_ID,
    }
    for name, value in env_values.items():
        monkeypatch.setenv(name, value)
    return env_values


def test_all_redesign_routes_fail_closed_without_auth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    for name in (
        "AZARK_VIEWER_KEY",
        "AZARK_API_KEY",
        "AZARK_ADMIN_KEY",
        "EDGE_AUTH_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    client, _manager = _client(tmp_path)
    run_body = {"target_slice": "components/overview", "goal": "Improve overview", "dry_run": True}

    responses = [
        client.get("/api/v1/redesign/catalog"),
        client.get("/api/v1/redesign/runs"),
        client.get("/api/v1/redesign/runs/missing"),
        client.get("/api/v1/redesign/runs/missing/events"),
        client.post("/api/v1/redesign/runs", json=run_body),
        client.post("/api/v1/redesign/runs/missing/approve", json={"confirm": True, "reason": "review"}),
        client.post("/api/v1/redesign/runs/missing/rollback"),
    ]

    assert all(response.status_code in {401, 403} for response in responses)


@pytest.mark.parametrize(
    "target_slice",
    [
        "../../etc/passwd",
        "..\\..\\Windows\\win.ini",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "%252e%252e%252fsecret",
    ],
)
def test_target_slice_rejects_traversal_and_absolute_paths(
    tmp_path: Path,
    configured_auth,
    target_slice: str,
):
    client, _manager = _client(tmp_path)

    response = client.post(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": OPERATOR_KEY},
        json={"target_slice": target_slice, "goal": "Improve the overview"},
    )

    assert response.status_code in {400, 422}


def test_catalog_run_sse_approve_and_rollback_lifecycle(
    tmp_path: Path,
    configured_auth,
):
    client, manager = _client(tmp_path)

    catalog = client.get(
        "/api/v1/redesign/catalog",
        headers={"X-AZARK-API-KEY": VIEWER_KEY},
    )
    assert catalog.status_code == 200
    catalog_payload = catalog.json()
    assert catalog_payload["design_md_present"] is True
    assert catalog_payload["agents_md_present"] is True
    assert catalog_payload["max_active_skills"] == 3
    assert catalog_payload["mcp_servers"] == [
        "codebase_memory",
        "shadcn_registry",
        "chrome_devtools_slim",
        "context7_docs",
        "playwright_rw",
    ]
    assert len(catalog_payload["skills"]) == 4

    created = client.post(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": OPERATOR_KEY},
        json={"target_slice": "components/overview", "goal": "Improve overview hierarchy"},
    )
    assert created.status_code == 201
    record = created.json()
    run_id = record["run_id"]
    assert record["target_slice"] == "components/overview"
    assert record["dry_run"] is True
    assert record["status"] == "PENDING_OWNER_APPROVAL"
    assert record["current_stage"] == 8
    assert record["hitl_review"]["can_rollback"] is True
    assert len(record["hitl_review"]["diff_hash"]) == 64

    listed = client.get(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": VIEWER_KEY},
    )
    inspected = client.get(
        f"/api/v1/redesign/runs/{run_id}",
        headers={"X-AZARK-API-KEY": VIEWER_KEY},
    )
    assert listed.status_code == inspected.status_code == 200
    assert listed.json()["count"] == 1
    assert inspected.json()["run_id"] == run_id

    events = client.get(
        f"/api/v1/redesign/runs/{run_id}/events",
        headers={"X-AZARK-API-KEY": VIEWER_KEY},
    )
    assert events.status_code == 200
    assert events.headers["content-type"].startswith("text/event-stream")
    assert "data: {\"run_id\":" in events.text
    assert "\"type\":\"STEP_STARTED\"" in events.text
    assert "\n\n" in events.text

    no_confirmation = client.post(
        f"/api/v1/redesign/runs/{run_id}/approve",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={},
    )
    assert no_confirmation.status_code == 400
    operator_approval = client.post(
        f"/api/v1/redesign/runs/{run_id}/approve",
        headers={"X-AZARK-API-KEY": OPERATOR_KEY},
        json={"confirm": True, "reason": "Owner review"},
    )
    assert operator_approval.status_code == 403
    approved = client.post(
        f"/api/v1/redesign/runs/{run_id}/approve",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
        json={"confirm": True, "reason": "Owner review"},
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED_READY_FOR_MERGE"

    rolled_back = client.post(
        f"/api/v1/redesign/runs/{run_id}/rollback",
        headers={"X-AZARK-API-KEY": ADMIN_KEY},
    )
    assert rolled_back.status_code == 200
    assert rolled_back.json()["status"] == "ROLLED_BACK"
    assert manager.rollback_ids
    assert manager.rollback_ids[0] in {"api-worktree-1"}


def test_unknown_run_returns_404_for_authenticated_reader(
    tmp_path: Path,
    configured_auth,
):
    client, _manager = _client(tmp_path)
    response = client.get(
        "/api/v1/redesign/runs/unknown",
        headers={"X-AZARK-API-KEY": VIEWER_KEY},
    )
    assert response.status_code == 404


def test_non_dry_run_requires_owner_role(tmp_path: Path, configured_auth):
    client, _manager = _client(tmp_path)

    response = client.post(
        "/api/v1/redesign/runs",
        headers={"X-AZARK-API-KEY": OPERATOR_KEY},
        json={
            "target_slice": "components/overview",
            "goal": "Improve overview",
            "dry_run": False,
        },
    )

    assert response.status_code == 403
