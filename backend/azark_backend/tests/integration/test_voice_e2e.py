import pytest
from nexus.application.gateway import NexusGateway

@pytest.mark.asyncio
async def test_nexus_voice_providers():
    gateway = NexusGateway()
    
    # Verify TTS synthesis
    audio_bytes = gateway.voice_adapter.synthesize("Hello AZARK", voice="nova")
    assert audio_bytes == b"MOCK_AUDIO_DATA"
    
    # Verify STT transcription
    transcription = gateway.voice_adapter.transcribe(b"dummy_audio")
    assert transcription == "Mocked transcription result"
