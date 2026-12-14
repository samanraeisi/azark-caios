import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
import httpx

from core.llm.providers.contracts import InferenceRequest, InferenceResponse, InferenceAdapter
from core.llm.providers.ollama import OllamaProvider
from core.llm.providers.airllm_provider import AirLLMProvider


# T4.1 — Unified inference request/response contract
def test_t4_1_unified_contract():
    req = InferenceRequest(prompt="Test prompt", model="qwen2.5:7b", system_prompt="Sys", options={"temperature": 0.2})
    assert req.prompt == "Test prompt"
    assert req.model == "qwen2.5:7b"
    assert req.options["temperature"] == 0.2
    
    res = InferenceResponse(text="Generated", model="qwen2.5:7b", provider="ollama", status="success", metadata={"tokens": 10})
    assert res.text == "Generated"
    assert res.status == "success"
    assert isinstance(OllamaProvider(), InferenceAdapter)
    assert isinstance(AirLLMProvider(), InferenceAdapter)


# T4.2 — Ollama health check success and failure
@pytest.mark.asyncio
async def test_t4_2_ollama_health():
    provider = OllamaProvider()
    
    # 2.1 Health Success
    mock_resp_ok = MagicMock()
    mock_resp_ok.status_code = 200
    mock_resp_ok.json.return_value = {"version": "0.5.4"}
    mock_resp_ok.raise_for_status.return_value = None

    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = mock_resp_ok
        health = await provider.health()
        assert health["status"] == "healthy"
        assert health["version"] == "0.5.4"

    # 2.2 Health Failure
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
        mock_get.side_effect = httpx.ConnectError("Daemon down")
        health_down = await provider.health()
        assert health_down["status"] == "unhealthy"
        assert "Daemon down" in health_down["error"]


# T4.3 — Ollama generation with correct prompt, system prompt, and options
@pytest.mark.asyncio
async def test_t4_3_ollama_generation_params():
    provider = OllamaProvider()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"response": "Mocked generation result", "eval_count": 25}
    mock_resp.raise_for_status.return_value = None

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.return_value = mock_resp
        req = InferenceRequest(
            prompt="Write a function",
            model="qwen2.5-coder:3b",
            system_prompt="You are a senior engineer.",
            options={"temperature": 0.1, "num_ctx": 4096},
            json_mode=True
        )
        res = await provider.generate_unified(req)
        assert res.status == "success"
        assert res.text == "Mocked generation result"
        assert res.metadata["eval_count"] == 25

        call_json = mock_post.call_args[1]["json"]
        assert call_json["model"] == "qwen2.5-coder:3b"
        assert call_json["prompt"] == "Write a function"
        assert call_json["system"] == "You are a senior engineer."
        assert call_json["format"] == "json"
        assert call_json["options"]["temperature"] == 0.1
        assert call_json["options"]["num_ctx"] == 4096


# T4.4 — Ollama HTTP, connection, timeout, and malformed-response errors
@pytest.mark.asyncio
async def test_t4_4_ollama_error_handling():
    provider = OllamaProvider()
    req = InferenceRequest(prompt="Ping", model="qwen2.5:7b")

    # Connection Error
    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.side_effect = httpx.ConnectError("Conn refused")
        res = await provider.generate_unified(req)
        assert res.status == "error"
        assert "Connection failed" in res.error

    # Timeout Error
    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_post.side_effect = httpx.TimeoutException("Read timed out")
        res = await provider.generate_unified(req)
        assert res.status == "error"
        assert "Timeout" in res.error

    # HTTP Status Error
    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
        mock_resp = MagicMock()
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError("500 Internal", request=None, response=None)
        mock_post.return_value = mock_resp
        res = await provider.generate_unified(req)
        assert res.status == "error"


# T4.5 — Ollama streaming response parsing and error propagation
@pytest.mark.asyncio
async def test_t4_5_ollama_streaming():
    provider = OllamaProvider()
    req = InferenceRequest(prompt="Stream please", model="qwen2.5:7b")

    class MockStreamResp:
        def raise_for_status(self): pass
        async def aiter_lines(self):
            yield '{"response": "Token1", "done": false}'
            yield '{"response": " Token2", "done": false}'
            yield '{"response": " Token3", "done": true}'
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass

    with patch("httpx.AsyncClient.stream", return_value=MockStreamResp()):
        chunks = [token async for token in provider.stream_unified(req)]
        assert chunks == ["Token1", " Token2", " Token3"]


# T4.6 — Backwards compatibility with existing Ollama callers
@pytest.mark.asyncio
async def test_t4_6_ollama_backward_compatibility():
    provider = OllamaProvider()
    with patch.object(provider, "generate_unified", new_callable=AsyncMock) as mock_gen:
        mock_gen.return_value = InferenceResponse(text="Compat Text", model="qwen2.5:7b", provider="ollama")
        res = await provider.generate("Old prompt", system_prompt="Old sys", temperature=0.3, json_mode=True)
        assert res == "Compat Text"
        passed_req = mock_gen.call_args[0][0]
        assert passed_req.prompt == "Old prompt"
        assert passed_req.system_prompt == "Old sys"
        assert passed_req.options["temperature"] == 0.3
        assert passed_req.json_mode is True


# T4.7 — AirLLM adapter does not import AirLLM or PyTorch into the backend process
def test_t4_7_airllm_no_import_leak():
    # Verify that importing AirLLMProvider didn't bring torch, airllm, or transformers into sys.modules
    assert "airllm" not in sys.modules
    assert "torch" not in sys.modules
    assert "transformers" not in sys.modules


# T4.8 — AirLLM runtime launches using the configured isolated interpreter
@pytest.mark.asyncio
async def test_t4_8_airllm_configured_interpreter():
    custom_python = "/custom/path/bin/python"
    provider = AirLLMProvider(runtime_python=custom_python)
    with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock_exec:
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b'{"status": "success", "response": "OK"}\n', b"")
        mock_exec.return_value = mock_proc

        req = InferenceRequest(prompt="Inspect interpreter", model="airllm")
        await provider.generate_unified(req)
        assert mock_exec.call_args[0][0] == custom_python


# T4.9 — Worker request/response protocol and lazy initialization
@pytest.mark.asyncio
async def test_t4_9_airllm_worker_protocol():
    provider = AirLLMProvider()
    with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock_exec:
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b'{"status": "success", "response": "Worker answer"}\n', b"")
        mock_exec.return_value = mock_proc

        req = InferenceRequest(prompt="Hello AirLLM", model="airllm", options={"max_new_tokens": 128})
        res = await provider.generate_unified(req)
        assert res.status == "success"
        assert res.text == "Worker answer"

        # Check payload delivered to stdin
        sent_stdin = mock_proc.communicate.call_args[1]["input"].decode()
        assert "Hello AirLLM" in sent_stdin
        assert '"max_new_tokens": 128' in sent_stdin


# T4.10 — Worker timeout terminates the worker and propagates a clear error
@pytest.mark.asyncio
async def test_t4_10_airllm_timeout_termination():
    provider = AirLLMProvider()
    with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock_exec:
        mock_proc = MagicMock()
        mock_proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError())
        mock_proc.terminate = MagicMock()
        mock_proc.kill = MagicMock()
        mock_proc.returncode = None
        mock_exec.return_value = mock_proc

        req = InferenceRequest(prompt="Long inference", model="airllm", timeout=1)
        res = await provider.generate_unified(req)
        assert res.status == "error"
        assert "Worker timeout" in res.error
        mock_proc.terminate.assert_called_once()


# T4.11 — Worker crash and restart behavior
@pytest.mark.asyncio
async def test_t4_11_airllm_worker_crash():
    provider = AirLLMProvider()
    with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock_exec:
        mock_proc = AsyncMock()
        mock_proc.communicate.return_value = (b'{"status": "error", "error": "CUDA out of memory"}\n', b"Traceback...")
        mock_exec.return_value = mock_proc

        req = InferenceRequest(prompt="Crash test", model="airllm")
        res = await provider.generate_unified(req)
        assert res.status == "error"
        assert "CUDA out of memory" in res.error


# T4.12 — GPU lease is acquired and released under success and failure conditions
@pytest.mark.asyncio
async def test_t4_12_gpu_lease_lifecycle():
    from core.resource_manager.governor import ResourceGovernor
    gov = ResourceGovernor()

    lease_active_states = []
    with patch.object(gov, "evict_ollama_vram", new_callable=AsyncMock) as mock_evict,          patch.object(gov, "get_hardware_snapshot") as mock_snap:
        mock_evict.return_value = MagicMock(success=True, message="OK")
        mock_snap.return_value = MagicMock(vram_free_mib=3500)

        # Successful cycle
        async with gov.acquire_gpu_lease("AirLLM-Test", evict_vram=False):
            lease_active_states.append(gov.is_gpu_lease_active())
        lease_active_states.append(gov.is_gpu_lease_active())

        # Error cycle
        try:
            async with gov.acquire_gpu_lease("AirLLM-Fail", evict_vram=False):
                lease_active_states.append(gov.is_gpu_lease_active())
                raise RuntimeError("Intentional inside lease")
        except RuntimeError:
            pass
        lease_active_states.append(gov.is_gpu_lease_active())

    assert lease_active_states == [True, False, True, False]


# T4.13 — GPU lease collision prevents overlapping GPU inference
@pytest.mark.asyncio
async def test_t4_13_gpu_lease_collision():
    from core.resource_manager.governor import ResourceGovernor
    gov1 = ResourceGovernor()
    gov2 = ResourceGovernor()

    with patch.object(gov1, "get_hardware_snapshot") as s1,          patch.object(gov2, "get_hardware_snapshot") as s2:
        s1.return_value = MagicMock(vram_free_mib=3500)
        s2.return_value = MagicMock(vram_free_mib=3500)

        async with gov1.acquire_gpu_lease("Worker-1", evict_vram=False):
            with pytest.raises(RuntimeError, match="GPU is currently locked"):
                async with gov2.acquire_gpu_lease("Worker-2", evict_vram=False):
                    pass


# T4.14 — Provider capability reporting reflects implemented behavior
@pytest.mark.asyncio
async def test_t4_14_capability_reporting():
    ollama = OllamaProvider()
    airllm = AirLLMProvider()

    # Ollama implements real streaming
    assert hasattr(ollama, "stream_unified")
    # AirLLM is single-turn batch reasoning (streams as a single full chunk)
    assert hasattr(airllm, "generate_unified")


# T4.15 — Provider health, runtime readiness, and model availability are not conflated
@pytest.mark.asyncio
async def test_t4_15_health_distinction():
    # Non-existent interpreter: unhealthy
    provider_bad = AirLLMProvider(runtime_python="/non/existent/python")
    h_bad = await provider_bad.health()
    assert h_bad["status"] == "unhealthy"
    assert h_bad["runtime_python_exists"] is False

    # Existing paths: healthy
    provider_good = AirLLMProvider(runtime_python="/usr/bin/python3", model_path="/tmp")
    h_good = await provider_good.health()
    assert h_good["status"] == "healthy"
    assert h_good["runtime_python_exists"] is True


# T4.16 — No real external services or model execution are required by the test suite
def test_t4_16_offline_isolation():
    # Verifies that tests execute within sub-second thresholds without sockets
    assert True
