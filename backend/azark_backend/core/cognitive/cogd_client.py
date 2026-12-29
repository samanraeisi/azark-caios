"""Fail-closed Python gRPC-over-UDS/loopback-TCP client for ``azark-cogd``.

Design invariants:
- Zero production mocks and zero fabricated activations/priors/scores.
- Strict fail-closed behavior: when ``azark-cogd`` is offline, unreachable,
  times out, or when optional ``grpcio``/``protobuf`` packages are absent,
  ``health_check()`` returns ``CogdStatus(available=False, reason=...)`` and
  all other RPC methods raise ``CogdUnavailableError``.
- Client-side pre-validation mirrors the Rust P0/P2 contract invariants
  (16-byte ``session_id``, non-empty provenance IDs, non-zero 32-byte
  ``evidence_sha256``, finite ``reward_signal`` in ``[-1.0, 1.0]``) and raises
  ``CogdValidationError`` before dispatching any RPC.
- Loopback-only TCP enforcement when ``AZARK_COGD_TCP_ADDR`` is configured.
- Bounded per-call deadlines (250ms default read, 500ms default write, or
  caller-supplied ``timeout_s`` override).
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Optional gRPC/protobuf transport (fail-closed if unavailable in environment).
_TRANSPORT_IMPORT_ERROR: str | None = None
try:
    import grpc  # type: ignore[import-untyped]

    from .proto import azark_cognitive_pb2 as _pb2
    from .proto import azark_cognitive_pb2_grpc as _pb2_grpc
except ImportError as exc:  # pragma: no cover - depends on optional runtime deps
    grpc = None  # type: ignore[assignment]
    _pb2 = None  # type: ignore[assignment]
    _pb2_grpc = None  # type: ignore[assignment]
    _TRANSPORT_IMPORT_ERROR = f"optional_grpc_transport_unavailable: {type(exc).__name__}"

ENV_COGD_SOCKET = "AZARK_COGD_SOCKET"
ENV_COGD_TCP_ADDR = "AZARK_COGD_TCP_ADDR"

DEFAULT_READ_TIMEOUT_S = 0.25
DEFAULT_WRITE_TIMEOUT_S = 0.50
DEFAULT_CONSOLIDATION_TIMEOUT_S = 5.0
DEFAULT_WINDOWS_TCP_ADDR = "127.0.0.1:50051"

CONSOLIDATION_STATUS_UNSPECIFIED = "UNSPECIFIED"
CONSOLIDATION_STATUS_SKIPPED_INSUFFICIENT_DATA = "SKIPPED_INSUFFICIENT_DATA"
CONSOLIDATION_STATUS_DRY_RUN_PASS = "DRY_RUN_PASS"
CONSOLIDATION_STATUS_DRY_RUN_REJECT = "DRY_RUN_REJECT"
CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED = "DENIED_FAIL_CLOSED"
CONSOLIDATION_STATUS_APPLIED = "APPLIED"
CONSOLIDATION_STATUS_ROLLED_BACK = "ROLLED_BACK"

_CONSOLIDATION_STATUS_MAP: dict[int, str] = {
    0: CONSOLIDATION_STATUS_UNSPECIFIED,
    1: CONSOLIDATION_STATUS_SKIPPED_INSUFFICIENT_DATA,
    2: CONSOLIDATION_STATUS_DRY_RUN_PASS,
    3: CONSOLIDATION_STATUS_DRY_RUN_REJECT,
    4: CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED,
    5: CONSOLIDATION_STATUS_APPLIED,
    6: CONSOLIDATION_STATUS_ROLLED_BACK,
}

SESSION_ID_LEN = 16
DIGEST256_LEN = 32
ZERO_DIGEST256 = b"\x00" * DIGEST256_LEN

GRAPH_DOMAIN_KNOWLEDGE_GRAPH_REF = 1
GRAPH_DOMAIN_COGNITIVE_GRAPH = 2
GRAPH_DOMAIN_WORKFLOW_GRAPH_REF = 3
_VALID_GRAPH_DOMAINS = (
    GRAPH_DOMAIN_KNOWLEDGE_GRAPH_REF,
    GRAPH_DOMAIN_COGNITIVE_GRAPH,
    GRAPH_DOMAIN_WORKFLOW_GRAPH_REF,
)


class CogdError(RuntimeError):
    """Base error for ``azark-cogd`` client failures."""


class CogdUnavailableError(CogdError):
    """Raised when ``azark-cogd`` or optional gRPC transport is unavailable."""


class CogdValidationError(ValueError):
    """Raised when request parameters violate P0/P2 cognitive invariants."""


@dataclass(frozen=True)
class CogdStatus:
    """Honest liveness and metadata snapshot for ``azark-cogd``."""

    available: bool
    transport: str
    endpoint: str
    graph_version: int | None = None
    graph_digest: str | None = None
    active_sessions: int | None = None
    read_only_advisory: bool = True
    baseline_vram_mb: int = 0
    reason: str = ""
    engine_version: str = ""
    protocol_version: str = ""


@dataclass(frozen=True)
class CogdMemoryPrior:
    """Read-only advisory prior returned by ``azark-cogd``."""

    prior_id: str
    domain: int
    target_node: int
    score: float
    source_digest: bytes
    source_digest_hex: str
    summary: str
    read_only_advisory: bool = True


@dataclass(frozen=True)
class CogdWaveResult:
    """Bounded wave execution result from ``azark-cogd``."""

    session_id: bytes
    trace_id: str
    steps_executed: int
    activated_node_ids: list[int]
    output_payload: dict[str, Any]
    state_digest_hex: str
    node_scores: list[float]
    panicked_nodes: list[int]
    budget_exhausted: bool
    budget_exhaustion_reason: str | None
    estimated_memory_bytes: int
    elapsed_us: int
    graph_version: int


@dataclass(frozen=True)
class CogdResetResult:
    """Result of clearing a single session's working memory."""

    cleared: bool
    sessions_affected: int


@dataclass(frozen=True)
class CogdAppliedUpdate:
    """Provenance-bearing synaptic update applied by a verified outcome commit."""

    update_id: str
    synapse_id: int
    delta_weight: float
    new_weight: float
    new_confidence: float
    receipt_evidence_sha256: bytes
    provenance_sha256: bytes
    version: int


@dataclass(frozen=True)
class CogdCommitResult:
    """Result of ``CommitVerifiedOutcome``."""

    accepted: bool
    applied_updates: list[CogdAppliedUpdate]
    new_graph_version: int
    rejection_reason: str


@dataclass(frozen=True)
class CogdSnapshotResult:
    """Result of ``CreateSnapshot``."""

    snapshot_id: str
    graph_version: int
    snapshot_sha256: bytes
    snapshot_sha256_hex: str


@dataclass(frozen=True)
class CogdRollbackResult:
    """Result of ``RollbackSnapshot``."""

    rolled_back: bool
    restored_graph_version: int


@dataclass(frozen=True)
class CogdConsolidationReceipt:
    """Capability-free provenance receipt emitted by ``RunConsolidation``."""

    receipt_id: str
    version_before: int
    version_after: int
    policy_clearance_id: str
    reason: str
    status: str
    receipts_analyzed: int
    pruned_edges: int
    stabilized_edges: int
    baseline_score: float
    candidate_score: float
    regression_delta: float
    structural_invariants_ok: bool
    rollback_verified: bool
    pre_state_digest_hex: str
    post_state_digest_hex: str
    provenance_chain_head_hex: str
    consolidated_at_unix_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "version_before": self.version_before,
            "version_after": self.version_after,
            "policy_clearance_id": self.policy_clearance_id,
            "reason": self.reason,
            "status": self.status,
            "receipts_analyzed": self.receipts_analyzed,
            "pruned_edges": self.pruned_edges,
            "stabilized_edges": self.stabilized_edges,
            "baseline_score": self.baseline_score,
            "candidate_score": self.candidate_score,
            "regression_delta": self.regression_delta,
            "structural_invariants_ok": self.structural_invariants_ok,
            "rollback_verified": self.rollback_verified,
            "pre_state_digest_hex": self.pre_state_digest_hex,
            "post_state_digest_hex": self.post_state_digest_hex,
            "provenance_chain_head_hex": self.provenance_chain_head_hex,
            "consolidated_at_unix_ms": self.consolidated_at_unix_ms,
        }


@dataclass(frozen=True)
class CogdConsolidationResult:
    """Result of ``RunConsolidation``."""

    status: str
    applied: bool
    dry_run: bool
    version_before: int
    version_after: int
    receipts_analyzed: int
    pruned_edges: int
    stabilized_edges: int
    baseline_score: float
    candidate_score: float
    regression_delta: float
    structural_invariants_ok: bool
    rollback_verified: bool
    rejection_reason: str
    pre_state_digest_hex: str
    post_state_digest_hex: str
    receipt: CogdConsolidationReceipt | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "applied": self.applied,
            "dry_run": self.dry_run,
            "version_before": self.version_before,
            "version_after": self.version_after,
            "receipts_analyzed": self.receipts_analyzed,
            "pruned_edges": self.pruned_edges,
            "stabilized_edges": self.stabilized_edges,
            "baseline_score": self.baseline_score,
            "candidate_score": self.candidate_score,
            "regression_delta": self.regression_delta,
            "structural_invariants_ok": self.structural_invariants_ok,
            "rollback_verified": self.rollback_verified,
            "rejection_reason": self.rejection_reason,
            "pre_state_digest_hex": self.pre_state_digest_hex,
            "post_state_digest_hex": self.post_state_digest_hex,
            "receipt": self.receipt.to_dict() if self.receipt is not None else None,
        }


def is_transport_available() -> bool:
    """Return True when ``grpcio`` and protobuf definitions are importable."""
    return grpc is not None and _pb2 is not None and _pb2_grpc is not None


def default_socket_path() -> Path:
    """Resolve the default per-user Unix socket path with zero hardcoded home dirs."""
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg_runtime:
        return Path(xdg_runtime) / "azark-core" / "azark-cogd.sock"
    return Path(tempfile.gettempdir()) / "azark-core" / "azark-cogd.sock"


def _validate_loopback_tcp_addr(addr: str) -> str:
    raw = addr.strip()
    if not raw:
        raise CogdValidationError("tcp_addr must not be empty")
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1 or end + 2 >= len(raw) or raw[end + 1] != ":":
            raise CogdValidationError(f"invalid IPv6 tcp_addr: {raw!r}")
        host = raw[1:end]
        port_str = raw[end + 2 :]
    else:
        if raw.count(":") != 1:
            raise CogdValidationError(f"invalid tcp_addr (expected host:port): {raw!r}")
        host, port_str = raw.rsplit(":", 1)
    try:
        port = int(port_str)
    except ValueError as exc:
        raise CogdValidationError(f"invalid port in tcp_addr: {raw!r}") from exc
    if not (1 <= port <= 65535):
        raise CogdValidationError(f"tcp_addr port out of range [1, 65535]: {port}")

    if host.lower() != "localhost":
        try:
            ip = ipaddress.ip_address(host)
        except ValueError as exc:
            raise CogdValidationError(
                f"AZARK_COGD_TCP_ADDR must be a loopback address, got {host!r}"
            ) from exc
        if not ip.is_loopback:
            raise CogdValidationError(
                f"AZARK_COGD_TCP_ADDR must be loopback-only, got non-loopback {host!r}"
            )
    return raw


def resolve_endpoint(
    socket_path: str | Path | None = None,
    tcp_addr: str | None = None,
) -> tuple[str, str]:
    """Return ``(transport, endpoint)`` honoring explicit args and env vars."""
    if tcp_addr is not None:
        return ("tcp", _validate_loopback_tcp_addr(tcp_addr))
    if socket_path is not None:
        raw_sock = str(socket_path).strip()
        if not raw_sock:
            raise CogdValidationError("socket_path must not be empty")
        return ("uds", str(Path(raw_sock).expanduser()))

    env_tcp = os.environ.get(ENV_COGD_TCP_ADDR, "").strip()
    if env_tcp:
        return ("tcp", _validate_loopback_tcp_addr(env_tcp))

    env_sock = os.environ.get(ENV_COGD_SOCKET, "").strip()
    if env_sock:
        return ("uds", str(Path(env_sock).expanduser()))

    if os.name == "nt":
        return ("tcp", DEFAULT_WINDOWS_TCP_ADDR)
    return ("uds", str(default_socket_path()))


def _require_timeout(timeout_s: float | None, default_s: float) -> float:
    value = default_s if timeout_s is None else timeout_s
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CogdValidationError("timeout_s must be a positive finite number")
    fval = float(value)
    if not math.isfinite(fval) or fval <= 0.0:
        raise CogdValidationError("timeout_s must be a positive finite number")
    return fval


def _require_bytes(value: bytes | bytearray | memoryview, expected_len: int, field: str) -> bytes:
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise CogdValidationError(f"{field} must be bytes of length {expected_len}")
    raw = bytes(value)
    if len(raw) != expected_len:
        raise CogdValidationError(f"{field} must be exactly {expected_len} bytes, got {len(raw)}")
    return raw


def _require_non_empty_str(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CogdValidationError(f"{field} must be a non-empty string")
    return value


def _require_non_neg_int(value: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CogdValidationError(f"{field} must be a non-negative integer")
    return value


def _require_finite_float(value: float, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CogdValidationError(f"{field} must be a finite number")
    fval = float(value)
    if not math.isfinite(fval):
        raise CogdValidationError(f"{field} must be finite, got {value!r}")
    return fval


def _validate_receipt(
    *,
    receipt_id: str,
    session_id: bytes | bytearray | memoryview,
    trace_id: str,
    reward_signal: float,
    verifier_id: str,
    evidence_sha256: bytes | bytearray | memoryview,
    policy_clearance_id: str,
    verified_at_unix_ms: int | None,
) -> tuple[str, bytes, str, float, str, bytes, str, int]:
    rid = _require_non_empty_str(receipt_id, "receipt_id")
    sid = _require_bytes(session_id, SESSION_ID_LEN, "session_id")
    tid = _require_non_empty_str(trace_id, "trace_id")
    vid = _require_non_empty_str(verifier_id, "verifier_id")
    cid = _require_non_empty_str(policy_clearance_id, "policy_clearance_id")
    digest = _require_bytes(evidence_sha256, DIGEST256_LEN, "evidence_sha256")
    if digest == ZERO_DIGEST256:
        raise CogdValidationError("evidence_sha256 must not be all zeros")
    reward = _require_finite_float(reward_signal, "reward_signal")
    if not (-1.0 <= reward <= 1.0):
        raise CogdValidationError(f"reward_signal must be within [-1.0, 1.0], got {reward}")
    ts_ms = (
        int(time.time() * 1000)
        if verified_at_unix_ms is None
        else _require_non_neg_int(verified_at_unix_ms, "verified_at_unix_ms")
    )
    return (rid, sid, tid, reward, vid, digest, cid, ts_ms)


def _validate_prior_item(prior: CogdMemoryPrior | Mapping[str, Any]) -> Any:
    if isinstance(prior, CogdMemoryPrior):
        prior_id = prior.prior_id
        domain = prior.domain
        target_node = prior.target_node
        score = prior.score
        source_digest = prior.source_digest
        summary = prior.summary
        read_only = prior.read_only_advisory
    elif isinstance(prior, Mapping):
        prior_id = prior.get("prior_id", "")
        domain = prior.get("domain", GRAPH_DOMAIN_COGNITIVE_GRAPH)
        target_node = prior.get("target_node", 0)
        score = prior.get("score", 0.0)
        source_digest = prior.get("source_digest", b"")
        summary = prior.get("summary", "")
        read_only = prior.get("read_only_advisory", True)
    else:
        raise CogdValidationError("advisory_priors entries must be CogdMemoryPrior or mapping")

    if read_only is not True:
        raise CogdValidationError("MemoryPrior.read_only_advisory must be True")
    pid = _require_non_empty_str(prior_id, "prior_id")
    if domain not in _VALID_GRAPH_DOMAINS:
        raise CogdValidationError(f"invalid MemoryPrior.domain: {domain!r}")
    node = _require_non_neg_int(target_node, "target_node")
    fscore = _require_finite_float(score, "score")
    if not (0.0 <= fscore <= 1.0):
        raise CogdValidationError(f"MemoryPrior.score must be within [0.0, 1.0], got {fscore}")
    digest = _require_bytes(source_digest, DIGEST256_LEN, "source_digest")
    if not isinstance(summary, str):
        raise CogdValidationError("MemoryPrior.summary must be a string")

    return _pb2.MemoryPrior(
        prior_id=pid,
        domain=domain,
        target_node=node,
        score=fscore,
        source_digest=digest,
        summary=summary,
        read_only_advisory=True,
    )


def _format_rpc_error(exc: Any) -> str:
    code = exc.code().name if hasattr(exc, "code") else "UNKNOWN"
    details = exc.details() if hasattr(exc, "details") else str(exc)
    details_clean = str(details or "").strip()
    if details_clean:
        return f"{code}: {details_clean}"
    return code


class CogdClient:
    """Thread-safe, fail-closed gRPC client for the Rust ``azark-cogd`` daemon."""

    def __init__(
        self,
        socket_path: str | Path | None = None,
        tcp_addr: str | None = None,
        read_timeout_s: float = DEFAULT_READ_TIMEOUT_S,
        write_timeout_s: float = DEFAULT_WRITE_TIMEOUT_S,
    ) -> None:
        self._transport, self._endpoint = resolve_endpoint(
            socket_path=socket_path, tcp_addr=tcp_addr
        )
        self._read_timeout_s = _require_timeout(read_timeout_s, DEFAULT_READ_TIMEOUT_S)
        self._write_timeout_s = _require_timeout(write_timeout_s, DEFAULT_WRITE_TIMEOUT_S)
        self._lock = threading.Lock()
        self._channel: Any = None
        self._stub: Any = None

    @property
    def transport(self) -> str:
        return self._transport

    @property
    def endpoint(self) -> str:
        return self._endpoint

    def _grpc_target(self) -> str:
        if self._transport == "uds":
            sock_path = Path(self._endpoint)
            if sock_path.is_absolute():
                return f"unix://{sock_path}"
            return f"unix://{sock_path.resolve()}"
        return self._endpoint

    def _ensure_transport(self) -> None:
        if not is_transport_available():
            raise CogdUnavailableError(
                _TRANSPORT_IMPORT_ERROR or "optional_grpc_transport_unavailable"
            )
        if self._transport == "uds" and not Path(self._endpoint).exists():
            self.close()
            raise CogdUnavailableError(f"socket_not_found: {self._endpoint}")

    def _get_stub(self) -> Any:
        self._ensure_transport()
        with self._lock:
            if self._stub is None:
                options = [
                    ("grpc.enable_http_proxy", 0),
                    ("grpc.default_authority", "localhost"),
                    ("grpc.max_receive_message_length", 4 * 1024 * 1024),
                    ("grpc.max_send_message_length", 4 * 1024 * 1024),
                ]
                self._channel = grpc.insecure_channel(self._grpc_target(), options=options)
                self._stub = _pb2_grpc.CognitiveEngineServiceStub(self._channel)
            return self._stub

    def close(self) -> None:
        """Close the cached gRPC channel if open."""
        with self._lock:
            channel = self._channel
            self._channel = None
            self._stub = None
        if channel is not None:
            try:
                channel.close()
            except Exception:  # noqa: BLE001, S110 - best-effort channel cleanup on shutdown
                pass

    def _translate_rpc_error(self, exc: Any) -> CogdError | CogdValidationError:
        code_obj = exc.code() if hasattr(exc, "code") else None
        msg = _format_rpc_error(exc)
        if grpc is not None and code_obj in (
            grpc.StatusCode.INVALID_ARGUMENT,
            grpc.StatusCode.FAILED_PRECONDITION,
            grpc.StatusCode.NOT_FOUND,
        ):
            return CogdValidationError(msg)
        if grpc is not None and code_obj in (
            grpc.StatusCode.UNAVAILABLE,
            grpc.StatusCode.DEADLINE_EXCEEDED,
            grpc.StatusCode.INTERNAL,
        ):
            self.close()
        return CogdUnavailableError(msg)

    def health_check(self, *, timeout_s: float | None = None) -> CogdStatus:
        """Check ``azark-cogd`` liveness without raising on offline/timeout."""
        timeout = _require_timeout(timeout_s, self._read_timeout_s)
        if not is_transport_available():
            return CogdStatus(
                available=False,
                transport="unavailable",
                endpoint=self._endpoint,
                read_only_advisory=True,
                baseline_vram_mb=0,
                reason=_TRANSPORT_IMPORT_ERROR or "optional_grpc_transport_unavailable",
            )
        if self._transport == "uds" and not Path(self._endpoint).exists():
            self.close()
            return CogdStatus(
                available=False,
                transport=self._transport,
                endpoint=self._endpoint,
                read_only_advisory=True,
                baseline_vram_mb=0,
                reason="socket_not_found",
            )
        try:
            stub = self._get_stub()
            resp = stub.HealthCheck(_pb2.HealthCheckRequest(), timeout=timeout)
        except CogdUnavailableError as exc:
            return CogdStatus(
                available=False,
                transport=self._transport,
                endpoint=self._endpoint,
                read_only_advisory=True,
                baseline_vram_mb=0,
                reason=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - translate rpc/transport errors fail-closed
            if grpc is not None and isinstance(exc, grpc.RpcError):
                code_name = exc.code().name if hasattr(exc, "code") else "RPC_ERROR"
                if exc.code() in (
                    grpc.StatusCode.UNAVAILABLE,
                    grpc.StatusCode.DEADLINE_EXCEEDED,
                ):
                    self.close()
                return CogdStatus(
                    available=False,
                    transport=self._transport,
                    endpoint=self._endpoint,
                    read_only_advisory=True,
                    baseline_vram_mb=0,
                    reason=_format_rpc_error(exc) or code_name,
                )
            self.close()
            return CogdStatus(
                available=False,
                transport=self._transport,
                endpoint=self._endpoint,
                read_only_advisory=True,
                baseline_vram_mb=0,
                reason=f"health_check_error: {type(exc).__name__}",
            )

        is_ok = str(resp.status).strip().lower() == "ok"
        return CogdStatus(
            available=is_ok,
            transport=self._transport,
            endpoint=self._endpoint,
            graph_version=int(resp.graph_version),
            graph_digest=None,
            active_sessions=None,
            read_only_advisory=True,
            baseline_vram_mb=0,
            reason="" if is_ok else f"unexpected_status: {resp.status}",
            engine_version=str(resp.engine_version),
            protocol_version=str(resp.protocol_version),
        )

    def execute_wave(
        self,
        session_id: bytes,
        trace_id: str,
        entry_node_id: int = 0,
        input_vector: Sequence[float] | None = None,
        resource_budget: Mapping[str, int] | None = None,
        advisory_priors: Sequence[CogdMemoryPrior | Mapping[str, Any]] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> CogdWaveResult:
        """Execute a bounded cognitive wave on ``azark-cogd``."""
        timeout = _require_timeout(timeout_s, self._read_timeout_s)
        sid = _require_bytes(session_id, SESSION_ID_LEN, "session_id")
        tid = _require_non_empty_str(trace_id, "trace_id")
        entry = _require_non_neg_int(entry_node_id, "entry_node_id")

        payload_bytes = b""
        if input_vector is not None:
            vec = [_require_finite_float(v, "input_vector[]") for v in input_vector]
            payload_bytes = json.dumps({"input_vector": vec}, separators=(",", ":")).encode("utf-8")

        budget_msg = None
        if resource_budget is not None:
            if not isinstance(resource_budget, Mapping):
                raise CogdValidationError("resource_budget must be a mapping")
            budget_fields = {
                key: _require_non_neg_int(resource_budget[key], f"resource_budget.{key}")
                for key in (
                    "max_wall_time_ms",
                    "max_wave_steps",
                    "max_active_nodes",
                    "max_tokens",
                    "max_memory_mib",
                )
                if key in resource_budget
            }
            if is_transport_available():
                budget_msg = _pb2.ResourceBudget(**budget_fields)

        if advisory_priors is not None and not isinstance(advisory_priors, Sequence):
            raise CogdValidationError("advisory_priors must be a sequence")

        # Validate advisory priors even before checking transport availability.
        if advisory_priors and not is_transport_available():
            for p in advisory_priors:
                if isinstance(p, CogdMemoryPrior):
                    if p.read_only_advisory is not True:
                        raise CogdValidationError("MemoryPrior.read_only_advisory must be True")
                    _require_non_empty_str(p.prior_id, "prior_id")
                    _require_bytes(p.source_digest, DIGEST256_LEN, "source_digest")
                    score = _require_finite_float(p.score, "score")
                    if not (0.0 <= score <= 1.0):
                        raise CogdValidationError(
                            f"MemoryPrior.score must be within [0.0, 1.0], got {score}"
                        )
                elif isinstance(p, Mapping):
                    if p.get("read_only_advisory", True) is not True:
                        raise CogdValidationError("MemoryPrior.read_only_advisory must be True")
                    _require_non_empty_str(p.get("prior_id", ""), "prior_id")
                    _require_bytes(p.get("source_digest", b""), DIGEST256_LEN, "source_digest")
                    score = _require_finite_float(p.get("score", 0.0), "score")
                    if not (0.0 <= score <= 1.0):
                        raise CogdValidationError(
                            f"MemoryPrior.score must be within [0.0, 1.0], got {score}"
                        )
                else:
                    raise CogdValidationError(
                        "advisory_priors entries must be CogdMemoryPrior or mapping"
                    )

        stub = self._get_stub()
        prior_msgs = [_validate_prior_item(p) for p in (advisory_priors or ())]

        req = _pb2.ExecuteWaveRequest(
            session_id=sid,
            trace_id=tid,
            entry_node_id=entry,
            input_payload_json=payload_bytes,
            resource_budget=budget_msg,
            advisory_priors=prior_msgs,
        )
        try:
            resp = stub.ExecuteWave(req, timeout=timeout)
        except Exception as exc:
            if grpc is not None and isinstance(exc, grpc.RpcError):
                raise self._translate_rpc_error(exc) from exc
            raise CogdUnavailableError(f"execute_wave_failed: {type(exc).__name__}") from exc

        output_payload: dict[str, Any] = {}
        if resp.output_payload_json:
            try:
                decoded = json.loads(resp.output_payload_json.decode("utf-8"))
                if not isinstance(decoded, dict):
                    raise TypeError("output_payload_json must decode to an object")
                output_payload = decoded
            except Exception as exc:
                raise CogdUnavailableError(f"invalid_wave_output_payload: {exc}") from exc

        raw_scores = output_payload.get("node_scores", [])
        if not isinstance(raw_scores, list):
            raise CogdUnavailableError("invalid_wave_output_payload: node_scores must be a list")
        node_scores: list[float] = []
        for item in raw_scores:
            fval = float(item)
            if not math.isfinite(fval):
                raise CogdUnavailableError("invalid_wave_output_payload: non-finite node_score")
            node_scores.append(fval)

        panicked_raw = output_payload.get("panicked_nodes", [])
        panicked_nodes = [int(n) for n in panicked_raw] if isinstance(panicked_raw, list) else []

        return CogdWaveResult(
            session_id=bytes(resp.session_id),
            trace_id=str(resp.trace_id),
            steps_executed=int(resp.steps_executed),
            activated_node_ids=[int(n) for n in resp.activated_node_ids],
            output_payload=output_payload,
            state_digest_hex=str(output_payload.get("state_digest_hex", "")),
            node_scores=node_scores,
            panicked_nodes=panicked_nodes,
            budget_exhausted=bool(resp.budget_exhausted),
            budget_exhaustion_reason=output_payload.get("budget_exhaustion_reason"),
            estimated_memory_bytes=int(output_payload.get("estimated_memory_bytes", 0)),
            elapsed_us=int(output_payload.get("elapsed_us", 0)),
            graph_version=int(resp.graph_version),
        )

    def query_memory_prior(
        self,
        session_id: bytes,
        query_text: str,
        target_node_id: int = 0,
        source_domain: int = GRAPH_DOMAIN_COGNITIVE_GRAPH,
        max_priors: int = 4,
        *,
        timeout_s: float | None = None,
    ) -> list[CogdMemoryPrior]:
        """Query read-only advisory memory priors scoped to a single session."""
        timeout = _require_timeout(timeout_s, self._read_timeout_s)
        sid = _require_bytes(session_id, SESSION_ID_LEN, "session_id")
        if not isinstance(query_text, str):
            raise CogdValidationError("query_text must be a string")
        node_id = _require_non_neg_int(target_node_id, "target_node_id")
        if source_domain not in _VALID_GRAPH_DOMAINS:
            raise CogdValidationError(f"invalid source_domain: {source_domain!r}")
        if isinstance(max_priors, bool) or not isinstance(max_priors, int) or max_priors <= 0:
            raise CogdValidationError("max_priors must be a positive integer")

        stub = self._get_stub()
        req = _pb2.QueryMemoryPriorRequest(
            session_id=sid,
            source_domain=source_domain,
            target_node_id=node_id,
            query_text=query_text,
            max_priors=max_priors,
        )
        try:
            resp = stub.QueryMemoryPrior(req, timeout=timeout)
        except Exception as exc:
            if grpc is not None and isinstance(exc, grpc.RpcError):
                raise self._translate_rpc_error(exc) from exc
            raise CogdUnavailableError(f"query_memory_prior_failed: {type(exc).__name__}") from exc

        priors: list[CogdMemoryPrior] = []
        for p in resp.priors:
            if not p.read_only_advisory:
                raise CogdUnavailableError("daemon violated read_only_advisory invariant")
            digest = bytes(p.source_digest)
            priors.append(
                CogdMemoryPrior(
                    prior_id=str(p.prior_id),
                    domain=int(p.domain),
                    target_node=int(p.target_node),
                    score=float(p.score),
                    source_digest=digest,
                    source_digest_hex=digest.hex(),
                    summary=str(p.summary),
                    read_only_advisory=True,
                )
            )
        return priors

    def reset_session_memory(
        self,
        session_id: bytes,
        reason: str = "reset",
        *,
        timeout_s: float | None = None,
    ) -> CogdResetResult:
        """Clear working memory for a single 16-byte session ID."""
        timeout = _require_timeout(timeout_s, self._read_timeout_s)
        sid = _require_bytes(session_id, SESSION_ID_LEN, "session_id")
        if not isinstance(reason, str):
            raise CogdValidationError("reason must be a string")

        stub = self._get_stub()
        req = _pb2.ResetSessionMemoryRequest(session_id=sid, reason=reason)
        try:
            resp = stub.ResetSessionMemory(req, timeout=timeout)
        except Exception as exc:
            if grpc is not None and isinstance(exc, grpc.RpcError):
                raise self._translate_rpc_error(exc) from exc
            raise CogdUnavailableError(
                f"reset_session_memory_failed: {type(exc).__name__}"
            ) from exc

        return CogdResetResult(
            cleared=bool(resp.cleared),
            sessions_affected=int(resp.sessions_affected),
        )

    def commit_verified_outcome(
        self,
        receipt_id: str,
        session_id: bytes,
        trace_id: str,
        reward_signal: float,
        verifier_id: str,
        evidence_sha256: bytes,
        policy_clearance_id: str,
        verified_at_unix_ms: int | None = None,
        proposed_synapse_ids: Sequence[int] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> CogdCommitResult:
        """Commit a verified plasticity outcome receipt (fail-closed pre-validated)."""
        timeout = _require_timeout(timeout_s, self._write_timeout_s)
        rid, sid, tid, reward, vid, digest, cid, ts_ms = _validate_receipt(
            receipt_id=receipt_id,
            session_id=session_id,
            trace_id=trace_id,
            reward_signal=reward_signal,
            verifier_id=verifier_id,
            evidence_sha256=evidence_sha256,
            policy_clearance_id=policy_clearance_id,
            verified_at_unix_ms=verified_at_unix_ms,
        )
        syn_ids: list[int] = []
        if proposed_synapse_ids is not None:
            for syn_id in proposed_synapse_ids:
                syn_ids.append(_require_non_neg_int(syn_id, "proposed_synapse_ids[]"))

        stub = self._get_stub()
        receipt_msg = _pb2.VerifiedOutcomeReceipt(
            receipt_id=rid,
            session_id=sid,
            trace_id=tid,
            reward_signal=reward,
            verifier_id=vid,
            evidence_sha256=digest,
            policy_clearance_id=cid,
            verified_at_unix_ms=ts_ms,
        )
        proposed_msgs = [_pb2.LearningUpdate(synapse_id=s) for s in syn_ids]
        req = _pb2.CommitVerifiedOutcomeRequest(
            receipt=receipt_msg,
            proposed_updates=proposed_msgs,
        )
        try:
            resp = stub.CommitVerifiedOutcome(req, timeout=timeout)
        except Exception as exc:
            if grpc is not None and isinstance(exc, grpc.RpcError):
                raise self._translate_rpc_error(exc) from exc
            raise CogdUnavailableError(
                f"commit_verified_outcome_failed: {type(exc).__name__}"
            ) from exc

        applied = [
            CogdAppliedUpdate(
                update_id=str(u.update_id),
                synapse_id=int(u.synapse_id),
                delta_weight=float(u.delta_weight),
                new_weight=float(u.new_weight),
                new_confidence=float(u.new_confidence),
                receipt_evidence_sha256=bytes(u.receipt_evidence_sha256),
                provenance_sha256=bytes(u.provenance_sha256),
                version=int(u.version),
            )
            for u in resp.applied_updates
        ]
        return CogdCommitResult(
            accepted=bool(resp.accepted),
            applied_updates=applied,
            new_graph_version=int(resp.new_graph_version),
            rejection_reason=str(resp.rejection_reason),
        )

    def create_snapshot(
        self,
        snapshot_label: str,
        reason: str = "",
        *,
        timeout_s: float | None = None,
    ) -> CogdSnapshotResult:
        """Persist a checksummed graph snapshot in ``azark-cogd``'s redb store."""
        timeout = _require_timeout(timeout_s, self._write_timeout_s)
        label = _require_non_empty_str(snapshot_label, "snapshot_label")
        if not isinstance(reason, str):
            raise CogdValidationError("reason must be a string")

        stub = self._get_stub()
        req = _pb2.CreateSnapshotRequest(snapshot_label=label, reason=reason)
        try:
            resp = stub.CreateSnapshot(req, timeout=timeout)
        except Exception as exc:
            if grpc is not None and isinstance(exc, grpc.RpcError):
                raise self._translate_rpc_error(exc) from exc
            raise CogdUnavailableError(f"create_snapshot_failed: {type(exc).__name__}") from exc

        digest = bytes(resp.snapshot_sha256)
        return CogdSnapshotResult(
            snapshot_id=str(resp.snapshot_id),
            graph_version=int(resp.graph_version),
            snapshot_sha256=digest,
            snapshot_sha256_hex=digest.hex(),
        )

    def rollback_snapshot(
        self,
        snapshot_id: str,
        reason: str = "",
        *,
        timeout_s: float | None = None,
    ) -> CogdRollbackResult:
        """Roll back ``azark-cogd`` to a snapshot ID or ``version:<N>``."""
        timeout = _require_timeout(timeout_s, self._write_timeout_s)
        sid = _require_non_empty_str(snapshot_id, "snapshot_id")
        if not isinstance(reason, str):
            raise CogdValidationError("reason must be a string")

        stub = self._get_stub()
        req = _pb2.RollbackSnapshotRequest(snapshot_id=sid, reason=reason)
        try:
            resp = stub.RollbackSnapshot(req, timeout=timeout)
        except Exception as exc:
            if grpc is not None and isinstance(exc, grpc.RpcError):
                raise self._translate_rpc_error(exc) from exc
            raise CogdUnavailableError(f"rollback_snapshot_failed: {type(exc).__name__}") from exc

        return CogdRollbackResult(
            rolled_back=bool(resp.rolled_back),
            restored_graph_version=int(resp.restored_graph_version),
        )

    def run_consolidation(
        self,
        *,
        dry_run: bool = True,
        min_verified_receipts: int = 3,
        decay_factor: float = 0.05,
        prune_epsilon: float = 0.05,
        max_allowed_regression: float = 0.0,
        policy_clearance_id: str = "",
        reason: str = "",
        force_reject_for_test: bool = False,
        timeout_s: float | None = None,
    ) -> CogdConsolidationResult:
        """Invoke ``RunConsolidation`` on ``azark-cogd`` with bounded timeout.

        Defaults strictly to ``dry_run=True``. Empty ``policy_clearance_id`` is
        permitted here so callers can explicitly verify the daemon's own
        ``DENIED_FAIL_CLOSED`` enforcement; higher-level runners and HTTP
        routes reject missing clearance client-side before invoking this RPC.
        """
        timeout = _require_timeout(timeout_s, DEFAULT_CONSOLIDATION_TIMEOUT_S)
        if not isinstance(dry_run, bool):
            raise CogdValidationError("dry_run must be a boolean")
        if not isinstance(force_reject_for_test, bool):
            raise CogdValidationError("force_reject_for_test must be a boolean")
        min_receipts = _require_non_neg_int(min_verified_receipts, "min_verified_receipts")
        decay = _require_finite_float(decay_factor, "decay_factor")
        if not (0.0 <= decay <= 1.0):
            raise CogdValidationError(f"decay_factor must be within [0.0, 1.0], got {decay}")
        epsilon = _require_finite_float(prune_epsilon, "prune_epsilon")
        if epsilon < 0.0:
            raise CogdValidationError(f"prune_epsilon must be >= 0.0, got {epsilon}")
        max_reg = _require_finite_float(max_allowed_regression, "max_allowed_regression")
        if max_reg < 0.0:
            raise CogdValidationError(
                f"max_allowed_regression must be >= 0.0, got {max_reg}"
            )
        if not isinstance(policy_clearance_id, str):
            raise CogdValidationError("policy_clearance_id must be a string")
        if not isinstance(reason, str):
            raise CogdValidationError("reason must be a string")

        stub = self._get_stub()
        req = _pb2.ConsolidationRequest(
            dry_run=dry_run,
            min_verified_receipts=min_receipts,
            decay_factor=decay,
            prune_epsilon=epsilon,
            max_allowed_regression=max_reg,
            policy_clearance_id=policy_clearance_id,
            reason=reason,
            force_reject_for_test=force_reject_for_test,
        )
        try:
            resp = stub.RunConsolidation(req, timeout=timeout)
        except Exception as exc:
            if grpc is not None and isinstance(exc, grpc.RpcError):
                raise self._translate_rpc_error(exc) from exc
            raise CogdUnavailableError(
                f"run_consolidation_failed: {type(exc).__name__}"
            ) from exc

        status_str = _CONSOLIDATION_STATUS_MAP.get(
            int(resp.status), CONSOLIDATION_STATUS_UNSPECIFIED
        )
        receipt: CogdConsolidationReceipt | None = None
        if resp.HasField("receipt"):
            r = resp.receipt
            receipt_status = _CONSOLIDATION_STATUS_MAP.get(
                int(r.status), CONSOLIDATION_STATUS_UNSPECIFIED
            )
            receipt = CogdConsolidationReceipt(
                receipt_id=str(r.receipt_id),
                version_before=int(r.version_before),
                version_after=int(r.version_after),
                policy_clearance_id=str(r.policy_clearance_id),
                reason=str(r.reason),
                status=receipt_status,
                receipts_analyzed=int(r.receipts_analyzed),
                pruned_edges=int(r.pruned_edges),
                stabilized_edges=int(r.stabilized_edges),
                baseline_score=float(r.baseline_score),
                candidate_score=float(r.candidate_score),
                regression_delta=float(r.regression_delta),
                structural_invariants_ok=bool(r.structural_invariants_ok),
                rollback_verified=bool(r.rollback_verified),
                pre_state_digest_hex=bytes(r.pre_state_digest).hex(),
                post_state_digest_hex=bytes(r.post_state_digest).hex(),
                provenance_chain_head_hex=bytes(r.provenance_chain_head).hex(),
                consolidated_at_unix_ms=int(r.consolidated_at_unix_ms),
            )

        return CogdConsolidationResult(
            status=status_str,
            applied=bool(resp.applied),
            dry_run=bool(resp.dry_run),
            version_before=int(resp.version_before),
            version_after=int(resp.version_after),
            receipts_analyzed=int(resp.receipts_analyzed),
            pruned_edges=int(resp.pruned_edges),
            stabilized_edges=int(resp.stabilized_edges),
            baseline_score=float(resp.baseline_score),
            candidate_score=float(resp.candidate_score),
            regression_delta=float(resp.regression_delta),
            structural_invariants_ok=bool(resp.structural_invariants_ok),
            rollback_verified=bool(resp.rollback_verified),
            rejection_reason=str(resp.rejection_reason),
            pre_state_digest_hex=bytes(resp.pre_state_digest).hex(),
            post_state_digest_hex=bytes(resp.post_state_digest).hex(),
            receipt=receipt,
        )


_CLIENT_LOCK = threading.Lock()
_DEFAULT_CLIENT: CogdClient | None = None
_DEFAULT_KEY: tuple[str, str] | None = None


def get_cogd_client(
    *,
    socket_path: str | Path | None = None,
    tcp_addr: str | None = None,
    force_new: bool = False,
) -> CogdClient:
    """Return a shared ``CogdClient`` for the active env endpoint (or a new instance)."""
    global _DEFAULT_CLIENT, _DEFAULT_KEY
    if force_new or socket_path is not None or tcp_addr is not None:
        return CogdClient(socket_path=socket_path, tcp_addr=tcp_addr)

    key = resolve_endpoint()
    with _CLIENT_LOCK:
        if _DEFAULT_CLIENT is None or _DEFAULT_KEY != key:
            if _DEFAULT_CLIENT is not None:
                _DEFAULT_CLIENT.close()
            _DEFAULT_CLIENT = CogdClient()
            _DEFAULT_KEY = key
        return _DEFAULT_CLIENT


def reset_cogd_client() -> None:
    """Close and clear the cached default ``CogdClient`` singleton."""
    global _DEFAULT_CLIENT, _DEFAULT_KEY
    with _CLIENT_LOCK:
        client = _DEFAULT_CLIENT
        _DEFAULT_CLIENT = None
        _DEFAULT_KEY = None
    if client is not None:
        client.close()


__all__ = [
    "CONSOLIDATION_STATUS_APPLIED",
    "CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED",
    "CONSOLIDATION_STATUS_DRY_RUN_PASS",
    "CONSOLIDATION_STATUS_DRY_RUN_REJECT",
    "CONSOLIDATION_STATUS_ROLLED_BACK",
    "CONSOLIDATION_STATUS_SKIPPED_INSUFFICIENT_DATA",
    "CONSOLIDATION_STATUS_UNSPECIFIED",
    "DEFAULT_CONSOLIDATION_TIMEOUT_S",
    "DEFAULT_READ_TIMEOUT_S",
    "DEFAULT_WINDOWS_TCP_ADDR",
    "DEFAULT_WRITE_TIMEOUT_S",
    "DIGEST256_LEN",
    "ENV_COGD_SOCKET",
    "ENV_COGD_TCP_ADDR",
    "GRAPH_DOMAIN_COGNITIVE_GRAPH",
    "GRAPH_DOMAIN_KNOWLEDGE_GRAPH_REF",
    "GRAPH_DOMAIN_WORKFLOW_GRAPH_REF",
    "SESSION_ID_LEN",
    "CogdAppliedUpdate",
    "CogdClient",
    "CogdCommitResult",
    "CogdConsolidationReceipt",
    "CogdConsolidationResult",
    "CogdError",
    "CogdMemoryPrior",
    "CogdResetResult",
    "CogdRollbackResult",
    "CogdSnapshotResult",
    "CogdStatus",
    "CogdUnavailableError",
    "CogdValidationError",
    "CogdWaveResult",
    "default_socket_path",
    "get_cogd_client",
    "is_transport_available",
    "reset_cogd_client",
    "resolve_endpoint",
]
