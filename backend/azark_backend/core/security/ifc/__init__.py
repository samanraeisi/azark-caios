"""Information Flow Control (IFC) and Data Lineage Governance subpackage."""

from core.security.ifc.labels import (
    Confidentiality,
    FlowLabel,
    Integrity,
    TaintEnvelope,
    compute_payload_sha256,
)
from core.security.ifc.lineage import (
    GENESIS_HASH,
    DataLineageGraph,
    LedgerAction,
    LedgerEntry,
    LineageNode,
    NodeKind,
)
from core.security.ifc.policy import (
    FlowDecision,
    IFCBlockedError,
    InformationFlowPolicy,
    OwnerDeclassificationToken,
    SinkDescriptor,
    issue_declassification_token,
)
from core.security.ifc.runtime_guard import (
    CANONICAL_SINK_IDS,
    IFCRuntimeGuard,
    build_default_sinks,
    get_ifc_runtime_guard,
    reset_ifc_runtime_guard,
    set_ifc_runtime_guard,
)

__all__ = [
    "CANONICAL_SINK_IDS",
    "GENESIS_HASH",
    "Confidentiality",
    "DataLineageGraph",
    "FlowDecision",
    "FlowLabel",
    "IFCBlockedError",
    "IFCRuntimeGuard",
    "InformationFlowPolicy",
    "Integrity",
    "LedgerAction",
    "LedgerEntry",
    "LineageNode",
    "NodeKind",
    "OwnerDeclassificationToken",
    "SinkDescriptor",
    "TaintEnvelope",
    "build_default_sinks",
    "compute_payload_sha256",
    "get_ifc_runtime_guard",
    "issue_declassification_token",
    "reset_ifc_runtime_guard",
    "set_ifc_runtime_guard",
]
