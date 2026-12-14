from __future__ import annotations

import ast
import json
import re
import threading
import unicodedata
from datetime import datetime, timezone
from typing import Any

from core.playbooks.registry import PlaybookRegistry
from core.playbooks.schemas import (
    PlaybookDocument,
    PlaybookPatchProposal,
    PlaybookRule,
    PlaybookSelfReviewResult,
)

_THINK_PATTERN = re.compile(r"</?think", re.IGNORECASE)
_SECRET_PATTERN = re.compile(
    r"""(?i)["']?\b(api[_-]?key|access[_-]?token|password|passwd|secret|client[_-]?secret|authorization|credential)\b"""
    r"""["']?\s*[:=]\s*(?:"[^"]+"|'[^']+'|[^\s,;}]+)"""
)
_BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/-]{12,}")
_VERIFICATION_PATTERN = re.compile(r"(?i)\b(pytest|unit tests?|integration tests?|verify|verification|compile|lint)\b")
_PYTHON_BLOCK_PATTERN = re.compile(r"```(?:python|py)\s*([\s\S]*?)```", re.IGNORECASE)


def _strict_json_loads(value: str) -> Any:
    return json.loads(
        value,
        parse_constant=lambda constant: (_ for _ in ()).throw(ValueError(constant)),
    )


def _persian_ratio(text: str) -> float:
    letters = [character for character in text if character.isalpha()]
    if not letters:
        return 0.0
    script_count = sum("ARABIC" in unicodedata.name(character, "") for character in letters)
    return script_count / len(letters)


def _python_syntax_is_valid(text: str) -> bool:
    blocks = _PYTHON_BLOCK_PATTERN.findall(text)
    source = "\n\n".join(blocks) if blocks else text
    if not source.strip():
        return False
    try:
        ast.parse(source)
    except (SyntaxError, ValueError, TypeError):
        return False
    return True


def _check_rule(check: str, artifact_text: str, metadata: dict[str, Any]) -> bool:
    if check == "non_empty":
        return bool(artifact_text.strip())
    if check == "no_think_leakage":
        return not bool(_THINK_PATTERN.search(artifact_text))
    if check == "valid_json":
        try:
            _strict_json_loads(artifact_text)
        except (json.JSONDecodeError, ValueError):
            return False
        return True
    if check == "persian_purity":
        return _persian_ratio(artifact_text) >= 0.70
    if check == "python_syntax":
        return _python_syntax_is_valid(artifact_text)
    if check == "has_verification":
        return bool(_VERIFICATION_PATTERN.search(artifact_text))
    if check == "no_secrets":
        return not bool(_SECRET_PATTERN.search(artifact_text) or _BEARER_PATTERN.search(artifact_text))
    if check == "chatml_jsonl":
        parsed_lines = []
        try:
            parsed_lines = [
                _strict_json_loads(line)
                for line in artifact_text.splitlines()
                if line.strip()
            ]
        except (json.JSONDecodeError, ValueError):
            return False
        return bool(parsed_lines) and all(
            isinstance(record, dict)
            and isinstance(record.get("messages"), list)
            and any(
                isinstance(message, dict)
                and message.get("role") == "user"
                and isinstance(message.get("content"), str)
                and bool(message["content"])
                for message in record["messages"]
            )
            and any(
                isinstance(message, dict)
                and message.get("role") == "assistant"
                and isinstance(message.get("content"), str)
                and bool(message["content"])
                for message in record["messages"]
            )
            for record in parsed_lines
        )
    return False


class PlaybookEngine:
    """Runs deterministic delivery reviews and AZK-R15 owner-gated rule evolution."""

    def __init__(self, registry: PlaybookRegistry | None = None) -> None:
        self.registry = registry or PlaybookRegistry()
        self._lock = threading.RLock()

    def run_self_review(
        self,
        playbook_id: str,
        artifact_text: str,
        metadata: dict[str, Any] | None = None,
    ) -> PlaybookSelfReviewResult:
        playbook = self.registry.get_playbook(playbook_id)
        context = metadata or {}
        checks: dict[str, bool] = {
            "security_non_empty": _check_rule("non_empty", artifact_text, context),
            "security_no_hidden_reasoning": _check_rule("no_think_leakage", artifact_text, context),
            "security_no_secrets": _check_rule("no_secrets", artifact_text, context),
        }
        blockers: list[str] = []
        failed_security_checks: set[str] = set()
        if not checks["security_non_empty"]:
            blockers.append("Artifact content must not be empty.")
            failed_security_checks.add("non_empty")
        if not checks["security_no_hidden_reasoning"]:
            blockers.append("Artifact content must not expose hidden reasoning.")
            failed_security_checks.add("no_think_leakage")
        if not checks["security_no_secrets"]:
            blockers.append("Artifact content must not expose credentials or secrets.")
            failed_security_checks.add("no_secrets")
        for rule in playbook.rules:
            if not rule.enabled:
                continue
            passed = _check_rule(rule.check, artifact_text, context)
            checks[rule.rule_id] = passed
            if rule.required and not passed and rule.check not in failed_security_checks:
                blockers.append(rule.description)
        return PlaybookSelfReviewResult(
            playbook_id=playbook.playbook_id,
            playbook_version=playbook.version,
            passed=not blockers,
            checks=checks,
            blockers=blockers,
        )

    def propose_patch_from_failure(
        self,
        playbook_id: str,
        failure_reason: str,
        suggested_rule: PlaybookRule | dict[str, Any],
    ) -> PlaybookPatchProposal:
        if not failure_reason.strip():
            raise ValueError("A concrete failure reason is required for a playbook patch proposal.")
        playbook = self.registry.get_playbook(playbook_id)
        rule = (
            suggested_rule
            if isinstance(suggested_rule, PlaybookRule)
            else PlaybookRule.model_validate(suggested_rule)
        )
        proposal = PlaybookPatchProposal(
            playbook_id=playbook_id,
            base_version=playbook.version,
            failure_reason=failure_reason.strip(),
            suggested_rule=rule,
        )
        self.registry.save_proposal(proposal)
        return proposal

    def approve_patch(
        self,
        proposal_id: str,
        owner_approved: bool,
    ) -> PlaybookDocument:
        if owner_approved is not True:
            raise PermissionError("AZK-R15 requires explicit owner approval before changing a playbook.")
        with self._lock:
            proposal = self.registry.get_proposal(proposal_id)
            if proposal.status != "pending_owner_approval":
                raise ValueError(f"Playbook patch proposal is not pending: {proposal_id}")
            active = self.registry.get_playbook(proposal.playbook_id)
            if active.version != proposal.base_version:
                raise RuntimeError(
                    "Playbook changed after this proposal was created; create a proposal against the new version."
                )
            rules = [rule.model_copy(deep=True) for rule in active.rules]
            replaced = False
            for index, existing in enumerate(rules):
                if existing.rule_id == proposal.suggested_rule.rule_id:
                    rules[index] = proposal.suggested_rule.model_copy(deep=True)
                    replaced = True
                    break
            if not replaced:
                rules.append(proposal.suggested_rule.model_copy(deep=True))
            now = datetime.now(timezone.utc).isoformat()
            updated = active.model_copy(
                update={
                    "version": active.version + 1,
                    "rules": rules,
                    "read_only": False,
                    "seed": False,
                    "updated_at": now,
                },
                deep=True,
            )
            self.registry.save_approved_playbook(updated, owner_approved=True)
            approved = proposal.model_copy(
                update={"status": "approved", "approved_at": now},
                deep=True,
            )
            self.registry.save_proposal(approved)
            return updated
