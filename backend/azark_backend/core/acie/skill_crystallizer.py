"""ACIE evidence-based skill crystallization, independent verification, and governed catalog.

Synthesizes strictly declarative, versioned skill proposals from verified,
same-scope evidence clusters meeting minimum evidence and quality thresholds.
Proposals never execute automatically: promotion and revocation both require a
cryptographically signed, unexpired, single-use Ed25519 FounderGate grant bound
to the canonical action fingerprint and manifest SHA-256 hash.

Standalone design: zero imports from worker_adapter or trajectory_learning.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional, Protocol, Sequence
from uuid import uuid4

from core.security.founder_gate import FounderGate, founder_action_fingerprint

IntegrityTier = Literal["VERIFIED_LOCAL", "OWNER_SIGNED", "UNTRUSTED_EXTERNAL"]
ProposalStatus = Literal["DRAFT", "VERIFIED", "REJECTED", "PROMOTED", "REVOKED"]

ALLOWED_TRUSTED_INTEGRITY = frozenset({"VERIFIED_LOCAL", "OWNER_SIGNED"})
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.-]+)?$")

PROMOTE_ACTION = "acie_skill_promote"
REVOKE_ACTION = "acie_skill_revoke"

MAX_DECLARATIVE_STEPS = 32
MAX_STEP_LENGTH = 500

_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("shell_exec_directive", re.compile(r"\b(?:rm\s+-rf|sudo|chmod|chown)\b", re.IGNORECASE)),
    ("shell_invocation", re.compile(r"\b(?:bash|sh|zsh|powershell|pwsh|cmd\.exe)\s+(?:-c|/c|-Command)\b", re.IGNORECASE)),
    ("shell_path", re.compile(r"(?:^|\s)/bin/(?:ba)?sh\b", re.IGNORECASE)),
    ("piped_installer", re.compile(r"\b(?:curl|wget)\b[^|\n]*\|\s*(?:ba)?sh\b", re.IGNORECASE)),
    ("python_exec", re.compile(r"\b(?:os\.system|subprocess\.|Popen|eval|exec|__import__)\s*\(")),
    ("shell_true", re.compile(r"\bshell\s*=\s*True\b")),
    ("shebang_script", re.compile(r"^\s*#!")),
    ("script_fence", re.compile(r"```(?:bash|sh|zsh|python|py|powershell|ps1|cmd|bat)\b", re.IGNORECASE)),
    ("html_script_tag", re.compile(r"<\s*script\b", re.IGNORECASE)),
    ("private_key_material", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9]{16,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("inline_secret_assignment", re.compile(r"\b(?:password|api_key|secret_key|access_token)\s*[:=]\s*\S+", re.IGNORECASE)),
)


class CrystallizationError(ValueError):
    """Raised when evidence fails threshold, provenance, schema, or safety gates."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_valid_score(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and 0.0 <= float(value) <= 1.0
    )


def _find_forbidden_patterns(texts: Sequence[str]) -> list[str]:
    hits: list[str] = []
    seen: set[str] = set()
    for text in texts:
        if "\x00" in text and "null_byte" not in seen:
            hits.append("null_byte")
            seen.add("null_byte")
        for label, pattern in _FORBIDDEN_PATTERNS:
            if label in seen:
                continue
            if pattern.search(text):
                hits.append(label)
                seen.add(label)
    return sorted(hits)


@dataclass(frozen=True)
class EvidenceItem:
    """Single piece of structured evidence eligible for ACIE skill synthesis."""

    evidence_id: str
    owner_id: str
    project_scope: str
    summary: str
    step_patterns: list[str]
    quality_score: float
    verification_passed: bool
    integrity: IntegrityTier
    quarantined: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "owner_id": self.owner_id,
            "project_scope": self.project_scope,
            "summary": self.summary,
            "step_patterns": list(self.step_patterns),
            "quality_score": float(self.quality_score),
            "verification_passed": bool(self.verification_passed),
            "integrity": self.integrity,
            "quarantined": bool(self.quarantined),
        }


class EvidenceSource(Protocol):
    """Decoupled interface for upstream trajectory or worker evidence providers."""

    def fetch_evidence(
        self,
        *,
        owner_id: str,
        project_scope: str,
    ) -> Sequence[EvidenceItem]:
        ...


def compute_manifest_sha256(
    *,
    skill_name: str,
    version: str,
    owner_id: str,
    project_scope: str,
    declarative_steps: Sequence[str],
    provenance_ids: Sequence[str],
    quality_score: float,
    baseline_score: float,
) -> str:
    """Compute the deterministic canonical SHA-256 digest of a declarative skill proposal."""
    canonical_payload = {
        "skill_name": skill_name,
        "version": version,
        "owner_id": owner_id,
        "project_scope": project_scope,
        "declarative_steps": list(declarative_steps),
        "provenance_ids": sorted(provenance_ids),
        "quality_score": round(float(quality_score), 6),
        "baseline_score": round(float(baseline_score), 6),
    }
    encoded = json.dumps(
        canonical_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass
class SkillProposal:
    """Declarative, versioned, non-executable skill proposal awaiting governance."""

    proposal_id: str
    skill_name: str
    version: str
    owner_id: str
    project_scope: str
    declarative_steps: list[str]
    provenance_ids: list[str]
    quality_score: float
    baseline_score: float
    manifest_sha256: str
    status: ProposalStatus = "DRAFT"
    verification_report: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_utc_now_iso)
    promoted_at: Optional[str] = None
    revoked_at: Optional[str] = None

    def recompute_manifest_sha256(self) -> str:
        return compute_manifest_sha256(
            skill_name=self.skill_name,
            version=self.version,
            owner_id=self.owner_id,
            project_scope=self.project_scope,
            declarative_steps=self.declarative_steps,
            provenance_ids=self.provenance_ids,
            quality_score=self.quality_score,
            baseline_score=self.baseline_score,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "skill_name": self.skill_name,
            "version": self.version,
            "owner_id": self.owner_id,
            "project_scope": self.project_scope,
            "declarative_steps": list(self.declarative_steps),
            "provenance_ids": list(self.provenance_ids),
            "quality_score": round(float(self.quality_score), 6),
            "baseline_score": round(float(self.baseline_score), 6),
            "manifest_sha256": self.manifest_sha256,
            "status": self.status,
            "verification_report": dict(self.verification_report),
            "created_at": self.created_at,
            "promoted_at": self.promoted_at,
            "revoked_at": self.revoked_at,
        }


class SkillCrystallizer:
    """Synthesizes declarative SkillProposals from trusted, same-scope evidence."""

    def __init__(
        self,
        *,
        min_evidence_count: int = 3,
        min_quality_score: float = 0.75,
    ) -> None:
        if min_evidence_count < 1:
            raise ValueError("min_evidence_count must be >= 1.")
        if not _is_valid_score(min_quality_score):
            raise ValueError("min_quality_score must be within [0.0, 1.0].")
        self.min_evidence_count = int(min_evidence_count)
        self.min_quality_score = float(min_quality_score)

    def crystallize(
        self,
        *,
        skill_name: str,
        version: str,
        evidence: Sequence[EvidenceItem],
        baseline_score: float = 0.5,
        proposal_id: Optional[str] = None,
    ) -> SkillProposal:
        normalized_name = (skill_name or "").strip().lower()
        normalized_version = (version or "").strip()
        if not SKILL_NAME_RE.fullmatch(normalized_name):
            raise CrystallizationError(
                f"Invalid skill_name {skill_name!r}; expected lowercase slug matching {SKILL_NAME_RE.pattern}."
            )
        if not SEMVER_RE.fullmatch(normalized_version):
            raise CrystallizationError(
                f"Invalid version {version!r}; expected semantic version (e.g. '1.0.0')."
            )
        if not _is_valid_score(baseline_score):
            raise CrystallizationError("baseline_score must be a finite number within [0.0, 1.0].")
        if not evidence:
            raise CrystallizationError("At least one evidence item is required.")
        if len(evidence) < self.min_evidence_count:
            raise CrystallizationError(
                f"Insufficient evidence count ({len(evidence)} < {self.min_evidence_count})."
            )

        seen_ids: set[str] = set()
        owners: set[str] = set()
        scopes: set[str] = set()
        all_texts: list[str] = [normalized_name]
        declarative_steps: list[str] = []
        seen_steps: set[str] = set()
        total_quality = 0.0

        for item in evidence:
            if not item.evidence_id or not item.evidence_id.strip():
                raise CrystallizationError("Evidence item is missing evidence_id.")
            if item.evidence_id in seen_ids:
                raise CrystallizationError(f"Duplicate evidence_id detected: {item.evidence_id!r}.")
            seen_ids.add(item.evidence_id)

            if item.quarantined:
                raise CrystallizationError(
                    f"Quarantined evidence {item.evidence_id!r} cannot be crystallized."
                )
            if item.integrity not in ALLOWED_TRUSTED_INTEGRITY:
                raise CrystallizationError(
                    f"Untrusted evidence integrity {item.integrity!r} for {item.evidence_id!r}."
                )
            if not item.verification_passed:
                raise CrystallizationError(
                    f"Unverified evidence {item.evidence_id!r} cannot be crystallized."
                )
            if not _is_valid_score(item.quality_score):
                raise CrystallizationError(
                    f"Invalid quality_score {item.quality_score!r} for {item.evidence_id!r}."
                )

            owner = (item.owner_id or "").strip()
            scope = (item.project_scope or "").strip()
            if not owner or not scope:
                raise CrystallizationError(
                    f"Evidence {item.evidence_id!r} must specify non-empty owner_id and project_scope."
                )
            owners.add(owner)
            scopes.add(scope)
            total_quality += float(item.quality_score)

            all_texts.append(item.summary or "")
            for raw_step in item.step_patterns:
                step = str(raw_step).strip()
                if not step:
                    continue
                if len(step) > MAX_STEP_LENGTH:
                    raise CrystallizationError(
                        f"Declarative step in {item.evidence_id!r} exceeds {MAX_STEP_LENGTH} characters."
                    )
                all_texts.append(step)
                step_key = step.casefold()
                if step_key not in seen_steps:
                    seen_steps.add(step_key)
                    declarative_steps.append(step)

        if len(owners) != 1 or len(scopes) != 1:
            raise CrystallizationError(
                "Cross-owner or cross-project evidence mixing is forbidden; all items must share one (owner_id, project_scope)."
            )

        forbidden = _find_forbidden_patterns(all_texts)
        if forbidden:
            raise CrystallizationError(
                f"Proposal rejected due to forbidden execution/script/secret patterns: {forbidden}."
            )

        if not declarative_steps:
            raise CrystallizationError("Evidence must yield at least one declarative step.")
        if len(declarative_steps) > MAX_DECLARATIVE_STEPS:
            raise CrystallizationError(
                f"Proposal exceeds maximum declarative step count ({MAX_DECLARATIVE_STEPS})."
            )

        avg_quality = round(total_quality / len(evidence), 6)
        if avg_quality < self.min_quality_score:
            raise CrystallizationError(
                f"Average evidence quality ({avg_quality:.4f}) is below minimum threshold ({self.min_quality_score:.4f})."
            )

        owner_id = next(iter(owners))
        project_scope = next(iter(scopes))
        provenance_ids = sorted(seen_ids)
        manifest_sha = compute_manifest_sha256(
            skill_name=normalized_name,
            version=normalized_version,
            owner_id=owner_id,
            project_scope=project_scope,
            declarative_steps=declarative_steps,
            provenance_ids=provenance_ids,
            quality_score=avg_quality,
            baseline_score=round(float(baseline_score), 6),
        )
        return SkillProposal(
            proposal_id=proposal_id or f"acie-prop-{uuid4().hex}",
            skill_name=normalized_name,
            version=normalized_version,
            owner_id=owner_id,
            project_scope=project_scope,
            declarative_steps=declarative_steps,
            provenance_ids=provenance_ids,
            quality_score=avg_quality,
            baseline_score=round(float(baseline_score), 6),
            manifest_sha256=manifest_sha,
            status="DRAFT",
        )


class IndependentSkillVerifier:
    """Independent verifier enforcing provenance, schema, safety, and regression gates."""

    def __init__(
        self,
        *,
        min_evidence_count: int = 3,
        min_quality_score: float = 0.75,
        min_improvement: float = 0.05,
    ) -> None:
        if min_evidence_count < 1:
            raise ValueError("min_evidence_count must be >= 1.")
        if not _is_valid_score(min_quality_score):
            raise ValueError("min_quality_score must be within [0.0, 1.0].")
        if not _is_valid_score(min_improvement):
            raise ValueError("min_improvement must be within [0.0, 1.0].")
        self.min_evidence_count = int(min_evidence_count)
        self.min_quality_score = float(min_quality_score)
        self.min_improvement = float(min_improvement)

    def verify(
        self,
        proposal: SkillProposal,
        evidence: Optional[Sequence[EvidenceItem]] = None,
    ) -> SkillProposal:
        failures: list[str] = []
        checks: dict[str, bool] = {}

        # 1. Deterministic schema validity
        schema_ok = (
            bool(proposal.proposal_id.strip())
            and bool(SKILL_NAME_RE.fullmatch(proposal.skill_name))
            and bool(SEMVER_RE.fullmatch(proposal.version))
            and bool(proposal.owner_id.strip())
            and bool(proposal.project_scope.strip())
            and 1 <= len(proposal.declarative_steps) <= MAX_DECLARATIVE_STEPS
            and all(isinstance(s, str) and 0 < len(s.strip()) <= MAX_STEP_LENGTH for s in proposal.declarative_steps)
            and _is_valid_score(proposal.quality_score)
            and _is_valid_score(proposal.baseline_score)
            and bool(SHA256_RE.fullmatch(proposal.manifest_sha256))
        )
        checks["schema_validity"] = schema_ok
        if not schema_ok:
            failures.append("Proposal failed deterministic schema validation.")

        # 2. Canonical manifest integrity
        expected_hash = proposal.recompute_manifest_sha256()
        manifest_ok = bool(
            SHA256_RE.fullmatch(proposal.manifest_sha256)
            and hmac.compare_digest(proposal.manifest_sha256, expected_hash)
        )
        checks["manifest_integrity"] = manifest_ok
        if not manifest_ok:
            failures.append("Proposal manifest_sha256 does not match canonical payload.")

        # 3. Provenance completeness and isolation
        unique_prov = set(proposal.provenance_ids)
        prov_ok = (
            len(proposal.provenance_ids) == len(unique_prov)
            and len(unique_prov) >= self.min_evidence_count
        )
        if not prov_ok:
            failures.append(
                f"Provenance count ({len(unique_prov)}) is below required minimum ({self.min_evidence_count}) or contains duplicates."
            )
        elif evidence is not None:
            evidence_ids = {item.evidence_id for item in evidence}
            if evidence_ids != unique_prov or len(evidence) != len(unique_prov):
                prov_ok = False
                failures.append("Supplied evidence does not match proposal provenance_ids exactly.")
            else:
                for item in evidence:
                    if (
                        item.quarantined
                        or item.integrity not in ALLOWED_TRUSTED_INTEGRITY
                        or not item.verification_passed
                        or item.owner_id != proposal.owner_id
                        or item.project_scope != proposal.project_scope
                    ):
                        prov_ok = False
                        failures.append(
                            f"Evidence {item.evidence_id!r} violates trust, verification, or scope isolation."
                        )
                        break
        checks["provenance_completeness"] = prov_ok

        # 4. Regression & improvement gate
        required_score = round(float(proposal.baseline_score) + self.min_improvement, 6)
        quality_ok = (
            _is_valid_score(proposal.quality_score)
            and _is_valid_score(proposal.baseline_score)
            and float(proposal.quality_score) >= self.min_quality_score
            and float(proposal.quality_score) >= required_score
        )
        checks["regression_improvement_gate"] = quality_ok
        if not quality_ok:
            failures.append(
                f"Quality score ({proposal.quality_score:.4f}) failed threshold "
                f"(min_quality={self.min_quality_score:.4f}, required_vs_baseline={required_score:.4f})."
            )

        # 5. Declarative safety check (no executable scripts or secrets)
        scan_texts: list[str] = [proposal.skill_name, *proposal.declarative_steps]
        if evidence is not None:
            for item in evidence:
                scan_texts.append(item.summary or "")
                scan_texts.extend(item.step_patterns)
        forbidden = _find_forbidden_patterns(scan_texts)
        safety_ok = not forbidden
        checks["declarative_safety"] = safety_ok
        if forbidden:
            failures.append(f"Forbidden execution/script/secret patterns detected: {forbidden}.")

        passed = all(checks.values())
        proposal.verification_report = {
            "passed": passed,
            "checks": checks,
            "failures": failures,
            "verified_at": _utc_now_iso(),
            "min_evidence_count": self.min_evidence_count,
            "min_quality_score": self.min_quality_score,
            "min_improvement": self.min_improvement,
            "required_score_vs_baseline": required_score,
        }
        proposal.status = "VERIFIED" if passed else "REJECTED"
        return proposal


class GovernedSkillCatalog:
    """In-memory versioned ACIE skill catalog gated by single-use Ed25519 FounderGate."""

    def __init__(
        self,
        *,
        crystallizer: Optional[SkillCrystallizer] = None,
        verifier: Optional[IndependentSkillVerifier] = None,
        min_evidence_count: int = 3,
        min_quality_score: float = 0.75,
        min_improvement: float = 0.05,
    ) -> None:
        self.crystallizer = crystallizer or SkillCrystallizer(
            min_evidence_count=min_evidence_count,
            min_quality_score=min_quality_score,
        )
        self.verifier = verifier or IndependentSkillVerifier(
            min_evidence_count=self.crystallizer.min_evidence_count,
            min_quality_score=self.crystallizer.min_quality_score,
            min_improvement=min_improvement,
        )
        self._lock = threading.RLock()
        self._proposals: dict[str, SkillProposal] = {}
        self._used_grant_ids: set[str] = set()

    @staticmethod
    def build_action_bindings(
        proposal: SkillProposal,
        action: Literal["acie_skill_promote", "acie_skill_revoke"],
    ) -> dict[str, Any]:
        """Compute canonical FounderGate target_scope, arguments, fingerprint, and hash."""
        target_scope = (
            f"acie:{proposal.owner_id}:{proposal.project_scope}:"
            f"{proposal.skill_name}@{proposal.version}"
        )
        arguments = {
            "proposal_id": proposal.proposal_id,
            "skill_name": proposal.skill_name,
            "version": proposal.version,
            "owner_id": proposal.owner_id,
            "project_scope": proposal.project_scope,
            "manifest_sha256": proposal.manifest_sha256,
        }
        return {
            "action": action,
            "target_scope": target_scope,
            "arguments": arguments,
            "action_fingerprint": founder_action_fingerprint(action, target_scope, arguments),
            "manifest_hash": proposal.manifest_sha256,
        }

    def crystallize_and_verify(
        self,
        *,
        skill_name: str,
        version: str,
        evidence: Sequence[EvidenceItem],
        baseline_score: float = 0.5,
        proposal_id: Optional[str] = None,
    ) -> SkillProposal:
        proposal = self.crystallizer.crystallize(
            skill_name=skill_name,
            version=version,
            evidence=evidence,
            baseline_score=baseline_score,
            proposal_id=proposal_id,
        )
        verified = self.verifier.verify(proposal, evidence=evidence)
        with self._lock:
            self._proposals[verified.proposal_id] = verified
        return verified

    def register_proposal(self, proposal: SkillProposal) -> SkillProposal:
        with self._lock:
            self._proposals[proposal.proposal_id] = proposal
        return proposal

    def get_proposal(self, proposal_id: str) -> Optional[SkillProposal]:
        with self._lock:
            return self._proposals.get(proposal_id)

    def list_proposals(
        self,
        *,
        owner_id: Optional[str] = None,
        project_scope: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[SkillProposal]:
        with self._lock:
            items = list(self._proposals.values())
        if owner_id is not None:
            items = [p for p in items if p.owner_id == owner_id]
        if project_scope is not None:
            items = [p for p in items if p.project_scope == project_scope]
        if status is not None:
            items = [p for p in items if p.status == status]
        return sorted(items, key=lambda p: (p.created_at, p.proposal_id))

    def _verify_founder_grant(
        self,
        proposal: SkillProposal,
        *,
        action: Literal["acie_skill_promote", "acie_skill_revoke"],
        founder_gate: Optional[FounderGate],
        founder_artifact: Any,
        expected_manifest_sha256: Optional[str],
    ) -> None:
        if not isinstance(founder_gate, FounderGate) or founder_artifact is None:
            raise PermissionError(
                "FounderGate signed single-use approval artifact is required "
                "(Boolean owner_approved alone is forbidden)."
            )
        actual_hash = proposal.recompute_manifest_sha256()
        if not hmac.compare_digest(actual_hash, proposal.manifest_sha256):
            raise PermissionError("Proposal manifest_sha256 integrity check failed.")
        if expected_manifest_sha256 is not None and (
            not isinstance(expected_manifest_sha256, str)
            or not hmac.compare_digest(expected_manifest_sha256, proposal.manifest_sha256)
        ):
            raise PermissionError("Supplied manifest_sha256 does not match the proposal manifest.")

        bindings = self.build_action_bindings(proposal, action)
        ok, error = founder_gate.verify_and_consume(
            founder_artifact,
            action=bindings["action"],
            target_scope=bindings["target_scope"],
            action_fingerprint=bindings["action_fingerprint"],
            expected_manifest_hash=bindings["manifest_hash"],
            consume=True,
        )
        if not ok:
            raise PermissionError(error or "FounderGate verification failed.")

    def promote(
        self,
        proposal_id: str,
        *,
        founder_gate: Optional[FounderGate] = None,
        founder_artifact: Any = None,
        expected_manifest_sha256: Optional[str] = None,
        owner_approved: bool = False,
    ) -> SkillProposal:
        del owner_approved  # Boolean approval is intentionally never accepted.
        with self._lock:
            proposal = self._proposals.get(proposal_id)
            if proposal is None:
                raise KeyError(f"Unknown ACIE proposal: {proposal_id!r}")
            if not isinstance(founder_gate, FounderGate) or founder_artifact is None:
                raise PermissionError(
                    "FounderGate signed single-use approval artifact is required "
                    "(Boolean owner_approved alone is forbidden)."
                )
            grant_id = (
                str(founder_artifact.get("grant_id"))
                if isinstance(founder_artifact, dict) and founder_artifact.get("grant_id")
                else str(getattr(founder_artifact, "grant_id", "") or "")
            )
            if grant_id and grant_id in self._used_grant_ids:
                raise PermissionError("Founder approval has already been consumed.")
            if proposal.status != "VERIFIED":
                raise ValueError(
                    f"Only VERIFIED proposals may be promoted (current status={proposal.status!r})."
                )
            self._verify_founder_grant(
                proposal,
                action=PROMOTE_ACTION,
                founder_gate=founder_gate,
                founder_artifact=founder_artifact,
                expected_manifest_sha256=expected_manifest_sha256,
            )
            if grant_id:
                self._used_grant_ids.add(grant_id)
            proposal.status = "PROMOTED"
            proposal.promoted_at = _utc_now_iso()
            return proposal

    def revoke(
        self,
        proposal_id: str,
        *,
        founder_gate: Optional[FounderGate] = None,
        founder_artifact: Any = None,
        expected_manifest_sha256: Optional[str] = None,
        reason: str = "",
    ) -> SkillProposal:
        with self._lock:
            proposal = self._proposals.get(proposal_id)
            if proposal is None:
                raise KeyError(f"Unknown ACIE proposal: {proposal_id!r}")
            if not isinstance(founder_gate, FounderGate) or founder_artifact is None:
                raise PermissionError(
                    "FounderGate signed single-use approval artifact is required for revocation."
                )
            grant_id = (
                str(founder_artifact.get("grant_id"))
                if isinstance(founder_artifact, dict) and founder_artifact.get("grant_id")
                else str(getattr(founder_artifact, "grant_id", "") or "")
            )
            if grant_id and grant_id in self._used_grant_ids:
                raise PermissionError("Founder approval has already been consumed.")
            if proposal.status != "PROMOTED":
                raise ValueError(
                    f"Only PROMOTED proposals may be revoked (current status={proposal.status!r})."
                )
            self._verify_founder_grant(
                proposal,
                action=REVOKE_ACTION,
                founder_gate=founder_gate,
                founder_artifact=founder_artifact,
                expected_manifest_sha256=expected_manifest_sha256,
            )
            if grant_id:
                self._used_grant_ids.add(grant_id)
            proposal.status = "REVOKED"
            proposal.revoked_at = _utc_now_iso()
            if reason.strip():
                proposal.verification_report["revocation_reason"] = reason.strip()[:500]
            return proposal

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            proposals = list(self._proposals.values())
        counts = {"DRAFT": 0, "VERIFIED": 0, "REJECTED": 0, "PROMOTED": 0, "REVOKED": 0}
        for p in proposals:
            counts[p.status] = counts.get(p.status, 0) + 1
        return {
            "proposal_count": len(proposals),
            "draft_count": counts["DRAFT"],
            "verified_count": counts["VERIFIED"],
            "rejected_count": counts["REJECTED"],
            "promoted_count": counts["PROMOTED"],
            "revoked_count": counts["REVOKED"],
            "min_evidence_count": self.crystallizer.min_evidence_count,
            "min_quality_score": self.crystallizer.min_quality_score,
            "min_improvement": self.verifier.min_improvement,
            "founder_gate_required": True,
        }


_catalog_lock = threading.Lock()
_default_catalog: Optional[GovernedSkillCatalog] = None


def get_acie_catalog() -> GovernedSkillCatalog:
    """Return the process-wide governed ACIE skill catalog."""
    global _default_catalog
    with _catalog_lock:
        if _default_catalog is None:
            _default_catalog = GovernedSkillCatalog()
        return _default_catalog


def set_acie_catalog(catalog: Optional[GovernedSkillCatalog]) -> None:
    """Replace the active ACIE skill catalog (application wiring / tests)."""
    global _default_catalog
    with _catalog_lock:
        _default_catalog = catalog


def reset_acie_catalog() -> None:
    """Clear the singleton ACIE skill catalog for deterministic test isolation."""
    set_acie_catalog(None)


__all__ = [
    "CrystallizationError",
    "EvidenceItem",
    "EvidenceSource",
    "GovernedSkillCatalog",
    "IndependentSkillVerifier",
    "PROMOTE_ACTION",
    "REVOKE_ACTION",
    "SkillCrystallizer",
    "SkillProposal",
    "compute_manifest_sha256",
    "get_acie_catalog",
    "reset_acie_catalog",
    "set_acie_catalog",
]
