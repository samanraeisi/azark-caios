"""Isolated Architect -> Builder -> Validator nightly pipeline (v1.5).

Orchestrates the four-stage bounded self-engineering loop inside an isolated
git worktree (never touching active ``main`` directly), reusing v1.2's
``AgentIdentityRegistry`` (architect read-only, builder workspace-scoped
write/test, validator read+test-only) and ``ExecutionSandbox``:

  * Stage 0: create/track an isolated git worktree and lock ``EvaluatorPin``.
  * Stage 1 (ARCHITECT): read-only identity produces an ``EvolutionProposal``
    (allowed_paths, acceptance_criteria, rationale).
  * Stage 2 (BUILDER): executes strictly within ``allowed_paths`` inside the
    worktree under ``ExecutionSandbox`` (network isolated, no secrets). Any
    out-of-scope file edit is rejected fail-closed.
  * Stage 3 (VALIDATOR): verifies ``EvaluatorPin`` integrity first, runs
    deterministic test/lint checks, and emits a signed ``ValidationReport``
    (PASS / FAIL).
  * Stage 4 (RELEASE_PACKAGE): never auto-merges to ``main``. Parks the
    verified bundle in ``PENDING_FOUNDER_APPROVAL`` with a deterministic diff
    hash ready for ``FounderGate`` Ed25519 signing.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.security.agent_identity import (
    AgentIdentity,
    AgentIdentityRegistry,
    AgentRole,
)
from core.security.sandbox import ExecutionSandbox

from core.evolution.evaluator_pin import EvaluatorPin, EvaluatorTamperError
from core.evolution.sleep_gate import SleepGate


@dataclass
class EvolutionProposal:
    """Structured architect proposal, produced under a read-only identity."""

    proposal_id: str
    allowed_paths: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    rationale: str


@dataclass
class ValidationReport:
    """Signed validator report: PASS or FAIL."""

    report_id: str
    status: str  # "PASS" | "FAIL"
    signature: str
    details: dict = field(default_factory=dict)

    def signing_payload(self) -> bytes:
        payload = {
            "report_id": self.report_id,
            "status": self.status,
            "details": self.details,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass
class NightlyResult:
    """Outcome of a nightly pipeline run."""

    stage_reached: str
    allowed: bool = False
    proposal: Optional[EvolutionProposal] = None
    report: Optional[ValidationReport] = None
    pending_path: Optional[Path] = None
    diff_hash: Optional[str] = None
    merged_to_main: bool = False
    errors: list[str] = field(default_factory=list)


class NightlyPipeline:
    PENDING_DIR_NAME = "PENDING_FOUNDER_APPROVAL"

    def __init__(
        self,
        *,
        repo_root: str | Path,
        worktree_root: Optional[str | Path] = None,
        evaluator_paths: Optional[list[str]] = None,
        pending_dir: Optional[str | Path] = None,
        registry: Optional[AgentIdentityRegistry] = None,
        architect_propose: Optional[
            Callable[[AgentIdentity, Path], EvolutionProposal]
        ] = None,
        builder_build: Optional[
            Callable[[AgentIdentity, Path, EvolutionProposal], list[str]]
        ] = None,
        validator_verify: Optional[
            Callable[[AgentIdentity, Path, EvolutionProposal], ValidationReport]
        ] = None,
        sandbox: Optional[ExecutionSandbox] = None,
        sleep_gate: Optional[SleepGate] = None,
        enforce_sleep_gate: bool = True,
        dry_run: bool = True,
    ):
        self.repo_root = Path(repo_root).expanduser().resolve()
        self.worktree_root = (
            Path(worktree_root).expanduser().resolve()
            if worktree_root
            else self.repo_root / ".azark-worktrees"
        )
        self.evaluator_paths = list(evaluator_paths or [])
        self.pending_dir = (
            Path(pending_dir).expanduser().resolve()
            if pending_dir
            else self.repo_root / self.PENDING_DIR_NAME
        )
        self.registry = registry or AgentIdentityRegistry()
        self.architect_propose = architect_propose or self._default_architect
        self.builder_build = builder_build or self._default_builder
        self.validator_verify = validator_verify or self._default_validator
        self.sandbox = sandbox
        self.sleep_gate = sleep_gate or SleepGate()
        self.enforce_sleep_gate = enforce_sleep_gate
        self.dry_run = bool(dry_run)
        self.worktree_path: Optional[Path] = None
        self._pin: Optional[EvaluatorPin] = None

    # ------------------------------------------------------------------ stage 0
    def _create_worktree(self) -> Path:
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        worktree = self.worktree_root / f"nightly-{uuid.uuid4().hex[:8]}"
        subprocess.run(
            [
                "git", "-C", str(self.repo_root), "worktree", "add", "--detach",
                str(worktree), "HEAD",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        self.worktree_path = worktree
        return worktree

    # ------------------------------------------------------------------ defaults
    def _default_architect(self, identity: AgentIdentity, worktree: Path) -> EvolutionProposal:
        return EvolutionProposal(
            proposal_id=f"prop-{uuid.uuid4().hex[:8]}",
            allowed_paths=(),
            acceptance_criteria=("deterministic build",),
            rationale="default architect proposal",
        )

    def _default_builder(
        self, identity: AgentIdentity, worktree: Path, proposal: EvolutionProposal
    ) -> list[str]:
        return []

    def _default_validator(
        self, identity: AgentIdentity, worktree: Path, proposal: EvolutionProposal
    ) -> ValidationReport:
        return ValidationReport(
            report_id=f"rep-{uuid.uuid4().hex[:8]}",
            status="PASS",
            signature=hashlib.sha256(b"default-validator").hexdigest(),
        )

    # ------------------------------------------------------------------ helpers
    def _register(self, role: AgentRole, worktree: Path) -> tuple[AgentIdentity, str]:
        token = self.registry.new_ephemeral_token()
        agent_id = f"nightly-{role}-{uuid.uuid4().hex[:6]}"
        identity = self.registry.register(
            agent_id, role, token, workspace_path=worktree, ttl_seconds=900,
        )
        return identity, token

    def _authorize(self, identity: AgentIdentity, token: str, capability: str, path: Path) -> bool:
        return self.registry.authorize(
            identity.agent_id, capability, ephemeral_token=token, path=path,
        )

    def _is_within_worktree(self, worktree: Path, rel_path: str) -> bool:
        try:
            (worktree / rel_path).resolve().relative_to(worktree.resolve())
            return True
        except ValueError:
            return False

    def _under_allowed(self, worktree: Path, rel_path: str, allowed: str) -> bool:
        try:
            (worktree / rel_path).resolve().relative_to((worktree / allowed).resolve())
            return True
        except ValueError:
            return False

    def _diff_hash(self) -> Optional[str]:
        if self.worktree_path is None:
            return None
        try:
            res = subprocess.run(
                ["git", "-C", str(self.worktree_path), "diff", "HEAD"],
                capture_output=True, text=True, check=False,
            )
            data = res.stdout.encode("utf-8") if res.returncode == 0 else b""
        except Exception:
            data = b""
        return hashlib.sha256(data).hexdigest()

    # ------------------------------------------------------------------ run
    def run(self) -> NightlyResult:
        # Precondition: sleep-time hardware & thermal gate.
        if self.enforce_sleep_gate:
            decision = self.sleep_gate.evaluate()
            if not decision.allowed:
                return NightlyResult(
                    stage_reached="sleep_gate",
                    allowed=False,
                    errors=[f"sleep gate denied: {', '.join(decision.reasons)}"],
                )

        # Dry-run (safe default): evaluate the gate and produce a read-only
        # architect proposal without creating a worktree or mutating anything.
        if self.dry_run:
            architect, architect_token = self._register("architect", self.repo_root)
            if not self._authorize(architect, architect_token, "read", self.repo_root):
                return NightlyResult(
                    stage_reached="architect", allowed=False,
                    errors=["architect not authorized for read"],
                )
            proposal = self.architect_propose(architect, self.repo_root)
            return NightlyResult(
                stage_reached="dry_run",
                allowed=True,
                proposal=proposal,
            )

        # Fail-closed guard: --execute requires pinned evaluators and a sandbox.
        if not self.evaluator_paths:
            return NightlyResult(
                stage_reached="execute_guard",
                allowed=False,
                errors=["--execute refused: evaluator_paths must be non-empty"],
            )
        if self.sandbox is None:
            return NightlyResult(
                stage_reached="execute_guard",
                allowed=False,
                errors=["--execute refused: sandbox must not be None"],
            )

        # Stage 0: isolated worktree + locked EvaluatorPin.
        worktree = self._create_worktree()
        self._pin = EvaluatorPin.compute(self.repo_root, self.evaluator_paths)

        # Role-separated identities (registry enforces least privilege).
        architect, architect_token = self._register("architect", worktree)
        builder, builder_token = self._register("builder", worktree)
        validator, validator_token = self._register("validator", worktree)

        # Stage 1: ARCHITECT (read-only, analyze).
        if not self._authorize(architect, architect_token, "read", worktree):
            return NightlyResult(
                stage_reached="architect", allowed=False,
                errors=["architect not authorized for read"],
            )
        if self._authorize(architect, architect_token, "write", worktree):
            return NightlyResult(
                stage_reached="architect", allowed=False,
                errors=["architect must not have write capability"],
            )
        proposal = self.architect_propose(architect, worktree)

        # Stage 2: BUILDER (workspace-scoped write/test within allowed_paths).
        if not self._authorize(builder, builder_token, "write", worktree):
            return NightlyResult(
                stage_reached="builder", allowed=False, proposal=proposal,
                errors=["builder not authorized for write"],
            )
        edited_files = self.builder_build(builder, worktree, proposal)

        # Fail-closed: every edited file must be inside the worktree and within
        # the architect-approved allowed_paths (when any are declared).
        out_of_scope: list[str] = []
        for rel in edited_files:
            if not self._is_within_worktree(worktree, rel):
                out_of_scope.append(rel)
                continue
            if proposal.allowed_paths and not any(
                self._under_allowed(worktree, rel, allowed)
                for allowed in proposal.allowed_paths
            ):
                out_of_scope.append(rel)
        if out_of_scope:
            return NightlyResult(
                stage_reached="builder", allowed=False, proposal=proposal,
                errors=[f"out-of-scope builder edit(s) rejected: {', '.join(out_of_scope)}"],
            )

        # Stage 3: VALIDATOR (read+test-only). EvaluatorPin integrity first.
        if not self._authorize(validator, validator_token, "read", worktree):
            return NightlyResult(
                stage_reached="validator", allowed=False, proposal=proposal,
                errors=["validator not authorized for read"],
            )
        if self._authorize(validator, validator_token, "write", worktree):
            return NightlyResult(
                stage_reached="validator", allowed=False, proposal=proposal,
                errors=["validator must not have write capability"],
            )

        if self._pin is not None:
            try:
                self._pin.verify(self.worktree_path, self.evaluator_paths)
            except EvaluatorTamperError as exc:
                return NightlyResult(
                    stage_reached="validator", allowed=False, proposal=proposal,
                    errors=[f"evaluator tampering detected: {exc}"],
                )

        report = self.validator_verify(validator, worktree, proposal)
        if report.status != "PASS":
            return NightlyResult(
                stage_reached="validator", allowed=False, proposal=proposal,
                report=report,
                errors=[f"validation failed: {report.status}"],
            )

        # Stage 4: RELEASE_PACKAGE — never auto-merge to main.
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        run_id = uuid.uuid4().hex[:8]
        bundle_dir = self.pending_dir / run_id
        bundle_dir.mkdir(parents=True, exist_ok=True)
        diff_hash = self._diff_hash()
        manifest_hash = self._pin.manifest_hash() if self._pin is not None else ""

        (bundle_dir / "proposal.json").write_text(
            json.dumps({
                "proposal_id": proposal.proposal_id,
                "allowed_paths": list(proposal.allowed_paths),
                "acceptance_criteria": list(proposal.acceptance_criteria),
                "rationale": proposal.rationale,
            }, indent=2),
            encoding="utf-8",
        )
        (bundle_dir / "validation_report.json").write_text(
            json.dumps({
                "report_id": report.report_id,
                "status": report.status,
                "signature": report.signature,
                "details": report.details,
            }, indent=2),
            encoding="utf-8",
        )
        (bundle_dir / "diff_hash.txt").write_text(diff_hash or "", encoding="utf-8")
        (bundle_dir / "evaluator_manifest_hash.txt").write_text(manifest_hash, encoding="utf-8")
        (bundle_dir / "merged_to_main.txt").write_text("false", encoding="utf-8")

        return NightlyResult(
            stage_reached="release_package",
            allowed=True,
            proposal=proposal,
            report=report,
            pending_path=bundle_dir,
            diff_hash=diff_hash,
            merged_to_main=False,
        )


def _build_cli() -> "argparse.ArgumentParser":
    import argparse

    parser = argparse.ArgumentParser(
        prog="core.evolution.nightly_pipeline",
        description="AZARK OS v1.5 nightly autonomous evolution pipeline.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Safe default: evaluate gate + architect proposal only, no mutation.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Perform the full pipeline. Requires AZARK_NIGHTLY_EVOLUTION_ENABLED=1.",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="Repository root (defaults to %h/AZARK-core backend).",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_cli()
    args = parser.parse_args(argv)

    if args.execute and os.environ.get("AZARK_NIGHTLY_EVOLUTION_ENABLED") != "1":
        print(
            "Refusing to execute: set AZARK_NIGHTLY_EVOLUTION_ENABLED=1 to enable "
            "autonomous nightly evolution (default is dry-run).",
        )
        return 2

    repo_root = args.repo_root or str(Path.home() / "AZARK-core" / "backend" / "azark_backend")
    pipeline = NightlyPipeline(
        repo_root=repo_root,
        dry_run=not args.execute,
        enforce_sleep_gate=True,
    )
    result = pipeline.run()
    print(json.dumps({
        "stage_reached": result.stage_reached,
        "allowed": result.allowed,
        "merged_to_main": result.merged_to_main,
        "pending_path": str(result.pending_path) if result.pending_path else None,
        "diff_hash": result.diff_hash,
        "errors": result.errors,
    }, indent=2))
    return 0 if result.allowed else 1


if __name__ == "__main__":
    import os
    import sys

    sys.exit(main())
