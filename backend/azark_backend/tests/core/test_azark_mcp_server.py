import hashlib
import sqlite3
import pytest

from core.mcp.azark_mcp_server import (
    get_shell_history,
    inspect_workspace_file,
    list_workspace_files,
    mcp,
    register_azark_local_mcp,
)
from nexus.infrastructure.adapters.mcp_adapter import McpNexusAdapter


@pytest.mark.asyncio
async def test_mcp_server_auto_generates_tool_schemas():
    tools = await mcp.list_tools()
    by_name = {t.name: t for t in tools}
    assert {"get_shell_history", "inspect_workspace_file", "list_workspace_files"}.issubset(by_name.keys())
    inspect_schema = getattr(by_name["inspect_workspace_file"], "inputSchema", None) or getattr(
        by_name["inspect_workspace_file"], "input_schema", {}
    )
    assert "relative_path" in (inspect_schema.get("properties") or {})


def test_workspace_tools_enforce_root_boundary(tmp_path, monkeypatch):
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(tmp_path))
    sample = tmp_path / "hello.txt"
    sample.write_text("line1\nline2\nline3\n", encoding="utf-8")

    assert list_workspace_files(".") == ["hello.txt"]
    assert inspect_workspace_file("hello.txt", start_line=2, max_lines=1) == "line2"

    with pytest.raises(ValueError):
        inspect_workspace_file("../etc/passwd")


def test_get_shell_history_reads_persisted_opencode_db(tmp_path, monkeypatch):
    proj = tmp_path / "repo"
    proj.mkdir()
    p_hash = hashlib.sha256(str(proj.resolve()).encode("utf-8")).hexdigest()[:12]
    persist_root = tmp_path / "shell_home"
    db_path = persist_root / p_hash / "home" / ".local" / "share" / "opencode" / "opencode.db"
    db_path.parent.mkdir(parents=True)

    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE session_v2 (id TEXT, slug TEXT, directory TEXT, title TEXT, time_updated INTEGER)")
    con.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, data TEXT)")
    con.execute("INSERT INTO session_v2 VALUES ('ses_mcp_1', 'clean-mcp', '/workspace', 'MCP Test', 1795200999)")
    con.execute('INSERT INTO session_message VALUES (\'msg_mcp_1\', \'ses_mcp_1\', \'user\', \'{"text":"hello mcp"}\')')
    con.commit()
    con.close()

    monkeypatch.setenv("AZARK_SHELL_PERSIST_ROOT", str(persist_root))
    res = get_shell_history(project_dir=str(proj))
    assert len(res["sessions"]) == 1
    assert res["sessions"][0]["id"] == "ses_mcp_1"
    assert "hello mcp" in res["messages"][0]["preview"]


def test_register_azark_local_mcp_wires_into_mcp_nexus_adapter():
    adapter = McpNexusAdapter()
    spec = register_azark_local_mcp(adapter)
    assert spec.server_id == "azark_local_tools"
    assert "azark_local_tools" in adapter._servers
    assert spec.transport == "stdio"
    assert spec.read_only is True
    assert "get_shell_history" in spec.allowed_tools
    assert spec.command[-2:] == ["-m", "core.mcp.azark_mcp_server"]


@pytest.mark.asyncio
async def test_native_mcp_http_endpoint_exposes_and_calls_decorator_tools(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    from httpx import ASGITransport, AsyncClient
    from api.server import app

    if getattr(app.state, "nexus", None) is None:
        monkeypatch.setattr(
            app.state,
            "nexus",
            SimpleNamespace(event_bus=None, adapter_catalog=None),
            raising=False,
        )
    monkeypatch.setenv("AZARK_WORKSPACE_ROOT", str(tmp_path))
    (tmp_path / "demo.txt").write_text("alpha\nbeta\n", encoding="utf-8")

    api_key = os.getenv("AZARK_API_KEY") or "azark-test-operator-key"
    monkeypatch.setenv("AZARK_API_KEY", api_key)
    headers = {"Authorization": f"Bearer {api_key}"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_list = await client.post(
            "/api/v1/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert r_list.status_code == 200
        names = {t["name"] for t in r_list.json()["result"]["tools"]}
        assert {"get_shell_history", "inspect_workspace_file", "list_workspace_files"}.issubset(names)

        r_call = await client.post(
            "/api/v1/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "inspect_workspace_file", "arguments": {"relative_path": "demo.txt"}},
            },
        )
        assert r_call.status_code == 200
        body = r_call.json()["result"]
        assert body.get("isError") is not True
        assert "alpha" in str(body)


@pytest.mark.asyncio
async def test_migrated_kiwix_and_memory_tools_auto_registered():
    from types import SimpleNamespace
    from core.mcp.azark_mcp_server import (
        call_azark_mcp_tool,
        list_azark_mcp_tool_definitions,
    )

    defs = {d["name"]: d for d in await list_azark_mcp_tool_definitions()}
    assert "kiwix_search" in defs
    assert "memory_resolve_context" in defs
    assert "query" in defs["kiwix_search"]["inputSchema"].get("properties", {})
    assert "depth" in defs["memory_resolve_context"]["inputSchema"].get("properties", {})

    class _FakeRegistry:
        def execute_tool(self, name, **kwargs):
            return SimpleNamespace(
                success=True,
                evidence="kiwix-test-hit",
                data={"matches": [{"title": "FastAPI", "query": kwargs["query"]}]},
                error_message=None,
            )

    fake_nexus = SimpleNamespace(tool_registry=_FakeRegistry())
    out = await call_azark_mcp_tool("kiwix_search", {"query": "FastAPI"}, nexus=fake_nexus)
    assert out["evidence"] == "kiwix-test-hit"
    assert out["matches"][0]["title"] == "FastAPI"
