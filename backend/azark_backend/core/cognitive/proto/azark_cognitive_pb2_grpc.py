"""gRPC client stub for `azark.cognitive.v1.CognitiveEngineService`.

Matches the RPC paths and wire types defined in
``azark-cognitive/proto/azark_cognitive.proto`` without requiring
``grpcio-tools`` code generation.
"""

from __future__ import annotations

import grpc

from . import azark_cognitive_pb2 as _pb2

SERVICE_FULL_NAME = "azark.cognitive.v1.CognitiveEngineService"


class CognitiveEngineServiceStub:
    """Client stub for ``azark.cognitive.v1.CognitiveEngineService``."""

    def __init__(self, channel: grpc.Channel) -> None:
        self.HealthCheck = channel.unary_unary(
            f"/{SERVICE_FULL_NAME}/HealthCheck",
            request_serializer=_pb2.HealthCheckRequest.SerializeToString,
            response_deserializer=_pb2.HealthCheckResponse.FromString,
        )
        self.ExecuteWave = channel.unary_unary(
            f"/{SERVICE_FULL_NAME}/ExecuteWave",
            request_serializer=_pb2.ExecuteWaveRequest.SerializeToString,
            response_deserializer=_pb2.ExecuteWaveResponse.FromString,
        )
        self.CommitVerifiedOutcome = channel.unary_unary(
            f"/{SERVICE_FULL_NAME}/CommitVerifiedOutcome",
            request_serializer=_pb2.CommitVerifiedOutcomeRequest.SerializeToString,
            response_deserializer=_pb2.CommitVerifiedOutcomeResponse.FromString,
        )
        self.QueryMemoryPrior = channel.unary_unary(
            f"/{SERVICE_FULL_NAME}/QueryMemoryPrior",
            request_serializer=_pb2.QueryMemoryPriorRequest.SerializeToString,
            response_deserializer=_pb2.QueryMemoryPriorResponse.FromString,
        )
        self.ResetSessionMemory = channel.unary_unary(
            f"/{SERVICE_FULL_NAME}/ResetSessionMemory",
            request_serializer=_pb2.ResetSessionMemoryRequest.SerializeToString,
            response_deserializer=_pb2.ResetSessionMemoryResponse.FromString,
        )
        self.CreateSnapshot = channel.unary_unary(
            f"/{SERVICE_FULL_NAME}/CreateSnapshot",
            request_serializer=_pb2.CreateSnapshotRequest.SerializeToString,
            response_deserializer=_pb2.CreateSnapshotResponse.FromString,
        )
        self.RollbackSnapshot = channel.unary_unary(
            f"/{SERVICE_FULL_NAME}/RollbackSnapshot",
            request_serializer=_pb2.RollbackSnapshotRequest.SerializeToString,
            response_deserializer=_pb2.RollbackSnapshotResponse.FromString,
        )
        self.CompileClusterManifest = channel.unary_unary(
            f"/{SERVICE_FULL_NAME}/CompileClusterManifest",
            request_serializer=_pb2.CompileClusterManifestRequest.SerializeToString,
            response_deserializer=_pb2.CompileClusterManifestResponse.FromString,
        )
        self.RunConsolidation = channel.unary_unary(
            f"/{SERVICE_FULL_NAME}/RunConsolidation",
            request_serializer=_pb2.ConsolidationRequest.SerializeToString,
            response_deserializer=_pb2.ConsolidationResponse.FromString,
        )


__all__ = ["SERVICE_FULL_NAME", "CognitiveEngineServiceStub"]
