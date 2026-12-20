"""Append-only DataLineageGraph and SHA-256 hash-chained audit ledger."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
import threading
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from core.security.ifc.labels import FlowLabel

GENESIS_HASH = "0" * 64

NodeKind = Literal["INGEST", "TRANSFORM", "DECLASSIFICATION", "SINK_DECISION"]
LedgerAction = Literal["ALLOW", "DENY", "DECLASSIFIED"]


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat()


def _canonical_json(data: Mapping[str, Any]) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class LineageNode:
    """Append-only node in the IFC data lineage DAG."""

    node_id: str
    kind: NodeKind
    label: FlowLabel
    parents: tuple[str, ...]
    payload_sha256: str
    operation: str
    sink_id: str | None = None
    decision: str | None = None
    reason: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_utc_iso_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "kind": self.kind,
            "label": self.label.to_dict(),
            "parents": list(self.parents),
            "payload_sha256": self.payload_sha256,
            "operation": self.operation,
            "sink_id": self.sink_id,
            "decision": self.decision,
            "reason": self.reason,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LineageNode:
        return cls(
            node_id=str(data["node_id"]),
            kind=str(data["kind"]),  # type: ignore[arg-type]
            label=FlowLabel.from_dict(data["label"]),
            parents=tuple(str(p) for p in data.get("parents", ())),
            payload_sha256=str(data.get("payload_sha256", "")),
            operation=str(data.get("operation", "")),
            sink_id=None if data.get("sink_id") is None else str(data["sink_id"]),
            decision=None if data.get("decision") is None else str(data["decision"]),
            reason=str(data.get("reason", "")),
            metadata=dict(data.get("metadata", {})),
            created_at=str(data.get("created_at", "")),
        )


@dataclass(frozen=True)
class LedgerEntry:
    """Single tamper-evident entry in the SHA-256 hash-chained flow decision ledger."""

    seq: int
    timestamp: str
    action: str
    node_id: str
    sink_id: str | None
    payload_sha256: str
    confidentiality: str
    integrity: str
    compartments: tuple[str, ...]
    reason: str
    prev_hash: str
    entry_hash: str

    def _hashable_body(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "timestamp": self.timestamp,
            "action": self.action,
            "node_id": self.node_id,
            "sink_id": self.sink_id,
            "payload_sha256": self.payload_sha256,
            "confidentiality": self.confidentiality,
            "integrity": self.integrity,
            "compartments": list(self.compartments),
            "reason": self.reason,
            "prev_hash": self.prev_hash,
        }

    def compute_hash(self) -> str:
        return hashlib.sha256(_canonical_json(self._hashable_body()).encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        data = self._hashable_body()
        data["entry_hash"] = self.entry_hash
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LedgerEntry:
        return cls(
            seq=int(data["seq"]),
            timestamp=str(data["timestamp"]),
            action=str(data["action"]),
            node_id=str(data["node_id"]),
            sink_id=None if data.get("sink_id") is None else str(data["sink_id"]),
            payload_sha256=str(data.get("payload_sha256", "")),
            confidentiality=str(data["confidentiality"]),
            integrity=str(data["integrity"]),
            compartments=tuple(str(c) for c in data.get("compartments", ())),
            reason=str(data.get("reason", "")),
            prev_hash=str(data["prev_hash"]),
            entry_hash=str(data["entry_hash"]),
        )


def _build_entry(
    *,
    seq: int,
    timestamp: str,
    action: str,
    node_id: str,
    sink_id: str | None,
    payload_sha256: str,
    label: FlowLabel,
    reason: str,
    prev_hash: str,
) -> LedgerEntry:
    provisional = LedgerEntry(
        seq=seq,
        timestamp=timestamp,
        action=action,
        node_id=node_id,
        sink_id=sink_id,
        payload_sha256=payload_sha256,
        confidentiality=label.confidentiality.name,
        integrity=label.integrity.name,
        compartments=tuple(sorted(label.compartments)),
        reason=reason,
        prev_hash=prev_hash,
        entry_hash="",
    )
    digest = provisional.compute_hash()
    return LedgerEntry(
        seq=provisional.seq,
        timestamp=provisional.timestamp,
        action=provisional.action,
        node_id=provisional.node_id,
        sink_id=provisional.sink_id,
        payload_sha256=provisional.payload_sha256,
        confidentiality=provisional.confidentiality,
        integrity=provisional.integrity,
        compartments=provisional.compartments,
        reason=provisional.reason,
        prev_hash=provisional.prev_hash,
        entry_hash=digest,
    )


class DataLineageGraph:
    """Thread-safe append-only lineage DAG with a SHA-256 hash-chained decision ledger."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._nodes: dict[str, LineageNode] = {}
        self._children: dict[str, list[str]] = {}
        self._ledger: list[LedgerEntry] = []

    @property
    def nodes(self) -> dict[str, LineageNode]:
        with self._lock:
            return dict(self._nodes)

    @property
    def ledger(self) -> list[LedgerEntry]:
        with self._lock:
            return list(self._ledger)

    def get_node(self, node_id: str) -> LineageNode | None:
        with self._lock:
            return self._nodes.get(node_id)

    def _add_node_locked(self, node: LineageNode) -> LineageNode:
        if node.node_id in self._nodes:
            raise ValueError(f"LineageNode {node.node_id!r} already exists.")
        for parent_id in node.parents:
            if parent_id not in self._nodes:
                raise KeyError(f"Parent lineage node {parent_id!r} does not exist.")
        self._nodes[node.node_id] = node
        self._children.setdefault(node.node_id, [])
        for parent_id in node.parents:
            self._children.setdefault(parent_id, []).append(node.node_id)
        return node

    def _append_ledger_locked(
        self,
        *,
        action: str,
        node_id: str,
        sink_id: str | None,
        payload_sha256: str,
        label: FlowLabel,
        reason: str,
        timestamp: str | None = None,
    ) -> LedgerEntry:
        prev_hash = self._ledger[-1].entry_hash if self._ledger else GENESIS_HASH
        entry = _build_entry(
            seq=len(self._ledger),
            timestamp=timestamp or _utc_iso_now(),
            action=action,
            node_id=node_id,
            sink_id=sink_id,
            payload_sha256=payload_sha256,
            label=label,
            reason=reason,
            prev_hash=prev_hash,
        )
        self._ledger.append(entry)
        return entry

    def record_ingestion(
        self,
        label: FlowLabel,
        *,
        payload_sha256: str = "",
        operation: str = "ingest",
        node_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> LineageNode:
        """Record a root ingestion node in the lineage DAG."""
        nid = node_id or f"ln-{uuid4().hex}"
        node = LineageNode(
            node_id=nid,
            kind="INGEST",
            label=label,
            parents=(),
            payload_sha256=payload_sha256,
            operation=operation,
            metadata=dict(metadata) if metadata is not None else {},
        )
        with self._lock:
            return self._add_node_locked(node)

    def record_transform(
        self,
        parents: Sequence[str],
        label: FlowLabel,
        *,
        payload_sha256: str = "",
        operation: str = "transform",
        node_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> LineageNode:
        """Record a derived/merged transformation node referencing parent nodes."""
        parent_tuple = tuple(dict.fromkeys(parents))
        if not parent_tuple:
            raise ValueError("record_transform requires at least one parent node_id.")
        nid = node_id or f"ln-{uuid4().hex}"
        node = LineageNode(
            node_id=nid,
            kind="TRANSFORM",
            label=label,
            parents=parent_tuple,
            payload_sha256=payload_sha256,
            operation=operation,
            metadata=dict(metadata) if metadata is not None else {},
        )
        with self._lock:
            return self._add_node_locked(node)

    def record_declassification(
        self,
        parent_node_id: str,
        new_label: FlowLabel,
        *,
        sink_id: str,
        payload_sha256: str,
        reason: str,
        token_id: str,
        approver_id: str,
        node_id: str | None = None,
    ) -> tuple[LineageNode, LedgerEntry]:
        """Record an explicit declassification/endorsement node and ledger entry."""
        nid = node_id or f"ln-decl-{uuid4().hex}"
        ts = _utc_iso_now()
        with self._lock:
            parents = (parent_node_id,) if parent_node_id in self._nodes else ()
            node = LineageNode(
                node_id=nid,
                kind="DECLASSIFICATION",
                label=new_label,
                parents=parents,
                payload_sha256=payload_sha256,
                operation="owner_declassification",
                sink_id=sink_id,
                decision="DECLASSIFIED",
                reason=reason,
                metadata={"token_id": token_id, "approver_id": approver_id},
                created_at=ts,
            )
            self._add_node_locked(node)
            entry = self._append_ledger_locked(
                action="DECLASSIFIED",
                node_id=nid,
                sink_id=sink_id,
                payload_sha256=payload_sha256,
                label=new_label,
                reason=reason,
                timestamp=ts,
            )
            return node, entry

    def record_decision(
        self,
        node_id: str,
        *,
        sink_id: str,
        action: LedgerAction,
        payload_sha256: str,
        label: FlowLabel,
        reason: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> LedgerEntry:
        """Append a flow decision to the hash-chained ledger and attach a DAG sink node."""
        ts = _utc_iso_now()
        with self._lock:
            if node_id in self._nodes:
                sink_node = LineageNode(
                    node_id=f"ln-sink-{uuid4().hex}",
                    kind="SINK_DECISION",
                    label=label,
                    parents=(node_id,),
                    payload_sha256=payload_sha256,
                    operation=f"sink:{sink_id}",
                    sink_id=sink_id,
                    decision=action,
                    reason=reason,
                    metadata=dict(metadata) if metadata is not None else {},
                    created_at=ts,
                )
                self._add_node_locked(sink_node)
            return self._append_ledger_locked(
                action=action,
                node_id=node_id,
                sink_id=sink_id,
                payload_sha256=payload_sha256,
                label=label,
                reason=reason,
                timestamp=ts,
            )

    def trace_ancestors(self, node_id: str) -> list[LineageNode]:
        """Return all upstream ancestor nodes of ``node_id`` in deterministic BFS order."""
        with self._lock:
            root = self._nodes.get(node_id)
            if root is None:
                return []
            visited: set[str] = set()
            result: list[LineageNode] = []
            queue: deque[str] = deque(root.parents)
            while queue:
                current_id = queue.popleft()
                if current_id in visited:
                    continue
                node = self._nodes.get(current_id)
                if node is None:
                    continue
                visited.add(current_id)
                result.append(node)
                for parent_id in node.parents:
                    if parent_id not in visited:
                        queue.append(parent_id)
            return result

    def trace_descendants(self, node_id: str) -> list[LineageNode]:
        """Return all downstream descendant nodes (including sink decisions) in BFS order."""
        with self._lock:
            if node_id not in self._nodes:
                return []
            visited: set[str] = set()
            result: list[LineageNode] = []
            queue: deque[str] = deque(self._children.get(node_id, ()))
            while queue:
                current_id = queue.popleft()
                if current_id in visited:
                    continue
                node = self._nodes.get(current_id)
                if node is None:
                    continue
                visited.add(current_id)
                result.append(node)
                for child_id in self._children.get(current_id, ()):
                    if child_id not in visited:
                        queue.append(child_id)
            return result

    def verify_chain(self) -> bool:
        """Verify the entire SHA-256 hash chain from genesis. Returns False on any tampering."""
        with self._lock:
            expected_prev = GENESIS_HASH
            for idx, entry in enumerate(self._ledger):
                if not isinstance(entry, LedgerEntry):
                    return False
                if entry.seq != idx:
                    return False
                if not hmac.compare_digest(entry.prev_hash, expected_prev):
                    return False
                try:
                    recomputed = entry.compute_hash()
                except Exception:
                    return False
                if not hmac.compare_digest(entry.entry_hash, recomputed):
                    return False
                expected_prev = entry.entry_hash
            return True

    def export_jsonl(self, path: str | Path) -> Path:
        """Atomically export DAG nodes and hash-chained ledger entries to a JSONL file."""
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            lines: list[str] = []
            for node in self._nodes.values():
                payload = {"record_type": "node", **node.to_dict()}
                lines.append(_canonical_json(payload))
            for entry in self._ledger:
                payload = {"record_type": "ledger", **entry.to_dict()}
                lines.append(_canonical_json(payload))
        content = "\n".join(lines) + ("\n" if lines else "")
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return target

    @classmethod
    def load_jsonl(cls, path: str | Path) -> DataLineageGraph:
        """Load a lineage graph and ledger verbatim (preserving any tampering for verify_chain)."""
        source = Path(path).expanduser()
        graph = cls()
        if not source.exists():
            return graph
        raw_lines = source.read_text(encoding="utf-8").splitlines()
        with graph._lock:
            for line in raw_lines:
                stripped = line.strip()
                if not stripped:
                    continue
                record = json.loads(stripped)
                rtype = record.get("record_type")
                if rtype == "node":
                    node = LineageNode.from_dict(record)
                    graph._nodes[node.node_id] = node
                    graph._children.setdefault(node.node_id, [])
                elif rtype == "ledger":
                    graph._ledger.append(LedgerEntry.from_dict(record))
            for node in graph._nodes.values():
                for parent_id in node.parents:
                    graph._children.setdefault(parent_id, []).append(node.node_id)
        return graph


__all__ = [
    "GENESIS_HASH",
    "DataLineageGraph",
    "LedgerAction",
    "LedgerEntry",
    "LineageNode",
    "NodeKind",
]
