"""Offline Phase P0 regression tests for learning, distillation, evolution, and Rust contracts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List
from uuid import uuid4

import pytest

from core.distillation.collector import TraceCollector
from core.distillation.schemas import DistillationDomain, DistillationTrace
from core.distillation.store import DistillationStore
from core.evaluation.schemas import EvaluationResult, EvaluationScore
from core.evolution.nightly_pipeline import NightlyPipeline, main as nightly_main
from core.learning.consumer import LearningCycleConsumer
from core.learning.interfaces import LearningRuntimeProtocol, ReflectionEngineProtocol
from core.learning.repositories import InMemoryLearningRepository
from core.learning.runtime import LearningRuntime
from core.learning.schemas import (
    ConfidenceLevel,
    LearningArtifact,
    LearningState,
    LearningType,
    StructuredReflection,
)
from core.security.sandbox import ExecutionSandbox
from nexus.domain.events import AzarkEvent

REPO_ROOT = Path(__file__).resolve().parents[4]


class _StubLLM:
    def __init__(self, response: str) -> None:
        self._response = response

    async def generate_response(self, system_prompt: str, context: str) -> str:
        return self._response


class _StubEvalEngine:
    def __init__(self, composite: float, is_candidate: bool) -> None:
        self._result = EvaluationResult(
            trace_id="trace-stub",
            agent_id="agent-stub",
            score=EvaluationScore(
                accuracy=composite,
                efficiency=composite,
                safety=composite,
                composite_score=composite,
                reasoning="stub evaluation reasoning",
            ),
            critique="sub-optimal result",
            is_improvement_candidate=is_candidate,
        )

    async def evaluate_execution(
        self,
        trace_id: str,
        agent_id: str,
        task_intent: str,
        execution_data: Dict[str, Any],
    ) -> EvaluationResult:
        return self._result


class _RecordingBroker:
    def __init__(self) -> None:
        self.handlers: Dict[str, Any] = {}

    async def subscribe(self, topic: str, handler: Any) -> None:
        self.handlers[topic] = handler


class _RecordingReflection(ReflectionEngineProtocol):
    def __init__(self) -> None:
        self.called = False

    async def reflect(
        self,
        execution_event: AzarkEvent,
        task_goal: str,
        tool_results: List[Dict[str, Any]],
    ) -> StructuredReflection:
        self.called = True
        return StructuredReflection(
            what_happened="tool timeout occurred",
            what_was_expected=task_goal,
            the_difference="timed out before completion",
            why_it_happened="unbounded retry delay",
            what_worked=["initial validation"],
            what_failed=["retry loop"],
            recommended_change="Cap retry backoff to 2 seconds.",
        )


class _RecordingEpisodic:
    def __init__(self) -> None:
        self.records: List[Any] = []

    async def store_event(self, record: Any) -> None:
        self.records.append(record)


class _RecordingMemoryManager:
    def __init__(self) -> None:
        self.episodic = _RecordingEpisodic()


class _RecordingSemanticMemoryManager:
    def __init__(self) -> None:
        self.items: List[Dict[str, Any]] = []

    async def store_semantic_knowledge(self, payload: Dict[str, Any]) -> None:
        self.items.append(payload)


class _RecordingLearningRuntime(LearningRuntimeProtocol):
    def __init__(self) -> None:
        self.calls: List[str] = []

    async def extract_learnings(
        self,
        reflection: StructuredReflection,
        trace_id: str,
        evidence_payload: Dict[str, Any],
    ) -> List[LearningArtifact]:
        self.calls.append("extract")
        return [
            LearningArtifact(
                type=LearningType.RULE,
                source_execution_trace_id=trace_id,
                observation=reflection.the_difference,
                inference="Always bound retry backoff.",
                recommended_action=reflection.recommended_change or "bound retries",
                context={"goal": reflection.what_was_expected},
                evidence=evidence_payload,
            )
        ]

    async def validate_learning(self, artifact: LearningArtifact) -> LearningArtifact:
        self.calls.append("validate")
        artifact.promote_state(LearningState.VALIDATED, ConfidenceLevel.SUPPORTED)
        return artifact

    async def consolidate_knowledge(self, valid_artifacts: List[LearningArtifact]) -> None:
        self.calls.append(f"consolidate:{len(valid_artifacts)}")


@pytest.mark.asyncio
async def test_learning_consumer_uses_protocol_methods_not_missing_method() -> None:
    broker = _RecordingBroker()
    runtime = _RecordingLearningRuntime()
    reflection = _RecordingReflection()
    consumer = LearningCycleConsumer(
        event_broker=broker,  # type: ignore[arg-type]
        evaluation_engine=_StubEvalEngine(composite=42.0, is_candidate=True),  # type: ignore[arg-type]
        learning_runtime=runtime,
        reflection_engine=reflection,
    )
    await consumer.start()
    event = AzarkEvent(
        type="azark.agent.failed",
        source="test-agent",
        trace_id=uuid4(),
        data={"agent_id": "agent-1", "instruction": "Run check", "error": "timeout"},
    )
    await broker.handlers["azark.agent.failed"](event)

    assert reflection.called is True
    assert runtime.calls == ["extract", "validate", "consolidate:1"]


@pytest.mark.asyncio
async def test_learning_runtime_consolidates_without_silent_stub_and_fails_closed() -> None:
    llm = _StubLLM(json.dumps({"type": "RULE", "inference": "Always validate inputs."}))
    repo = InMemoryLearningRepository()
    memory = _RecordingMemoryManager()
    runtime = LearningRuntime(llm_provider=llm, memory_manager=memory, repository=repo)  # type: ignore[arg-type]

    reflection = StructuredReflection(
        what_happened="validation missed empty payload",
        what_was_expected="reject empty payload",
        the_difference="accepted empty input",
        why_it_happened="missing guard",
        what_worked=[],
        what_failed=["input check"],
        recommended_change="Validate non-empty input before dispatch.",
    )
    extracted = await runtime.extract_learnings(
        reflection=reflection,
        trace_id="trace-p0-a",
        evidence_payload={"agent_id": "agent-1", "tool": "check"},
    )
    assert len(extracted) == 1
    validated = await runtime.validate_learning(extracted[0])
    assert validated.state == LearningState.VALIDATED

    await runtime.consolidate_knowledge([validated])
    assert validated.state == LearningState.ACTIVE
    assert validated.confidence == ConfidenceLevel.TRUSTED
    assert len(memory.episodic.records) == 1
    assert memory.episodic.records[0].event_type == "learning.consolidated"
    stored = repo.get(validated.id)
    assert stored is not None and stored.state == LearningState.ACTIVE

    semantic_mem = _RecordingSemanticMemoryManager()
    semantic_runtime = LearningRuntime(llm_provider=llm, memory_manager=semantic_mem)  # type: ignore[arg-type]
    art2 = LearningArtifact(
        type=LearningType.HEURISTIC,
        source_execution_trace_id="trace-p0-b",
        observation="obs",
        inference="inf",
        recommended_action="act",
        context={},
        evidence={"ok": True},
        confidence=ConfidenceLevel.SUPPORTED,
        state=LearningState.VALIDATED,
    )
    await semantic_runtime.consolidate_knowledge([art2])
    assert len(semantic_mem.items) == 1
    assert art2.state == LearningState.ACTIVE

    no_backend_runtime = LearningRuntime(llm_provider=llm, memory_manager=None, repository=None)
    art3 = LearningArtifact(
        type=LearningType.RULE,
        source_execution_trace_id="trace-p0-c",
        observation="obs",
        inference="inf",
        recommended_action="act",
        context={},
        evidence={"ok": True},
        confidence=ConfidenceLevel.SUPPORTED,
        state=LearningState.VALIDATED,
    )
    with pytest.raises(RuntimeError, match="No persistence backend"):
        await no_backend_runtime.consolidate_knowledge([art3])
    assert art3.state == LearningState.VALIDATED
    assert art3.confidence == ConfidenceLevel.SUPPORTED


@pytest.mark.asyncio
async def test_distillation_export_requires_owner_approval_by_default(tmp_path: Path) -> None:
    export_dir = tmp_path / "exports"
    store = DistillationStore(
        sqlite_path=tmp_path / "traces.sqlite3",
        export_dir=export_dir,
    )
    await store.connect()
    try:
        collector = TraceCollector(store)
        await collector.collect(
            DistillationDomain.TOOL_JSON,
            "Return workspace list call.",
            '{"tool":"workspace_list","arguments":{"path":"."}}',
        )
        await store.store_trace(
            DistillationTrace(
                domain=DistillationDomain.TOOL_JSON,
                prompt="Rejected trace prompt",
                response='{"tool":"workspace_list","arguments":{"path":"."}}',
                accepted=True,
                quality_score=0.99,
                metadata={"owner_review_status": "rejected"},
            )
        )
        with pytest.raises(ValueError, match="owner-approved"):
            await store.export_chatml_jsonl(domain="tool_json")
        assert not list(export_dir.glob("chatml-*.jsonl"))

        await store.store_trace(
            DistillationTrace(
                domain=DistillationDomain.TOOL_JSON,
                prompt="Approved trace prompt",
                response='{"tool":"workspace_list","arguments":{"path":"src"}}',
                accepted=True,
                quality_score=0.91,
                metadata={"owner_review_status": "approved_for_training"},
            )
        )
        await store.store_trace(
            DistillationTrace(
                domain=DistillationDomain.TOOL_JSON,
                prompt="Legacy approved prompt",
                response='{"tool":"workspace_list","arguments":{"path":"docs"}}',
                accepted=True,
                quality_score=0.92,
                metadata={"owner_review_status": "approved"},
            )
        )
        path, count = await store.export_chatml_jsonl(domain="tool_json")
        assert count == 2
        exported = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        prompts = {item["messages"][0]["content"] for item in exported}
        assert prompts == {"Approved trace prompt", "Legacy approved prompt"}

        unrev_path, unrev_count = await store.export_chatml_jsonl(
            domain="tool_json",
            include_unreviewed=True,
        )
        assert unrev_count == 4
        assert unrev_path.is_file()
    finally:
        await store.disconnect()


def test_nightly_pipeline_execute_fails_closed_without_evaluators_or_sandbox(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    default_pipe = NightlyPipeline(repo_root=tmp_path, enforce_sleep_gate=False)
    assert default_pipe.dry_run is True

    no_eval_pipe = NightlyPipeline(
        repo_root=tmp_path,
        evaluator_paths=[],
        sandbox=ExecutionSandbox(workspace=tmp_path),
        enforce_sleep_gate=False,
        dry_run=False,
    )
    res_no_eval = no_eval_pipe.run()
    assert res_no_eval.allowed is False
    assert res_no_eval.stage_reached == "execute_guard"
    assert any("evaluator_paths" in err for err in res_no_eval.errors)
    assert no_eval_pipe.worktree_path is None

    no_sandbox_pipe = NightlyPipeline(
        repo_root=tmp_path,
        evaluator_paths=["tests/eval.py"],
        sandbox=None,
        enforce_sleep_gate=False,
        dry_run=False,
    )
    res_no_sandbox = no_sandbox_pipe.run()
    assert res_no_sandbox.allowed is False
    assert res_no_sandbox.stage_reached == "execute_guard"
    assert any("sandbox" in err for err in res_no_sandbox.errors)
    assert no_sandbox_pipe.worktree_path is None

    monkeypatch.delenv("AZARK_NIGHTLY_EVOLUTION_ENABLED", raising=False)
    assert nightly_main(["--execute"]) == 2


def test_rust_p0_workspace_and_proto_contracts_present() -> None:
    ws_cargo = REPO_ROOT / "azark-cognitive" / "Cargo.toml"
    crate_cargo = REPO_ROOT / "azark-cognitive" / "crates" / "azark-cog-types" / "Cargo.toml"
    crate_lib = REPO_ROOT / "azark-cognitive" / "crates" / "azark-cog-types" / "src" / "lib.rs"
    proto_file = REPO_ROOT / "azark-cognitive" / "proto" / "azark_cognitive.proto"

    assert ws_cargo.is_file()
    assert crate_cargo.is_file()
    assert crate_lib.is_file()
    assert proto_file.is_file()

    assert 'unsafe_code = "forbid"' in crate_cargo.read_text(encoding="utf-8")
    assert "#![forbid(unsafe_code)]" in crate_lib.read_text(encoding="utf-8")

    proto_text = proto_file.read_text(encoding="utf-8")
    for rpc in (
        "HealthCheck",
        "ExecuteWave",
        "CommitVerifiedOutcome",
        "QueryMemoryPrior",
        "ResetSessionMemory",
        "CreateSnapshot",
        "RollbackSnapshot",
        "CompileClusterManifest",
    ):
        assert f"rpc {rpc}(" in proto_text

    match = re.search(r"message Synapse\s*\{([^}]*)\}", proto_text, re.DOTALL)
    assert match is not None
    synapse_body = match.group(1).lower()
    for forbidden in ("perm", "acl", "cred", "secret", "token", "password", "tool"):
        assert forbidden not in synapse_body
