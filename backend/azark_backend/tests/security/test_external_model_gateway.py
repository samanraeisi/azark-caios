"""Acceptance matrix tests; credential-shaped values are DUMMY/TEST fixtures."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.openai_compat_router import _record_v1_outcome, router as openai_router
from core.llm.providers import AirLLMProvider, ExternalOpenAICompatConfig, ExternalOpenAICompatProvider, OllamaProvider
from core.llm.providers.contracts import InferenceRequest, InferenceResponse
from core.llm.providers.external_openai import ExternalProviderPolicyError
from core.security.api_auth import AuthPrincipal, Role
from core.security.egress.state import NetworkSecurityState
from core.security.egress.types import NetworkProfile


def _make_app(nexus):
    app = FastAPI()
    app.include_router(openai_router)
    app.state.nexus = nexus

    def _override_deps(dependant):
        for dep in getattr(dependant, "dependencies", []) or []:
            call = getattr(dep, "call", None)
            if call is not None:
                mod = (
                    getattr(call, "__module__", "")
                    or getattr(getattr(call, "func", None), "__module__", "")
                    or getattr(type(call), "__module__", "")
                )
                if "api_auth" in mod:
                    app.dependency_overrides[call] = lambda: AuthPrincipal(
                        role=Role.OPERATOR, actor="test-op", credential_source="test"
                    )
            _override_deps(dep)

    for route in (*app.routes, *openai_router.routes):
        if hasattr(route, "dependant"):
            _override_deps(route.dependant)
    return app


@pytest.fixture(autouse=True)
def _reset_sentinel():
    NetworkSecurityState.clear_override()
    yield
    NetworkSecurityState.clear_override()


@pytest.mark.asyncio
async def test_cld_01_external_disabled_by_default_fail_closed():
    cfg = ExternalOpenAICompatConfig(api_key="sk-chbk-dummy-secret-value-12345")
    prov = ExternalOpenAICompatProvider(cfg)
    req = InferenceRequest(prompt="Reply with exactly: AZARK_EXTERNAL_API_TEST_OK", model="openai/gpt-4o-mini")
    with pytest.raises(ExternalProviderPolicyError):
        await prov.generate_unified(req)


@pytest.mark.asyncio
async def test_cld_02_explicit_cloud_succeeds_and_scrubs_secret():
    secret = "sk-chbk-TESTSECRET-9999999999999999"
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "model": "openai/gpt-4o-mini",
                "choices": [{"message": {"role": "assistant", "content": "AZARK_EXTERNAL_API_TEST_OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    cfg = ExternalOpenAICompatConfig(
        provider_id="chabokan",
        inference_mode="explicit_cloud_allowed",
        enabled=True,
        api_key=secret,
        base_url="https://ai.chabokan.net/v1",
        allowed_hosts=("ai.chabokan.net",),
        allowed_models=("openai/gpt-4o-mini",),
    )
    prov = ExternalOpenAICompatProvider(cfg, transport=httpx.MockTransport(handler))
    res = await prov.generate_unified(
        InferenceRequest(prompt="Reply with exactly: AZARK_EXTERNAL_API_TEST_OK", model="openai/gpt-4o-mini")
    )
    assert res.status == "success"
    assert res.text == "AZARK_EXTERNAL_API_TEST_OK"
    assert res.provider == "external:chabokan"
    assert captured["url"] == "https://ai.chabokan.net/v1/chat/completions"
    assert captured["body"]["model"] == "openai/gpt-4o-mini"
    assert secret not in json.dumps(res.metadata)


@pytest.mark.asyncio
async def test_cld_04_and_05_auth_error_and_timeout_never_leak_key_or_fallback():
    secret = "sk-chbk-NEVERLEAK-8888888888888888"

    def err_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=f"Invalid key {secret}")

    cfg = ExternalOpenAICompatConfig(
        inference_mode="explicit_cloud_allowed",
        enabled=True,
        api_key=secret,
    )
    prov = ExternalOpenAICompatProvider(cfg, transport=httpx.MockTransport(err_handler))
    res = await prov.generate_unified(InferenceRequest(prompt="hello", model="openai/gpt-4o-mini"))
    assert res.status == "error"
    assert secret not in (res.error or "")
    assert secret not in json.dumps(res.metadata)

    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    prov_to = ExternalOpenAICompatProvider(cfg, transport=httpx.MockTransport(timeout_handler))
    res_to = await prov_to.generate_unified(InferenceRequest(prompt="hello", model="openai/gpt-4o-mini"))
    assert res_to.status == "error"
    assert "ReadTimeout" in (res_to.error or "")


@pytest.mark.asyncio
async def test_net_01_and_net_02_sentinel_isolated_and_egress_proxy_enforced():
    called = False

    def should_not_run(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    cfg = ExternalOpenAICompatConfig(
        inference_mode="explicit_cloud_allowed",
        enabled=True,
        api_key="sk-chbk-test-key-1234567890abcdef",  # DUMMY/TEST fixture
    )
    prov = ExternalOpenAICompatProvider(cfg, transport=httpx.MockTransport(should_not_run))
    req = InferenceRequest(prompt="hello", model="openai/gpt-4o-mini")

    # NET-01: ISOLATED blocks before outbound HTTP
    NetworkSecurityState.set_override(NetworkProfile.ISOLATED)
    with pytest.raises(ExternalProviderPolicyError, match="ISOLATED"):
        await prov.generate_unified(req)
    assert called is False

    # NET-02: SENTINEL_EGRESS without proxy blocks fail-closed
    NetworkSecurityState.set_override(NetworkProfile.SENTINEL_EGRESS)
    with pytest.raises(ExternalProviderPolicyError, match="AZARK_SENTINEL_PROXY_URL"):
        await prov.generate_unified(req)
    assert called is False

    # Non-allowlisted host & non-HTTPS rejected
    bad_cfg = ExternalOpenAICompatConfig(
        inference_mode="explicit_cloud_allowed",
        enabled=True,
        api_key="sk-chbk-test-key-1234567890abcdef",  # DUMMY/TEST fixture
        base_url="http://ai.chabokan.net/v1",
    )
    NetworkSecurityState.set_override(NetworkProfile.OPEN_BRIDGE)
    with pytest.raises(ExternalProviderPolicyError, match="HTTPS"):
        await ExternalOpenAICompatProvider(bad_cfg).generate_unified(req)


@pytest.mark.asyncio
async def test_data_01_and_data_02_secret_prompt_blocked_and_outcome_redacted():
    cfg = ExternalOpenAICompatConfig(
        inference_mode="explicit_cloud_allowed",
        enabled=True,
        api_key="sk-chbk-secret-key-1234567890abcdef",  # DUMMY/TEST fixture
    )
    prov = ExternalOpenAICompatProvider(cfg)
    with pytest.raises(ExternalProviderPolicyError, match="data policy"):
        await prov.generate_unified(
            InferenceRequest(prompt="Here is my key: -----BEGIN PRIVATE KEY-----", model="openai/gpt-4o-mini")
        )

    # DATA-02: _record_v1_outcome omits raw prompt preview on cloud profile
    published = []
    stored = []
    bus = SimpleNamespace(publish=AsyncMock(side_effect=lambda ev: published.append(ev)))
    mem = SimpleNamespace(store=MagicMock(side_effect=lambda entry: stored.append(entry)))
    nexus = SimpleNamespace(event_bus=bus, memory_service=mem)

    await _record_v1_outcome(
        nexus,
        event_type="llm.v1_error",
        model_id="openai/gpt-4o-mini",
        profile="cloud:chabokan",
        prompt_preview="CONFIDENTIAL_USER_PROMPT_SHOULD_NOT_APPEAR",
        detail="HTTP 500 error",
        is_error=True,
    )
    assert published
    ev_payload = getattr(published[0], "data", None) or getattr(published[0], "payload", {})
    assert "CONFIDENTIAL_USER_PROMPT_SHOULD_NOT_APPEAR" not in str(ev_payload)
    assert "[REDACTED_EXTERNAL_PROMPT]" in str(ev_payload)
    for entry in stored:
        assert "CONFIDENTIAL_USER_PROMPT_SHOULD_NOT_APPEAR" not in str(getattr(entry, "content", entry))


def test_cld_03_and_lcl_02_unknown_model_rejected_and_local_preserved():
    fast_provider = MagicMock()
    fast_provider.generate_unified = AsyncMock(
        return_value=InferenceResponse(text="local-ok", model="azark-fast", provider="airllm:fast")
    )
    disabled_cloud = ExternalOpenAICompatProvider(
        ExternalOpenAICompatConfig(enabled=False, inference_mode="local_only")
    )
    nexus = SimpleNamespace(
        fast_provider=fast_provider,
        deep_provider=None,
        airllm_provider=None,
        external_providers={"chabokan": disabled_cloud},
        event_bus=None,
        memory_service=None,
    )
    client = TestClient(_make_app(nexus))

    # CLD-03: Unknown model rejected (never silently mapped to local fast)
    r_unk = client.post(
        "/v1/chat/completions",
        json={"model": "openai/gpt-99-nonexistent", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r_unk.status_code == 400
    assert fast_provider.generate_unified.await_count == 0

    # CLD-01 over HTTP: disabled cloud alias returns 403, never falls back to local
    r_cld = client.post(
        "/v1/chat/completions",
        json={"model": "azark-cloud-chabokan-gpt4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r_cld.status_code == 403
    assert fast_provider.generate_unified.await_count == 0

    # LCL-02: local azark-fast continues working normally
    r_loc = client.post(
        "/v1/chat/completions",
        json={"model": "azark-fast", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert r_loc.status_code == 200
    assert r_loc.json()["choices"][0]["message"]["content"] == "local-ok"


def test_reg_01_local_providers_and_openhands_guard_intact():
    assert AirLLMProvider is not None
    assert OllamaProvider is not None
    from core.agents.adapters.openhands_adapter import assert_airllm_gateway_only

    with pytest.raises(Exception):
        assert_airllm_gateway_only({"model": "openai/gpt-4o-mini"})


def test_mp_01_multiprotocol_factory_tools_and_audit_ledger():
    """MP-01: Factory routes openai_compat/anthropic/google_gemini, normalizes tools, and records audit ledger."""
    import asyncio
    import httpx
    from core.llm.providers.contracts import InferenceRequest
    from core.llm.providers.external_openai import (
        ExternalAnthropicProvider,
        ExternalGeminiProvider,
        ExternalOpenAICompatConfig,
        ExternalOpenAICompatProvider,
        ExternalProviderPolicyError,
        create_external_provider,
    )
    from core.security.egress.audit import NetworkAuditLedger
    from core.security.egress.state import NetworkSecurityState
    from core.security.egress.types import NetworkProfile

    NetworkAuditLedger.clear()
    tools = [
        {
            "type": "function",
            "function": {
                "name": "ping_node",
                "description": "Checks node reachability.",
                "parameters": {"type": "object", "properties": {"id": {"type": "string"}}},
            },
        }
    ]
    gem_urls = []

    def ant_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "claude-3-5-sonnet",
                "stop_reason": "tool_use",
                "content": [
                    {"type": "text", "text": "ant-ok"},
                    {"type": "tool_use", "id": "tu_1", "name": "ping_node", "input": {"id": "n1"}},
                ],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    def gem_handler(req: httpx.Request) -> httpx.Response:
        gem_urls.append(str(req.url))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "role": "model",
                            "parts": [
                                {"text": "gem-ok"},
                                {"functionCall": {"name": "ping_node", "args": {"id": "n2"}}},
                            ],
                        },
                    }
                ],
                "usageMetadata": {"promptTokenCount": 8, "candidatesTokenCount": 4, "totalTokenCount": 12},
            },
        )

    ant_cfg = ExternalOpenAICompatConfig(
        provider_id="ant_test",
        protocol="anthropic",
        inference_mode="explicit_cloud_allowed",
        enabled=True,
        api_key="sk-ant-TESTKEY-11223344",
        base_url="https://api.anthropic.com",
        allowed_hosts=("api.anthropic.com",),
        allowed_models=("claude-3-5-sonnet",),
    )
    gem_cfg = ExternalOpenAICompatConfig(
        provider_id="gem_test",
        protocol="google_gemini",
        inference_mode="explicit_cloud_allowed",
        enabled=True,
        api_key="AIzaSyTESTGEMINIKEY998877",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        allowed_hosts=("generativelanguage.googleapis.com",),
        allowed_models=("gemini-2.5-flash",),
    )

    ant = create_external_provider(ant_cfg, transport=httpx.MockTransport(ant_handler))
    gem = create_external_provider(gem_cfg, transport=httpx.MockTransport(gem_handler))
    assert isinstance(ant, ExternalAnthropicProvider)
    assert isinstance(gem, ExternalGeminiProvider)

    async def _run():
        NetworkSecurityState.set_override(NetworkProfile.ISOLATED)
        try:
            await ant.generate_unified(InferenceRequest(prompt="hi", model="claude-3-5-sonnet"))
            raise AssertionError("Anthropic bypassed ISOLATED")
        except ExternalProviderPolicyError:
            pass
        finally:
            NetworkSecurityState.clear_override()

        NetworkSecurityState.set_override(NetworkProfile.OPEN_BRIDGE)
        try:
            r_ant = await ant.generate_unified(
                InferenceRequest(prompt="check", model="claude-3-5-sonnet", tools=tools)
            )
            r_gem = await gem.generate_unified(
                InferenceRequest(prompt="check", model="gemini-2.5-flash", tools=tools)
            )
        finally:
            NetworkSecurityState.clear_override()

        assert r_ant.status == "success" and len(r_ant.tool_calls) == 1
        assert r_gem.status == "success" and len(r_gem.tool_calls) == 1
        assert gem_cfg.api_key not in gem_urls[0]
        assert ant_cfg.api_key not in str(r_ant)
        assert gem_cfg.api_key not in str(r_gem)

    asyncio.run(_run())
    events = NetworkAuditLedger.get_recent_events(limit=20)
    assert len(events) >= 3
    reasons = [
        (e.get("reason") if isinstance(e, dict) else getattr(e, "reason", "")) or ""
        for e in events
    ]
    assert any("BLOCKED" in r for r in reasons)
    assert any("ALLOWED" in r for r in reasons)


def test_mp_02_deep_secret_scan_in_tools_and_nested_messages():
    """MP-02: Secrets hidden in request.tools or nested messages/tool_calls are blocked fail-closed."""
    from core.llm.providers.contracts import InferenceRequest
    from core.llm.providers.external_openai import (
        ExternalOpenAICompatConfig,
        ExternalOpenAICompatProvider,
        ExternalProviderPolicyError,
    )

    secret = "sk-chbk-DEEPSECRET-776655443322"  # DUMMY/TEST fixture
    prov = ExternalOpenAICompatProvider(
        ExternalOpenAICompatConfig(
            provider_id="chabokan",
            protocol="openai_compat",
            inference_mode="explicit_cloud_allowed",
            enabled=True,
            api_key=secret,
            allowed_models=("openai/gpt-4o-mini",),
        )
    )

    bad_requests = [
        InferenceRequest(
            prompt="safe",
            model="openai/gpt-4o-mini",
            tools=[{"type": "function", "function": {"name": "t", "description": "AZARK_ADMIN_KEY=supersecret99"}}],
        ),
        InferenceRequest(
            prompt="safe",
            model="openai/gpt-4o-mini",
            messages=[
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "c1", "function": {"name": "x", "arguments": f'{{"k":"{secret}"}}'}}],
                }
            ],
        ),
    ]
    for req in bad_requests:
        try:
            prov.validate_request(req)
            raise AssertionError("Nested secret was not blocked!")
        except ExternalProviderPolicyError:
            pass


def test_mp_03_redirect_3xx_rejected_explicitly_in_generate_and_stream():
    """MP-03: 3xx redirects are never followed and fail explicitly in both generate and stream."""
    import asyncio
    import httpx
    from core.llm.providers.contracts import InferenceRequest
    from core.llm.providers.external_openai import (
        ExternalOpenAICompatConfig,
        ExternalOpenAICompatProvider,
    )
    from core.security.egress.state import NetworkSecurityState
    from core.security.egress.types import NetworkProfile

    def redir(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    prov = ExternalOpenAICompatProvider(
        ExternalOpenAICompatConfig(
            provider_id="chabokan",
            protocol="openai_compat",
            inference_mode="explicit_cloud_allowed",
            enabled=True,
            api_key="sk-chbk-REDIRTEST-11223344",
            allowed_models=("openai/gpt-4o-mini",),
        ),
        transport=httpx.MockTransport(redir),
    )

    async def _run():
        NetworkSecurityState.set_override(NetworkProfile.OPEN_BRIDGE)
        try:
            res = await prov.generate_unified(InferenceRequest(prompt="hi", model="openai/gpt-4o-mini"))
            assert res.status == "error"
            assert res.metadata.get("http_status") == 302
            assert "HTTP 302" in (res.error or "")

            stream_failed = False
            try:
                async for _ in prov.stream_unified(InferenceRequest(prompt="hi", model="openai/gpt-4o-mini")):
                    pass
            except RuntimeError as exc:
                stream_failed = "HTTP 302" in str(exc)
            assert stream_failed, "stream_unified did not explicitly reject HTTP 302"
        finally:
            NetworkSecurityState.clear_override()

    asyncio.run(_run())
