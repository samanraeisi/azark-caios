"""Protobuf message and enum definitions for `azark.cognitive.v1`.

Constructed directly via ``google.protobuf.descriptor_pb2.FileDescriptorProto``
inside an isolated ``DescriptorPool`` so that the module matches
``azark-cognitive/proto/azark_cognitive.proto`` 1:1 on the wire without
requiring ``protoc`` or ``grpcio-tools`` at build or install time.
"""

from __future__ import annotations

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

PROTO_PACKAGE = "azark.cognitive.v1"
PROTO_FILE_NAME = "azark_cognitive.proto"

_FIELD_TYPE = descriptor_pb2.FieldDescriptorProto
_LABEL_OPTIONAL = _FIELD_TYPE.LABEL_OPTIONAL
_LABEL_REPEATED = _FIELD_TYPE.LABEL_REPEATED

# Enum constants mirroring azark-cognitive/proto/azark_cognitive.proto
GRAPH_DOMAIN_UNSPECIFIED = 0
GRAPH_DOMAIN_KNOWLEDGE_GRAPH_REF = 1
GRAPH_DOMAIN_COGNITIVE_GRAPH = 2
GRAPH_DOMAIN_WORKFLOW_GRAPH_REF = 3

NODE_KIND_UNSPECIFIED = 0
NODE_KIND_PERCEPTION = 1
NODE_KIND_CLASSIFIER = 2
NODE_KIND_PLANNER = 3
NODE_KIND_REASONER = 4
NODE_KIND_MEMORY_READER = 5
NODE_KIND_MEMORY_ADVISOR = 6
NODE_KIND_RETRIEVER = 7
NODE_KIND_VERIFIER = 8
NODE_KIND_CRITIC = 9
NODE_KIND_SYNTHESIZER = 10
NODE_KIND_ROUTER = 11
NODE_KIND_COORDINATOR = 12

LEARNING_ELIGIBILITY_UNSPECIFIED = 0
LEARNING_ELIGIBILITY_FROZEN = 1
LEARNING_ELIGIBILITY_SESSION_WORKING_MEMORY_ONLY = 2
LEARNING_ELIGIBILITY_VERIFIED_THREE_FACTOR_PLASTIC = 3

SYNAPSE_KIND_UNSPECIFIED = 0
SYNAPSE_KIND_DEPENDENCY = 1
SYNAPSE_KIND_DATA_FLOW = 2
SYNAPSE_KIND_ACTIVATION = 3
SYNAPSE_KIND_LEARNED_ASSOCIATION = 4
SYNAPSE_KIND_MEMORY_ASSOCIATION = 5
SYNAPSE_KIND_DELEGATION = 6
SYNAPSE_KIND_FEEDBACK = 7

CONSOLIDATION_STATUS_UNSPECIFIED = 0
CONSOLIDATION_STATUS_SKIPPED_INSUFFICIENT_DATA = 1
CONSOLIDATION_STATUS_DRY_RUN_PASS = 2
CONSOLIDATION_STATUS_DRY_RUN_REJECT = 3
CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED = 4
CONSOLIDATION_STATUS_APPLIED = 5
CONSOLIDATION_STATUS_ROLLED_BACK = 6


def _add_enum(
    file_proto: descriptor_pb2.FileDescriptorProto,
    name: str,
    values: list[tuple[str, int]],
) -> None:
    enum_proto = file_proto.enum_type.add()
    enum_proto.name = name
    for value_name, number in values:
        val = enum_proto.value.add()
        val.name = value_name
        val.number = number


def _add_field(
    msg_proto: descriptor_pb2.DescriptorProto,
    name: str,
    number: int,
    field_type: int,
    *,
    label: int = _LABEL_OPTIONAL,
    type_name: str | None = None,
    proto3_optional: bool = False,
) -> None:
    field = msg_proto.field.add()
    field.name = name
    field.number = number
    field.label = label
    field.type = field_type
    if type_name is not None:
        field.type_name = type_name
    if proto3_optional:
        oneof_idx = len(msg_proto.oneof_decl)
        oneof = msg_proto.oneof_decl.add()
        oneof.name = f"_{name}"
        field.oneof_index = oneof_idx
        field.proto3_optional = True


def _fqn(symbol: str) -> str:
    return f".{PROTO_PACKAGE}.{symbol}"


def _build_file_descriptor_proto() -> descriptor_pb2.FileDescriptorProto:
    fp = descriptor_pb2.FileDescriptorProto()
    fp.name = PROTO_FILE_NAME
    fp.package = PROTO_PACKAGE
    fp.syntax = "proto3"

    # Enums
    _add_enum(
        fp,
        "GraphDomain",
        [
            ("GRAPH_DOMAIN_UNSPECIFIED", 0),
            ("GRAPH_DOMAIN_KNOWLEDGE_GRAPH_REF", 1),
            ("GRAPH_DOMAIN_COGNITIVE_GRAPH", 2),
            ("GRAPH_DOMAIN_WORKFLOW_GRAPH_REF", 3),
        ],
    )
    _add_enum(
        fp,
        "NodeKind",
        [
            ("NODE_KIND_UNSPECIFIED", 0),
            ("NODE_KIND_PERCEPTION", 1),
            ("NODE_KIND_CLASSIFIER", 2),
            ("NODE_KIND_PLANNER", 3),
            ("NODE_KIND_REASONER", 4),
            ("NODE_KIND_MEMORY_READER", 5),
            ("NODE_KIND_MEMORY_ADVISOR", 6),
            ("NODE_KIND_RETRIEVER", 7),
            ("NODE_KIND_VERIFIER", 8),
            ("NODE_KIND_CRITIC", 9),
            ("NODE_KIND_SYNTHESIZER", 10),
            ("NODE_KIND_ROUTER", 11),
            ("NODE_KIND_COORDINATOR", 12),
        ],
    )
    _add_enum(
        fp,
        "LearningEligibility",
        [
            ("LEARNING_ELIGIBILITY_UNSPECIFIED", 0),
            ("LEARNING_ELIGIBILITY_FROZEN", 1),
            ("LEARNING_ELIGIBILITY_SESSION_WORKING_MEMORY_ONLY", 2),
            ("LEARNING_ELIGIBILITY_VERIFIED_THREE_FACTOR_PLASTIC", 3),
        ],
    )
    _add_enum(
        fp,
        "SynapseKind",
        [
            ("SYNAPSE_KIND_UNSPECIFIED", 0),
            ("SYNAPSE_KIND_DEPENDENCY", 1),
            ("SYNAPSE_KIND_DATA_FLOW", 2),
            ("SYNAPSE_KIND_ACTIVATION", 3),
            ("SYNAPSE_KIND_LEARNED_ASSOCIATION", 4),
            ("SYNAPSE_KIND_MEMORY_ASSOCIATION", 5),
            ("SYNAPSE_KIND_DELEGATION", 6),
            ("SYNAPSE_KIND_FEEDBACK", 7),
        ],
    )
    _add_enum(
        fp,
        "ConsolidationStatus",
        [
            ("CONSOLIDATION_STATUS_UNSPECIFIED", 0),
            ("CONSOLIDATION_STATUS_SKIPPED_INSUFFICIENT_DATA", 1),
            ("CONSOLIDATION_STATUS_DRY_RUN_PASS", 2),
            ("CONSOLIDATION_STATUS_DRY_RUN_REJECT", 3),
            ("CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED", 4),
            ("CONSOLIDATION_STATUS_APPLIED", 5),
            ("CONSOLIDATION_STATUS_ROLLED_BACK", 6),
        ],
    )

    # Synapse
    m = fp.message_type.add()
    m.name = "Synapse"
    _add_field(m, "id", 1, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "source", 2, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "target", 3, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "domain", 4, _FIELD_TYPE.TYPE_ENUM, type_name=_fqn("GraphDomain"))
    _add_field(m, "kind", 5, _FIELD_TYPE.TYPE_ENUM, type_name=_fqn("SynapseKind"))
    _add_field(m, "weight", 6, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "w_min", 7, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "w_max", 8, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "confidence", 9, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(
        m, "eligibility", 10, _FIELD_TYPE.TYPE_ENUM, type_name=_fqn("LearningEligibility")
    )
    _add_field(m, "version", 11, _FIELD_TYPE.TYPE_UINT64)

    # ResourceBudget
    m = fp.message_type.add()
    m.name = "ResourceBudget"
    _add_field(m, "max_wall_time_ms", 1, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "max_wave_steps", 2, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "max_active_nodes", 3, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "max_tokens", 4, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "max_memory_mib", 5, _FIELD_TYPE.TYPE_UINT32)

    # VerifiedOutcomeReceipt
    m = fp.message_type.add()
    m.name = "VerifiedOutcomeReceipt"
    _add_field(m, "receipt_id", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "session_id", 2, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "trace_id", 3, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "reward_signal", 4, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "verifier_id", 5, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "evidence_sha256", 6, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "policy_clearance_id", 7, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "verified_at_unix_ms", 8, _FIELD_TYPE.TYPE_UINT64)

    # LearningUpdate
    m = fp.message_type.add()
    m.name = "LearningUpdate"
    _add_field(m, "update_id", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "synapse_id", 2, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "delta_weight", 3, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "new_weight", 4, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "new_confidence", 5, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "receipt_evidence_sha256", 6, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "provenance_sha256", 7, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "version", 8, _FIELD_TYPE.TYPE_UINT64)

    # MemoryPrior
    m = fp.message_type.add()
    m.name = "MemoryPrior"
    _add_field(m, "prior_id", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "domain", 2, _FIELD_TYPE.TYPE_ENUM, type_name=_fqn("GraphDomain"))
    _add_field(m, "target_node", 3, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "score", 4, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "source_digest", 5, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "summary", 6, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "read_only_advisory", 7, _FIELD_TYPE.TYPE_BOOL)

    # AgentBuildManifest
    m = fp.message_type.add()
    m.name = "AgentBuildManifest"
    _add_field(m, "schema_version", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "agent_id", 2, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "source_cluster_id", 3, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "role", 4, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "domain", 5, _FIELD_TYPE.TYPE_ENUM, type_name=_fqn("GraphDomain"))
    _add_field(m, "capabilities", 6, _FIELD_TYPE.TYPE_STRING, label=_LABEL_REPEATED)
    _add_field(m, "input_schema_uri", 7, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "output_schema_uri", 8, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "runtime_adapter", 9, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "memory_scope", 10, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "approved_tools", 11, _FIELD_TYPE.TYPE_STRING, label=_LABEL_REPEATED)
    _add_field(m, "permission_scope", 12, _FIELD_TYPE.TYPE_STRING, label=_LABEL_REPEATED)
    _add_field(
        m, "resource_budget", 13, _FIELD_TYPE.TYPE_MESSAGE, type_name=_fqn("ResourceBudget")
    )
    _add_field(m, "evaluation_report_sha256", 14, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "provenance_hashes", 15, _FIELD_TYPE.TYPE_BYTES, label=_LABEL_REPEATED)
    _add_field(m, "version", 16, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "rollback_ref", 17, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "founder_signature", 18, _FIELD_TYPE.TYPE_STRING, proto3_optional=True)

    # HealthCheck
    m = fp.message_type.add()
    m.name = "HealthCheckRequest"

    m = fp.message_type.add()
    m.name = "HealthCheckResponse"
    _add_field(m, "status", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "engine_version", 2, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "protocol_version", 3, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "graph_version", 4, _FIELD_TYPE.TYPE_UINT64)

    # ExecuteWave
    m = fp.message_type.add()
    m.name = "ExecuteWaveRequest"
    _add_field(m, "session_id", 1, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "trace_id", 2, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "entry_node_id", 3, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "input_payload_json", 4, _FIELD_TYPE.TYPE_BYTES)
    _add_field(
        m, "resource_budget", 5, _FIELD_TYPE.TYPE_MESSAGE, type_name=_fqn("ResourceBudget")
    )
    _add_field(
        m,
        "advisory_priors",
        6,
        _FIELD_TYPE.TYPE_MESSAGE,
        label=_LABEL_REPEATED,
        type_name=_fqn("MemoryPrior"),
    )

    m = fp.message_type.add()
    m.name = "ExecuteWaveResponse"
    _add_field(m, "session_id", 1, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "trace_id", 2, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "steps_executed", 3, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "activated_node_ids", 4, _FIELD_TYPE.TYPE_UINT32, label=_LABEL_REPEATED)
    _add_field(m, "output_payload_json", 5, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "graph_version", 6, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "budget_exhausted", 7, _FIELD_TYPE.TYPE_BOOL)

    # CommitVerifiedOutcome
    m = fp.message_type.add()
    m.name = "CommitVerifiedOutcomeRequest"
    _add_field(
        m,
        "receipt",
        1,
        _FIELD_TYPE.TYPE_MESSAGE,
        type_name=_fqn("VerifiedOutcomeReceipt"),
    )
    _add_field(
        m,
        "proposed_updates",
        2,
        _FIELD_TYPE.TYPE_MESSAGE,
        label=_LABEL_REPEATED,
        type_name=_fqn("LearningUpdate"),
    )

    m = fp.message_type.add()
    m.name = "CommitVerifiedOutcomeResponse"
    _add_field(m, "accepted", 1, _FIELD_TYPE.TYPE_BOOL)
    _add_field(
        m,
        "applied_updates",
        2,
        _FIELD_TYPE.TYPE_MESSAGE,
        label=_LABEL_REPEATED,
        type_name=_fqn("LearningUpdate"),
    )
    _add_field(m, "new_graph_version", 3, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "rejection_reason", 4, _FIELD_TYPE.TYPE_STRING)

    # QueryMemoryPrior
    m = fp.message_type.add()
    m.name = "QueryMemoryPriorRequest"
    _add_field(m, "session_id", 1, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "source_domain", 2, _FIELD_TYPE.TYPE_ENUM, type_name=_fqn("GraphDomain"))
    _add_field(m, "target_node_id", 3, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "query_text", 4, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "max_priors", 5, _FIELD_TYPE.TYPE_UINT32)

    m = fp.message_type.add()
    m.name = "QueryMemoryPriorResponse"
    _add_field(
        m,
        "priors",
        1,
        _FIELD_TYPE.TYPE_MESSAGE,
        label=_LABEL_REPEATED,
        type_name=_fqn("MemoryPrior"),
    )

    # ResetSessionMemory
    m = fp.message_type.add()
    m.name = "ResetSessionMemoryRequest"
    _add_field(m, "session_id", 1, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "reason", 2, _FIELD_TYPE.TYPE_STRING)

    m = fp.message_type.add()
    m.name = "ResetSessionMemoryResponse"
    _add_field(m, "cleared", 1, _FIELD_TYPE.TYPE_BOOL)
    _add_field(m, "sessions_affected", 2, _FIELD_TYPE.TYPE_UINT32)

    # CreateSnapshot
    m = fp.message_type.add()
    m.name = "CreateSnapshotRequest"
    _add_field(m, "snapshot_label", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "reason", 2, _FIELD_TYPE.TYPE_STRING)

    m = fp.message_type.add()
    m.name = "CreateSnapshotResponse"
    _add_field(m, "snapshot_id", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "graph_version", 2, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "snapshot_sha256", 3, _FIELD_TYPE.TYPE_BYTES)

    # RollbackSnapshot
    m = fp.message_type.add()
    m.name = "RollbackSnapshotRequest"
    _add_field(m, "snapshot_id", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "reason", 2, _FIELD_TYPE.TYPE_STRING)

    m = fp.message_type.add()
    m.name = "RollbackSnapshotResponse"
    _add_field(m, "rolled_back", 1, _FIELD_TYPE.TYPE_BOOL)
    _add_field(m, "restored_graph_version", 2, _FIELD_TYPE.TYPE_UINT64)

    # CompileClusterManifest
    m = fp.message_type.add()
    m.name = "CompileClusterManifestRequest"
    _add_field(m, "cluster_id", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "agent_id", 2, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "role", 3, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "approved_tools", 4, _FIELD_TYPE.TYPE_STRING, label=_LABEL_REPEATED)
    _add_field(m, "permission_scope", 5, _FIELD_TYPE.TYPE_STRING, label=_LABEL_REPEATED)
    _add_field(
        m, "resource_budget", 6, _FIELD_TYPE.TYPE_MESSAGE, type_name=_fqn("ResourceBudget")
    )
    _add_field(m, "evaluation_report_sha256", 7, _FIELD_TYPE.TYPE_BYTES)

    m = fp.message_type.add()
    m.name = "CompileClusterManifestResponse"
    _add_field(
        m, "manifest", 1, _FIELD_TYPE.TYPE_MESSAGE, type_name=_fqn("AgentBuildManifest")
    )

    # ConsolidationReceipt
    m = fp.message_type.add()
    m.name = "ConsolidationReceipt"
    _add_field(m, "receipt_id", 1, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "version_before", 2, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "version_after", 3, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "policy_clearance_id", 4, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "reason", 5, _FIELD_TYPE.TYPE_STRING)
    _add_field(
        m,
        "status",
        6,
        _FIELD_TYPE.TYPE_ENUM,
        type_name=_fqn("ConsolidationStatus"),
    )
    _add_field(m, "receipts_analyzed", 7, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "pruned_edges", 8, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "stabilized_edges", 9, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "baseline_score", 10, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "candidate_score", 11, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "regression_delta", 12, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "structural_invariants_ok", 13, _FIELD_TYPE.TYPE_BOOL)
    _add_field(m, "rollback_verified", 14, _FIELD_TYPE.TYPE_BOOL)
    _add_field(m, "pre_state_digest", 15, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "post_state_digest", 16, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "provenance_chain_head", 17, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "consolidated_at_unix_ms", 18, _FIELD_TYPE.TYPE_UINT64)

    # RunConsolidation
    m = fp.message_type.add()
    m.name = "ConsolidationRequest"
    _add_field(m, "dry_run", 1, _FIELD_TYPE.TYPE_BOOL, proto3_optional=True)
    _add_field(
        m, "min_verified_receipts", 2, _FIELD_TYPE.TYPE_UINT32, proto3_optional=True
    )
    _add_field(m, "decay_factor", 3, _FIELD_TYPE.TYPE_FLOAT, proto3_optional=True)
    _add_field(m, "prune_epsilon", 4, _FIELD_TYPE.TYPE_FLOAT, proto3_optional=True)
    _add_field(m, "max_allowed_regression", 5, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "policy_clearance_id", 6, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "reason", 7, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "force_reject_for_test", 8, _FIELD_TYPE.TYPE_BOOL)

    m = fp.message_type.add()
    m.name = "ConsolidationResponse"
    _add_field(
        m,
        "status",
        1,
        _FIELD_TYPE.TYPE_ENUM,
        type_name=_fqn("ConsolidationStatus"),
    )
    _add_field(m, "applied", 2, _FIELD_TYPE.TYPE_BOOL)
    _add_field(m, "dry_run", 3, _FIELD_TYPE.TYPE_BOOL)
    _add_field(m, "version_before", 4, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "version_after", 5, _FIELD_TYPE.TYPE_UINT64)
    _add_field(m, "receipts_analyzed", 6, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "pruned_edges", 7, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "stabilized_edges", 8, _FIELD_TYPE.TYPE_UINT32)
    _add_field(m, "baseline_score", 9, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "candidate_score", 10, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "regression_delta", 11, _FIELD_TYPE.TYPE_FLOAT)
    _add_field(m, "structural_invariants_ok", 12, _FIELD_TYPE.TYPE_BOOL)
    _add_field(m, "rollback_verified", 13, _FIELD_TYPE.TYPE_BOOL)
    _add_field(m, "rejection_reason", 14, _FIELD_TYPE.TYPE_STRING)
    _add_field(m, "pre_state_digest", 15, _FIELD_TYPE.TYPE_BYTES)
    _add_field(m, "post_state_digest", 16, _FIELD_TYPE.TYPE_BYTES)
    _add_field(
        m,
        "receipt",
        17,
        _FIELD_TYPE.TYPE_MESSAGE,
        type_name=_fqn("ConsolidationReceipt"),
    )

    # Service declaration for descriptor completeness
    svc = fp.service.add()
    svc.name = "CognitiveEngineService"
    for rpc_name, req_name, resp_name in (
        ("HealthCheck", "HealthCheckRequest", "HealthCheckResponse"),
        ("ExecuteWave", "ExecuteWaveRequest", "ExecuteWaveResponse"),
        (
            "CommitVerifiedOutcome",
            "CommitVerifiedOutcomeRequest",
            "CommitVerifiedOutcomeResponse",
        ),
        ("QueryMemoryPrior", "QueryMemoryPriorRequest", "QueryMemoryPriorResponse"),
        ("ResetSessionMemory", "ResetSessionMemoryRequest", "ResetSessionMemoryResponse"),
        ("CreateSnapshot", "CreateSnapshotRequest", "CreateSnapshotResponse"),
        ("RollbackSnapshot", "RollbackSnapshotRequest", "RollbackSnapshotResponse"),
        (
            "CompileClusterManifest",
            "CompileClusterManifestRequest",
            "CompileClusterManifestResponse",
        ),
        ("RunConsolidation", "ConsolidationRequest", "ConsolidationResponse"),
    ):
        method = svc.method.add()
        method.name = rpc_name
        method.input_type = _fqn(req_name)
        method.output_type = _fqn(resp_name)

    return fp


_POOL = descriptor_pool.DescriptorPool()
_FILE_DESC = _POOL.AddSerializedFile(_build_file_descriptor_proto().SerializeToString())


def _cls(name: str):
    return message_factory.GetMessageClass(_FILE_DESC.message_types_by_name[name])


DESCRIPTOR = _FILE_DESC

Synapse = _cls("Synapse")
ResourceBudget = _cls("ResourceBudget")
VerifiedOutcomeReceipt = _cls("VerifiedOutcomeReceipt")
LearningUpdate = _cls("LearningUpdate")
MemoryPrior = _cls("MemoryPrior")
AgentBuildManifest = _cls("AgentBuildManifest")

HealthCheckRequest = _cls("HealthCheckRequest")
HealthCheckResponse = _cls("HealthCheckResponse")
ExecuteWaveRequest = _cls("ExecuteWaveRequest")
ExecuteWaveResponse = _cls("ExecuteWaveResponse")
CommitVerifiedOutcomeRequest = _cls("CommitVerifiedOutcomeRequest")
CommitVerifiedOutcomeResponse = _cls("CommitVerifiedOutcomeResponse")
QueryMemoryPriorRequest = _cls("QueryMemoryPriorRequest")
QueryMemoryPriorResponse = _cls("QueryMemoryPriorResponse")
ResetSessionMemoryRequest = _cls("ResetSessionMemoryRequest")
ResetSessionMemoryResponse = _cls("ResetSessionMemoryResponse")
CreateSnapshotRequest = _cls("CreateSnapshotRequest")
CreateSnapshotResponse = _cls("CreateSnapshotResponse")
RollbackSnapshotRequest = _cls("RollbackSnapshotRequest")
RollbackSnapshotResponse = _cls("RollbackSnapshotResponse")
CompileClusterManifestRequest = _cls("CompileClusterManifestRequest")
CompileClusterManifestResponse = _cls("CompileClusterManifestResponse")
ConsolidationReceipt = _cls("ConsolidationReceipt")
ConsolidationRequest = _cls("ConsolidationRequest")
ConsolidationResponse = _cls("ConsolidationResponse")

__all__ = [
    "CONSOLIDATION_STATUS_APPLIED",
    "CONSOLIDATION_STATUS_DENIED_FAIL_CLOSED",
    "CONSOLIDATION_STATUS_DRY_RUN_PASS",
    "CONSOLIDATION_STATUS_DRY_RUN_REJECT",
    "CONSOLIDATION_STATUS_ROLLED_BACK",
    "CONSOLIDATION_STATUS_SKIPPED_INSUFFICIENT_DATA",
    "CONSOLIDATION_STATUS_UNSPECIFIED",
    "DESCRIPTOR",
    "GRAPH_DOMAIN_COGNITIVE_GRAPH",
    "GRAPH_DOMAIN_KNOWLEDGE_GRAPH_REF",
    "GRAPH_DOMAIN_UNSPECIFIED",
    "GRAPH_DOMAIN_WORKFLOW_GRAPH_REF",
    "LEARNING_ELIGIBILITY_FROZEN",
    "LEARNING_ELIGIBILITY_SESSION_WORKING_MEMORY_ONLY",
    "LEARNING_ELIGIBILITY_UNSPECIFIED",
    "LEARNING_ELIGIBILITY_VERIFIED_THREE_FACTOR_PLASTIC",
    "NODE_KIND_CLASSIFIER",
    "NODE_KIND_COORDINATOR",
    "NODE_KIND_CRITIC",
    "NODE_KIND_MEMORY_ADVISOR",
    "NODE_KIND_MEMORY_READER",
    "NODE_KIND_PERCEPTION",
    "NODE_KIND_PLANNER",
    "NODE_KIND_REASONER",
    "NODE_KIND_RETRIEVER",
    "NODE_KIND_ROUTER",
    "NODE_KIND_SYNTHESIZER",
    "NODE_KIND_UNSPECIFIED",
    "NODE_KIND_VERIFIER",
    "PROTO_FILE_NAME",
    "PROTO_PACKAGE",
    "SYNAPSE_KIND_ACTIVATION",
    "SYNAPSE_KIND_DATA_FLOW",
    "SYNAPSE_KIND_DELEGATION",
    "SYNAPSE_KIND_DEPENDENCY",
    "SYNAPSE_KIND_FEEDBACK",
    "SYNAPSE_KIND_LEARNED_ASSOCIATION",
    "SYNAPSE_KIND_MEMORY_ASSOCIATION",
    "SYNAPSE_KIND_UNSPECIFIED",
    "AgentBuildManifest",
    "CommitVerifiedOutcomeRequest",
    "CommitVerifiedOutcomeResponse",
    "CompileClusterManifestRequest",
    "CompileClusterManifestResponse",
    "ConsolidationReceipt",
    "ConsolidationRequest",
    "ConsolidationResponse",
    "CreateSnapshotRequest",
    "CreateSnapshotResponse",
    "ExecuteWaveRequest",
    "ExecuteWaveResponse",
    "HealthCheckRequest",
    "HealthCheckResponse",
    "LearningUpdate",
    "MemoryPrior",
    "QueryMemoryPriorRequest",
    "QueryMemoryPriorResponse",
    "ResetSessionMemoryRequest",
    "ResetSessionMemoryResponse",
    "ResourceBudget",
    "RollbackSnapshotRequest",
    "RollbackSnapshotResponse",
    "Synapse",
    "VerifiedOutcomeReceipt",
]
