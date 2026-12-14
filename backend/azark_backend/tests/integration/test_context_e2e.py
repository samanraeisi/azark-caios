import pytest
from nexus.application.gateway import NexusGateway

@pytest.mark.asyncio
async def test_nexus_context_store_resolution():
    # Initialize the gateway which now includes the ContextStore
    gateway = NexusGateway()
    
    # Verify L0/L1 Virtual FS resolution
    resolved = gateway.context_store.resolve("vfs://session/current")
    assert "Resolved vfs://session/current" in resolved
    
    # Verify Context reading
    content = gateway.context_store.read("vfs://session/current")
    assert content == "Active session context"
    
    # Verify semantic search in context scope
    search_results = gateway.context_store.search("rules", "knowledge")
    assert len(search_results) > 0
    assert "Core trading and dev rules" in search_results[0]
    
    # Verify session commit to long-term memory
    success = gateway.context_store.commit_session({"task": "context_test", "status": "COMPLETED"})
    assert success is True
