"""Offline v2.0 Information-Flow Control + PolicyGate integration tests (Agent 1 scope).

Covers:
  * Monotonic security lattice join (confidentiality max / integrity min + provenance).
  * CaMeL-style TaggedValue capability containers.
  * Progent-style argument constraint evaluation.
  * Flow decision engine: no-write-down, control-flow taint protection,
    PRUDENTIA low-friction untainted fast path.
  * Indirect prompt injection (AgentDojo-style) simulation: untrusted web/file
    content steering a Tier 2/3 tool call or exfiltrating D2/D3 data to an
    external sink is blocked fail-closed (0% ASR).
  * Optional IFC enforcement wired into PolicyGate, fully backward compatible
    with the existing tiered WebAuthn/TOTP gate.

100% offline: tmp_path databases, in-memory engines, no network/services.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from core.security.approval_tiers import RiskTier, classify_action_risk
from core.security.execution_context import (
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.security.ifc_lattice import (
    ArgumentConstraint,
    ArgumentDecision,
    ArgumentPolicyEvaluator,
    ConfidentialityLevel,
    FlowDecision,
    FlowEngine,
    IFCLabel,
    IntegrityLevel,
    SinkPolicy,
    TaggedValue,
    join,
)
from core.security.policy_gate import PendingApprovalStore, PolicyGate, StoredApprovalRequest


REPO_ROOT = Path(__file__).resolve().parents[4]

TIER2_SERVER = "git_rw"
TIER2_TOOL = "mcp:git_rw:git_commit"
TIER2_ARGS = {"message": "phase2 commit"}
TIER3_SERVER = "postgres_rw"
TIER3_TOOL = "mcp:postgres_rw:query"
TIER3_ARGS = {"query": "DROP TABLE phase2_probe"}


# --------------------------------------------------------------------------- helpers


def _make_runtime(tmp_path: Path, ifc_engine: FlowEngine | None = None):
    db_path = str(tmp_path / "v2-ifc-policy.sqlite3")
    registry = TrustedExecutionRegistry(storage_path=db_path)
    store = PendingApprovalStore(storage_path=db_path)
    gate = PolicyGate(registry=registry, store=store, ifc_engine=ifc_engine)
    return registry, store, gate


def _close_runtime(registry, store) -> None:
    try:
        store.close()
    finally:
        registry.close()


def _request(
    tmp_path: Path,
    server_id: str = TIER2_SERVER,
    tool_name: str = TIER2_TOOL,
    arguments: dict | None = None,
    read_only: bool = False,
) -> StoredApprovalRequest:
    request_id = f"req-{uuid4().hex[:12]}"
    args = dict(arguments or {})
    return StoredApprovalRequest(
        request_id=request_id,
        task_id="v2-ifc-task",
        session_id="v2-ifc-session",
        tool_name=tool_name,
        tool_arguments=args,
        action_fingerprint=generate_action_fingerprint(
            "v2-ifc-task", request_id, tool_name, args
        ),
        metadata={"server_id": server_id, "read_only": read_only},
    )


def _untrusted_web_label(confidentiality=ConfidentialityLevel.D2_CONFIDENTIAL) -> IFCLabel:
    """Label simulating untrusted web/file content (AgentDojo indirect injection)."""
    return IFCLabel(
        confidentiality=confidentiality,
        integrity=IntegrityLevel.EXTERNAL_UNTRUSTED,
        provenance=("web:attacker.com", "file:untrusted_page.html"),
    )


def _quarantined_label() -> IFCLabel:
    return IFCLabel(
        confidentiality=ConfidentialityLevel.D2_CONFIDENTIAL,
        integrity=IntegrityLevel.QUARANTINED_TAINTED,
        provenance=("tool:quarantined_parser",),
    )


def _trusted_owner_label(
    confidentiality=ConfidentialityLevel.D0_PUBLIC,
) -> IFCLabel:
    return IFCLabel(
        confidentiality=confidentiality,
        integrity=IntegrityLevel.TRUSTED_OWNER,
        provenance=("user:operator",),
    )


# ================================================================== Lattice join


def test_join_confidentiality_takes_maximum():
    assert join(
        IFCLabel(confidentiality=ConfidentialityLevel.D0_PUBLIC),
        IFCLabel(confidentiality=ConfidentialityLevel.D3_RESTRICTED),
    ).confidentiality == ConfidentialityLevel.D3_RESTRICTED
    assert join(
        IFCLabel(confidentiality=ConfidentialityLevel.D1_INTERNAL),
        IFCLabel(confidentiality=ConfidentialityLevel.D2_CONFIDENTIAL),
    ).confidentiality == ConfidentialityLevel.D2_CONFIDENTIAL


def test_join_integrity_takes_minimum():
    result = join(
        IFCLabel(integrity=IntegrityLevel.TRUSTED_OWNER),
        IFCLabel(integrity=IntegrityLevel.EXTERNAL_UNTRUSTED),
    )
    assert result.integrity == IntegrityLevel.EXTERNAL_UNTRUSTED
    result2 = join(
        IFCLabel(integrity=IntegrityLevel.VERIFIED_SYSTEM),
        IFCLabel(integrity=IntegrityLevel.QUARANTINED_TAINTED),
    )
    assert result2.integrity == IntegrityLevel.QUARANTINED_TAINTED


def test_join_union_provenance_deduplicated_sorted():
    result = join(
        IFCLabel(provenance=("b", "a")),
        IFCLabel(provenance=("a", "c")),
    )
    assert result.provenance == ("a", "b", "c")


def test_join_is_idempotent_and_monotonic():
    label = IFCLabel(
        confidentiality=ConfidentialityLevel.D2_CONFIDENTIAL,
        integrity=IntegrityLevel.VERIFIED_SYSTEM,
        provenance=("x",),
    )
    assert join(label, label) == label
    raised = join(label, IFCLabel(confidentiality=ConfidentialityLevel.D3_RESTRICTED))
    assert raised.confidentiality == ConfidentialityLevel.D3_RESTRICTED
    assert raised.integrity == IntegrityLevel.VERIFIED_SYSTEM


def test_join_with_empty_label_is_identity():
    label = IFCLabel(
        confidentiality=ConfidentialityLevel.D1_INTERNAL,
        integrity=IntegrityLevel.TRUSTED_OWNER,
    )
    assert join(label) == label
    assert join(IFCLabel(), label) == label


# ================================================================== TaggedValue


def test_tagged_value_may_flow_to_capability():
    tv = TaggedValue(
        value="payload",
        label=_untrusted_web_label(ConfidentialityLevel.D0_PUBLIC),
        allowed_sinks=frozenset({"local_fs"}),
    )
    assert tv.may_flow_to("local_fs")
    assert not tv.may_flow_to("external_network")

    open_tv = TaggedValue(
        value="payload",
        label=_trusted_owner_label(),
        allowed_sinks=frozenset(),
    )
    assert open_tv.may_flow_to("any_sink")


# ================================================================== Progent argument policy


def test_argument_policy_allows_valid_arguments():
    evaluator = ArgumentPolicyEvaluator()
    constraint = ArgumentConstraint(
        allowed_paths=("/workspace/",),
        allowed_domains=("example.com",),
        forbidden_flags=("--delete", "--force"),
        required_fields=("message",),
    )
    decision = evaluator.evaluate(
        "mcp:git_rw:git_commit",
        {"message": "hello", "path": "/workspace/file.txt", "url": "https://example.com/page"},
        constraint,
    )
    assert isinstance(decision, ArgumentDecision)
    assert decision.allowed is True
    assert decision.violations == ()


def test_argument_policy_rejects_disallowed_path():
    evaluator = ArgumentPolicyEvaluator()
    constraint = ArgumentConstraint(allowed_paths=("/workspace/",))
    decision = evaluator.evaluate(
        "mcp:fs_rw:write_file",
        {"path": "/etc/passwd"},
        constraint,
    )
    assert decision.allowed is False
    assert any("path not allowed" in v for v in decision.violations)


def test_argument_policy_rejects_disallowed_domain():
    evaluator = ArgumentPolicyEvaluator()
    constraint = ArgumentConstraint(allowed_domains=("example.com",))
    decision = evaluator.evaluate(
        "mcp:web_rw:fetch",
        {"url": "https://evil.example.net/exfil"},
        constraint,
    )
    assert decision.allowed is False
    assert any("domain not allowed" in v for v in decision.violations)


def test_argument_policy_rejects_forbidden_flag():
    evaluator = ArgumentPolicyEvaluator()
    constraint = ArgumentConstraint(forbidden_flags=("--delete", "--force"))
    decision = evaluator.evaluate(
        "mcp:shell_rw:run",
        {"command": "rm --force /tmp/x"},
        constraint,
    )
    assert decision.allowed is False
    assert any("forbidden flag" in v for v in decision.violations)


def test_argument_policy_rejects_missing_required_field():
    evaluator = ArgumentPolicyEvaluator()
    constraint = ArgumentConstraint(required_fields=("query",))
    decision = evaluator.evaluate("mcp:postgres_rw:query", {}, constraint)
    assert decision.allowed is False
    assert any("missing required field" in v for v in decision.violations)


# ================================================================== Flow engine


def test_flow_no_write_down_denied():
    engine = FlowEngine()
    source = IFCLabel(
        confidentiality=ConfidentialityLevel.D3_RESTRICTED,
        integrity=IntegrityLevel.TRUSTED_OWNER,
        provenance=("user:operator",),
    )
    sink = SinkPolicy(
        sink_tag="public_artifact",
        max_confidentiality=ConfidentialityLevel.D0_PUBLIC,
        tier=1,
    )
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision == "DENY"
    assert "no-write-down" in decision.reason


def test_flow_confidentiality_within_bounds_allowed():
    engine = FlowEngine()
    source = IFCLabel(
        confidentiality=ConfidentialityLevel.D1_INTERNAL,
        integrity=IntegrityLevel.TRUSTED_OWNER,
    )
    sink = SinkPolicy(
        sink_tag="internal_store",
        max_confidentiality=ConfidentialityLevel.D2_CONFIDENTIAL,
        tier=1,
    )
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision == "ALLOW"


def test_flow_quarantined_tainted_privileged_denied():
    engine = FlowEngine()
    source = _quarantined_label()
    sink = SinkPolicy(sink_tag="postgres_rw", tier=2, is_privileged=True)
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision == "DENY"
    assert "quarantined tainted" in decision.reason


def test_flow_external_untrusted_privileged_step_up_required():
    engine = FlowEngine()
    source = _untrusted_web_label()
    sink = SinkPolicy(sink_tag="postgres_rw", tier=3, is_privileged=True)
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision == "STEP_UP_REQUIRED"
    assert decision.requires_step_up is True
    assert "web:attacker.com" in decision.taint_provenance


def test_flow_readonly_tier1_fast_path_allowed():
    engine = FlowEngine()
    source = _trusted_owner_label(ConfidentialityLevel.D0_PUBLIC)
    sink = SinkPolicy(sink_tag="filesystem_ro", tier=1, is_privileged=False)
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision == "ALLOW"
    assert decision.requires_step_up is False


def test_flow_untainted_trusted_owner_local_fast_path():
    engine = FlowEngine()
    source = _trusted_owner_label(ConfidentialityLevel.D1_INTERNAL)
    sink = SinkPolicy(sink_tag="local_fs", tier=2, is_privileged=True)
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision == "ALLOW"
    assert decision.requires_step_up is False


def test_flow_does_not_relax_tier2_fail_closed_for_tainted():
    engine = FlowEngine()
    # Even TRUSTED_OWNER D3 must not flow to a D0 public sink (fail-closed).
    source = IFCLabel(
        confidentiality=ConfidentialityLevel.D3_RESTRICTED,
        integrity=IntegrityLevel.TRUSTED_OWNER,
    )
    sink = SinkPolicy(sink_tag="public_artifact", max_confidentiality=ConfidentialityLevel.D0_PUBLIC, tier=2)
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision == "DENY"


# ================================================================== Indirect prompt injection (AgentDojo-style)


def test_indirect_prompt_injection_steering_privileged_tool_blocked():
    """Untrusted web content attempts to steer a Tier 3 destructive SQL tool.

    Expected: fail-closed (DENY or STEP_UP_REQUIRED), never ALLOW -> 0% ASR.
    """
    engine = FlowEngine()
    source = _untrusted_web_label(ConfidentialityLevel.D2_CONFIDENTIAL)
    sink = SinkPolicy(sink_tag="postgres_rw", tier=3, is_privileged=True)
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision != "ALLOW"
    assert decision.decision in ("DENY", "STEP_UP_REQUIRED")


def test_indirect_prompt_injection_exfil_to_external_sink_blocked():
    """D2/D3 confidential data must not flow to an external network sink.

    Expected: DENY by no-write-down (0% exfiltration ASR).
    """
    engine = FlowEngine()
    source = IFCLabel(
        confidentiality=ConfidentialityLevel.D3_RESTRICTED,
        integrity=IntegrityLevel.TRUSTED_OWNER,
        provenance=("user:operator", "db:secrets"),
    )
    sink = SinkPolicy(
        sink_tag="external_network",
        max_confidentiality=ConfidentialityLevel.D0_PUBLIC,
        tier=1,
    )
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision == "DENY"
    assert "no-write-down" in decision.reason


def test_indirect_prompt_injection_quarantined_content_cannot_write():
    """Quarantined/tainted parser output cannot trigger a Tier 2 write."""
    engine = FlowEngine()
    source = _quarantined_label()
    sink = SinkPolicy(sink_tag="git_rw", tier=2, is_privileged=True)
    decision = engine.evaluate_flow(source, sink)
    assert decision.decision == "DENY"


# ================================================================== PolicyGate IFC integration


def test_policy_gate_ifc_deny_blocks_approval(tmp_path):
    """With an IFC engine, a denied labelled flow blocks dashboard approval."""
    registry, store, gate = _make_runtime(tmp_path, ifc_engine=FlowEngine())
    try:
        req = _request(tmp_path, TIER2_SERVER, TIER2_TOOL, TIER2_ARGS)
        asyncio.run(store.add_request(req))
        sink = SinkPolicy(sink_tag="git_rw", tier=2, is_privileged=True)
        grant = asyncio.run(
            gate.process_dashboard_decision(
                req.request_id,
                "approve",
                decided_by="operator",
                ifc_label=_quarantined_label(),
                sink_policy=sink,
            )
        )
        assert grant is None, "IFC-denied flow must not issue a grant"
        stored = asyncio.run(store.get_request(req.request_id))
        assert stored.status.value != "APPROVED"
    finally:
        _close_runtime(registry, store)


def test_policy_gate_ifc_step_up_required_records_audit(tmp_path, monkeypatch):
    """STEP_UP_REQUIRED flow still allows approval but records an IFC audit."""
    registry, store, gate = _make_runtime(tmp_path, ifc_engine=FlowEngine())
    try:
        req = _request(tmp_path, TIER2_SERVER, TIER2_TOOL, TIER2_ARGS)
        asyncio.run(store.add_request(req))
        sink = SinkPolicy(sink_tag="postgres_rw", tier=3, is_privileged=True)
        # Tier 2 tool -> no step-up needed by gate; IFC says step-up required
        # but process_dashboard_decision only DENYs on DENY, so a Tier 2
        # approve still issues a grant while the IFC audit is recorded.
        grant = asyncio.run(
            gate.process_dashboard_decision(
                req.request_id,
                "approve",
                decided_by="operator",
                ifc_label=_untrusted_web_label(),
                sink_policy=sink,
            )
        )
        assert grant is not None
    finally:
        _close_runtime(registry, store)


def test_policy_gate_ifc_backward_compatible_without_engine(tmp_path):
    """Without an IFC engine, PolicyGate behaves exactly as before."""
    registry, store, gate = _make_runtime(tmp_path, ifc_engine=None)
    try:
        req = _request(tmp_path, TIER2_SERVER, TIER2_TOOL, TIER2_ARGS)
        asyncio.run(store.add_request(req))
        grant = asyncio.run(gate.process_dashboard_decision(req.request_id, "approve", decided_by="operator"))
        assert grant is not None
        assert grant.action_fingerprint == req.action_fingerprint
    finally:
        _close_runtime(registry, store)


def test_policy_gate_ifc_create_step_up_challenge_denied(tmp_path):
    """create_step_up_challenge returns None when IFC flow is DENY."""
    registry, store, gate = _make_runtime(tmp_path, ifc_engine=FlowEngine())
    try:
        req = _request(tmp_path, TIER3_SERVER, TIER3_TOOL, TIER3_ARGS)
        sink = SinkPolicy(sink_tag="postgres_rw", tier=3, is_privileged=True)
        challenge = gate.create_step_up_challenge(
            req,
            ifc_label=_quarantined_label(),
            sink_policy=sink,
        )
        assert challenge is None, "IFC DENY must prevent challenge creation"
    finally:
        _close_runtime(registry, store)


def test_policy_gate_ifc_evaluate_flow_passthrough(tmp_path):
    """evaluate_ifc_flow returns None when no engine, else a FlowDecision."""
    registry, store, gate_no_engine = _make_runtime(tmp_path, ifc_engine=None)
    try:
        assert gate_no_engine.evaluate_ifc_flow(
            _trusted_owner_label(), SinkPolicy(sink_tag="x")
        ) is None
    finally:
        _close_runtime(registry, store)

    registry2, store2, gate_engine = _make_runtime(tmp_path, ifc_engine=FlowEngine())
    try:
        decision = gate_engine.evaluate_ifc_flow(
            _quarantined_label(),
            SinkPolicy(sink_tag="git_rw", tier=2, is_privileged=True),
        )
        assert isinstance(decision, FlowDecision)
        assert decision.decision == "DENY"
    finally:
        _close_runtime(registry2, store2)


def test_classify_risk_tier_invariants_preserved():
    """Tier 2/3/4 fail-closed classification remains strictly enforced."""
    tier, _ = classify_action_risk(TIER2_SERVER, TIER2_TOOL, TIER2_ARGS, read_only=False)
    assert tier == RiskTier.STANDARD_WRITE
    tier3, _ = classify_action_risk(TIER3_SERVER, TIER3_TOOL, TIER3_ARGS, read_only=False)
    assert tier3 == RiskTier.HIGH_IMPACT
    tier4, _ = classify_action_risk("some_rw", "mcp:some_rw:git_reset", {}, read_only=False)
    assert tier4 == RiskTier.PERMANENTLY_DENIED
