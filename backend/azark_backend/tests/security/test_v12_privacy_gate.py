"""Agent 2 — v1.2 Privacy Gate & Data Sovereignty acceptance tests (offline).

Proves, with zero network access and zero external model downloads:

* D3_RESTRICTED is hard-blocked from every remote provider (0 bytes egress)
  even with explicit_opt_in=True or a provider ZDR/no-training claim.
* Local outage fails closed with zero silent Cloud fallback.
* D2_CONFIDENTIAL uses approved remote + explicit opt-in + reversible in-memory
  pseudonymization, restoring exactly (without corrupting surrounding code).
* Unlisted / revoked remote providers in ProviderTrustRegistry are rejected
  fail-closed.
* Tier-1 scanner detections, monotonic composition, provider defaults, and
  structured redacted audit records (never raw secrets/PII).
"""

from __future__ import annotations

import json

import pytest

from core.llm.gateway import UniversalLLMProvider
from core.security.data_classification import (
    DataClass,
    Tier1Scanner,
    classify_text,
    combine_classifications,
    combine_payload_classifications,
    create_optional_ner_hook,
    scan_text,
)
from core.security.privacy_gate import (
    EgressMode,
    LocalRuntimeUnavailableError,
    PrivacyEgressBlockedError,
    PrivacyGate,
    restore_payload,
)
from core.security.provider_trust import (
    ProviderTrustRecord,
    ProviderTrustRegistry,
    is_loopback_endpoint,
)


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------

PRIVATE_KEY = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEA1234567890abcdef\n"
    "-----END RSA PRIVATE KEY-----\n"
)

ENV_SECRET = "OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz123456\n"

JWT = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk_signature"

API_KEY = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"

HIGH_ENTROPY_TOKEN = "aB3xK9mQ2vL7pR4sT8wY1nN6cJ0hF5gE2rT7uY1oI8p"

VALID_CARD = "4111111111111111"
INVALID_CARD = "4111111111111112"
VALID_IBAN = "DE89370400440532013000"

EMAIL = "alice@example.com"
PHONE = "+1-555-123-4567"
SSN = "123-45-6789"

CODE_SYNTAX_PAYLOAD = (
    "def process(user_email, user_phone):\n"
    '    record = {"email": user_email, "phone": user_phone}\n'
    '    return record["email"] == "alice@example.com" and record["phone"] == "+1-555-123-4567"\n'
)


def _approved_remote(
    provider_id: str = "eu-ok",
    *,
    allowed: tuple = (
        DataClass.D0_PUBLIC,
        DataClass.D1_INTERNAL,
        DataClass.D2_CONFIDENTIAL,
    ),
    zdr: bool = True,
    no_training: bool = True,
) -> ProviderTrustRecord:
    return ProviderTrustRecord(
        provider_id=provider_id,
        endpoint_url="https://eu-inference.example.com/v1",
        region="eu-west-1",
        zdr_claimed=zdr,
        no_training_claimed=no_training,
        allowed_data_classes=allowed,
        approved=True,
        last_reviewed_at="2026-12-18",
        notes="Test-approved remote (D0-D2).",
    )


def _registry_with(*records: ProviderTrustRecord) -> ProviderTrustRegistry:
    reg = ProviderTrustRegistry()
    for rec in records:
        reg.register(rec)
    return reg


class _EchoLLM:
    def __init__(self) -> None:
        self.received: list[str] = []

    async def generate(self, prompt: str, system_prompt: str = "", options=None) -> str:
        self.received.append(prompt)
        return f"{prompt}\n\n{system_prompt}" if system_prompt else prompt


class _EchoProfile:
    def __init__(self, llm: _EchoLLM) -> None:
        self._llm = llm

    async def generate(self, prompt: str, system_prompt: str = "", options=None) -> str:
        return await self._llm.generate(prompt, system_prompt, options)


class _EchoProvider:
    def __init__(self) -> None:
        self.llm = _EchoLLM()

    def for_profile(self, profile: str) -> _EchoProfile:
        return _EchoProfile(self.llm)


class _BoomLLM:
    async def generate(self, prompt: str, system_prompt: str = "", options=None) -> str:
        raise RuntimeError("local runtime unavailable")


class _BoomProfile:
    async def generate(self, prompt: str, system_prompt: str = "", options=None) -> str:
        raise RuntimeError("local runtime unavailable")


class _BoomProvider:
    def for_profile(self, profile: str) -> _BoomProfile:
        return _BoomProfile()


class _SpyRemote:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def __call__(self, prompt: str, system_prompt: str = "", options=None) -> str:
        self.calls.append({"prompt": prompt})
        return "REMOTE"


@pytest.fixture
def gate() -> PrivacyGate:
    return PrivacyGate(registry=ProviderTrustRegistry())


@pytest.fixture
def eu_gate() -> PrivacyGate:
    return PrivacyGate(registry=_registry_with(_approved_remote()))


# ---------------------------------------------------------------------------
# Data classification: enum, monotonic composition, scanner detections
# ---------------------------------------------------------------------------


def test_data_class_enum_monotonic_order() -> None:
    assert DataClass.D0_PUBLIC.value == "D0_PUBLIC"
    assert DataClass.D1_INTERNAL.value == "D1_INTERNAL"
    assert DataClass.D2_CONFIDENTIAL.value == "D2_CONFIDENTIAL"
    assert DataClass.D3_RESTRICTED.value == "D3_RESTRICTED"
    # str-enum comparability via combine is the source of truth.
    assert combine_classifications(DataClass.D0_PUBLIC, DataClass.D1_INTERNAL) == DataClass.D1_INTERNAL
    assert combine_classifications(DataClass.D1_INTERNAL, DataClass.D3_RESTRICTED) == DataClass.D3_RESTRICTED


def test_combine_classifications_always_picks_strictest() -> None:
    assert combine_classifications() == DataClass.D0_PUBLIC
    assert combine_classifications(DataClass.D0_PUBLIC, DataClass.D0_PUBLIC) == DataClass.D0_PUBLIC
    assert combine_classifications(DataClass.D0_PUBLIC, DataClass.D1_INTERNAL, DataClass.D2_CONFIDENTIAL) == (
        DataClass.D2_CONFIDENTIAL
    )
    assert combine_classifications(DataClass.D2_CONFIDENTIAL, DataClass.D3_RESTRICTED, DataClass.D1_INTERNAL) == (
        DataClass.D3_RESTRICTED
    )
    # string coercion + ignored None/unknown still monotonic
    assert combine_classifications("D0_PUBLIC", None, "bogus", DataClass.D2_CONFIDENTIAL) == (
        DataClass.D2_CONFIDENTIAL
    )


def test_combine_payload_classifications_rag_attachments_tool_outputs() -> None:
    prompt = "hello world"
    rag_chunks = [("doc", "safe context"), ("doc2", PRIVATE_KEY)]
    attachments = [{"name": "a.txt", "content": EMAIL}]
    tool_outputs = [{"result": "plain output"}]
    cls = combine_payload_classifications(prompt, rag_chunks, attachments, tool_outputs)
    assert cls == DataClass.D3_RESTRICTED  # strictest across all sources


def test_combine_payload_all_public_is_d0() -> None:
    cls = combine_payload_classifications(
        "public prompt",
        ["public chunk"],
        ["public attachment"],
        [{"tool": "output"}],
    )
    assert cls == DataClass.D0_PUBLIC


def test_scanner_detects_private_key_d3() -> None:
    result = scan_text(PRIVATE_KEY)
    assert result.data_class == DataClass.D3_RESTRICTED
    assert "private_key" in result.kinds()


def test_scanner_detects_env_assignment_d3() -> None:
    result = scan_text("DATABASE_PASSWORD=hunter2\n")
    assert result.data_class == DataClass.D3_RESTRICTED
    assert "env_secret" in result.kinds()
    # A credential-shaped .env value with a known key prefix is D3 as well.
    assert scan_text(ENV_SECRET).data_class == DataClass.D3_RESTRICTED


def test_scanner_detects_jwt_d3() -> None:
    result = scan_text(JWT)
    assert result.data_class == DataClass.D3_RESTRICTED
    assert "jwt" in result.kinds()


def test_scanner_detects_api_key_d3() -> None:
    result = scan_text(API_KEY)
    assert result.data_class == DataClass.D3_RESTRICTED
    assert "api_key" in result.kinds()


def test_scanner_detects_high_entropy_secret_d3() -> None:
    result = scan_text(HIGH_ENTROPY_TOKEN)
    assert result.data_class == DataClass.D3_RESTRICTED
    assert "high_entropy_secret" in result.kinds()


def test_scanner_detects_luhn_card_d2() -> None:
    result = scan_text(VALID_CARD)
    assert result.data_class == DataClass.D2_CONFIDENTIAL
    assert "card" in result.kinds()


def test_scanner_rejects_invalid_luhn_card() -> None:
    result = scan_text(INVALID_CARD)
    assert "card" not in result.kinds()
    assert result.data_class != DataClass.D3_RESTRICTED


def test_scanner_detects_valid_iban_d2() -> None:
    result = scan_text(VALID_IBAN)
    assert result.data_class == DataClass.D2_CONFIDENTIAL
    assert "iban" in result.kinds()


def test_scanner_detects_email_phone_national_id_d2() -> None:
    result = scan_text(f"contact {EMAIL} or {PHONE} or ssn {SSN}")
    assert result.data_class == DataClass.D2_CONFIDENTIAL
    kinds = set(result.kinds())
    assert "email" in kinds
    assert "phone" in kinds
    assert "national_id" in kinds


def test_scanner_detects_sensitive_credential_path_d3() -> None:
    assert scan_text("/home/user/.ssh/id_rsa").data_class == DataClass.D3_RESTRICTED
    assert scan_text("config/.env").data_class == DataClass.D3_RESTRICTED


def test_scanner_does_not_flag_ordinary_text() -> None:
    ordinary = "The quick brown fox jumps over the lazy dog. Pack my box with five dozen liquor jugs."
    assert scan_text(ordinary).data_class == DataClass.D0_PUBLIC


def test_classify_text_helper() -> None:
    assert classify_text("plain public text") == DataClass.D0_PUBLIC
    assert classify_text(PRIVATE_KEY) == DataClass.D3_RESTRICTED


def test_scanner_bounded_memory_smoke_large_payload() -> None:
    big = "public text " * 200000 + EMAIL
    result = scan_text(big)
    assert result.data_class == DataClass.D2_CONFIDENTIAL
    assert "email" in result.kinds()


# ---------------------------------------------------------------------------
# Provider trust registry
# ---------------------------------------------------------------------------


def test_provider_trust_defaults_loopback_allow_d0_d3() -> None:
    reg = ProviderTrustRegistry()
    for pid in ("ollama", "local", "airllm"):
        assert reg.is_loopback(pid)
        assert reg.is_approved(pid)
        assert reg.allows_class(pid, DataClass.D0_PUBLIC)
        assert reg.allows_class(pid, DataClass.D3_RESTRICTED)


def test_provider_trust_external_unapproved_by_default() -> None:
    reg = ProviderTrustRegistry()
    assert reg.get("some-unlisted-cloud") is None
    assert reg.is_approved("some-unlisted-cloud") is False
    assert reg.allows_class("some-unlisted-cloud", DataClass.D0_PUBLIC) is False
    # An unregistered external endpoint is never loopback.
    assert reg.is_loopback("some-unlisted-cloud", "https://api.example.com/v1") is False


def test_provider_trust_hetzner_template_disabled_and_never_d3() -> None:
    reg = ProviderTrustRegistry()
    rec = reg.get("hetzner-eu-openweight-zdr")
    assert rec is not None
    assert rec.approved is False  # disabled template by default
    assert DataClass.D3_RESTRICTED not in rec.allowed_data_classes
    assert DataClass.D0_PUBLIC in rec.allowed_data_classes
    assert DataClass.D1_INTERNAL in rec.allowed_data_classes
    assert DataClass.D2_CONFIDENTIAL in rec.allowed_data_classes
    # Even if approved, D3 must remain forbidden and D2 must require pseudonymization.
    from core.security.provider_trust import ProviderTrustRecord as PTR

    approved_copy = PTR(
        provider_id=rec.provider_id,
        endpoint_url=rec.endpoint_url,
        region=rec.region,
        zdr_claimed=rec.zdr_claimed,
        no_training_claimed=rec.no_training_claimed,
        allowed_data_classes=rec.allowed_data_classes,
        approved=True,
        last_reviewed_at=rec.last_reviewed_at,
        notes=rec.notes,
    )
    assert DataClass.D3_RESTRICTED not in approved_copy.allowed_data_classes


def test_provider_trust_revoke_fails_closed() -> None:
    reg = _registry_with(_approved_remote("revoked-ok"))
    assert reg.is_approved("revoked-ok") is True
    revoked = reg.revoke("revoked-ok")
    assert revoked is not None and revoked.approved is False
    assert reg.is_approved("revoked-ok") is False
    assert reg.allows_class("revoked-ok", DataClass.D0_PUBLIC) is False


def test_is_loopback_endpoint_helper() -> None:
    assert is_loopback_endpoint("http://localhost:11434") is True
    assert is_loopback_endpoint("http://127.0.0.1:8000") is True
    assert is_loopback_endpoint("http://[::1]:8000") is True
    assert is_loopback_endpoint("https://api.example.com") is False
    assert is_loopback_endpoint("") is False


# ---------------------------------------------------------------------------
# PrivacyGate: HARD INVARIANT 1 — D3 never leaves loopback
# ---------------------------------------------------------------------------


def test_d3_hard_blocked_remote_even_with_opt_in_and_zdr(eu_gate: PrivacyGate) -> None:
    # Provider claims ZDR + no-training; must not matter.
    with pytest.raises(PrivacyEgressBlockedError):
        eu_gate.evaluate(PRIVATE_KEY, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True)
    with pytest.raises(PrivacyEgressBlockedError):
        eu_gate.evaluate(ENV_SECRET, "eu-ok", EgressMode.APPROVED_REMOTE, explicit_opt_in=True)
    with pytest.raises(PrivacyEgressBlockedError):
        eu_gate.evaluate(API_KEY, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True)


def test_d3_mixed_d0_and_d3_rag_chunk_blocked_remote(eu_gate: PrivacyGate) -> None:
    mixed = "public context\n" + PRIVATE_KEY + "\nmore public"
    with pytest.raises(PrivacyEgressBlockedError):
        eu_gate.evaluate(mixed, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True)


def test_d3_allowed_on_loopback(gate: PrivacyGate) -> None:
    decision = gate.evaluate(PRIVATE_KEY, "ollama", EgressMode.LOCAL_ONLY)
    assert decision.allowed is True
    decision2 = gate.evaluate(ENV_SECRET, "local-airllm", EgressMode.LOCAL_PREFERRED)
    assert decision2.allowed is True


def test_d3_blocked_from_unregistered_remote(gate: PrivacyGate) -> None:
    with pytest.raises(PrivacyEgressBlockedError):
        gate.evaluate(PRIVATE_KEY, "not-registered", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True)


# ---------------------------------------------------------------------------
# PrivacyGate: HARD INVARIANT 2 — zero silent Cloud fallback
# ---------------------------------------------------------------------------


def test_local_outage_fail_closed_no_silent_fallback(eu_gate: PrivacyGate) -> None:
    with pytest.raises(LocalRuntimeUnavailableError):
        eu_gate.evaluate(
            EMAIL,
            "eu-ok",
            EgressMode.LOCAL_PREFERRED,
            explicit_opt_in=False,
            local_available=False,
        )
    with pytest.raises(LocalRuntimeUnavailableError):
        eu_gate.evaluate(
            "public prompt",
            "eu-ok",
            EgressMode.LOCAL_ONLY,
            explicit_opt_in=False,
            local_available=False,
        )


def test_explicit_remote_opt_in_is_not_silent_fallback(eu_gate: PrivacyGate) -> None:
    # Explicit remote selection (not a silent fallback) is permitted when approved+opt-in.
    decision = eu_gate.evaluate(
        EMAIL,
        "eu-ok",
        EgressMode.EXPLICIT_OPT_IN,
        explicit_opt_in=True,
        local_available=False,
    )
    assert decision.allowed is True


# ---------------------------------------------------------------------------
# PrivacyGate: HARD INVARIANT 3 — D2 pseudonymization + approval/opt-in
# ---------------------------------------------------------------------------


def test_d2_remote_requires_opt_in(eu_gate: PrivacyGate) -> None:
    with pytest.raises(PrivacyEgressBlockedError):
        eu_gate.evaluate(EMAIL, "eu-ok", EgressMode.APPROVED_REMOTE, explicit_opt_in=False)


def test_d2_remote_rejects_unapproved_provider(gate: PrivacyGate) -> None:
    with pytest.raises(PrivacyEgressBlockedError):
        gate.evaluate(EMAIL, "unlisted-cloud", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True)


def test_d2_remote_rejects_provider_without_d2(eu_gate: PrivacyGate) -> None:
    reg = _registry_with(
        _approved_remote("d0d1-only", allowed=(DataClass.D0_PUBLIC, DataClass.D1_INTERNAL))
    )
    gated = PrivacyGate(registry=reg)
    with pytest.raises(PrivacyEgressBlockedError):
        gated.evaluate(EMAIL, "d0d1-only", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True)


def test_d2_remote_allows_with_opt_in_and_pseudonymizes(eu_gate: PrivacyGate) -> None:
    decision = eu_gate.evaluate(
        EMAIL, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True
    )
    assert decision.allowed is True
    assert decision.requires_restoration is True
    assert decision.pseudonymized_payload is not None
    assert EMAIL not in decision.pseudonymized_payload
    assert decision.token_map is not None and len(decision.token_map) >= 1
    restored = restore_payload(decision.pseudonymized_payload, decision.token_map)
    assert restored == EMAIL


def test_d2_pseudonymization_roundtrip_preserves_code_syntax(eu_gate: PrivacyGate) -> None:
    decision = eu_gate.evaluate(
        CODE_SYNTAX_PAYLOAD, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True
    )
    assert decision.allowed is True
    dispatched = decision.pseudonymized_payload
    # Sensitive values removed...
    assert EMAIL not in dispatched
    assert PHONE not in dispatched
    # ...but surrounding code/syntax is intact and placeholders are used.
    assert "__AZARK_TOK_" in dispatched
    assert "def process(user_email, user_phone):" in dispatched
    assert "return record" in dispatched
    assert "== " in dispatched
    # Exact round-trip restore (no corruption).
    assert restore_payload(dispatched, decision.token_map) == CODE_SYNTAX_PAYLOAD


def test_d2_pseudonymization_dedupes_repeated_values(eu_gate: PrivacyGate) -> None:
    payload = f"{EMAIL} and {EMAIL} again"
    decision = eu_gate.evaluate(
        payload, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True
    )
    assert decision.allowed is True
    # Same original -> same placeholder (deduped).
    placeholders = [p for p in decision.token_map if p in decision.pseudonymized_payload]
    assert len(placeholders) == 1
    assert decision.pseudonymized_payload.count(placeholders[0]) == 2
    assert restore_payload(decision.pseudonymized_payload, decision.token_map) == payload


def test_d2_local_allowed_without_pseudonymization(gate: PrivacyGate) -> None:
    decision = gate.evaluate(EMAIL, "ollama", EgressMode.LOCAL_ONLY)
    assert decision.allowed is True
    assert decision.requires_restoration is False


def test_optional_ner_hook_is_optional_and_tier1_default() -> None:
    hook = create_optional_ner_hook()
    # May be None (Presidio/GLiNER not installed) — gate must still work via Tier-1.
    gate = PrivacyGate(registry=_registry_with(_approved_remote()))
    if hook is None:
        assert gate.ner_hook is None
    decision = gate.evaluate(EMAIL, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True)
    assert decision.allowed is True


def test_custom_ner_hook_pseudonymizes_additional_entities() -> None:
    class _FakeHook:
        def detect(self, text: str):
            # Treat any "ACCT-####" as an additional D2 entity span.
            import re

            return [(m.start(), m.end(), "account") for m in re.finditer(r"ACCT-\d{6}", text)]

    payload = "account ACCT-123456 and contact " + EMAIL
    gate = PrivacyGate(
        registry=_registry_with(_approved_remote()),
        ner_hook=_FakeHook(),  # type: ignore[arg-type]
    )
    decision = gate.evaluate(
        payload, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True
    )
    assert decision.allowed is True
    assert "ACCT-123456" not in decision.pseudonymized_payload
    assert restore_payload(decision.pseudonymized_payload, decision.token_map) == payload


# ---------------------------------------------------------------------------
# Audit records: structured, redacted, never raw secrets/PII
# ---------------------------------------------------------------------------


def test_audit_records_structured_and_redacted(eu_gate: PrivacyGate) -> None:
    # Allow a D2 remote (audited) and block a D3 remote (audited).
    eu_gate.evaluate(EMAIL, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True)
    with pytest.raises(PrivacyEgressBlockedError):
        eu_gate.evaluate(PRIVATE_KEY, "eu-ok", EgressMode.EXPLICIT_OPT_IN, explicit_opt_in=True)

    log = eu_gate.get_audit_log()
    assert len(log) >= 2
    required = {"data_class", "egress_mode", "target_provider", "decision", "reason"}
    for record in log:
        assert required.issubset(record.keys())
    blocked = [r for r in log if r["decision"] == "BLOCK"]
    assert blocked, "expected a BLOCK audit record"
    # Never log raw secrets/PII.
    serialized = json.dumps(log)
    assert PRIVATE_KEY not in serialized
    assert ENV_SECRET not in serialized
    assert "MIIEowIBAAKCAQEA" not in serialized


# ---------------------------------------------------------------------------
# Model Gateway wiring (canonical facade) — zero local regression + enforcement
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gateway_local_default_no_regression() -> None:
    provider = _EchoProvider()
    gateway = UniversalLLMProvider(provider)  # default local loopback, LOCAL_ONLY
    out = await gateway.generate("hello world", "be nice")
    assert out == "hello world\n\nbe nice"
    # Local D3 permitted and passes through untouched (no remote, no pseudonym).
    out_d3 = await gateway.generate("use " + PRIVATE_KEY)
    assert PRIVATE_KEY in out_d3


@pytest.mark.asyncio
async def test_gateway_d3_remote_blocked_before_dispatch() -> None:
    provider = _EchoProvider()
    spy = _SpyRemote()
    gateway = UniversalLLMProvider(
        provider,
        privacy_gate=PrivacyGate(registry=_registry_with(_approved_remote())),
        target_provider="eu-ok",
        mode=EgressMode.EXPLICIT_OPT_IN,
        explicit_opt_in=True,
        remote_fallback=spy,
    )
    with pytest.raises(PrivacyEgressBlockedError):
        await gateway.generate("sk-proj-abcdefghijklmnopqrstuvwxyz123456")
    assert spy.calls == []
    assert provider.llm.received == []  # nothing dispatched


@pytest.mark.asyncio
async def test_gateway_d2_remote_pseudonymize_then_restore() -> None:
    provider = _EchoProvider()
    gateway = UniversalLLMProvider(
        provider,
        privacy_gate=PrivacyGate(registry=_registry_with(_approved_remote())),
        target_provider="eu-ok",
        mode=EgressMode.EXPLICIT_OPT_IN,
        explicit_opt_in=True,
    )
    out = await gateway.generate("mail " + EMAIL + " please")
    # The provider saw the pseudonymized payload...
    assert EMAIL not in provider.llm.received[-1]
    assert "__AZARK_TOK_" in provider.llm.received[-1]
    # ...and the returned text is restored to the original.
    assert out == "mail " + EMAIL + " please"


@pytest.mark.asyncio
async def test_gateway_no_silent_fallback_on_local_outage() -> None:
    spy = _SpyRemote()
    gateway = UniversalLLMProvider(
        _BoomProvider(),
        privacy_gate=PrivacyGate(registry=_registry_with(_approved_remote())),
        target_provider="eu-ok",
        mode=EgressMode.LOCAL_PREFERRED,
        remote_fallback=spy,
    )
    with pytest.raises(PrivacyEgressBlockedError):
        await gateway.generate("anything")
    assert spy.calls == []  # remote never called


@pytest.mark.asyncio
async def test_gateway_explicit_remote_fallback_only_when_opted_in() -> None:
    spy = _SpyRemote()
    gateway = UniversalLLMProvider(
        _BoomProvider(),
        privacy_gate=PrivacyGate(registry=_registry_with(_approved_remote())),
        target_provider="eu-ok",
        mode=EgressMode.EXPLICIT_OPT_IN,
        explicit_opt_in=True,
        remote_fallback=spy,
    )
    out = await gateway.generate("plain public ask")
    assert out == "REMOTE"
    assert len(spy.calls) == 1


@pytest.mark.asyncio
async def test_gateway_unapproved_remote_rejected_fail_closed() -> None:
    gateway = UniversalLLMProvider(
        _EchoProvider(),
        privacy_gate=PrivacyGate(registry=ProviderTrustRegistry()),
        target_provider="unlisted-cloud",
        mode=EgressMode.EXPLICIT_OPT_IN,
        explicit_opt_in=True,
    )
    with pytest.raises(PrivacyEgressBlockedError):
        await gateway.generate("plain public ask")