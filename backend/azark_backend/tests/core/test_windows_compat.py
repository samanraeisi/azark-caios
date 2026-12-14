"""
Cross-platform (Fedora Linux / Windows 11) compatibility verification suite.
Validates dynamic workspace resolution, PolicyGate prefix-bypass resistance,
UTF-8 tool output handling, and bilingual Kiwix search against real modules.
"""

from __future__ import annotations

import inspect
from pathlib import Path
import pytest

from core.agents.adapters.opencode_acp_adapter import OpenCodeACPAdapter
from core.memory.nomad_client import NomadVaultClient
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.tools.bounded_diagnostic_tools import GitStatusInspectTool, KiwixSearchTool


def test_opencode_adapter_has_no_hardcoded_linux_home():
    src = inspect.getsource(OpenCodeACPAdapter)
    assert "/home/developer" not in src
    assert Path(OpenCodeACPAdapter.DEFAULT_WORKSPACE_ROOT).exists()


def test_policy_gate_blocks_sibling_prefix_path_bypass(tmp_path):
    workspace = tmp_path / "azark_ws"
    sibling = tmp_path / "azark_ws_evil"
    workspace.mkdir()
    sibling.mkdir()
    evil_file = sibling / "secret.txt"
    evil_file.write_text("do-not-touch", encoding="utf-8")

    gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())
    denied = gate.evaluate_workspace_scoped_trust(
        tool_name="sandbox_read_file",
        arguments={"file_path": str(evil_file)},
        workspace_root=str(workspace),
        task_id="task-prefix-test",
        action_id="act-1",
    )
    assert denied is None

    safe_file = workspace / "ok.txt"
    safe_file.write_text("ok", encoding="utf-8")
    allowed = gate.evaluate_workspace_scoped_trust(
        tool_name="sandbox_read_file",
        arguments={"file_path": str(safe_file)},
        workspace_root=str(workspace),
        task_id="task-prefix-test",
        action_id="act-2",
    )
    assert allowed is not None


def test_opencode_forbidden_marker_blocks_core_paths(tmp_path):
    ws = tmp_path / "repo"
    core_dir = ws / "azark_backend" / "core"
    core_dir.mkdir(parents=True)

    adapter = OpenCodeACPAdapter(workspace_root=ws)
    with pytest.raises(PermissionError):
        adapter._validate_workspace(str(core_dir))


def test_git_status_tool_runs_real_utf8_command():
    tool = GitStatusInspectTool()
    res = tool._run()
    assert res.success is True
    assert res.data["branch"] != "unknown"


@pytest.mark.asyncio
async def test_nomad_kiwix_live_bilingual_search():
    client = NomadVaultClient()
    en_hits = await client.search_kiwix("bash", limit=3)
    fa_hits = await client.search_kiwix("ایران", limit=3)
    assert len(en_hits) >= 1
    assert len(fa_hits) >= 1


def test_kiwix_search_tool_extracts_real_excerpt():
    tool = KiwixSearchTool()
    if not tool.zim_dir.is_dir() or not any(tool.zim_dir.glob("*.zim")):
        pytest.skip("Optional Kiwix ZIM archives are not installed.")
    res = tool._run(query="FastAPI", archive_filter="fastapi", limit=3)
    assert res.success is True
    assert len(res.data["matches"]) >= 1
    assert len(res.data["article_excerpt"]) > 20
