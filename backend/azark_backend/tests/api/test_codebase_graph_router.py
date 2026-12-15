"""Unit tests for the operational Codebase Knowledge Graph router."""

from __future__ import annotations

# Credential-shaped values in this test module are DUMMY/TEST fixtures only.

import sqlite3
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.codebase_graph_router import load_codebase_graph, router
from api.v1 import codebase_graph_router as codebase_module
from core.security.api_auth import AuthPrincipal, Role
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.policy_gate import PendingApprovalStore, PolicyGate


def _seed_sample_db(db_path: Path, root_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        f"""
        CREATE TABLE projects (name TEXT, indexed_at TEXT, root_path TEXT);
        CREATE TABLE nodes (
            id INTEGER PRIMARY KEY,
            project TEXT,
            label TEXT,
            name TEXT,
            qualified_name TEXT,
            file_path TEXT,
            start_line INTEGER,
            end_line INTEGER,
            properties TEXT
        );
        CREATE TABLE edges (
            id INTEGER PRIMARY KEY,
            project TEXT,
            source_id INTEGER,
            target_id INTEGER,
            type TEXT,
            properties TEXT
        );
        INSERT INTO projects VALUES ('example-workspace', '2026-11-22T13:10:37Z', '{root_path}');
        INSERT INTO projects VALUES ('example-workspace::missed', '2026-11-22T13:10:37Z', '');
        INSERT INTO nodes VALUES (1, 'example-workspace', 'Project', 'example-workspace', 'example-workspace', '{{}}', 0, 0, '{{}}');
        INSERT INTO nodes VALUES (2, 'example-workspace', 'File', 'server.py', 'api.server', 'app.py', 1, 20, '{{}}');
        INSERT INTO nodes VALUES (3, 'example-workspace', 'Class', 'NexusCore', 'nexus.NexusCore', 'core.py', 1, 10, '{{}}');
        INSERT INTO nodes VALUES (4, 'example-workspace', 'Method', 'dispatch', 'nexus.NexusCore.dispatch', 'core.py', 2, 8, '{{}}');
        INSERT INTO nodes VALUES (5, 'example-workspace', 'Function', 'helper_fn', 'utils.helper_fn', 'utils.py', 1, 5, '{{}}');
        INSERT INTO edges VALUES (1, 'example-workspace', 1, 2, 'CONTAINS_FILE', '{{}}');
        INSERT INTO edges VALUES (2, 'example-workspace', 2, 3, 'IMPORTS', '{{}}');
        INSERT INTO edges VALUES (3, 'example-workspace', 3, 4, 'DEFINES_METHOD', '{{}}');
        INSERT INTO edges VALUES (4, 'example-workspace', 4, 5, 'CALLS', '{{}}');
        """
    )
    conn.commit()
    conn.close()


def test_load_codebase_graph_modes_and_local_hops(tmp_path: Path) -> None:
    db_file = tmp_path / "example-workspace.db"
    _seed_sample_db(db_file, tmp_path)

    arch = load_codebase_graph(db_path=db_file, mode="architecture")
    assert arch["db_available"] is True
    assert arch["stats"]["total_nodes"] == 5
    assert arch["stats"]["returned_nodes"] == 3
    assert arch["nodes"][0]["file_path"] == ""

    full = load_codebase_graph(db_path=db_file, mode="full")
    assert full["stats"]["returned_nodes"] == 5
    assert full["stats"]["returned_edges"] == 4

    local_1hop = load_codebase_graph(db_path=db_file, focus_id=3, hops=1)
    assert local_1hop["mode"] == "local"
    assert {n["id"] for n in local_1hop["nodes"]} == {2, 3, 4}


def test_load_codebase_graph_missing_db_graceful(tmp_path: Path) -> None:
    res = load_codebase_graph(db_path=tmp_path / "does_not_exist.db")
    assert res["db_available"] is False
    assert res["nodes"] == []
    assert res["edges"] == []


def test_graph_db_resolver_skips_non_graph_databases(tmp_path: Path, monkeypatch) -> None:
    """Layer 2B regression: activity.db/_config.db in the shared cache dir must
    never be selected as the graph DB (caused HTTP 500 'no such table: projects')."""
    import os
    import time

    cache_dir = tmp_path / ".cache" / "codebase-memory-mcp"
    cache_dir.mkdir(parents=True)
    graph_db = cache_dir / "example-workspace.db"
    _seed_sample_db(graph_db, tmp_path)
    activity_db = cache_dir / "activity.db"
    conn = sqlite3.connect(str(activity_db))
    conn.execute("CREATE TABLE activity_meta (key TEXT, value TEXT)")
    conn.commit()
    conn.close()
    config_db = cache_dir / "_config.db"
    conn = sqlite3.connect(str(config_db))
    conn.execute("CREATE TABLE config (key TEXT, value TEXT)")
    conn.commit()
    conn.close()
    # Make the non-graph databases strictly newest by mtime.
    now = time.time()
    os.utime(graph_db, (now - 200, now - 200))
    os.utime(config_db, (now - 100, now - 100))
    os.utime(activity_db, (now, now))

    monkeypatch.delenv("AZARK_CODEBASE_MEMORY_DB", raising=False)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    resolved = codebase_module._resolve_graph_db_path()
    assert resolved == graph_db
    graph = load_codebase_graph(mode="full")
    assert graph["db_available"] is True
    assert graph["stats"]["returned_nodes"] == 5
    assert graph["stats"]["returned_edges"] == 4


def test_load_graph_schema_invalid_db_is_graceful(tmp_path: Path) -> None:
    bad_db = tmp_path / "activity.db"
    conn = sqlite3.connect(str(bad_db))
    conn.execute("CREATE TABLE activity_meta (key TEXT, value TEXT)")
    conn.commit()
    conn.close()
    res = load_codebase_graph(db_path=bad_db, mode="full")
    assert res["db_available"] is False
    assert res["nodes"] == []
    assert res["edges"] == []


def test_pick_project_prefers_current_repo_root_over_stale_newer(tmp_path: Path) -> None:
    repo_root = Path(codebase_module.__file__).resolve().parents[4]
    stale_root = tmp_path / "stale-workspace"
    stale_root.mkdir()
    db_file = tmp_path / "multi.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        f"""
        CREATE TABLE projects (name TEXT, indexed_at TEXT, root_path TEXT);
        CREATE TABLE nodes (id INTEGER PRIMARY KEY, project TEXT, label TEXT, name TEXT,
            qualified_name TEXT, file_path TEXT, start_line INTEGER, end_line INTEGER, properties TEXT);
        CREATE TABLE edges (id INTEGER PRIMARY KEY, project TEXT, source_id INTEGER,
            target_id INTEGER, type TEXT, properties TEXT);
        INSERT INTO projects VALUES ('stale-workspace', '2026-12-20T00:00:00Z', '{stale_root}');
        INSERT INTO projects VALUES ('current-workspace', '2026-12-01T00:00:00Z', '{repo_root}');
        INSERT INTO nodes VALUES (1, 'stale-workspace', 'File', 'stale.py', 'stale', 'stale.py', 1, 3, '{{}}');
        INSERT INTO nodes VALUES (2, 'current-workspace', 'File', 'current.py', 'current', 'current.py', 1, 3, '{{}}');
        """
    )
    conn.commit()
    conn.close()
    graph = load_codebase_graph(db_path=db_file, mode="full")
    assert graph["project"] == "current-workspace"
    assert graph["root_path"] == str(repo_root)
    assert [n["name"] for n in graph["nodes"]] == ["current.py"]


def test_resolve_workspace_root_ignores_stale_db_root(tmp_path: Path, monkeypatch) -> None:
    stale_root = tmp_path / "stale-workspace"
    stale_root.mkdir()
    db_file = tmp_path / "stale.db"
    _seed_sample_db(db_file, stale_root)
    monkeypatch.delenv("AZARK_WORKSPACE_ROOT", raising=False)
    monkeypatch.setenv("AZARK_CODEBASE_MEMORY_DB", str(db_file))
    resolved = codebase_module._resolve_workspace_root()
    assert resolved == Path(codebase_module.__file__).resolve().parents[4]


def test_codebase_graph_snippet_and_edit_endpoints(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    sample_file = ws / "app.py"
    sample_file.write_text("def hello():\n    return 'v1'\n", encoding="utf-8")
    (ws / ".env").write_text("SECRET=123\n", encoding="utf-8")

    db_file = tmp_path / "example-workspace.db"
    _seed_sample_db(db_file, ws)
    monkeypatch.setenv("AZARK_CODEBASE_MEMORY_DB", str(db_file))
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(ws))
    monkeypatch.setenv("AZARK_API_KEY", "test-operator-key-0123456789")  # DUMMY/TEST fixture
    monkeypatch.setenv("AZARK_AUTH_ENABLED", "true")

    app = FastAPI()
    app.include_router(router)
    registry = TrustedExecutionRegistry()
    app.state.policy_gate = PolicyGate(registry=registry, store=PendingApprovalStore())
    client = TestClient(app)

    # Unauthenticated calls must fail closed
    assert client.get("/api/v1/codebase/graph").status_code in (401, 403)
    assert client.post("/api/v1/codebase/edit", json={"file_path": "app.py", "content": "x"}).status_code in (401, 403)

    headers = {"X-AZARK-API-KEY": "test-operator-key-0123456789"}  # DUMMY/TEST fixture
    principal = AuthPrincipal(role=Role.OPERATOR, actor="test-editor", credential_source="test")
    app.dependency_overrides[codebase_module.OPERATOR_AUTH] = lambda: principal

    ok = client.get("/api/v1/codebase/graph?mode=full", headers=headers)
    assert ok.status_code == 200
    assert len(ok.json()["nodes"]) == 5

    snip = client.get("/api/v1/codebase/snippet?file_path=app.py", headers=headers)
    assert snip.status_code == 200
    assert "return 'v1'" in snip.json()["content"]

    # Secret files and path traversal must remain blocked
    assert client.get("/api/v1/codebase/snippet?file_path=.env", headers=headers).status_code == 403
    assert client.post("/api/v1/codebase/edit", json={"file_path": "../escape.py", "content": "x"}, headers=headers).status_code == 403

    for extension in (".keystore", ".jks"):
        protected = ws / f"secret{extension}"
        protected.write_text("private material\n", encoding="utf-8")
        assert client.get(
            f"/api/v1/codebase/snippet?file_path={protected.name}",
            headers=headers,
        ).status_code == 403
        denied_edit = client.post(
            "/api/v1/codebase/edit",
            json={"file_path": protected.name, "content": "overwritten"},
            headers=headers,
        )
        assert denied_edit.status_code == 403
        assert protected.read_text(encoding="utf-8") == "private material\n"

    outside = tmp_path / "outside.py"
    outside.write_text("outside\n", encoding="utf-8")
    (ws / "outside-link.py").symlink_to(outside)
    assert client.get(
        "/api/v1/codebase/snippet?file_path=outside-link.py",
        headers=headers,
    ).status_code == 403
    assert outside.read_text(encoding="utf-8") == "outside\n"

    # Authorized edit writes atomically inside workspace
    edit_args = {
        "file_path": "app.py",
        "content": "def hello():\n    return 'v2'\n",
        "actor": principal.actor,
        "role": principal.role.name,
        "operation": "codebase_edit",
    }
    task_id = f"codebase-edit:{principal.actor}:{principal.role.name}"
    action_id = "test-edit-once"
    grant = registry.issue_grant(
        tool_name="write_file",
        task_id=task_id,
        action_id=action_id,
        fingerprint=generate_action_fingerprint(task_id, action_id, "write_file", edit_args),
        source=ApprovalSource.USER_CLI,
        target_path="app.py",
    )
    edit = client.post(
        "/api/v1/codebase/edit",
        json={
            "file_path": "app.py",
            "content": edit_args["content"],
            "approval_grant_id": str(grant.grant_id),
        },
        headers=headers,
    )
    assert edit.status_code == 200
    assert edit.json()["status"] == "saved"
    assert "return 'v2'" in sample_file.read_text(encoding="utf-8")
    saved_content = sample_file.read_bytes()

    replay = client.post(
        "/api/v1/codebase/edit",
        json={
            "file_path": "app.py",
            "content": edit_args["content"],
            "approval_grant_id": str(grant.grant_id),
        },
        headers=headers,
    )
    assert replay.status_code == 403
    assert sample_file.read_bytes() == saved_content

    missing = client.post(
        "/api/v1/codebase/edit",
        json={"file_path": "app.py", "content": "unapproved\n"},
        headers=headers,
    )
    assert missing.status_code == 403
    assert sample_file.read_bytes() == saved_content

    mismatched_args = {**edit_args, "content": "different approved content\n"}
    mismatched_action = "test-edit-mismatch"
    mismatched_grant = registry.issue_grant(
        tool_name="write_file",
        task_id=task_id,
        action_id=mismatched_action,
        fingerprint=generate_action_fingerprint(
            task_id,
            mismatched_action,
            "write_file",
            mismatched_args,
        ),
        source=ApprovalSource.USER_CLI,
        target_path="app.py",
    )
    mismatch = client.post(
        "/api/v1/codebase/edit",
        json={
            "file_path": "app.py",
            "content": "unapproved\n",
            "approval_grant_id": str(mismatched_grant.grant_id),
        },
        headers=headers,
    )
    assert mismatch.status_code == 403
    assert sample_file.read_bytes() == saved_content

    expired_action = "test-edit-expired"
    expired_grant = registry.issue_grant(
        tool_name="write_file",
        task_id=task_id,
        action_id=expired_action,
        fingerprint=generate_action_fingerprint(
            task_id,
            expired_action,
            "write_file",
            edit_args,
        ),
        source=ApprovalSource.USER_CLI,
        ttl_seconds=-1,
        target_path="app.py",
    )
    expired = client.post(
        "/api/v1/codebase/edit",
        json={
            "file_path": "app.py",
            "content": edit_args["content"],
            "approval_grant_id": str(expired_grant.grant_id),
        },
        headers=headers,
    )
    assert expired.status_code == 403
    assert sample_file.read_bytes() == saved_content
