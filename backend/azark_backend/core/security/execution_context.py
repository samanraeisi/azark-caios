"""
Core Security Layer: Trusted Execution Context and Approval Grant Engine.
Enforces immutable, action-bound human approval grants and cryptographic action fingerprints.
Strictly decoupled from Nexus layer (Zero upward imports).
"""

import json
import hashlib
import logging
import sqlite3
import threading
from enum import Enum
from pathlib import PurePosixPath
from typing import Any, Dict, Optional, Tuple
from datetime import datetime, timezone, timedelta
from pydantic import BaseModel, ConfigDict, Field
from uuid import UUID, uuid4
from core.security.durable_state import SQLiteSecurityState

logger = logging.getLogger("AZARK.Security.ExecutionContext")

# Reserved authorization fields that must never be accepted from untrusted LLM kwargs
RESERVED_AUTH_FIELDS = {
    "user_approved",
    "_trusted_user_approval",
    "approval_token",
    "is_human_approved",
    "approval_source",
    "approval_grant_id",
    "_ambient_trust_mode",
    "ambient_trust_mode",
    "execution_context",
}


class ApprovalSource(str, Enum):
    """Authorized origin channels for human approval grants."""
    USER_CLI = "USER_CLI"
    DASHBOARD_CONFIRMATION = "DASHBOARD_CONFIRMATION"
    SYSTEM_OVERRIDE = "SYSTEM_OVERRIDE"          # Restricted; not valid for ordinary human approvals
    UNTRUSTED_MODEL = "UNTRUSTED_MODEL"          # Explicitly rejected


# Argument keys whose string values are repository paths; canonicalized to
# slash-separated POSIX form so fingerprints match across POSIX/Windows.
_PATH_ARG_KEYS = frozenset(
    {"file_path", "relative_path", "target_path", "target_scope", "protected_path", "path"}
)


def canonicalize_scope_path(scope: str) -> str:
    """Canonicalize a repo-relative path scope to slash-separated POSIX form."""
    text = str(scope)
    if not text.strip():
        return text
    return PurePosixPath(text.replace("\\", "/")).as_posix()


def generate_action_fingerprint(
    task_id: str,
    action_id: str,
    tool_name: str,
    arguments: Dict[str, Any]
) -> str:
    """
    Generates a deterministic SHA-256 fingerprint binding tool name, normalized arguments,
    task_id, and action_id. Prevents argument tampering and cross-action replay.
    """
    def _canonicalize(val: Any, key: Optional[str] = None) -> Any:
        if isinstance(val, dict):
            return {k: _canonicalize(v, str(k)) for k, v in sorted(val.items())}
        elif isinstance(val, list):
            return [_canonicalize(v, key) for v in val]
        elif isinstance(val, str) and key in _PATH_ARG_KEYS:
            return canonicalize_scope_path(val)
        return val

    clean_args = _canonicalize(arguments)
    normalized_json = json.dumps(clean_args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    raw_payload = f"{task_id}|{action_id}|{tool_name}|{normalized_json}"
    return hashlib.sha256(raw_payload.encode("utf-8")).hexdigest()


class ApprovalGrant(BaseModel):
    """
    Single-use, time-bounded, action-bound authorization grant.
    """
    model_config = ConfigDict(frozen=False)

    grant_id: UUID = Field(default_factory=uuid4)
    tool_name: str
    action_fingerprint: str
    task_id: str
    action_id: str
    agent_id: Optional[str] = None
    target_path: Optional[str] = None
    branch: Optional[str] = None
    source: ApprovalSource
    issued_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    expires_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc) + timedelta(minutes=5))
    is_consumed: bool = False

    def validate_and_consume(
        self,
        fingerprint: str,
        tool_name: str,
        task_id: str,
        action_id: str,
        agent_id: Optional[str] = None,
        target_path: Optional[str] = None,
        branch: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        """Validates all cryptographic constraints and marks grant as consumed atomically."""
        if self.is_consumed:
            logger.warning(f"Replay attack blocked: Grant {self.grant_id} has already been consumed.")
            return False, "Approval grant already consumed (Replay Attack blocked)."

        now = datetime.now(timezone.utc)
        if now > self.expires_at:
            logger.warning(f"Expired grant rejected: {self.grant_id} (expired at {self.expires_at}).")
            return False, f"Approval grant expired at {self.expires_at.isoformat()}."

        if self.source not in (ApprovalSource.USER_CLI, ApprovalSource.DASHBOARD_CONFIRMATION):
            logger.warning(f"Untrusted approval source rejected: {self.source}")
            return False, f"Approval source '{self.source.value}' is not an authorized human control channel."

        if self.tool_name != tool_name:
            logger.warning(f"Cross-tool misuse blocked: Grant issued for '{self.tool_name}', presented for '{tool_name}'.")
            return False, f"Cross-tool grant reuse rejected (Issued for '{self.tool_name}', presented for '{tool_name}')."

        if self.agent_id is not None and agent_id != self.agent_id:
            logger.warning(
                f"Agent isolation violation: Grant {self.grant_id} scoped to agent '{self.agent_id}', presented by '{agent_id}'."
            )
            return False, f"Agent isolation violation: Grant is strictly scoped to agent '{self.agent_id}'."

        if self.task_id != task_id or self.action_id != action_id:
            logger.warning(f"Action mismatch: Grant bound to {self.task_id}:{self.action_id}, presented for {task_id}:{action_id}.")
            return False, "Task/Action ID binding mismatch."

        if self.target_path is not None and (
            target_path is None
            or canonicalize_scope_path(str(target_path)) != canonicalize_scope_path(self.target_path)
        ):
            logger.warning(
                "Target path mismatch: Grant bound to '%s', presented for '%s'.",
                self.target_path,
                target_path,
            )
            return False, "Target path binding mismatch."

        if self.branch is not None and branch != self.branch:
            logger.warning(
                "Branch mismatch: Grant bound to '%s', presented for '%s'.",
                self.branch,
                branch,
            )
            return False, "Branch binding mismatch."

        if self.action_fingerprint != fingerprint:
            logger.warning(f"Fingerprint mismatch on grant {self.grant_id}.")
            return False, "Action fingerprint mismatch: Arguments or scope do not match granted approval."

        # Atomically consume
        self.is_consumed = True
        logger.info(f"Grant {self.grant_id} verified and consumed successfully for tool '{tool_name}'.")
        return True, None


class TrustedExecutionRegistry:
    """Transactional local repository managing issued ApprovalGrants."""

    def __init__(self, storage_path: Optional[str] = None):
        self._state = SQLiteSecurityState(storage_path)
        self._grants: Dict[UUID, ApprovalGrant] = {}
        self._lock = threading.RLock()

    def issue_grant(
        self,
        tool_name: str,
        task_id: str,
        action_id: str,
        fingerprint: str,
        source: ApprovalSource = ApprovalSource.USER_CLI,
        ttl_seconds: int = 300,
        agent_id: Optional[str] = None,
        target_path: Optional[str] = None,
        branch: Optional[str] = None,
    ) -> ApprovalGrant:
        grant = ApprovalGrant(
            tool_name=tool_name,
            task_id=task_id,
            action_id=action_id,
            agent_id=agent_id,
            target_path=canonicalize_scope_path(target_path) if isinstance(target_path, str) else target_path,
            branch=branch,
            action_fingerprint=fingerprint,
            source=source,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds),
            is_consumed=False
        )
        with self._state.transaction() as connection:
            connection.execute(
                """
                INSERT INTO trusted_execution_grants
                    (grant_id, agent_id, expires_at, consumed, payload)
                VALUES (?, ?, ?, 0, ?)
                """,
                (
                    str(grant.grant_id),
                    grant.agent_id or "",
                    grant.expires_at.isoformat(),
                    grant.model_dump_json(),
                ),
            )
        with self._lock:
            self._grants[grant.grant_id] = grant
        return grant

    def get_grant(self, grant_id: UUID) -> Optional[ApprovalGrant]:
        with self._lock:
            cached = self._grants.get(grant_id)
        if cached is not None:
            return cached
        with self._state.read() as connection:
            row = connection.execute(
                "SELECT payload FROM trusted_execution_grants WHERE grant_id = ?",
                (str(grant_id),),
            ).fetchone()
        grant = ApprovalGrant.model_validate_json(row["payload"]) if row else None
        if grant is not None:
            with self._lock:
                self._grants[grant_id] = grant
        return grant

    def consume_once(self, namespace: str, nonce: str) -> bool:
        """Atomically records a one-use signed artifact nonce."""
        with self._state.transaction() as connection:
            try:
                connection.execute(
                    """
                    INSERT INTO consumed_nonces(namespace, nonce, consumed_at)
                    VALUES (?, ?, ?)
                    """,
                    (namespace, nonce, datetime.now(timezone.utc).isoformat()),
                )
            except sqlite3.IntegrityError:
                return False
        return True

    def get_grant_for_agent(self, grant_id: UUID, agent_id: str) -> Optional[ApprovalGrant]:
        """Returns a grant only if it is explicitly scoped to the requesting agent_id."""
        grant = self.get_grant(grant_id)
        if grant is None or grant.agent_id != agent_id:
            return None
        return grant

    def list_grants_for_agent(self, agent_id: str) -> list[ApprovalGrant]:
        """Lists only grants belonging to the specified agent_id (cross-agent isolation)."""
        with self._state.read() as connection:
            rows = connection.execute(
                """
                SELECT payload FROM trusted_execution_grants
                WHERE agent_id = ? ORDER BY expires_at DESC
                """,
                (agent_id,),
            ).fetchall()
        return [ApprovalGrant.model_validate_json(row["payload"]) for row in rows]

    def revoke_grant(self, grant_id: UUID, reason: str = "Revoked by security coordinator") -> bool:
        """Invalidates an unconsumed grant immediately to prevent orphan reuse."""
        with self._state.transaction() as connection:
            row = connection.execute(
                """
                SELECT payload, consumed FROM trusted_execution_grants
                WHERE grant_id = ?
                """,
                (str(grant_id),),
            ).fetchone()
            if not row or row["consumed"]:
                return False
            grant = ApprovalGrant.model_validate_json(row["payload"])
            grant.is_consumed = True
            connection.execute(
                """
                UPDATE trusted_execution_grants SET consumed = 1, payload = ?
                WHERE grant_id = ? AND consumed = 0
                """,
                (grant.model_dump_json(), str(grant_id)),
            )
            with self._lock:
                cached = self._grants.get(grant_id)
                if cached is not None:
                    cached.is_consumed = True
        logger.warning("Grant %s revoked (%s).", grant_id, reason)
        return True

    def verify_and_consume(
        self,
        grant_id: UUID,
        fingerprint: str,
        tool_name: str,
        task_id: str,
        action_id: str,
        agent_id: Optional[str] = None,
        target_path: Optional[str] = None,
        branch: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        with self._state.transaction() as connection:
            row = connection.execute(
                """
                SELECT payload, consumed FROM trusted_execution_grants
                WHERE grant_id = ?
                """,
                (str(grant_id),),
            ).fetchone()
            if row is None:
                return False, f"Approval grant '{grant_id}' not found in trusted registry."
            if row["consumed"]:
                return False, "Approval grant already consumed (Replay Attack blocked)."
            with self._lock:
                grant = self._grants.get(grant_id)
            if grant is None:
                grant = ApprovalGrant.model_validate_json(row["payload"])
            if not grant:
                return False, f"Approval grant '{grant_id}' not found in trusted registry."
            valid, error = grant.validate_and_consume(
                fingerprint,
                tool_name,
                task_id,
                action_id,
                agent_id=agent_id,
                target_path=target_path,
                branch=branch,
            )
            if valid:
                connection.execute(
                    """
                    UPDATE trusted_execution_grants
                    SET consumed = 1, payload = ?
                    WHERE grant_id = ? AND consumed = 0
                    """,
                    (grant.model_dump_json(), str(grant_id)),
                )
                with self._lock:
                    cached = self._grants.get(grant_id)
                    if cached is not None:
                        cached.is_consumed = True
            return valid, error

    def close(self) -> None:
        self._state.close()


class TrustedExecutionContext(BaseModel):
    """
    Immutable execution context passed out-of-band to BaseTool.execute().
    Guarantees that human approval metadata is isolated from model-generated kwargs.
    """
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    task_id: str
    action_id: str
    tool_name: str
    action_fingerprint: str
    agent_id: Optional[str] = None
    target_path: Optional[str] = None
    branch: Optional[str] = None
    founder_approval: Optional[Dict[str, Any]] = None
    approval_grant_id: Optional[UUID] = None
    registry: Optional[TrustedExecutionRegistry] = Field(default=None, exclude=True)

    def verify_authorization(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        target_path: Optional[str] = None,
        branch: Optional[str] = None,
        founder_target_scope: Optional[str] = None,
        founder_manifest_hash: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        """Verifies context fingerprint and delegates grant consumption to the registry."""
        if self.tool_name != tool_name:
            return False, "TrustedExecutionContext tool name mismatch."
        effective_target = target_path if target_path is not None else self.target_path
        if isinstance(effective_target, str):
            effective_target = canonicalize_scope_path(effective_target)
        effective_branch = branch if branch is not None else self.branch
        recomputed_fp = generate_action_fingerprint(self.task_id, self.action_id, tool_name, arguments)
        if self.action_fingerprint != recomputed_fp:
            return False, "Context fingerprint corrupted or mismatched against tool arguments."

        from core.security.founder_gate import (
            FounderGate,
            founder_action_fingerprint,
            founder_gate_required,
            manifest_hash,
        )

        scope = founder_target_scope
        if scope is None:
            scope = str(
                arguments.get("file_path")
                or arguments.get("relative_path")
                or arguments.get("target_path")
                or arguments.get("path")
                or ""
            )
        scope = canonicalize_scope_path(scope)
        if founder_gate_required(tool_name, arguments, scope):
            operation = str(
                arguments.get("operation")
                or arguments.get("action")
                or tool_name
            ).strip().lower()
            founder_fingerprint = founder_action_fingerprint(operation, scope, arguments)
            expected_manifest = founder_manifest_hash
            if expected_manifest is None:
                content = arguments.get("content")
                expected_manifest = (
                    manifest_hash(content)
                    if isinstance(content, str)
                    else manifest_hash(
                        json.dumps(
                            arguments,
                            sort_keys=True,
                            separators=(",", ":"),
                            ensure_ascii=False,
                        )
                    )
                )
            gate = FounderGate.from_env(self.registry) if self.registry is not None else None
            if gate is None:
                return False, "Founder Gate has no trusted execution registry."
            founder_ok, founder_error = gate.verify_and_consume(
                self.founder_approval,
                action=operation,
                target_scope=scope,
                action_fingerprint=founder_fingerprint,
                expected_manifest_hash=expected_manifest,
            )
            if not founder_ok:
                return False, founder_error or "Founder Gate denied the protected operation."

        if not self.approval_grant_id:
            return False, "No approval grant ID attached to TrustedExecutionContext."

        if not self.registry:
            return False, "TrustedExecutionRegistry is unreachable from context."

        return self.registry.verify_and_consume(
            self.approval_grant_id,
            recomputed_fp,
            tool_name,
            self.task_id,
            self.action_id,
            agent_id=self.agent_id,
            target_path=effective_target,
            branch=effective_branch,
        )
