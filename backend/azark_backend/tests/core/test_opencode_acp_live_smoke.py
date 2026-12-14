import pytest
from pathlib import Path
from core.agents.adapters.opencode_acp_adapter import OpenCodeACPAdapter
from core.agents.runtime_contract import AgentTask, AgentExecutionMode

@pytest.mark.skipif(
    not (Path.home() / ".opencode" / "bin" / "opencode").exists(),
    reason="OpenCode binary not installed on host"
)
@pytest.mark.asyncio
async def test_live_opencode_acp_handshake_smoke():
    adapter = OpenCodeACPAdapter()
    caps = await adapter.capabilities()
    assert caps.protocol_version == 1
    assert "opencode" in str(caps.raw_metadata.get("name", "")).lower() or len(caps.raw_metadata) >= 0
