import pytest
from nexus.application.gateway import NexusGateway

@pytest.mark.asyncio
async def test_nexus_trading_capabilities():
    gateway = NexusGateway()
    
    # Verify Market Analysis
    analysis = gateway.trading_adapter.analyze_market("XAUUSD")
    assert "Mocked market analysis for XAUUSD" in analysis
    
    # Verify Trade Proposal Generation
    proposal = gateway.trading_adapter.produce_trade_proposal("XAUUSD")
    assert proposal["action"] == "BUY"
    assert proposal["risk_level"] == "MEDIUM"
    
    # Verify Risk Assessment
    is_approved = gateway.trading_adapter.assess_risk(proposal)
    assert is_approved is True
    
    # Verify High-Risk Rejection
    rejected_proposal = {"asset": "BTCUSD", "action": "BUY", "risk_level": "HIGH"}
    is_rejected = gateway.trading_adapter.assess_risk(rejected_proposal)
    assert is_rejected is False
