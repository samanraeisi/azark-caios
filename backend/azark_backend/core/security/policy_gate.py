"""
AZARK OS — Authoritative PolicyGate and Approval State Machine (AG10-02-A).
Guarantees fail-closed authorization, atomic state transitions,
durable request tracking, and zero client-forged trust.
"""
import asyncio
import hmac
import logging
import sqlite3
import threading
import time
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple, Union
from uuid import UUID, uuid4
from datetime import datetime, timezone, timedelta

from pydantic import BaseModel, Field, ConfigDict
from core.agents.runtime_contract import AgentPermissionRequest
from core.security.execution_context import (
    TrustedExecutionRegistry,
    ApprovalSource,
    ApprovalGrant,
    TrustedExecutionContext,
    generate_action_fingerprint,
)
from core.security.durable_state import SQLiteSecurityState
from core.security.approval_tiers import (
    RiskTier,
    classify_action_risk,
    compute_action_fingerprint,
)
from core.security.webauthn_gate import (
    ALLOWED_STEP_UP_METHODS,
    StepUpChallengeStore,
    verify_totp_typed,
    verify_webauthn_assertion,
)
from core.security.ifc_lattice import (
    ArgumentConstraint,
    ArgumentDecision,
    ArgumentPolicyEvaluator,
    FlowDecision,
    FlowEngine,
    IFCLabel,
    SinkPolicy,
    TaggedValue,
)

logger = logging.getLogger("AZARK.Security.PolicyGate")

# Sentinel distinguishing "caller omitted ifc_engine" (default-on FlowEngine)
# from an explicit ``ifc_engine=None`` opt-out (legacy backward compatibility).
_IFC_ENGINE_DEFAULT: Any = object()


def _record_approval_transition(connection: sqlite3.Connection, request: "StoredApprovalRequest") -> None:
    connection.execute(
        """
        INSERT INTO approval_transitions
            (request_id, status, changed_at, decided_by, reason, grant_id, payload)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            request.request_id,
            request.status.value,
            datetime.now(timezone.utc).isoformat(),
            request.decided_by,
            request.decision_reason,
            str(request.issued_grant_id) if request.issued_grant_id else None,
            request.model_dump_json(),
        ),
    )


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"

class ExecutionProfile(str, Enum):
    """Authoritative operational capability ceilings enforced by PolicyGate."""
    AUTONOMOUS_SANDBOX = "AUTONOMOUS_SANDBOX"
    OPERATOR_REALTIME = "OPERATOR_REALTIME"
    INTERACTIVE_ADMIN = "INTERACTIVE_ADMIN"


class StoredApprovalRequest(BaseModel):
    """Authoritative server-side representation of an action pending operator approval."""
    model_config = ConfigDict(arbitrary_types_allowed=True)

    request_id: str
    task_id: str
    session_id: str
    tool_name: str
    tool_title: Optional[str] = None
    tool_kind: Optional[str] = None
    tool_arguments: Dict[str, Any] = Field(default_factory=dict)
    action_fingerprint: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    requested_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    expires_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc) + timedelta(minutes=5))
    decided_at: Optional[datetime] = None
    decided_by: Optional[str] = None
    decision_reason: Optional[str] = None
    issued_grant_id: Optional[UUID] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

    def is_expired(self) -> bool:
        return datetime.now(timezone.utc) > self.expires_at


class PendingApprovalStore:
    """Transactional local store for pending dashboard permission requests."""

    def __init__(self, storage_path: Optional[str] = None):
        self._lock = asyncio.Lock()
        self._state = SQLiteSecurityState(storage_path)

    async def add_request(self, request: Union[AgentPermissionRequest, StoredApprovalRequest], task_id: Optional[str] = None) -> StoredApprovalRequest:
        """Stores a new permission request ensuring all security invariants are met."""
        async with self._lock:
            if isinstance(request, StoredApprovalRequest):
                stored = request
            else:
                req_id = str(request.transport_request_id)
                # Derive authoritative task_id from request metadata or fallback safely
                resolved_task_id = (
                    task_id
                    or request.metadata.get("task_id")
                    or getattr(request, "task_id", None)
                    or f"task-unknown-{uuid4().hex[:6]}"
                )

                # Ensure fingerprint is computed if missing
                fp = request.action_fingerprint
                if not fp:
                    fp = generate_action_fingerprint(
                        str(resolved_task_id),
                        req_id,
                        request.tool_name,
                        request.tool_arguments
                    )

                stored = StoredApprovalRequest(
                    request_id=req_id,
                    task_id=str(resolved_task_id),
                    session_id=request.session_id,
                    tool_name=request.tool_name,
                    tool_title=request.tool_title,
                    tool_kind=request.tool_kind,
                    tool_arguments=dict(request.tool_arguments),
                    action_fingerprint=fp,
                    status=ApprovalStatus.PENDING,
                    metadata=dict(request.metadata)
                )

            with self._state.transaction() as connection:
                try:
                    connection.execute(
                        """
                        INSERT INTO approval_requests
                            (request_id, task_id, status, expires_at, payload, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            stored.request_id,
                            stored.task_id,
                            stored.status.value,
                            stored.expires_at.isoformat(),
                            stored.model_dump_json(),
                            datetime.now(timezone.utc).isoformat(),
                        ),
                    )
                    _record_approval_transition(connection, stored)
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"Approval request '{stored.request_id}' already exists.") from exc
            logger.info(f"PendingApprovalStore: Registered request '{stored.request_id}' for task '{stored.task_id}'.")
            return stored

    async def get_request(self, request_id: str) -> Optional[StoredApprovalRequest]:
        """Retrieves a request without mutating its state or destroying it prematurely."""
        async with self._lock:
            with self._state.transaction() as connection:
                row = connection.execute(
                    "SELECT payload, status FROM approval_requests WHERE request_id = ?",
                    (str(request_id),),
                ).fetchone()
                if row is None:
                    return None
                req = StoredApprovalRequest.model_validate_json(row["payload"])
                if row["status"] == ApprovalStatus.PENDING.value and req.is_expired():
                    req.status = ApprovalStatus.EXPIRED
                    connection.execute(
                        """
                        UPDATE approval_requests
                        SET status = ?, payload = ?, updated_at = ?
                        WHERE request_id = ? AND status = ?
                        """,
                        (
                            ApprovalStatus.EXPIRED.value,
                            req.model_dump_json(),
                            datetime.now(timezone.utc).isoformat(),
                            req.request_id,
                            ApprovalStatus.PENDING.value,
                        ),
                    )
                    _record_approval_transition(connection, req)
                return req

    async def get_all_pending(self) -> List[StoredApprovalRequest]:
        """Returns all unexpired pending requests with clean expired sweep."""
        async with self._lock:
            active: List[StoredApprovalRequest] = []
            with self._state.transaction() as connection:
                rows = connection.execute(
                    """
                    SELECT request_id, payload FROM approval_requests
                    WHERE status = ?
                    """,
                    (ApprovalStatus.PENDING.value,),
                ).fetchall()
                now = datetime.now(timezone.utc)
                for row in rows:
                    req = StoredApprovalRequest.model_validate_json(row["payload"])
                    if now > req.expires_at:
                        req.status = ApprovalStatus.EXPIRED
                        connection.execute(
                            """
                            UPDATE approval_requests
                            SET status = ?, payload = ?, updated_at = ?
                            WHERE request_id = ? AND status = ?
                            """,
                            (
                                ApprovalStatus.EXPIRED.value,
                                req.model_dump_json(),
                                now.isoformat(),
                                req.request_id,
                                ApprovalStatus.PENDING.value,
                            ),
                        )
                        _record_approval_transition(connection, req)
                    else:
                        active.append(req)
            return active

    async def get_all(self) -> List[Any]:
        """Backward compatibility layer for legacy components expecting AgentPermissionRequest list."""
        stored_list = await self.get_all_pending()
        legacy_list = []
        for s in stored_list:
            legacy_req = AgentPermissionRequest(
                session_id=s.session_id,
                transport_request_id=s.request_id,
                tool_name=s.tool_name,
                tool_title=s.tool_title,
                tool_kind=s.tool_kind,
                tool_arguments=s.tool_arguments,
                action_fingerprint=s.action_fingerprint,
                metadata=s.metadata
            )
            legacy_list.append(legacy_req)
        return legacy_list

    async def get_history(self, request_id: str) -> List[StoredApprovalRequest]:
        """Returns the append-only state-transition history for one approval request."""
        async with self._lock:
            with self._state.read() as connection:
                rows = connection.execute(
                    """
                    SELECT payload FROM approval_transitions
                    WHERE request_id = ? ORDER BY transition_id
                    """,
                    (str(request_id),),
                ).fetchall()
            return [StoredApprovalRequest.model_validate_json(row["payload"]) for row in rows]

    async def pop_request(self, request_id: str) -> Optional[StoredApprovalRequest]:
        """Terminates a pending request without deleting its durable history."""
        return await self.transition_state(
            str(request_id),
            ApprovalStatus.FAILED,
            decided_by="system",
            reason="Request removed from the pending queue",
        )

    async def transition_state(
        self,
        request_id: str,
        target_status: ApprovalStatus,
        decided_by: str = "operator",
        reason: Optional[str] = None,
        grant_id: Optional[UUID] = None
    ) -> Optional[StoredApprovalRequest]:
        """Atomically transitions request state preventing race conditions and premature data loss."""
        async with self._lock:
            with self._state.transaction() as connection:
                row = connection.execute(
                    """
                    SELECT payload FROM approval_requests
                    WHERE request_id = ? AND status = ?
                    """,
                    (str(request_id), ApprovalStatus.PENDING.value),
                ).fetchone()
                if row is None:
                    return None
                req = StoredApprovalRequest.model_validate_json(row["payload"])
                now = datetime.now(timezone.utc)
                if now > req.expires_at:
                    req.status = ApprovalStatus.EXPIRED
                    connection.execute(
                        """
                        UPDATE approval_requests SET status = ?, payload = ?, updated_at = ?
                        WHERE request_id = ? AND status = ?
                        """,
                        (
                            ApprovalStatus.EXPIRED.value,
                            req.model_dump_json(),
                            now.isoformat(),
                            req.request_id,
                            ApprovalStatus.PENDING.value,
                        ),
                    )
                    _record_approval_transition(connection, req)
                    logger.warning("PendingApprovalStore: Cannot transition expired request '%s'.", request_id)
                    return None

                req.status = target_status
                req.decided_at = now
                req.decided_by = decided_by
                req.decision_reason = reason
                req.issued_grant_id = grant_id
                connection.execute(
                    """
                    UPDATE approval_requests
                    SET status = ?, payload = ?, updated_at = ?
                    WHERE request_id = ? AND status = ?
                    """,
                    (
                        target_status.value,
                        req.model_dump_json(),
                        now.isoformat(),
                        req.request_id,
                        ApprovalStatus.PENDING.value,
                    ),
                )
                _record_approval_transition(connection, req)
                return req

    async def approve_with_grant(
        self,
        request_id: str,
        grant: ApprovalGrant,
        decided_by: str,
        reason: Optional[str],
    ) -> Optional[StoredApprovalRequest]:
        """Commits an approval transition and its grant in one SQLite transaction."""
        async with self._lock:
            with self._state.transaction() as connection:
                row = connection.execute(
                    """
                    SELECT payload FROM approval_requests
                    WHERE request_id = ? AND status = ?
                    """,
                    (str(request_id), ApprovalStatus.PENDING.value),
                ).fetchone()
                if row is None:
                    return None
                req = StoredApprovalRequest.model_validate_json(row["payload"])
                now = datetime.now(timezone.utc)
                if req.is_expired():
                    req.status = ApprovalStatus.EXPIRED
                    connection.execute(
                        """
                        UPDATE approval_requests
                        SET status = ?, payload = ?, updated_at = ?
                        WHERE request_id = ? AND status = ?
                        """,
                        (
                            ApprovalStatus.EXPIRED.value,
                            req.model_dump_json(),
                            now.isoformat(),
                            req.request_id,
                            ApprovalStatus.PENDING.value,
                        ),
                    )
                    _record_approval_transition(connection, req)
                    return None
                if (
                    grant.task_id != req.task_id
                    or grant.action_id != req.request_id
                    or grant.tool_name != req.tool_name
                    or grant.action_fingerprint != req.action_fingerprint
                    or grant.source is not ApprovalSource.DASHBOARD_CONFIRMATION
                    or grant.is_consumed
                    or grant.expires_at <= now
                ):
                    raise ValueError("Approval grant does not match the stored permission request.")

                req.status = ApprovalStatus.APPROVED
                req.decided_at = now
                req.decided_by = decided_by
                req.decision_reason = reason
                req.issued_grant_id = grant.grant_id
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
                connection.execute(
                    """
                    UPDATE approval_requests
                    SET status = ?, payload = ?, updated_at = ?
                    WHERE request_id = ? AND status = ?
                    """,
                    (
                        ApprovalStatus.APPROVED.value,
                        req.model_dump_json(),
                        now.isoformat(),
                        req.request_id,
                        ApprovalStatus.PENDING.value,
                    ),
                )
                _record_approval_transition(connection, req)
                return req

    def close(self) -> None:
        self._state.close()


# --- Native Rust fast path (azark_policy_rs) ---
_NATIVE_POLICY_RS = None
try:
    import sys as _sys
    from pathlib import Path as _Path

    _rs_policy_dir = _Path(__file__).resolve().parents[2] / "native" / "azark_policy_rs" / "python"
    if _rs_policy_dir.is_dir() and str(_rs_policy_dir) not in _sys.path:
        _sys.path.insert(0, str(_rs_policy_dir))
    import azark_policy_rs as _azark_policy_rs  # type: ignore

    _NATIVE_POLICY_RS = _azark_policy_rs
except Exception:
    _NATIVE_POLICY_RS = None


def _flatten_policy_strings(obj: Any) -> List[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        out: List[str] = []
        for v in obj.values():
            out.extend(_flatten_policy_strings(v))
        return out
    if isinstance(obj, (list, tuple)):
        out = []
        for v in obj:
            out.extend(_flatten_policy_strings(v))
        return out
    return []


class PolicyGate:
    """Authoritative Policy Gate enforcing cryptographic action-bound security contracts."""
    def __init__(
        self,
        registry: TrustedExecutionRegistry,
        store: PendingApprovalStore,
        event_bus: Optional[Any] = None,
        ifc_engine: Any = _IFC_ENGINE_DEFAULT,
    ):
        self.registry = registry
        self.store = store
        self.event_bus = event_bus
        # Default-on IFC: omitting the argument attaches a FlowEngine so IFC
        # protection is active whenever an ifc_label/sink is supplied.
        # Passing ``ifc_engine=None`` explicitly remains the legacy opt-out.
        if ifc_engine is _IFC_ENGINE_DEFAULT:
            self.ifc_engine: Optional[FlowEngine] = FlowEngine()
        else:
            self.ifc_engine = ifc_engine
        self.logger = logger
        self.step_up_challenges = StepUpChallengeStore()
        self.webauthn_public_keys: Dict[str, str | bytes] = {}
        self._step_up_lock = threading.Lock()
        self._step_up_authorizations: Dict[str, Tuple[str, float]] = {}

    @staticmethod
    def get_action_risk(request: StoredApprovalRequest) -> Tuple[str, RiskTier, str, str]:
        """Return server, tier, reason, and canonical fingerprint for a stored request."""
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        arguments = request.tool_arguments if isinstance(request.tool_arguments, dict) else {}
        server_id = str(
            metadata.get("server_id")
            or metadata.get("mcp_server_id")
            or arguments.get("server_id")
            or ""
        )
        if not server_id and request.tool_name.lower().startswith("mcp:"):
            tool_parts = request.tool_name.split(":")
            if len(tool_parts) >= 3:
                server_id = tool_parts[1]
        tier, reason = classify_action_risk(
            server_id,
            request.tool_name,
            arguments,
            read_only=bool(metadata.get("read_only", False)),
        )
        fingerprint = compute_action_fingerprint(server_id, request.tool_name, arguments)
        return server_id, tier, reason, fingerprint

    # ------------------------------------------------------------------ IFC
    def evaluate_ifc_flow(
        self,
        ifc_label: IFCLabel,
        sink_policy: SinkPolicy,
        tagged_value: Optional[TaggedValue] = None,
    ) -> Optional[FlowDecision]:
        """Evaluate an IFC flow decision when an engine is attached.

        The default engine is attached unless the caller explicitly opted out
        with ``ifc_engine=None`` (legacy behavior), in which case this
        returns None.
        """
        if self.ifc_engine is None:
            return None
        return self.ifc_engine.evaluate_flow(ifc_label, sink_policy, tagged_value)

    def _audit_ifc(
        self,
        request_id: str,
        decision: str,
        reason: str,
        ifc_label: IFCLabel,
        sink_tag: str,
    ) -> None:
        """Record a structured IFC audit entry without logging raw secrets."""
        safe_reason = reason.replace("\n", " ").replace("\r", " ")[:200]
        self.logger.info(
            "IFC audit request_id=%s decision=%s sink=%s confidentiality=%s integrity=%s "
            "provenance=%s reason=%s",
            request_id,
            decision,
            sink_tag,
            ifc_label.confidentiality.value,
            ifc_label.integrity.value,
            ",".join(ifc_label.provenance) if ifc_label.provenance else "unknown",
            safe_reason,
        )

    def create_step_up_challenge(
        self,
        request: StoredApprovalRequest,
        *,
        ifc_label: Optional[IFCLabel] = None,
        sink_policy: Optional[SinkPolicy] = None,
        tagged_value: Optional[TaggedValue] = None,
    ):
        """Create a challenge only for a high-impact pending action.

        IFC fail-closed: when an engine is configured and the labelled flow to the
        sink is denied, no challenge is created.
        """
        _, tier, _, fingerprint = self.get_action_risk(request)
        if tier != RiskTier.HIGH_IMPACT:
            return None
        if self.ifc_engine is not None and ifc_label is not None and sink_policy is not None:
            decision = self.ifc_engine.evaluate_flow(ifc_label, sink_policy, tagged_value)
            if decision is not None and decision.decision == "DENY":
                self._audit_ifc(
                    request.request_id, decision.decision, decision.reason, ifc_label, sink_policy.sink_tag
                )
                return None
        return self.step_up_challenges.create(request.request_id, fingerprint)

    def register_webauthn_credential(self, credential_id: str, public_key: str | bytes) -> None:
        """Register a trusted WebAuthn credential's public key."""
        if not credential_id:
            raise ValueError("Credential ID must not be empty.")
        self.webauthn_public_keys[str(credential_id)] = public_key

    def verify_step_up(self, request: StoredApprovalRequest, proof: Optional[Dict[str, Any]]) -> bool:
        """Consume and verify one proof, then issue a short-lived internal approval ticket."""
        if not isinstance(proof, dict):
            return False
        challenge_id = proof.get("challenge_id")
        if not isinstance(challenge_id, str) or not challenge_id:
            return False

        # Consume before validating any proof fields so failed attempts cannot replay.
        challenge = self.step_up_challenges.consume(challenge_id)
        if challenge is None:
            return False

        _, tier, _, fingerprint = self.get_action_risk(request)
        if tier != RiskTier.HIGH_IMPACT:
            return False
        if challenge.request_id != request.request_id:
            return False
        if not hmac.compare_digest(challenge.action_fingerprint, fingerprint):
            return False

        submitted_fingerprint = proof.get("action_fingerprint")
        if not isinstance(submitted_fingerprint, str) or not hmac.compare_digest(
            submitted_fingerprint, fingerprint
        ):
            return False

        method = proof.get("method")
        if method not in ALLOWED_STEP_UP_METHODS:
            return False

        if method == "webauthn":
            credential_id = proof.get("credential_id")
            if not isinstance(credential_id, str) or not credential_id:
                return False
            public_key = self.webauthn_public_keys.get(str(credential_id))
            if public_key is None:
                return False
            verified = verify_webauthn_assertion(
                expected_challenge=challenge.challenge,
                expected_action_fingerprint=fingerprint,
                submitted_action_fingerprint=submitted_fingerprint,
                client_data_json=proof.get("client_data_json", ""),
                authenticator_data=proof.get("authenticator_data", ""),
                signature=proof.get("signature", ""),
                public_key=public_key,
            )
        else:
            short_fingerprint = fingerprint[:8].upper()
            verified = verify_totp_typed(
                code=proof.get("totp_code", ""),
                typed_confirmation=proof.get("typed_confirmation", ""),
                short_fingerprint=short_fingerprint,
            )

        if verified:
            with self._step_up_lock:
                self._step_up_authorizations[request.request_id] = (
                    fingerprint,
                    time.time() + 60,
                )
        return verified

    def _consume_step_up_authorization(self, request: StoredApprovalRequest) -> bool:
        _, _, _, fingerprint = self.get_action_risk(request)
        with self._step_up_lock:
            authorization = self._step_up_authorizations.pop(request.request_id, None)
        return bool(
            authorization
            and authorization[1] > time.time()
            and hmac.compare_digest(authorization[0], fingerprint)
        )

    async def emit_approval_event(self, event_type: str, data: Dict[str, Any]) -> None:
        """Emits a canonical security event over the EventBus if available."""
        if not self.event_bus:
            return
        try:
            from nexus.domain.events import AzarkEvent, EventPriority
            evt = AzarkEvent(
                type=event_type,
                source="policy_gate",
                priority=EventPriority.CRITICAL if "required" in event_type else EventPriority.HIGH,
                data=data
            )
            import inspect
            pub_res = self.event_bus.publish(evt)
            if inspect.isawaitable(pub_res):
                await pub_res
        except Exception as exc:
            self.logger.debug(f"EventBus emission failed: {exc}")

    async def process_dashboard_decision(
        self,
        request_id: str,
        action: str,
        task_id: Optional[str] = None,
        decided_by: str = "operator",
        reason: Optional[str] = None,
        *,
        ifc_label: Optional[IFCLabel] = None,
        sink_policy: Optional[SinkPolicy] = None,
        tagged_value: Optional[TaggedValue] = None,
    ) -> Optional[ApprovalGrant]:
        """
        Safely processes an operator decision:
        1. Inspects authoritative stored request (DOES NOT prematurely destroy it).
        2. Validates unexpired state and action fingerprint.
        3. Derives task_id authoritatively from stored backend state.
        4. Transitions state atomically and issues single-use ApprovalGrant if approved.
        """
        req = await self.store.get_request(str(request_id))
        if not req:
            self.logger.warning(f"PolicyGate: Request '{request_id}' not found.")
            return None

        if req.status != ApprovalStatus.PENDING:
            self.logger.warning(f"PolicyGate: Request '{request_id}' is not in PENDING state (Current: {req.status}).")
            return None

        if req.is_expired():
            self.logger.warning(f"PolicyGate: Request '{request_id}' has expired.")
            await self.store.transition_state(request_id, ApprovalStatus.EXPIRED)
            return None

        normalized_action = action.strip().lower()

        if normalized_action in ("approve", "allow", "allow_once"):
            _, risk_tier, _, _ = self.get_action_risk(req)
            if risk_tier == RiskTier.PERMANENTLY_DENIED:
                self.logger.warning("PolicyGate: Permanently denied request '%s' cannot be approved.", request_id)
                return None
            if risk_tier == RiskTier.HIGH_IMPACT and not self._consume_step_up_authorization(req):
                self.logger.warning("PolicyGate: High-impact request '%s' is missing verified step-up proof.", request_id)
                return None

            # IFC fail-closed: deny approval when the labelled flow violates the sink policy.
            if self.ifc_engine is not None and ifc_label is not None and sink_policy is not None:
                flow = self.ifc_engine.evaluate_flow(ifc_label, sink_policy, tagged_value)
                if flow is not None and flow.decision == "DENY":
                    self._audit_ifc(
                        request_id, flow.decision, flow.reason, ifc_label, sink_policy.sink_tag
                    )
                    self.logger.warning("PolicyGate: IFC flow denied for request '%s'.", request_id)
                    return None
                if flow is not None and flow.requires_step_up:
                    self._audit_ifc(
                        request_id, flow.decision, flow.reason, ifc_label, sink_policy.sink_tag
                    )

            if not req.action_fingerprint:
                self.logger.error(f"PolicyGate: Request '{request_id}' is missing cryptographic action fingerprint.")
                await self.store.transition_state(request_id, ApprovalStatus.FAILED, reason="Missing action fingerprint")
                return None

            # Authoritative binding: task_id derived strictly from backend stored request
            authoritative_task_id = req.task_id

            grant = ApprovalGrant(
                tool_name=req.tool_name,
                task_id=authoritative_task_id,
                action_id=str(req.request_id),
                action_fingerprint=req.action_fingerprint,
                source=ApprovalSource.DASHBOARD_CONFIRMATION,
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=300),
            )

            transitioned = await self.store.approve_with_grant(
                request_id=request_id,
                grant=grant,
                decided_by=decided_by,
                reason=reason,
            )
            if transitioned is None:
                self.logger.warning("PolicyGate: Approval request '%s' was already resolved or expired.", request_id)
                return None

            await self.emit_approval_event("security.approval_approved", {
                "request_id": str(request_id),
                "task_id": authoritative_task_id,
                "grant_id": str(grant.grant_id),
                "decided_by": decided_by
            })

            self.logger.info(f"PolicyGate: Successfully approved '{request_id}' and issued grant '{grant.grant_id}'.")
            return grant

        elif normalized_action in ("reject", "deny"):
            await self.store.transition_state(
                request_id=request_id,
                target_status=ApprovalStatus.REJECTED,
                decided_by=decided_by,
                reason=reason
            )
            await self.emit_approval_event("security.approval_rejected", {
                "request_id": str(request_id),
                "task_id": req.task_id,
                "decided_by": decided_by,
                "reason": reason
            })
            self.logger.info(f"PolicyGate: Operator rejected request '{request_id}'.")
            return None

        else:
            self.logger.error(f"PolicyGate: Unrecognized decision action '{action}'.")
            return None

    def evaluate_workspace_scoped_trust(
        self,
        tool_name: str,
        arguments: dict,
        workspace_root: str,
        task_id: str,
        action_id: str,
    ) -> Optional[TrustedExecutionContext]:
        """Auto-grants execution context if operations are bounded within the authorized workspace."""
        from pathlib import Path

        target_path = arguments.get("file_path") or arguments.get("path") or arguments.get("directory")
        if target_path:
            if _NATIVE_POLICY_RS is not None:
                ok, reason = _NATIVE_POLICY_RS.validate_workspace_path(
                    str(target_path), str(workspace_root), False, "workspace"
                )
                if not ok:
                    self.logger.warning("Workspace breach attempted: %s", reason)
                    return None
            else:
                try:
                    resolved_target = Path(target_path).resolve()
                    resolved_workspace = Path(workspace_root).resolve()
                    if not resolved_target.is_relative_to(resolved_workspace):
                        self.logger.warning(f"Workspace breach attempted: {resolved_target} is outside {resolved_workspace}")
                        return None
                except Exception as e:
                    self.logger.error(f"Path resolution failed: {e}")
                    return None

        fingerprint = generate_action_fingerprint(task_id, action_id, tool_name, arguments)
        grant = self.registry.issue_grant(
            tool_name=tool_name,
            task_id=task_id,
            action_id=action_id,
            fingerprint=fingerprint,
            source=ApprovalSource.USER_CLI,
            ttl_seconds=600,
        )

        return TrustedExecutionContext(
            task_id=task_id,
            action_id=action_id,
            tool_name=tool_name,
            action_fingerprint=fingerprint,
            approval_grant_id=grant.grant_id,
            registry=self.registry,
        )

    _AUTONOMOUS_ALLOWED_TOOLS = frozenset({
        "workspace_list_files",
        "sandbox_read_file",
        "sandbox_propose_patch",
        "sandbox_apply_patch",
        "write_file",
        "read_file",
        "grep_search",
        "git_status_inspect",
        "bounded_pytest",
        "kiwix_search",
        "code_intelligence",
        "hardware_telemetry",
        "hardware_control",
        "atlas_profile_dataset",
        "atlas_summarize_artifact",
    })

    _OPERATOR_REALTIME_TOOLS = _AUTONOMOUS_ALLOWED_TOOLS | frozenset({
        "workspace_tool",
        "filesystem_tool",
        "opencode_tool",
        "webops_tool",
        "browser_tool",
        "economic_calendar_tool",
        "atlas_run_experiment",
        "terminal_exec",
    })

    _HARDWARE_ACTIONS_BY_PROFILE = {
        ExecutionProfile.AUTONOMOUS_SANDBOX: frozenset({
            "snapshot",
            "evict_vram",
            "set_process_nice",
        }),
        ExecutionProfile.OPERATOR_REALTIME: frozenset({
            "snapshot",
            "evict_vram",
            "set_process_nice",
            "cpu_epp",
            "amd_dpm",
            "zram_compact",
        }),
        ExecutionProfile.INTERACTIVE_ADMIN: frozenset({
            "snapshot",
            "evict_vram",
            "set_process_nice",
            "cpu_governor",
            "cpu_epp",
            "amd_dpm",
            "nvidia_power_limit",
            "zram_compact",
            "drop_caches",
        }),
    }

    _CATASTROPHIC_COMMAND_PATTERNS = (
        "rm -rf /",
        "mkfs.",
        "dd if=/dev/zero of=/dev/",
        ":(){ :|:& };:",
    )

    _AUTONOMOUS_FORBIDDEN_SUBSTRINGS = (
        "rm -rf",
        "sudo ",
        "git push",
        "git reset --hard",
        "chmod ",
        "chown ",
        "systemctl",
        "mkfs",
        "dd if=",
        "curl ",
        "wget ",
    )

    @staticmethod
    def _read_active_git_branch(workspace_root: str) -> str:
        import subprocess
        try:
            res = subprocess.run(
                ["git", "-C", str(workspace_root), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            return res.stdout.strip() if res.returncode == 0 else ""
        except Exception:
            return ""

    @staticmethod
    def _read_gpu_temperature_c() -> Optional[float]:
        try:
            from core.hardware.hwctl_bridge import get_hwctl_client

            temp = get_hwctl_client().get_nvidia_temp_c()
            if temp is not None:
                return temp
        except Exception:
            pass
        import subprocess
        try:
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if res.returncode == 0 and res.stdout.strip():
                return float(res.stdout.strip().splitlines()[0].strip())
        except Exception:
            pass
        return None

    def evaluate_autonomous_sandbox_trust(
        self,
        tool_name: str,
        arguments: dict,
        workspace_root: str,
        task_id: str,
        action_id: str,
        allowed_branch_prefixes: Tuple[str, ...] = ("azark/nightly-", "azark/bench-"),
        max_gpu_temp_c: float = 82.0,
        current_branch: Optional[str] = None,
        gpu_temp_override_c: Optional[float] = None,
    ) -> Optional[TrustedExecutionContext]:
        """
        Fail-closed PolicyGate profile for unattended overnight runs (AUTONOMOUS_SANDBOX).
        Enforces:
          1. Isolated git branch invariant (strictly blocks main/master/detached HEAD).
          2. Strict tool allowlist and destructive command denylist.
          3. Workspace path containment + protection of .git/.env/keys.
          4. GPU thermal circuit breaker (>= max_gpu_temp_c halts execution for cooldown).
        """
        from pathlib import Path

        branch = (
            current_branch.strip()
            if current_branch is not None
            else self._read_active_git_branch(workspace_root)
        )
        if _NATIVE_POLICY_RS is not None:
            branch_ok, branch_reason = _NATIVE_POLICY_RS.check_autonomous_branch(
                branch, list(allowed_branch_prefixes)
            )
            if not branch_ok:
                self.logger.warning("AUTONOMOUS_SANDBOX denied: %s.", branch_reason)
                return None

            temp_c = (
                float(gpu_temp_override_c)
                if gpu_temp_override_c is not None
                else self._read_gpu_temperature_c()
            )
            target_paths = [
                str(raw)
                for key in ("file_path", "path", "directory", "target_path")
                if (raw := (arguments or {}).get(key))
            ]
            ok, reason = _NATIVE_POLICY_RS.evaluate_autonomous_policy(
                tool_name or "",
                _flatten_policy_strings(arguments or {}),
                target_paths,
                str(workspace_root),
                branch,
                list(allowed_branch_prefixes),
                temp_c,
                float(max_gpu_temp_c),
            )
            if not ok:
                self.logger.warning("AUTONOMOUS_SANDBOX denied: %s.", reason)
                return None
        else:
            if not branch or branch in ("main", "master", "HEAD") or not any(
                branch.startswith(prefix) for prefix in allowed_branch_prefixes
            ):
                self.logger.warning(
                    "AUTONOMOUS_SANDBOX denied: active branch '%s' is outside allowed prefixes %s.",
                    branch,
                    allowed_branch_prefixes,
                )
                return None

            temp_c = (
                float(gpu_temp_override_c)
                if gpu_temp_override_c is not None
                else self._read_gpu_temperature_c()
            )
            if temp_c is not None and temp_c >= max_gpu_temp_c:
                self.logger.warning(
                    "AUTONOMOUS_SANDBOX thermal circuit breaker tripped: GPU %.1fC >= %.1fC.",
                    temp_c,
                    max_gpu_temp_c,
                )
                return None

            norm_tool = (tool_name or "").strip().lower()
            if norm_tool not in self._AUTONOMOUS_ALLOWED_TOOLS:
                self.logger.warning("AUTONOMOUS_SANDBOX denied: tool '%s' is not allowlisted.", tool_name)
                return None

            for val in _flatten_policy_strings(arguments or {}):
                low = val.lower()
                if any(bad in low for bad in self._AUTONOMOUS_FORBIDDEN_SUBSTRINGS):
                    self.logger.warning("AUTONOMOUS_SANDBOX denied: forbidden command pattern in arguments.")
                    return None

            resolved_workspace = Path(workspace_root).resolve()
            for key in ("file_path", "path", "directory", "target_path"):
                raw_target = (arguments or {}).get(key)
                if not raw_target:
                    continue
                try:
                    p = Path(str(raw_target))
                    resolved_target = p.resolve() if p.is_absolute() else (resolved_workspace / p).resolve()
                    if not resolved_target.is_relative_to(resolved_workspace):
                        self.logger.warning("AUTONOMOUS_SANDBOX breach blocked: %s outside %s", resolved_target, resolved_workspace)
                        return None
                    rel_parts = resolved_target.relative_to(resolved_workspace).parts
                    fname = resolved_target.name.lower()
                    if ".git" in rel_parts or fname == ".env" or fname.startswith(".env.") or fname.endswith((".pem", ".key", ".keystore", ".jks", ".p12", ".pfx")):
                        self.logger.warning("AUTONOMOUS_SANDBOX protected path blocked: %s", resolved_target)
                        return None
                except Exception as exc:
                    self.logger.error("AUTONOMOUS_SANDBOX path validation failed: %s", exc)
                    return None

        fingerprint = generate_action_fingerprint(task_id, action_id, tool_name, arguments or {})
        grant = self.registry.issue_grant(
            tool_name=tool_name,
            task_id=task_id,
            action_id=action_id,
            fingerprint=fingerprint,
            source=ApprovalSource.USER_CLI,
            ttl_seconds=180,
            target_path=str((arguments or {}).get("file_path")) if (arguments or {}).get("file_path") else None,
            branch=branch,
        )
        return TrustedExecutionContext(
            task_id=task_id,
            action_id=action_id,
            tool_name=tool_name,
            action_fingerprint=fingerprint,
            target_path=str((arguments or {}).get("file_path")) if (arguments or {}).get("file_path") else None,
            branch=branch,
            approval_grant_id=grant.grant_id,
            registry=self.registry,
        )

    def get_capability_matrix(self) -> Dict[str, Any]:
        """Returns the authoritative capability ceiling for each operational profile."""
        return {
            ExecutionProfile.AUTONOMOUS_SANDBOX.value: {
                "mode": "offline_unattended_self_improvement",
                "branch_isolation_required": True,
                "allowed_tools": sorted(self._AUTONOMOUS_ALLOWED_TOOLS),
                "hardware_actions": sorted(self._HARDWARE_ACTIONS_BY_PROFILE[ExecutionProfile.AUTONOMOUS_SANDBOX]),
                "thermal_guard_c": 82.0,
            },
            ExecutionProfile.OPERATOR_REALTIME.value: {
                "mode": "realtime_operational_execution",
                "branch_isolation_required": False,
                "allowed_tools": sorted(self._OPERATOR_REALTIME_TOOLS),
                "hardware_actions": sorted(self._HARDWARE_ACTIONS_BY_PROFILE[ExecutionProfile.OPERATOR_REALTIME]),
                "thermal_guard_c": 84.0,
            },
            ExecutionProfile.INTERACTIVE_ADMIN.value: {
                "mode": "interactive_admin_full_ceiling",
                "branch_isolation_required": False,
                "allowed_tools": ["*"],
                "hardware_actions": sorted(self._HARDWARE_ACTIONS_BY_PROFILE[ExecutionProfile.INTERACTIVE_ADMIN]),
                "thermal_guard_c": 86.0,
            },
        }

    def evaluate_role_capability_trust(
        self,
        profile: ExecutionProfile,
        tool_name: str,
        arguments: dict,
        workspace_root: str,
        task_id: str,
        action_id: str,
        current_branch: Optional[str] = None,
        gpu_temp_override_c: Optional[float] = None,
    ) -> Optional[TrustedExecutionContext]:
        """
        Evaluates full role-scoped capability ceilings across all three AZARK OS modes:
          - AUTONOMOUS_SANDBOX: delegates to strict isolated-branch fail-closed evaluator.
          - OPERATOR_REALTIME : unlocks real-time code, workspace, diagnostic, and bounded
                                hardware profile actions while enforcing workspace safety.
          - INTERACTIVE_ADMIN : unlocks full tool & hardware control ceiling under active
                                human-in-the-loop oversight while still blocking catastrophic wipes.
        """
        from pathlib import Path

        norm_tool = (tool_name or "").strip().lower()
        hw_action = str(arguments.get("action") or "").strip().lower()

        if profile == ExecutionProfile.AUTONOMOUS_SANDBOX:
            if norm_tool == "hardware_control" and hw_action not in self._HARDWARE_ACTIONS_BY_PROFILE[profile]:
                self.logger.warning(
                    "AUTONOMOUS_SANDBOX denied hardware_control action '%s'.", hw_action
                )
                return None
            return self.evaluate_autonomous_sandbox_trust(
                tool_name=tool_name,
                arguments=arguments,
                workspace_root=workspace_root,
                task_id=task_id,
                action_id=action_id,
                allowed_branch_prefixes=("azark/nightly-", "azark/bench-", "azark/mission-"),
                max_gpu_temp_c=82.0,
                current_branch=current_branch,
                gpu_temp_override_c=gpu_temp_override_c,
            )

        flat_strings = _flatten_policy_strings(arguments)
        if _NATIVE_POLICY_RS is not None:
            cmd_ok, cmd_reason = _NATIVE_POLICY_RS.scan_command_safety(flat_strings, profile.value)
            if not cmd_ok:
                self.logger.warning("PolicyGate[%s] blocked %s.", profile.value, cmd_reason)
                return None

            temp_c = (
                float(gpu_temp_override_c)
                if gpu_temp_override_c is not None
                else self._read_gpu_temperature_c()
            )
            target_path = arguments.get("file_path") or arguments.get("path") or arguments.get("directory")
            target_paths = [str(target_path)] if target_path else []
            ok, reason = _NATIVE_POLICY_RS.evaluate_role_policy(
                profile.value,
                tool_name or "",
                hw_action,
                flat_strings,
                target_paths,
                str(workspace_root),
                temp_c,
            )
            if not ok:
                self.logger.warning("PolicyGate[%s] denied: %s.", profile.value, reason)
                return None
        else:
            joined_args = " ".join(flat_strings).lower()
            if any(bad in joined_args for bad in self._CATASTROPHIC_COMMAND_PATTERNS):
                self.logger.warning("PolicyGate[%s] blocked catastrophic command pattern.", profile.value)
                return None

            max_temp = 84.0 if profile == ExecutionProfile.OPERATOR_REALTIME else 86.0
            temp_c = (
                float(gpu_temp_override_c)
                if gpu_temp_override_c is not None
                else self._read_gpu_temperature_c()
            )
            if temp_c is not None and temp_c >= max_temp and norm_tool != "hardware_control":
                self.logger.warning(
                    "PolicyGate[%s] thermal guard tripped (%.1fC >= %.1fC).",
                    profile.value,
                    temp_c,
                    max_temp,
                )
                return None

            if profile == ExecutionProfile.OPERATOR_REALTIME:
                if norm_tool not in self._OPERATOR_REALTIME_TOOLS:
                    self.logger.warning("OPERATOR_REALTIME denied tool '%s' (requires INTERACTIVE_ADMIN).", tool_name)
                    return None
                if norm_tool == "hardware_control" and hw_action not in self._HARDWARE_ACTIONS_BY_PROFILE[profile]:
                    self.logger.warning("OPERATOR_REALTIME denied hardware_control action '%s'.", hw_action)
                    return None

                target_path = arguments.get("file_path") or arguments.get("path") or arguments.get("directory")
                if target_path:
                    try:
                        ws = Path(workspace_root).resolve()
                        tgt = Path(target_path)
                        resolved = (ws / tgt).resolve() if not tgt.is_absolute() else tgt.resolve()
                        if not resolved.is_relative_to(ws):
                            self.logger.warning("OPERATOR_REALTIME blocked workspace escape: %s", resolved)
                            return None
                        if resolved.name in (".env", ".env.local") or ".git" in resolved.parts:
                            self.logger.warning("OPERATOR_REALTIME blocked protected file: %s", resolved)
                            return None
                    except Exception as exc:
                        self.logger.error("OPERATOR_REALTIME path validation failed: %s", exc)
                        return None

            elif profile == ExecutionProfile.INTERACTIVE_ADMIN:
                if norm_tool == "hardware_control" and hw_action and hw_action not in self._HARDWARE_ACTIONS_BY_PROFILE[profile]:
                    self.logger.warning("INTERACTIVE_ADMIN denied unrecognized hardware_control action '%s'.", hw_action)
                    return None

        fingerprint = generate_action_fingerprint(task_id, action_id, tool_name, arguments)
        source = (
            ApprovalSource.USER_CLI
            if profile == ExecutionProfile.INTERACTIVE_ADMIN
            else ApprovalSource.DASHBOARD_CONFIRMATION
        )
        grant = self.registry.issue_grant(
            tool_name=tool_name,
            task_id=task_id,
            action_id=action_id,
            fingerprint=fingerprint,
            source=source,
            ttl_seconds=900,
        )
        return TrustedExecutionContext(
            task_id=task_id,
            action_id=action_id,
            tool_name=tool_name,
            action_fingerprint=fingerprint,
            approval_grant_id=grant.grant_id,
            registry=self.registry,
        )
