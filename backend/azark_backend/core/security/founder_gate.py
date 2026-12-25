"""Fail-closed, owner-signed authorization for protected Core operations."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Optional, Tuple
from uuid import UUID

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from core.security.execution_context import TrustedExecutionRegistry

logger = logging.getLogger("AZARK.Security.FounderGate")

FOUNDER_PUBLIC_KEY_ENV = "AZARK_FOUNDER_PUBLIC_KEY_FILE"
FOUNDER_ID_ENV = "AZARK_FOUNDER_ID"
MAX_APPROVAL_LIFETIME = timedelta(hours=24)
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

FOUNDER_ONLY_ACTIONS = frozenset(
    {
        "core_release",
        "core_replace",
        "core_upgrade",
        "core_rollback",
    }
)
FOUNDER_MUTATION_TOOLS = frozenset(
    {
        "write_file",
        "sandbox_apply_patch",
        "openhands:write_file",
        "openhands:apply_patch",
        "opencode_engine",
    }
)

# Argument keys whose values are repository paths and must be canonicalized
# to slash-separated POSIX form before fingerprinting (Windows parity).
PATH_ARGUMENT_KEYS = frozenset(
    {"file_path", "relative_path", "target_path", "target_scope", "protected_path", "path"}
)


def canonicalize_target_scope(scope: str) -> str:
    """Canonicalize a repo-relative scope to slash-separated POSIX form.

    Converts backslashes to forward slashes and removes redundant ``./``
    segments (via :class:`~pathlib.PurePosixPath`) so a scope constructed on
    Windows matches the exact slash-separated scope covered by a signed
    Founder artifact. ``..`` segments are preserved (never silently
    resolved), and an empty scope is returned unchanged.
    """
    text = str(scope)
    if not text.strip():
        return text
    return PurePosixPath(text.replace("\\", "/")).as_posix()


def _canonicalize_path_arguments(arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Canonicalize known path-valued arguments for fingerprint stability."""
    canonical: Dict[str, Any] = {}
    for key, value in dict(arguments).items():
        if key in PATH_ARGUMENT_KEYS and isinstance(value, str):
            canonical[key] = canonicalize_target_scope(value)
        elif isinstance(value, dict):
            canonical[key] = _canonicalize_path_arguments(value)
        elif isinstance(value, list):
            canonical[key] = [
                _canonicalize_path_arguments(v) if isinstance(v, dict) else v for v in value
            ]
        else:
            canonical[key] = value
    return canonical


class FounderApprovalArtifact(BaseModel):
    """Signed, expiring approval for one exact protected operation and manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    grant_id: UUID
    founder_id: str = Field(min_length=1, max_length=160)
    action: str = Field(min_length=1, max_length=160)
    target_scope: str = Field(min_length=1, max_length=1024)
    action_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    issued_at: datetime
    expires_at: datetime
    signature: str = Field(min_length=1, max_length=256)

    @field_validator("target_scope", mode="before")
    @classmethod
    def _canonical_scope(cls, value: Any) -> Any:
        return canonicalize_target_scope(value) if isinstance(value, str) else value

    def signing_payload(self) -> bytes:
        """Returns the canonical UTF-8 payload covered by the founder signature."""
        payload = self.model_dump(mode="json", exclude={"signature"})
        return json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")


class ChainedFounderCommitGrant(BaseModel):
    """Process-local commit grant chained to a consumed Founder-approved write."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mission_id: str = Field(min_length=1, max_length=256)
    protected_paths: Tuple[str, ...]
    manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    phases: Tuple[str, ...]
    approval_nonce: UUID
    signature: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("protected_paths", mode="before")
    @classmethod
    def _canonical_protected_paths(cls, value: Any) -> Any:
        if isinstance(value, (list, tuple)):
            return tuple(
                canonicalize_target_scope(item) if isinstance(item, str) else item
                for item in value
            )
        return value

    def signing_payload(self) -> bytes:
        payload = self.model_dump(mode="json", exclude={"signature"})
        return json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")


def founder_action_fingerprint(
    action: str,
    target_scope: str,
    arguments: Dict[str, Any],
) -> str:
    payload = {
        "action": action,
        "target_scope": canonicalize_target_scope(target_scope),
        "arguments": _canonicalize_path_arguments(arguments),
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def manifest_hash(content: bytes | str) -> str:
    raw = content.encode("utf-8") if isinstance(content, str) else content
    return hashlib.sha256(raw).hexdigest()


def is_founder_protected_path(target: str) -> bool:
    """Returns whether a workspace-relative or absolute path belongs to protected Core."""
    parts = tuple(part.lower() for part in PurePosixPath(target.replace("\\", "/")).parts)
    for index in range(len(parts) - 1):
        if parts[index : index + 2] == ("core", "security"):
            return True
    protected_files = {
        ("core", "operator", "mission_runner.py"),
        ("core", "tools", "base.py"),
        ("core", "tools", "registry.py"),
        ("core", "tools", "sandbox_patch_tools.py"),
        ("core", "tools", "opencode_tool.py"),
        ("api", "v1", "autonomous_router.py"),
        ("api", "v1", "codebase_graph_router.py"),
        ("api", "v1", "hardware_router.py"),
        ("api", "v1", "permissions_router.py"),
        ("api", "v1", "security_router.py"),
    }
    if any(
        parts[index : index + len(path)] == path
        for path in protected_files
        for index in range(len(parts) - len(path) + 1)
    ):
        return True
    for index in range(len(parts) - 1):
        if parts[index : index + 2] == (".github", "workflows"):
            return True
    if any(part in {"release", "releases"} for part in parts):
        return True
    filename = parts[-1] if parts else ""
    if filename in {"pyproject.toml", "docker-compose.yml", "docker-compose.yaml"}:
        return True
    if filename.startswith(("requirements", "dockerfile")):
        return True
    return any(filename.startswith(prefix) for prefix in ("release_", "publish_", "deploy_"))


def founder_gate_required(tool_name: str, arguments: Dict[str, Any], target_scope: str) -> bool:
    action = str(arguments.get("operation") or arguments.get("action") or tool_name).strip().lower()
    if action in FOUNDER_ONLY_ACTIONS:
        return True
    if tool_name not in FOUNDER_MUTATION_TOOLS:
        return False
    if tool_name == "opencode_engine":
        if str(arguments.get("action") or "").strip().lower() != "write":
            return False
    return is_founder_protected_path(target_scope)


class FounderGate:
    """Verifies signed founder approvals and consumes each grant ID atomically once."""

    def __init__(
        self,
        registry: TrustedExecutionRegistry,
        public_key: Optional[Ed25519PublicKey],
        founder_id: Optional[str],
    ):
        self.registry = registry
        self.public_key = public_key
        self.founder_id = founder_id
        self._lifecycle_key = secrets.token_bytes(32)

    @classmethod
    def from_env(cls, registry: TrustedExecutionRegistry) -> "FounderGate":
        key_path = os.getenv(FOUNDER_PUBLIC_KEY_ENV, "").strip()
        founder_id = os.getenv(FOUNDER_ID_ENV, "").strip()
        public_key: Optional[Ed25519PublicKey] = None
        if key_path and founder_id:
            try:
                loaded = serialization.load_pem_public_key(Path(key_path).read_bytes())
                if isinstance(loaded, Ed25519PublicKey):
                    public_key = loaded
            except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
                logger.warning("Founder Gate public-key configuration is invalid.")
        return cls(registry=registry, public_key=public_key, founder_id=founder_id or None)

    def verify_and_consume(
        self,
        artifact_value: Any,
        *,
        action: str,
        target_scope: str,
        action_fingerprint: str,
        expected_manifest_hash: str,
        consume: bool = True,
    ) -> Tuple[bool, Optional[str]]:
        canonical_target = canonicalize_target_scope(target_scope)
        artifact: Optional[FounderApprovalArtifact] = None
        reason = "Founder approval is missing or malformed."
        try:
            if isinstance(artifact_value, FounderApprovalArtifact):
                artifact = artifact_value
            elif isinstance(artifact_value, dict):
                artifact = FounderApprovalArtifact.model_validate(artifact_value)
        except ValidationError:
            artifact = None

        if artifact is None:
            self._audit(action, canonical_target, None, "denied")
            return False, reason
        if self.public_key is None or not self.founder_id:
            self._audit(action, canonical_target, artifact.grant_id, "denied")
            return False, "Founder Gate is not configured."

        now = datetime.now(timezone.utc)
        if artifact.founder_id != self.founder_id:
            reason = "Founder identity does not match the configured owner."
        elif (
            artifact.action != action
            or canonicalize_target_scope(artifact.target_scope) != canonical_target
        ):
            reason = "Founder approval action or target scope does not match."
        elif not hmac.compare_digest(artifact.action_fingerprint, action_fingerprint):
            reason = "Founder approval action fingerprint does not match."
        elif (
            not SHA256_PATTERN.fullmatch(expected_manifest_hash)
            or not hmac.compare_digest(artifact.manifest_hash, expected_manifest_hash)
        ):
            reason = "Founder approval manifest hash does not match."
        elif artifact.issued_at.tzinfo is None or artifact.expires_at.tzinfo is None:
            reason = "Founder approval timestamps must include a timezone."
        elif artifact.issued_at > now + timedelta(seconds=30):
            reason = "Founder approval issue time is in the future."
        elif artifact.expires_at <= now or artifact.expires_at <= artifact.issued_at:
            reason = "Founder approval is expired or has an invalid validity interval."
        elif artifact.expires_at - artifact.issued_at > MAX_APPROVAL_LIFETIME:
            reason = "Founder approval validity interval exceeds the allowed maximum."
        else:
            try:
                signature = base64.b64decode(artifact.signature, validate=True)
                self.public_key.verify(signature, artifact.signing_payload())
            except (InvalidSignature, ValueError, TypeError, UnsupportedAlgorithm):
                reason = "Founder approval signature is invalid."
            else:
                if consume and not self.registry.consume_once("founder", str(artifact.grant_id)):
                    reason = "Founder approval has already been consumed."
                else:
                    self._audit(action, canonical_target, artifact.grant_id, "granted")
                    return True, None

        self._audit(action, canonical_target, artifact.grant_id, "denied")
        return False, reason

    def issue_chained_commit_grant(
        self,
        artifact_value: Any,
        *,
        action: str,
        target_scope: str,
        action_fingerprint: str,
        expected_manifest_hash: str,
        mission_id: str,
    ) -> Tuple[Optional[ChainedFounderCommitGrant], Optional[str]]:
        """Chains commit authority to a successfully verified Founder-approved write."""
        valid, error = self.verify_and_consume(
            artifact_value,
            action=action,
            target_scope=target_scope,
            action_fingerprint=action_fingerprint,
            expected_manifest_hash=expected_manifest_hash,
            consume=False,
        )
        if not valid:
            return None, error
        try:
            artifact = (
                artifact_value
                if isinstance(artifact_value, FounderApprovalArtifact)
                else FounderApprovalArtifact.model_validate(artifact_value)
            )
        except ValidationError:
            return None, "Founder approval is missing or malformed."
        unsigned = ChainedFounderCommitGrant(
            mission_id=mission_id,
            protected_paths=(canonicalize_target_scope(target_scope),),
            manifest_hash=expected_manifest_hash,
            phases=("write", "verify", "commit"),
            approval_nonce=artifact.grant_id,
            signature="0" * 64,
        )
        signature = hmac.new(
            self._lifecycle_key,
            unsigned.signing_payload(),
            hashlib.sha256,
        ).hexdigest()
        return unsigned.model_copy(update={"signature": signature}), None

    def verify_chained_commit_grant(
        self,
        grant: Any,
        *,
        mission_id: str,
        protected_path: str,
        expected_manifest_hash: str,
    ) -> Tuple[bool, Optional[str]]:
        """Verifies the process-local chained grant and exact lifecycle bindings."""
        try:
            parsed = (
                grant
                if isinstance(grant, ChainedFounderCommitGrant)
                else ChainedFounderCommitGrant.model_validate(grant)
            )
        except ValidationError:
            return False, "Chained Founder commit grant is missing or malformed."
        if (
            parsed.mission_id != mission_id
            or parsed.protected_paths != (canonicalize_target_scope(protected_path),)
            or parsed.phases != ("write", "verify", "commit")
            or not hmac.compare_digest(parsed.manifest_hash, expected_manifest_hash)
        ):
            return False, "Chained Founder commit grant scope or manifest does not match."
        expected_signature = hmac.new(
            self._lifecycle_key,
            parsed.model_copy(update={"signature": "0" * 64}).signing_payload(),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(parsed.signature, expected_signature):
            return False, "Chained Founder commit grant signature is invalid."
        if not self.registry.consume_once("founder_commit", str(parsed.approval_nonce)):
            return False, "Chained Founder commit grant has already been consumed."
        return True, None

    @staticmethod
    def _audit(
        action: str,
        target_scope: str,
        grant_id: Optional[UUID],
        status_value: str,
    ) -> None:
        safe_action = action.replace("\n", "").replace("\r", "")[:160]
        safe_target = canonicalize_target_scope(target_scope).replace("\n", "").replace("\r", "")[:1024]
        logger.info(
            "Founder Gate audit action=%s target=%s grant_id=%s status=%s",
            safe_action,
            safe_target,
            str(grant_id) if grant_id else "missing",
            status_value,
        )
