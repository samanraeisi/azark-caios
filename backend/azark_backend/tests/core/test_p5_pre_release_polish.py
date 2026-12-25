"""Cross-platform regression tests for the pre-release polish debts (PR #5).

Covers:
1. ``core.learning.resolution`` imports ``InMemoryLearningRepository`` cleanly.
2. ``InMemoryLearningRepository.get_active_knowledge()`` matches the async
   contract expected by ``CompoundEngine`` and ``PersistentLearningRepository``.
3. ``azark_cli.wait_for_readiness()`` falls back to ``/api/v1/overview``
   (accepting 200 keyed or 401 unkeyed fail-closed; rejecting 404 and conn errors)
   and prints a clean endpoint label.
4. ``core.llm.providers.ollama.FAST_MODEL_FALLBACKS`` excludes decommissioned
   legacy models (``qwen2.5:3b``, ``qwen2.5-coder:3b``, ``qwen3.5:2b``,
   ``nomic-embed-text``) and ``local_kb.py`` docstrings reflect
   ``qwen3-embedding:0.6b``.
"""

from __future__ import annotations

import importlib
import importlib.util
import re
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2]
CLI_PATH = BACKEND_DIR / "azark_cli.py"
LOCAL_KB_PATH = BACKEND_DIR / "core" / "memory" / "local_kb.py"


def _load_cli():
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    spec = importlib.util.spec_from_file_location("azark_cli_polish_test", CLI_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_resolution_module_imports_cleanly() -> None:
    module = importlib.import_module("core.learning.resolution")
    assert hasattr(module, "ContradictionEngine")


@pytest.mark.asyncio
async def test_in_memory_repository_get_active_knowledge_compatible_with_compound_engine() -> None:
    from core.learning.compound import CompoundEngine
    from core.learning.repositories import InMemoryLearningRepository
    from core.learning.schemas import LearningArtifact, LearningState, LearningType

    repo = InMemoryLearningRepository()
    active_rule = LearningArtifact(
        id="LRN-ACTIVE-1",
        type=LearningType.RULE,
        source_execution_trace="trace-1",
        observation="obs",
        inference="Validate None before strip().",
        recommended_action="Add None guard.",
        context={"phase": "testing"},
        evidence={"passed_count": 3},
        validation_status=LearningState.ACTIVE,
    )
    pending_rule = LearningArtifact(
        id="LRN-PENDING-1",
        type=LearningType.RULE,
        source_execution_trace="trace-2",
        observation="obs2",
        inference="Unapproved rule.",
        recommended_action="Do not activate.",
        context={"phase": "testing"},
        evidence={"passed_count": 1},
        validation_status=LearningState.PENDING_VALIDATION,
    )
    repo.save(active_rule)
    repo.save(pending_rule)

    rules = await repo.get_active_knowledge(LearningType.RULE)
    assert [a.id for a in rules] == ["LRN-ACTIVE-1"]
    assert await repo.get_active_knowledge(LearningType.ANTI_PATTERN) == []
    assert [a.id for a in await repo.get_active_knowledge()] == ["LRN-ACTIVE-1"]

    engine = CompoundEngine(repo)
    guidelines = await engine.generate_dynamic_guidelines()
    assert "Validate None before strip()." in guidelines
    assert "Unapproved rule." not in guidelines


@pytest.mark.parametrize(
    ("overview_result", "expected_backend", "expected_endpoint"),
    [
        ((True, 200, "ok"), True, "/api/v1/overview"),
        ((True, 401, "HTTP 401"), True, "/api/v1/overview"),
        ((False, 404, "HTTP 404"), False, None),
        ((False, 0, "Connection refused"), False, None),
    ],
)
def test_wait_for_readiness_overview_fallback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    overview_result: tuple[bool, int, str],
    expected_backend: bool,
    expected_endpoint: str | None,
) -> None:
    cli = _load_cli()
    monkeypatch.setattr(cli, "_docker_container_health", lambda _name: "healthy")

    def fake_probe(url: str, timeout: float = 2.0, headers=None, ok_codes=(200,)):
        if url.endswith("/health"):
            return (False, 404, "HTTP 404")
        if url.endswith("/api/v1/overview"):
            return overview_result
        return (True, 200, "ok")

    monkeypatch.setattr(cli, "_probe_http", fake_probe)
    spec = {"docker_containers": [], "frontend": True}
    payload = cli.wait_for_readiness(spec, timeout_s=0.1)
    assert payload["backend"] is expected_backend
    assert payload.get("backend_endpoint") == expected_endpoint
    assert payload["ready"] is expected_backend

    cli.print_readiness_payload(payload)
    out = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
    if expected_endpoint == "/api/v1/overview":
        assert "backend http://127.0.0.1:8000 (/api/v1/overview): ready" in out
    else:
        assert "not ready" in out


def test_ollama_fallbacks_and_local_kb_docstrings_cleaned() -> None:
    from core.llm.providers.ollama import FAST_MODEL_FALLBACKS

    legacy = {"qwen2.5:3b", "qwen2.5-coder:3b", "qwen3.5:2b", "nomic-embed-text"}
    assert set(FAST_MODEL_FALLBACKS).isdisjoint(legacy)
    assert "qwen3:1.7b" in FAST_MODEL_FALLBACKS
    assert "azark-4b-artemis-textonly:latest" in FAST_MODEL_FALLBACKS
    assert "granite4.2:3b" in FAST_MODEL_FALLBACKS

    kb_text = LOCAL_KB_PATH.read_text(encoding="utf-8")
    assert "nomic-embed-text" not in kb_text
    assert "qwen3-embedding:0.6b" in kb_text
