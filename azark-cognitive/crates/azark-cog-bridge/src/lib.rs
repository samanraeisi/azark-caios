#![forbid(unsafe_code)]

//! gRPC IPC bridge implementing `azark.cognitive.v1.CognitiveEngineService`.
//!
//! Implemented RPCs:
//! - `HealthCheck`, `ExecuteWave`, `CommitVerifiedOutcome`, `QueryMemoryPrior`,
//!   `ResetSessionMemory`, `CreateSnapshot`, `RollbackSnapshot`.
//! - Fail-closed `Status::unimplemented`: `CompileClusterManifest` (deferred to P7+).

use std::net::SocketAddr;
use std::sync::Arc;

use azark_cog_persistence::{PersistenceError, SnapshotStore};
use azark_cog_runtime::{CognitiveRuntime, RuntimeError, WaveInput};
use azark_cog_types::{
    Digest256, GraphDomain, MemoryPrior, NodeId, ResourceBudget, SessionId, SynapseId,
    VerifiedOutcomeReceipt,
};
use serde_json::json;
use tokio::net::TcpListener;
use tokio_stream::wrappers::TcpListenerStream;
use tonic::transport::Server;
use tonic::{Request, Response, Status};

#[allow(clippy::result_large_err)]
pub mod proto {
    tonic::include_proto!("azark.cognitive.v1");
}

use proto::cognitive_engine_service_server::{
    CognitiveEngineService, CognitiveEngineServiceServer,
};
use proto::{
    CommitVerifiedOutcomeRequest, CommitVerifiedOutcomeResponse, CompileClusterManifestRequest,
    CompileClusterManifestResponse, CreateSnapshotRequest, CreateSnapshotResponse,
    ExecuteWaveRequest, ExecuteWaveResponse, GraphDomain as ProtoGraphDomain, HealthCheckRequest,
    HealthCheckResponse, QueryMemoryPriorRequest, QueryMemoryPriorResponse,
    ResetSessionMemoryRequest, ResetSessionMemoryResponse, RollbackSnapshotRequest,
    RollbackSnapshotResponse,
};

pub const PROTOCOL_VERSION: &str = "azark.cognitive.v1";

/// Concrete gRPC service wrapping `CognitiveRuntime` and `SnapshotStore`.
#[derive(Clone)]
pub struct CognitiveEngineGrpc {
    runtime: Arc<CognitiveRuntime>,
    store: Arc<SnapshotStore>,
}

impl CognitiveEngineGrpc {
    pub fn new(runtime: Arc<CognitiveRuntime>, store: Arc<SnapshotStore>) -> Self {
        Self { runtime, store }
    }

    pub fn into_server(self) -> CognitiveEngineServiceServer<Self> {
        CognitiveEngineServiceServer::new(self)
    }
}

#[tonic::async_trait]
impl CognitiveEngineService for CognitiveEngineGrpc {
    async fn health_check(
        &self,
        _request: Request<HealthCheckRequest>,
    ) -> Result<Response<HealthCheckResponse>, Status> {
        let graph_version = self.runtime.shared_graph().current_version();
        Ok(Response::new(HealthCheckResponse {
            status: "ok".to_string(),
            engine_version: env!("CARGO_PKG_VERSION").to_string(),
            protocol_version: PROTOCOL_VERSION.to_string(),
            graph_version,
        }))
    }

    async fn execute_wave(
        &self,
        request: Request<ExecuteWaveRequest>,
    ) -> Result<Response<ExecuteWaveResponse>, Status> {
        let req = request.into_inner();
        let session_id = parse_session_id(&req.session_id).map_err(|e| *e)?;
        let budget = match req.resource_budget {
            Some(b) => ResourceBudget {
                max_wall_time_ms: b.max_wall_time_ms,
                max_wave_steps: b.max_wave_steps,
                max_active_nodes: b.max_active_nodes,
                max_tokens: b.max_tokens,
                max_memory_mib: b.max_memory_mib,
            },
            None => self.runtime.default_budget().clone(),
        };

        let input_vector = parse_input_vector(&req.input_payload_json).map_err(|e| *e)?;
        let advisory_priors = parse_advisory_priors(&req.advisory_priors).map_err(|e| *e)?;

        let wave_input = WaveInput {
            session_id,
            trace_id: req.trace_id,
            entry_node_id: Some(NodeId(req.entry_node_id)),
            input_vector,
            budget,
            advisory_priors,
        };

        let runtime = Arc::clone(&self.runtime);
        let result = tokio::task::spawn_blocking(move || runtime.execute_wave(&wave_input))
            .await
            .map_err(|e| Status::internal(format!("wave worker join error: {e}")))?
            .map_err(|e| Status::invalid_argument(e.to_string()))?;

        let output_payload_json = serde_json::to_vec(&json!({
            "state_digest_hex": result.state_digest_hex,
            "node_scores": result.node_scores,
            "panicked_nodes": result.panicked_nodes.iter().map(|n| n.0).collect::<Vec<u32>>(),
            "budget_exhaustion_reason": result.budget_exhaustion_reason,
            "estimated_memory_bytes": result.estimated_memory_bytes,
            "elapsed_us": result.elapsed_us,
        }))
        .map_err(|e| Status::internal(format!("output serialization error: {e}")))?;

        Ok(Response::new(ExecuteWaveResponse {
            session_id: result.session_id.as_bytes().to_vec(),
            trace_id: result.trace_id,
            steps_executed: result.steps_executed,
            activated_node_ids: result.activated_node_ids.iter().map(|n| n.0).collect(),
            output_payload_json,
            graph_version: result.graph_version,
            budget_exhausted: result.budget_exhausted,
        }))
    }

    async fn commit_verified_outcome(
        &self,
        request: Request<CommitVerifiedOutcomeRequest>,
    ) -> Result<Response<CommitVerifiedOutcomeResponse>, Status> {
        let req = request.into_inner();
        let proto_receipt = req
            .receipt
            .ok_or_else(|| Status::invalid_argument("receipt is required"))?;
        let receipt = parse_verified_receipt(&proto_receipt).map_err(|e| *e)?;

        let target_ids: Option<Vec<SynapseId>> = if req.proposed_updates.is_empty() {
            None
        } else {
            Some(
                req.proposed_updates
                    .iter()
                    .map(|u| SynapseId(u.synapse_id))
                    .collect(),
            )
        };

        let runtime = Arc::clone(&self.runtime);
        let store = Arc::clone(&self.store);
        let reason = format!("verified_outcome:{}", receipt.receipt_id);

        let (applied_updates, new_graph_version, new_state_digest) =
            tokio::task::spawn_blocking(move || -> Result<_, Box<Status>> {
                let prepared = runtime
                    .prepare_verified_commit(&receipt, target_ids.as_deref())
                    .map_err(|e| Box::new(map_runtime_error(e)))?;
                let entry = store
                    .commit_plastic_transition(
                        &prepared.pre_graph,
                        &prepared.post_graph,
                        &receipt,
                        &prepared.applied_updates,
                        &reason,
                    )
                    .map_err(|e| Box::new(map_persistence_error(e)))?;
                let version = prepared.post_graph.version();
                let digest = entry.new_state_digest;
                runtime.publish_committed_graph(prepared.post_graph);
                Ok((prepared.applied_updates, version, digest))
            })
            .await
            .map_err(|e| Status::internal(format!("plasticity worker join error: {e}")))?
            .map_err(|e| *e)?;

        let proto_updates: Vec<proto::LearningUpdate> = applied_updates
            .iter()
            .map(|u| proto::LearningUpdate {
                update_id: u.update_id.clone(),
                synapse_id: u.synapse_id.0,
                delta_weight: u.delta_weight,
                new_weight: u.new_weight,
                new_confidence: u.new_confidence,
                receipt_evidence_sha256: u.receipt_evidence_sha256.as_bytes().to_vec(),
                provenance_sha256: u.provenance_sha256.as_bytes().to_vec(),
                version: u.version,
            })
            .collect();

        tracing::info!(
            new_graph_version,
            modified_synapses = proto_updates.len(),
            state_digest = %new_state_digest.to_hex(),
            "committed verified plasticity outcome"
        );

        Ok(Response::new(CommitVerifiedOutcomeResponse {
            accepted: true,
            applied_updates: proto_updates,
            new_graph_version,
            rejection_reason: String::new(),
        }))
    }

    async fn query_memory_prior(
        &self,
        request: Request<QueryMemoryPriorRequest>,
    ) -> Result<Response<QueryMemoryPriorResponse>, Status> {
        let req = request.into_inner();
        let session_id = parse_session_id(&req.session_id).map_err(|e| *e)?;
        let target_node = NodeId(req.target_node_id);
        let max_priors = if req.max_priors == 0 {
            1
        } else {
            req.max_priors
        };
        let query_text = req.query_text;
        let runtime = Arc::clone(&self.runtime);

        let priors = tokio::task::spawn_blocking(move || {
            runtime.query_memory_prior(session_id, target_node, &query_text, max_priors)
        })
        .await
        .map_err(|e| Status::internal(format!("memory prior worker join error: {e}")))?
        .map_err(map_runtime_error)?;

        let proto_priors = priors
            .into_iter()
            .map(|p| proto::MemoryPrior {
                prior_id: p.prior_id,
                domain: ProtoGraphDomain::CognitiveGraph as i32,
                target_node: p.target_node.0,
                score: p.score,
                source_digest: p.source_digest.as_bytes().to_vec(),
                summary: p.summary,
                read_only_advisory: true,
            })
            .collect();

        Ok(Response::new(QueryMemoryPriorResponse {
            priors: proto_priors,
        }))
    }

    async fn reset_session_memory(
        &self,
        request: Request<ResetSessionMemoryRequest>,
    ) -> Result<Response<ResetSessionMemoryResponse>, Status> {
        let req = request.into_inner();
        let session_id = parse_session_id(&req.session_id).map_err(|e| *e)?;
        let cleared = self.runtime.reset_session_memory(session_id);
        tracing::info!(
            session_id = %session_id.to_hex(),
            cleared,
            reason = %req.reason,
            "reset session working memory"
        );
        Ok(Response::new(ResetSessionMemoryResponse {
            cleared,
            sessions_affected: u32::from(cleared),
        }))
    }

    async fn create_snapshot(
        &self,
        request: Request<CreateSnapshotRequest>,
    ) -> Result<Response<CreateSnapshotResponse>, Status> {
        let req = request.into_inner();
        let graph = self.runtime.shared_graph().load_full();
        let snapshot_id = SnapshotStore::generate_snapshot_id(graph.version(), &req.snapshot_label);
        let store = Arc::clone(&self.store);
        let label = req.snapshot_label;
        let reason = req.reason;

        let metadata = tokio::task::spawn_blocking(move || {
            store.create_snapshot(&snapshot_id, &label, &reason, &graph)
        })
        .await
        .map_err(|e| Status::internal(format!("snapshot worker join error: {e}")))?
        .map_err(map_persistence_error)?;

        Ok(Response::new(CreateSnapshotResponse {
            snapshot_id: metadata.snapshot_id,
            graph_version: metadata.graph_version,
            snapshot_sha256: metadata.blake3_digest.as_bytes().to_vec(),
        }))
    }

    async fn rollback_snapshot(
        &self,
        request: Request<RollbackSnapshotRequest>,
    ) -> Result<Response<RollbackSnapshotResponse>, Status> {
        let req = request.into_inner();
        if req.snapshot_id.trim().is_empty() {
            return Err(Status::invalid_argument("snapshot_id must not be empty"));
        }
        let store = Arc::clone(&self.store);
        let runtime = Arc::clone(&self.runtime);
        let shared = runtime.shared_graph().clone();
        let snapshot_id = req.snapshot_id;
        let reason = req.reason;

        let metadata = tokio::task::spawn_blocking(move || -> Result<_, Box<Status>> {
            let meta = if let Some(ver_str) = snapshot_id.strip_prefix("version:") {
                let target_ver: u64 = ver_str.parse().map_err(|_| {
                    Box::new(Status::invalid_argument(
                        "version: rollback target must be an unsigned integer",
                    ))
                })?;
                store
                    .rollback_to_version(target_ver, &shared, &reason)
                    .map_err(|e| Box::new(map_persistence_error(e)))?
            } else {
                store
                    .rollback_snapshot(&snapshot_id, &shared, &reason)
                    .map_err(|e| Box::new(map_persistence_error(e)))?
            };
            runtime.restore_traces_from_graph();
            Ok(meta)
        })
        .await
        .map_err(|e| Status::internal(format!("rollback worker join error: {e}")))?
        .map_err(|e| *e)?;

        Ok(Response::new(RollbackSnapshotResponse {
            rolled_back: true,
            restored_graph_version: metadata.graph_version,
        }))
    }

    async fn compile_cluster_manifest(
        &self,
        _request: Request<CompileClusterManifestRequest>,
    ) -> Result<Response<CompileClusterManifestResponse>, Status> {
        Err(Status::unimplemented(
            "CompileClusterManifest is deferred to Phase P7+ in P1",
        ))
    }
}

fn parse_session_id(bytes: &[u8]) -> Result<SessionId, Box<Status>> {
    let arr: [u8; 16] = bytes.try_into().map_err(|_| {
        Box::new(Status::invalid_argument(
            "session_id must be exactly 16 bytes",
        ))
    })?;
    Ok(SessionId::new(arr))
}

fn parse_input_vector(raw: &[u8]) -> Result<Vec<f32>, Box<Status>> {
    if raw.is_empty() {
        return Ok(Vec::new());
    }
    let val: serde_json::Value = serde_json::from_slice(raw).map_err(|e| {
        Box::new(Status::invalid_argument(format!(
            "invalid input_payload_json: {e}"
        )))
    })?;
    let Some(arr) = val.get("input_vector").and_then(|v| v.as_array()) else {
        return Ok(Vec::new());
    };
    let mut out = Vec::with_capacity(arr.len());
    for item in arr {
        let f = item.as_f64().ok_or_else(|| {
            Box::new(Status::invalid_argument(
                "input_vector entries must be numeric",
            ))
        })?;
        out.push(f as f32);
    }
    Ok(out)
}

fn parse_advisory_priors(priors: &[proto::MemoryPrior]) -> Result<Vec<MemoryPrior>, Box<Status>> {
    let mut out = Vec::with_capacity(priors.len());
    for p in priors {
        let domain = match ProtoGraphDomain::try_from(p.domain) {
            Ok(ProtoGraphDomain::KnowledgeGraphRef) => GraphDomain::KnowledgeGraphRef,
            Ok(ProtoGraphDomain::WorkflowGraphRef) => GraphDomain::WorkflowGraphRef,
            Ok(ProtoGraphDomain::CognitiveGraph) => GraphDomain::CognitiveGraph,
            _ => {
                return Err(Box::new(Status::invalid_argument(
                    "invalid MemoryPrior.domain",
                )))
            }
        };
        let digest_bytes: [u8; 32] = p.source_digest.as_slice().try_into().map_err(|_| {
            Box::new(Status::invalid_argument(
                "MemoryPrior.source_digest must be exactly 32 bytes",
            ))
        })?;
        let prior = MemoryPrior {
            prior_id: p.prior_id.clone(),
            domain,
            target_node: NodeId(p.target_node),
            score: p.score,
            source_digest: Digest256::new(digest_bytes),
            summary: p.summary.clone(),
            read_only_advisory: p.read_only_advisory,
        };
        prior
            .validate()
            .map_err(|e| Box::new(Status::invalid_argument(e.to_string())))?;
        out.push(prior);
    }
    Ok(out)
}

fn parse_verified_receipt(
    p: &proto::VerifiedOutcomeReceipt,
) -> Result<VerifiedOutcomeReceipt, Box<Status>> {
    let session_id = parse_session_id(&p.session_id)?;
    let evidence_bytes: [u8; 32] = p.evidence_sha256.as_slice().try_into().map_err(|_| {
        Box::new(Status::invalid_argument(
            "receipt.evidence_sha256 must be exactly 32 bytes",
        ))
    })?;
    let receipt = VerifiedOutcomeReceipt {
        receipt_id: p.receipt_id.clone(),
        session_id,
        trace_id: p.trace_id.clone(),
        reward_signal: p.reward_signal,
        verifier_id: p.verifier_id.clone(),
        evidence_sha256: Digest256::new(evidence_bytes),
        policy_clearance_id: p.policy_clearance_id.clone(),
        verified_at_unix_ms: p.verified_at_unix_ms,
    };
    azark_cog_graph::validate_receipt_for_commit(&receipt)
        .map_err(|e| Box::new(Status::invalid_argument(e.to_string())))?;
    Ok(receipt)
}

fn map_runtime_error(err: RuntimeError) -> Status {
    match err {
        RuntimeError::Graph(azark_cog_graph::GraphError::NonPlasticSynapseImmutable(_)) => {
            Status::failed_precondition(err.to_string())
        }
        other => Status::invalid_argument(other.to_string()),
    }
}

fn map_persistence_error(err: PersistenceError) -> Status {
    match err {
        PersistenceError::EmptySnapshotId => Status::invalid_argument(err.to_string()),
        PersistenceError::SnapshotNotFound(_)
        | PersistenceError::VersionNotFound(_)
        | PersistenceError::ProvenanceNotFound(_) => Status::not_found(err.to_string()),
        PersistenceError::ChecksumMismatch { .. }
        | PersistenceError::MissingChecksum(_)
        | PersistenceError::InvalidChecksumLength(_, _)
        | PersistenceError::VersionMismatch { .. }
        | PersistenceError::InvalidPayload(_) => Status::data_loss(err.to_string()),
        other => Status::internal(other.to_string()),
    }
}

/// Serves `CognitiveEngineService` over loopback TCP (Windows primary / cross-platform test transport).
pub async fn serve_tcp(
    addr: SocketAddr,
    service: CognitiveEngineGrpc,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    serve_tcp_with_shutdown(addr, service, std::future::pending()).await
}

/// Serves `CognitiveEngineService` over loopback TCP until `shutdown` completes.
pub async fn serve_tcp_with_shutdown<F>(
    addr: SocketAddr,
    service: CognitiveEngineGrpc,
    shutdown: F,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>>
where
    F: std::future::Future<Output = ()>,
{
    let listener = TcpListener::bind(addr).await?;
    let incoming = TcpListenerStream::new(listener);
    Server::builder()
        .add_service(service.into_server())
        .serve_with_incoming_shutdown(incoming, shutdown)
        .await?;
    Ok(())
}

/// Ensures any missing parent directories exist for `path`.
pub fn ensure_parent_dir(
    path: &std::path::Path,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)?;
        }
    }
    Ok(())
}

#[cfg(unix)]
struct SocketCleanupGuard {
    path: std::path::PathBuf,
}

#[cfg(unix)]
impl Drop for SocketCleanupGuard {
    fn drop(&mut self) {
        use std::os::unix::fs::FileTypeExt;
        if let Ok(meta) = std::fs::symlink_metadata(&self.path) {
            if meta.file_type().is_socket() {
                let _ = std::fs::remove_file(&self.path);
            }
        }
    }
}

#[cfg(unix)]
fn prepare_uds_socket_path(
    path: &std::path::Path,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    use std::os::unix::fs::FileTypeExt;

    ensure_parent_dir(path)?;

    match std::fs::symlink_metadata(path) {
        Ok(meta) => {
            if !meta.file_type().is_socket() {
                return Err(format!(
                    "refusing to remove non-socket path at UDS target: {}",
                    path.display()
                )
                .into());
            }
            match std::os::unix::net::UnixStream::connect(path) {
                Ok(_live_stream) => {
                    return Err(format!(
                        "UDS socket is already active and listening: {}",
                        path.display()
                    )
                    .into());
                }
                Err(err) => match err.kind() {
                    std::io::ErrorKind::ConnectionRefused | std::io::ErrorKind::NotFound => {
                        match std::fs::remove_file(path) {
                            Ok(()) => {}
                            Err(rm_err) if rm_err.kind() == std::io::ErrorKind::NotFound => {}
                            Err(rm_err) => return Err(rm_err.into()),
                        }
                    }
                    std::io::ErrorKind::WouldBlock => {
                        return Err(format!(
                            "UDS socket appears active (backlog full): {}",
                            path.display()
                        )
                        .into());
                    }
                    _ => return Err(err.into()),
                },
            }
        }
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {}
        Err(err) => return Err(err.into()),
    }

    Ok(())
}

/// Serves `CognitiveEngineService` over a Unix Domain Socket (primary Linux transport).
#[cfg(unix)]
pub async fn serve_uds(
    path: &std::path::Path,
    service: CognitiveEngineGrpc,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    serve_uds_with_shutdown(path, service, std::future::pending()).await
}

/// Serves `CognitiveEngineService` over a Unix Domain Socket (mode `0600`)
/// until `shutdown` completes, removing the socket file on exit.
#[cfg(unix)]
pub async fn serve_uds_with_shutdown<F>(
    path: &std::path::Path,
    service: CognitiveEngineGrpc,
    shutdown: F,
) -> Result<(), Box<dyn std::error::Error + Send + Sync>>
where
    F: std::future::Future<Output = ()>,
{
    use std::os::unix::fs::PermissionsExt;
    use tokio::net::UnixListener;
    use tokio_stream::wrappers::UnixListenerStream;

    prepare_uds_socket_path(path)?;
    let listener = UnixListener::bind(path)?;
    let _cleanup = SocketCleanupGuard {
        path: path.to_path_buf(),
    };
    // Owner-only permissions for local IPC security.
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600))?;
    let incoming = UnixListenerStream::new(listener);
    Server::builder()
        .add_service(service.into_server())
        .serve_with_incoming_shutdown(incoming, shutdown)
        .await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use azark_cog_graph::{build_synthetic_graph, SharedGraph};
    use azark_cog_runtime::RuntimeConfig;
    use proto::cognitive_engine_service_client::CognitiveEngineServiceClient;
    use tempfile::tempdir;
    use tonic::Code;

    async fn spawn_test_server_with_seed(
    ) -> (SocketAddr, tempfile::TempDir, tokio::task::JoinHandle<()>) {
        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("cog_test.redb");
        let store = Arc::new(SnapshotStore::open(&db_path).expect("open store"));
        let graph = build_synthetic_graph(16, 48, 32, 101).expect("graph");
        let shared = SharedGraph::new(graph);
        let runtime = Arc::new(
            CognitiveRuntime::new(shared.clone(), RuntimeConfig::default()).expect("runtime"),
        );
        // Seed session 0x55 working memory so QueryMemoryPrior and ResetSessionMemory are exercised end-to-end.
        let sid = SessionId::new([0x55; 16]);
        let key = azark_cog_memory::SessionScope::encode_query_vector("test", 256);
        let val = azark_cog_memory::SessionScope::encode_query_vector("value-for-test", 256);
        runtime
            .record_session_memory(sid, &key, &val)
            .expect("seed memory");

        let svc = CognitiveEngineGrpc::new(runtime, Arc::clone(&store));

        let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
        let addr = listener.local_addr().expect("local_addr");
        let incoming = TcpListenerStream::new(listener);
        let handle = tokio::spawn(async move {
            let _ = Server::builder()
                .add_service(svc.into_server())
                .serve_with_incoming(incoming)
                .await;
        });
        (addr, dir, handle)
    }

    #[tokio::test]
    async fn rpc_health_wave_snapshot_rollback_and_unimplemented_fail_closed() {
        // Spawn server keeping a runtime handle to seed session memory for RPC test.
        let (addr, _dir, handle) = spawn_test_server_with_seed().await;
        let endpoint = format!("http://{addr}");
        let mut client = CognitiveEngineServiceClient::connect(endpoint)
            .await
            .expect("connect");

        let health = client
            .health_check(HealthCheckRequest {})
            .await
            .expect("health")
            .into_inner();
        assert_eq!(health.status, "ok");
        assert_eq!(health.protocol_version, PROTOCOL_VERSION);
        assert_eq!(health.graph_version, 1);

        let wave = client
            .execute_wave(ExecuteWaveRequest {
                session_id: vec![0x55; 16],
                trace_id: "trace-grpc-1".into(),
                entry_node_id: 0,
                input_payload_json: br#"{"input_vector":[0.1,0.2,0.3]}"#.to_vec(),
                resource_budget: Some(proto::ResourceBudget {
                    max_wall_time_ms: 500,
                    max_wave_steps: 2,
                    max_active_nodes: 16,
                    max_tokens: 0,
                    max_memory_mib: 64,
                }),
                advisory_priors: vec![],
            })
            .await
            .expect("execute_wave")
            .into_inner();
        assert_eq!(wave.steps_executed, 2);
        assert!(!wave.budget_exhausted);
        assert_eq!(wave.graph_version, 1);

        let snap = client
            .create_snapshot(CreateSnapshotRequest {
                snapshot_label: "grpc-snap".into(),
                reason: "integration-test".into(),
            })
            .await
            .expect("create_snapshot")
            .into_inner();
        assert!(!snap.snapshot_id.is_empty());
        assert_eq!(snap.snapshot_sha256.len(), 32);

        let rb = client
            .rollback_snapshot(RollbackSnapshotRequest {
                snapshot_id: snap.snapshot_id,
                reason: "verify-rollback".into(),
            })
            .await
            .expect("rollback_snapshot")
            .into_inner();
        assert!(rb.rolled_back);
        assert_eq!(rb.restored_graph_version, 1);

        // CommitVerifiedOutcome is wired in P2 and fails closed on invalid receipts.
        let e1 = client
            .commit_verified_outcome(CommitVerifiedOutcomeRequest {
                receipt: None,
                proposed_updates: vec![],
            })
            .await
            .expect_err("missing receipt must fail closed");
        assert_eq!(e1.code(), Code::InvalidArgument);

        let bad_digest = client
            .commit_verified_outcome(CommitVerifiedOutcomeRequest {
                receipt: Some(proto::VerifiedOutcomeReceipt {
                    receipt_id: "r-zero".into(),
                    session_id: vec![0x55; 16],
                    trace_id: "t-zero".into(),
                    reward_signal: 1.0,
                    verifier_id: "pytest".into(),
                    evidence_sha256: vec![0u8; 32],
                    policy_clearance_id: "clr-1".into(),
                    verified_at_unix_ms: 1_766_868_000_000,
                }),
                proposed_updates: vec![],
            })
            .await
            .expect_err("zero evidence digest must fail closed");
        assert_eq!(bad_digest.code(), Code::InvalidArgument);

        let bad_reward = client
            .commit_verified_outcome(CommitVerifiedOutcomeRequest {
                receipt: Some(proto::VerifiedOutcomeReceipt {
                    receipt_id: "r-bad".into(),
                    session_id: vec![0x55; 16],
                    trace_id: "t-bad".into(),
                    reward_signal: 2.5,
                    verifier_id: "pytest".into(),
                    evidence_sha256: vec![0xAB; 32],
                    policy_clearance_id: "clr-1".into(),
                    verified_at_unix_ms: 1_766_868_000_000,
                }),
                proposed_updates: vec![],
            })
            .await
            .expect_err("out-of-range reward must fail closed");
        assert_eq!(bad_reward.code(), Code::InvalidArgument);

        let accepted = client
            .commit_verified_outcome(CommitVerifiedOutcomeRequest {
                receipt: Some(proto::VerifiedOutcomeReceipt {
                    receipt_id: "r-ok".into(),
                    session_id: vec![0x55; 16],
                    trace_id: "t-ok".into(),
                    reward_signal: 0.75,
                    verifier_id: "pytest-verifier".into(),
                    evidence_sha256: vec![0xCD; 32],
                    policy_clearance_id: "clr-ok".into(),
                    verified_at_unix_ms: 1_766_868_000_000,
                }),
                proposed_updates: vec![],
            })
            .await
            .expect("valid receipt accepted")
            .into_inner();
        assert!(accepted.accepted);
        assert_eq!(accepted.new_graph_version, 2);

        // Rollback via version:1 restores v1 cleanly and resets traces.
        let rb_ver = client
            .rollback_snapshot(RollbackSnapshotRequest {
                snapshot_id: "version:1".into(),
                reason: "verify-version-rollback".into(),
            })
            .await
            .expect("rollback version:1")
            .into_inner();
        assert!(rb_ver.rolled_back);
        assert_eq!(rb_ver.restored_graph_version, 1);

        // QueryMemoryPrior and ResetSessionMemory are wired end-to-end in P3.
        let prior_resp = client
            .query_memory_prior(QueryMemoryPriorRequest {
                session_id: vec![0x55; 16],
                source_domain: ProtoGraphDomain::CognitiveGraph as i32,
                target_node_id: 2,
                query_text: "test".into(),
                max_priors: 4,
            })
            .await
            .expect("query_memory_prior")
            .into_inner();
        assert_eq!(prior_resp.priors.len(), 1);
        assert!(prior_resp.priors[0].read_only_advisory);
        assert_eq!(
            prior_resp.priors[0].domain,
            ProtoGraphDomain::CognitiveGraph as i32
        );
        assert_eq!(prior_resp.priors[0].target_node, 2);

        // Other sessions must see zero cross-session bleed.
        let other_resp = client
            .query_memory_prior(QueryMemoryPriorRequest {
                session_id: vec![0x66; 16],
                source_domain: ProtoGraphDomain::CognitiveGraph as i32,
                target_node_id: 2,
                query_text: "test".into(),
                max_priors: 4,
            })
            .await
            .expect("other session query")
            .into_inner();
        assert!(other_resp.priors.is_empty());

        let reset_resp = client
            .reset_session_memory(ResetSessionMemoryRequest {
                session_id: vec![0x55; 16],
                reason: "test-reset".into(),
            })
            .await
            .expect("reset_session_memory")
            .into_inner();
        assert!(reset_resp.cleared);
        assert_eq!(reset_resp.sessions_affected, 1);

        let after_reset = client
            .query_memory_prior(QueryMemoryPriorRequest {
                session_id: vec![0x55; 16],
                source_domain: ProtoGraphDomain::CognitiveGraph as i32,
                target_node_id: 2,
                query_text: "test".into(),
                max_priors: 4,
            })
            .await
            .expect("post-reset query")
            .into_inner();
        assert!(after_reset.priors.is_empty());

        // CompileClusterManifest remains explicitly unimplemented until P8.

        let e4 = client
            .compile_cluster_manifest(CompileClusterManifestRequest {
                cluster_id: "c1".into(),
                agent_id: "a1".into(),
                role: "planner".into(),
                approved_tools: vec![],
                permission_scope: vec![],
                resource_budget: None,
                evaluation_report_sha256: vec![],
            })
            .await
            .expect_err("must be unimplemented");
        assert_eq!(e4.code(), Code::Unimplemented);

        handle.abort();
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn uds_lifecycle_creates_dirs_checks_stale_sets_0600_and_cleans_up() {
        use std::os::unix::fs::PermissionsExt;

        let dir = tempdir().expect("tempdir");
        let nested_sock = dir.path().join("deep/runtime/azark-cogd.sock");
        let db_path = dir.path().join("cog_uds_test.redb");
        let store = Arc::new(SnapshotStore::open(&db_path).expect("open store"));
        let graph = build_synthetic_graph(8, 16, 16, 7).expect("graph");
        let shared = SharedGraph::new(graph);
        let runtime =
            Arc::new(CognitiveRuntime::new(shared, RuntimeConfig::default()).expect("runtime"));
        let svc = CognitiveEngineGrpc::new(runtime, store);

        // 1. Refuse to remove a non-socket regular file.
        let regular_file = dir.path().join("not-a-socket");
        std::fs::write(&regular_file, b"keep-me").expect("write regular file");
        assert!(prepare_uds_socket_path(&regular_file).is_err());
        assert_eq!(std::fs::read(&regular_file).expect("read back"), b"keep-me");

        // 2. Create a stale socket file (bind and drop listener without removing file).
        std::fs::create_dir_all(nested_sock.parent().expect("parent")).expect("create parent");
        let stale_listener =
            std::os::unix::net::UnixListener::bind(&nested_sock).expect("bind stale");
        drop(stale_listener);
        assert!(nested_sock.exists());

        // 3. serve_uds_with_shutdown removes stale socket, binds with mode 0600, and cleans up on shutdown.
        let (tx, rx) = tokio::sync::oneshot::channel::<()>();
        let sock_for_task = nested_sock.clone();
        let server_task = tokio::spawn(async move {
            serve_uds_with_shutdown(&sock_for_task, svc, async {
                let _ = rx.await;
            })
            .await
            .expect("serve_uds_with_shutdown");
        });

        // Wait until the new socket is bound and listening.
        let mut ready = false;
        for _ in 0..50 {
            if std::os::unix::net::UnixStream::connect(&nested_sock).is_ok() {
                ready = true;
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
        assert!(ready, "UDS socket did not become ready in time");

        let mode = std::fs::metadata(&nested_sock)
            .expect("metadata")
            .permissions()
            .mode()
            & 0o777;
        assert_eq!(mode, 0o600, "UDS socket permissions must be 0600");

        // 4. Refuse to overwrite a live socket listener.
        assert!(prepare_uds_socket_path(&nested_sock).is_err());

        // 5. Graceful shutdown unlinks the socket file.
        tx.send(()).expect("send shutdown");
        server_task.await.expect("join server task");
        assert!(
            !nested_sock.exists(),
            "UDS socket must be removed on graceful shutdown"
        );

        // 6. Also verify missing parent dirs are created automatically.
        let fresh_sock = dir.path().join("new/nested/dir/azark-cogd.sock");
        prepare_uds_socket_path(&fresh_sock).expect("create missing parents");
        assert!(fresh_sock.parent().expect("parent").is_dir());
    }

    #[tokio::test]
    async fn routing_plastic_profile_records_priors_commits_updates_and_rolls_back_bit_exact() {
        let dir = tempdir().expect("tempdir");
        let db_path = dir.path().join("cog_routing_plastic.redb");
        let store = Arc::new(SnapshotStore::open(&db_path).expect("open store"));
        let graph =
            azark_cog_graph::build_routing_plastic_graph(16, 48, 32, 2026).expect("routing graph");
        let baseline_digest = graph.compute_canonical_digest();
        let shared = SharedGraph::new(graph);
        let runtime =
            Arc::new(CognitiveRuntime::new(shared.clone(), RuntimeConfig::default()).expect("rt"));
        let svc = CognitiveEngineGrpc::new(runtime, Arc::clone(&store));

        let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
        let addr = listener.local_addr().expect("local_addr");
        let incoming = TcpListenerStream::new(listener);
        let handle = tokio::spawn(async move {
            let _ = Server::builder()
                .add_service(svc.into_server())
                .serve_with_incoming(incoming)
                .await;
        });

        let mut client = CognitiveEngineServiceClient::connect(format!("http://{addr}"))
            .await
            .expect("connect");

        // Snapshot v1 baseline before any verified commits.
        let snap = client
            .create_snapshot(CreateSnapshotRequest {
                snapshot_label: "v1-baseline".into(),
                reason: "p36-test".into(),
            })
            .await
            .expect("create_snapshot")
            .into_inner();
        assert_eq!(snap.graph_version, 1);

        let sid_a = vec![0xAA; 16];
        let sid_b = vec![0xBB; 16];

        // ExecuteWave on session A with non-empty input_vector records fast-weight memory
        // and accumulates eligibility traces across plastic routing edges.
        let wave_a = client
            .execute_wave(ExecuteWaveRequest {
                session_id: sid_a.clone(),
                trace_id: "trace-p36-a".into(),
                entry_node_id: 0,
                input_payload_json: br#"{"input_vector":[0.5,-0.25,0.75,0.1]}"#.to_vec(),
                resource_budget: Some(proto::ResourceBudget {
                    max_wall_time_ms: 500,
                    max_wave_steps: 4,
                    max_active_nodes: 16,
                    max_tokens: 0,
                    max_memory_mib: 64,
                }),
                advisory_priors: vec![],
            })
            .await
            .expect("wave_a")
            .into_inner();
        assert!(wave_a.steps_executed >= 2);
        assert_eq!(wave_a.graph_version, 1);

        // Session A gets read-only advisory prior; Session B sees 0 priors (0% bleed).
        let prior_a = client
            .query_memory_prior(QueryMemoryPriorRequest {
                session_id: sid_a.clone(),
                source_domain: ProtoGraphDomain::CognitiveGraph as i32,
                target_node_id: 0,
                query_text: "trace-p36-a".into(),
                max_priors: 4,
            })
            .await
            .expect("prior_a")
            .into_inner();
        assert!(!prior_a.priors.is_empty());
        assert!(prior_a.priors.iter().all(|p| p.read_only_advisory));

        let prior_b_empty = client
            .query_memory_prior(QueryMemoryPriorRequest {
                session_id: sid_b.clone(),
                source_domain: ProtoGraphDomain::CognitiveGraph as i32,
                target_node_id: 0,
                query_text: "trace-p36-a".into(),
                max_priors: 4,
            })
            .await
            .expect("prior_b_empty")
            .into_inner();
        assert!(prior_b_empty.priors.is_empty());

        // Reset session A clears only session A.
        let reset_a = client
            .reset_session_memory(ResetSessionMemoryRequest {
                session_id: sid_a.clone(),
                reason: "p36-reset".into(),
            })
            .await
            .expect("reset_a")
            .into_inner();
        assert!(reset_a.cleared);

        let prior_a_after = client
            .query_memory_prior(QueryMemoryPriorRequest {
                session_id: sid_a.clone(),
                source_domain: ProtoGraphDomain::CognitiveGraph as i32,
                target_node_id: 0,
                query_text: "trace-p36-a".into(),
                max_priors: 4,
            })
            .await
            .expect("prior_a_after")
            .into_inner();
        assert!(prior_a_after.priors.is_empty());

        // Reset session A cleared both its fast-weight memory and eligibility traces;
        // execute a fresh wave for session A before committing a verified outcome.
        let _wave_a_commit = client
            .execute_wave(ExecuteWaveRequest {
                session_id: sid_a.clone(),
                trace_id: "trace-p36-a-commit".into(),
                entry_node_id: 0,
                input_payload_json: br#"{"input_vector":[0.5,-0.25,0.75,0.1]}"#.to_vec(),
                resource_budget: Some(proto::ResourceBudget {
                    max_wall_time_ms: 500,
                    max_wave_steps: 4,
                    max_active_nodes: 16,
                    max_tokens: 0,
                    max_memory_mib: 64,
                }),
                advisory_priors: vec![],
            })
            .await
            .expect("wave_a_commit")
            .into_inner();

        // Verified outcome commits plastic updates (applied_updates_count > 0) while leaving
        // immutable Dependency/DataFlow/Feedback edges untouched.
        let commit = client
            .commit_verified_outcome(CommitVerifiedOutcomeRequest {
                receipt: Some(proto::VerifiedOutcomeReceipt {
                    receipt_id: "r-p36-ok".into(),
                    session_id: sid_a,
                    trace_id: "trace-p36-a".into(),
                    reward_signal: 0.9,
                    verifier_id: "p36-verifier".into(),
                    evidence_sha256: vec![0x5A; 32],
                    policy_clearance_id: "clr-p36-ok".into(),
                    verified_at_unix_ms: 1_766_868_000_000,
                }),
                proposed_updates: vec![],
            })
            .await
            .expect("commit")
            .into_inner();
        assert!(commit.accepted);
        assert_eq!(commit.new_graph_version, 2);
        assert!(!commit.applied_updates.is_empty());

        let v2_graph = shared.load_full();
        assert_ne!(v2_graph.compute_canonical_digest(), baseline_digest);
        for (idx, syn) in v2_graph.synapses().iter().enumerate() {
            if !syn.kind.is_plastic() {
                assert_eq!(v2_graph.syn_activation_counts()[idx], 0);
                assert_eq!(v2_graph.syn_success_counts()[idx], 0);
            }
        }

        // Rollback to version:1 restores bit-exact baseline digest.
        let rb = client
            .rollback_snapshot(RollbackSnapshotRequest {
                snapshot_id: "version:1".into(),
                reason: "p36-rollback".into(),
            })
            .await
            .expect("rollback")
            .into_inner();
        assert!(rb.rolled_back);
        assert_eq!(rb.restored_graph_version, 1);
        assert_eq!(shared.load().compute_canonical_digest(), baseline_digest);

        handle.abort();
    }
}
