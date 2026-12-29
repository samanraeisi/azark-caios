#![forbid(unsafe_code)]

//! Structure-of-Arrays (SoA) cognitive graph, synchronous node kernels, and
//! wait-free concurrent snapshot reads via `arc-swap`.
//!
//! Enforces P0/P1 invariants:
//! - Capability-free `Synapse` edges (validated via `azark-cog-types`).
//! - Frozen synaptic weights in P1 (`try_update_synapse_weight` fails closed).
//! - Contiguous SoA buffers for cache-friendly deterministic wave execution.

use std::collections::HashMap;
use std::sync::Arc;

pub mod consolidation;
pub mod plasticity;

use arc_swap::{ArcSwap, Guard};
use azark_cog_compute::{ComputeBackend, DenseMat, DenseVec, DeterministicRng};
use azark_cog_types::{
    ContractError, Digest256, GraphDomain, LearningEligibility, NodeId, NodeKind, Synapse,
    SynapseId, SynapseKind,
};
use serde::{Deserialize, Serialize};
use thiserror::Error;

pub use consolidation::{
    build_consolidation_candidate, compute_prune_floor, evaluate_replay_gate_for_graphs,
    ConsolidationCandidate, ConsolidationConfig, ConsolidationReport, ProvenanceSignal,
    ReplayGateEvaluation,
};
pub use plasticity::{
    accumulate_eligibility_traces, activation_phi, assert_synapse_capability_free,
    validate_receipt_for_commit, PlasticityCommitOutput, PlasticityConfig, PlasticityRule,
    SynapseEngine,
};

/// Errors returned during graph construction, validation, or mutation attempts.
#[derive(Debug, Error, Clone, PartialEq)]
pub enum GraphError {
    #[error("contract validation failed: {0}")]
    Contract(#[from] ContractError),
    #[error("graph dimension must be > 0")]
    ZeroDimension,
    #[error("duplicate node id: {0:?}")]
    DuplicateNodeId(NodeId),
    #[error("duplicate synapse id: {0:?}")]
    DuplicateSynapseId(SynapseId),
    #[error("unknown node id referenced by synapse: {0:?}")]
    UnknownNodeId(NodeId),
    #[error("unknown synapse id: {0:?}")]
    UnknownSynapseId(SynapseId),
    #[error("node state buffer length mismatch: expected {expected}, got {actual}")]
    StateBufferMismatch { expected: usize, actual: usize },
    #[error("non-finite threshold {value} on node {node_id:?}")]
    InvalidThreshold { node_id: NodeId, value: f32 },
    #[error("non-finite state value {value} at offset {index}")]
    InvalidStateValue { index: usize, value: f32 },
    #[error("synaptic weights are frozen in Phase P1 (no automatic plasticity)")]
    WeightsFrozenInP1,
    #[error("non-plastic or frozen synapse {0:?} cannot be modified by plasticity")]
    NonPlasticSynapseImmutable(SynapseId),
    #[error("outcome receipt evidence_sha256 must not be all zeros")]
    ZeroEvidenceDigest,
    #[error("invalid plasticity configuration: {0}")]
    InvalidPlasticityConfig(&'static str),
    #[error("node array lengths mismatch: {0}")]
    ArrayLengthMismatch(&'static str),
}

/// Specification for constructing a single node in a `CognitiveGraph`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NodeSpec {
    pub id: NodeId,
    pub kind: NodeKind,
    pub threshold: f32,
    pub initial_state: Vec<f32>,
    pub label: String,
}

fn default_zero_digest() -> Digest256 {
    Digest256::new([0u8; 32])
}

/// Serializable canonical representation of a `CognitiveGraph` for snapshotting.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct GraphSnapshotData {
    pub version: u64,
    pub dim: usize,
    pub node_ids: Vec<NodeId>,
    pub node_kinds: Vec<NodeKind>,
    pub node_thresholds: Vec<f32>,
    pub node_states: Vec<f32>,
    pub node_labels: Vec<String>,
    pub synapses: Vec<Synapse>,
    pub frozen: bool,
    // P2 SoA plasticity state (defaulted when omitted by P1 callers)
    #[serde(default)]
    pub syn_activation_counts: Vec<u64>,
    #[serde(default)]
    pub syn_success_counts: Vec<u64>,
    #[serde(default)]
    pub syn_failure_counts: Vec<u64>,
    #[serde(default)]
    pub syn_eligibility_traces: Vec<f32>,
    #[serde(default)]
    pub syn_provenance_hashes: Vec<Digest256>,
    #[serde(default)]
    pub last_node_activations: Vec<f32>,
    #[serde(default = "default_zero_digest")]
    pub provenance_chain_head: Digest256,
}

/// Contiguous Structure-of-Arrays (SoA) cognitive graph with CSR/CSC adjacency.
#[derive(Debug, Clone)]
pub struct CognitiveGraph {
    version: u64,
    dim: usize,
    frozen: bool,

    // SoA node columns
    node_ids: Vec<NodeId>,
    node_kinds: Vec<NodeKind>,
    node_thresholds: Vec<f32>,
    node_states: Vec<f32>,
    node_labels: Vec<String>,
    node_id_to_idx: HashMap<NodeId, usize>,
    last_node_activations: Vec<f32>,

    // Canonical validated P0 Synapse edges (capability-free)
    synapses: Vec<Synapse>,
    synapse_id_to_idx: HashMap<SynapseId, usize>,

    // P2 SoA plasticity state (parallel to `synapses`)
    syn_activation_counts: Vec<u64>,
    syn_success_counts: Vec<u64>,
    syn_failure_counts: Vec<u64>,
    syn_eligibility_traces: Vec<f32>,
    syn_provenance_hashes: Vec<Digest256>,
    provenance_chain_head: Digest256,

    // CSC incoming adjacency (sorted deterministically by source index)
    incoming_offsets: Vec<usize>,
    incoming_sources: Vec<usize>,
    incoming_weights: Vec<f32>,
    incoming_edge_indices: Vec<usize>,

    // CSR outgoing adjacency (sorted deterministically by target index)
    outgoing_offsets: Vec<usize>,
    outgoing_targets: Vec<usize>,
    outgoing_edge_indices: Vec<usize>,
}

impl CognitiveGraph {
    /// Builds a validated SoA `CognitiveGraph`, setting `frozen` dynamically
    /// from whether any synapse is plastic (`VerifiedThreeFactorPlastic`).
    pub fn build(
        version: u64,
        dim: usize,
        nodes: Vec<NodeSpec>,
        synapses: Vec<Synapse>,
    ) -> Result<Self, GraphError> {
        let mut node_ids = Vec::with_capacity(nodes.len());
        let mut node_kinds = Vec::with_capacity(nodes.len());
        let mut node_thresholds = Vec::with_capacity(nodes.len());
        let mut node_states = Vec::with_capacity(nodes.len().saturating_mul(dim));
        let mut node_labels = Vec::with_capacity(nodes.len());

        for spec in nodes {
            if spec.initial_state.len() != dim {
                return Err(GraphError::StateBufferMismatch {
                    expected: dim,
                    actual: spec.initial_state.len(),
                });
            }
            node_ids.push(spec.id);
            node_kinds.push(spec.kind);
            node_thresholds.push(spec.threshold);
            node_states.extend_from_slice(&spec.initial_state);
            node_labels.push(spec.label);
        }

        let num_nodes = node_ids.len();
        let num_syn = synapses.len();
        let has_plastic_edges = synapses
            .iter()
            .any(|s| s.eligibility == LearningEligibility::VerifiedThreeFactorPlastic);
        Self::from_snapshot_data(GraphSnapshotData {
            version,
            dim,
            node_ids,
            node_kinds,
            node_thresholds,
            node_states,
            node_labels,
            synapses,
            frozen: !has_plastic_edges,
            syn_activation_counts: vec![0; num_syn],
            syn_success_counts: vec![0; num_syn],
            syn_failure_counts: vec![0; num_syn],
            syn_eligibility_traces: vec![0.0; num_syn],
            syn_provenance_hashes: vec![Digest256::new([0u8; 32]); num_syn],
            last_node_activations: vec![0.0; num_nodes],
            provenance_chain_head: Digest256::new([0u8; 32]),
        })
    }

    /// Reconstructs and strictly validates a `CognitiveGraph` from snapshot data.
    pub fn from_snapshot_data(data: GraphSnapshotData) -> Result<Self, GraphError> {
        if data.dim == 0 {
            return Err(GraphError::ZeroDimension);
        }
        let n = data.node_ids.len();
        if data.node_kinds.len() != n {
            return Err(GraphError::ArrayLengthMismatch("node_kinds"));
        }
        if data.node_thresholds.len() != n {
            return Err(GraphError::ArrayLengthMismatch("node_thresholds"));
        }
        if data.node_labels.len() != n {
            return Err(GraphError::ArrayLengthMismatch("node_labels"));
        }
        let expected_states = n
            .checked_mul(data.dim)
            .ok_or(GraphError::StateBufferMismatch {
                expected: usize::MAX,
                actual: data.node_states.len(),
            })?;
        if data.node_states.len() != expected_states {
            return Err(GraphError::StateBufferMismatch {
                expected: expected_states,
                actual: data.node_states.len(),
            });
        }

        let mut node_id_to_idx = HashMap::with_capacity(n);
        for (idx, &id) in data.node_ids.iter().enumerate() {
            if node_id_to_idx.insert(id, idx).is_some() {
                return Err(GraphError::DuplicateNodeId(id));
            }
            let threshold = data.node_thresholds[idx];
            if !threshold.is_finite() {
                return Err(GraphError::InvalidThreshold {
                    node_id: id,
                    value: threshold,
                });
            }
        }
        for (index, &value) in data.node_states.iter().enumerate() {
            if !value.is_finite() {
                return Err(GraphError::InvalidStateValue { index, value });
            }
        }

        let mut synapse_id_to_idx = HashMap::with_capacity(data.synapses.len());
        let mut incoming_buckets: Vec<Vec<(usize, usize, f32)>> = vec![Vec::new(); n];
        let mut outgoing_buckets: Vec<Vec<(usize, usize)>> = vec![Vec::new(); n];

        for (edge_idx, syn) in data.synapses.iter().enumerate() {
            syn.validate()?;
            if synapse_id_to_idx.insert(syn.id, edge_idx).is_some() {
                return Err(GraphError::DuplicateSynapseId(syn.id));
            }
            let &src_idx = node_id_to_idx
                .get(&syn.source)
                .ok_or(GraphError::UnknownNodeId(syn.source))?;
            let &dst_idx = node_id_to_idx
                .get(&syn.target)
                .ok_or(GraphError::UnknownNodeId(syn.target))?;
            incoming_buckets[dst_idx].push((src_idx, edge_idx, syn.weight));
            outgoing_buckets[src_idx].push((dst_idx, edge_idx));
        }

        // Deterministic adjacency ordering so parallel reductions are bit-exact.
        let mut incoming_offsets = Vec::with_capacity(n + 1);
        let mut incoming_sources = Vec::with_capacity(data.synapses.len());
        let mut incoming_weights = Vec::with_capacity(data.synapses.len());
        let mut incoming_edge_indices = Vec::with_capacity(data.synapses.len());
        incoming_offsets.push(0);
        for mut bucket in incoming_buckets {
            bucket.sort_unstable_by_key(|&(src_idx, edge_idx, _)| (src_idx, edge_idx));
            for (src_idx, edge_idx, weight) in bucket {
                incoming_sources.push(src_idx);
                incoming_weights.push(weight);
                incoming_edge_indices.push(edge_idx);
            }
            incoming_offsets.push(incoming_sources.len());
        }

        let mut outgoing_offsets = Vec::with_capacity(n + 1);
        let mut outgoing_targets = Vec::with_capacity(data.synapses.len());
        let mut outgoing_edge_indices = Vec::with_capacity(data.synapses.len());
        outgoing_offsets.push(0);
        for mut bucket in outgoing_buckets {
            bucket.sort_unstable_by_key(|&(dst_idx, edge_idx)| (dst_idx, edge_idx));
            for (dst_idx, edge_idx) in bucket {
                outgoing_targets.push(dst_idx);
                outgoing_edge_indices.push(edge_idx);
            }
            outgoing_offsets.push(outgoing_targets.len());
        }

        let m = data.synapses.len();
        let syn_activation_counts = if data.syn_activation_counts.is_empty() {
            vec![0; m]
        } else if data.syn_activation_counts.len() != m {
            return Err(GraphError::ArrayLengthMismatch("syn_activation_counts"));
        } else {
            data.syn_activation_counts
        };
        let syn_success_counts = if data.syn_success_counts.is_empty() {
            vec![0; m]
        } else if data.syn_success_counts.len() != m {
            return Err(GraphError::ArrayLengthMismatch("syn_success_counts"));
        } else {
            data.syn_success_counts
        };
        let syn_failure_counts = if data.syn_failure_counts.is_empty() {
            vec![0; m]
        } else if data.syn_failure_counts.len() != m {
            return Err(GraphError::ArrayLengthMismatch("syn_failure_counts"));
        } else {
            data.syn_failure_counts
        };
        let syn_eligibility_traces = if data.syn_eligibility_traces.is_empty() {
            vec![0.0; m]
        } else if data.syn_eligibility_traces.len() != m {
            return Err(GraphError::ArrayLengthMismatch("syn_eligibility_traces"));
        } else {
            for (index, &value) in data.syn_eligibility_traces.iter().enumerate() {
                if !value.is_finite() {
                    return Err(GraphError::InvalidStateValue { index, value });
                }
            }
            data.syn_eligibility_traces
        };
        let syn_provenance_hashes = if data.syn_provenance_hashes.is_empty() {
            vec![Digest256::new([0u8; 32]); m]
        } else if data.syn_provenance_hashes.len() != m {
            return Err(GraphError::ArrayLengthMismatch("syn_provenance_hashes"));
        } else {
            data.syn_provenance_hashes
        };
        let last_node_activations = if data.last_node_activations.is_empty() {
            vec![0.0; n]
        } else if data.last_node_activations.len() != n {
            return Err(GraphError::ArrayLengthMismatch("last_node_activations"));
        } else {
            for (index, &value) in data.last_node_activations.iter().enumerate() {
                if !value.is_finite() {
                    return Err(GraphError::InvalidStateValue { index, value });
                }
            }
            data.last_node_activations
        };

        Ok(Self {
            version: data.version,
            dim: data.dim,
            frozen: data.frozen,
            node_ids: data.node_ids,
            node_kinds: data.node_kinds,
            node_thresholds: data.node_thresholds,
            node_states: data.node_states,
            node_labels: data.node_labels,
            node_id_to_idx,
            last_node_activations,
            synapses: data.synapses,
            synapse_id_to_idx,
            syn_activation_counts,
            syn_success_counts,
            syn_failure_counts,
            syn_eligibility_traces,
            syn_provenance_hashes,
            provenance_chain_head: data.provenance_chain_head,
            incoming_offsets,
            incoming_sources,
            incoming_weights,
            incoming_edge_indices,
            outgoing_offsets,
            outgoing_targets,
            outgoing_edge_indices,
        })
    }

    /// Exports the canonical serializable snapshot data.
    pub fn to_snapshot_data(&self) -> GraphSnapshotData {
        GraphSnapshotData {
            version: self.version,
            dim: self.dim,
            node_ids: self.node_ids.clone(),
            node_kinds: self.node_kinds.clone(),
            node_thresholds: self.node_thresholds.clone(),
            node_states: self.node_states.clone(),
            node_labels: self.node_labels.clone(),
            synapses: self.synapses.clone(),
            frozen: self.frozen,
            syn_activation_counts: self.syn_activation_counts.clone(),
            syn_success_counts: self.syn_success_counts.clone(),
            syn_failure_counts: self.syn_failure_counts.clone(),
            syn_eligibility_traces: self.syn_eligibility_traces.clone(),
            syn_provenance_hashes: self.syn_provenance_hashes.clone(),
            last_node_activations: self.last_node_activations.clone(),
            provenance_chain_head: self.provenance_chain_head,
        }
    }

    pub fn version(&self) -> u64 {
        self.version
    }

    pub fn dim(&self) -> usize {
        self.dim
    }

    pub fn num_nodes(&self) -> usize {
        self.node_ids.len()
    }

    pub fn num_synapses(&self) -> usize {
        self.synapses.len()
    }

    pub fn is_frozen(&self) -> bool {
        self.frozen
    }

    pub fn node_ids(&self) -> &[NodeId] {
        &self.node_ids
    }

    pub fn node_kinds(&self) -> &[NodeKind] {
        &self.node_kinds
    }

    pub fn node_thresholds(&self) -> &[f32] {
        &self.node_thresholds
    }

    pub fn node_states(&self) -> &[f32] {
        &self.node_states
    }

    pub fn node_labels(&self) -> &[String] {
        &self.node_labels
    }

    pub fn node_state(&self, node_idx: usize) -> &[f32] {
        let start = node_idx * self.dim;
        &self.node_states[start..start + self.dim]
    }

    pub fn node_index(&self, id: NodeId) -> Option<usize> {
        self.node_id_to_idx.get(&id).copied()
    }

    pub fn synapses(&self) -> &[Synapse] {
        &self.synapses
    }

    pub fn synapse_by_id(&self, id: SynapseId) -> Option<&Synapse> {
        self.synapse_id_to_idx
            .get(&id)
            .map(|&idx| &self.synapses[idx])
    }

    pub fn synapse_index(&self, id: SynapseId) -> Option<usize> {
        self.synapse_id_to_idx.get(&id).copied()
    }

    pub fn syn_activation_counts(&self) -> &[u64] {
        &self.syn_activation_counts
    }

    pub fn syn_success_counts(&self) -> &[u64] {
        &self.syn_success_counts
    }

    pub fn syn_failure_counts(&self) -> &[u64] {
        &self.syn_failure_counts
    }

    pub fn syn_eligibility_traces(&self) -> &[f32] {
        &self.syn_eligibility_traces
    }

    pub fn syn_provenance_hashes(&self) -> &[Digest256] {
        &self.syn_provenance_hashes
    }

    pub fn last_node_activations(&self) -> &[f32] {
        &self.last_node_activations
    }

    pub fn provenance_chain_head(&self) -> Digest256 {
        self.provenance_chain_head
    }

    /// Computes a deterministic canonical BLAKE3 digest covering all weights,
    /// traces, counters, node states, thresholds, and provenance chain hashes.
    pub fn compute_canonical_digest(&self) -> Digest256 {
        let mut h = blake3::Hasher::new();
        h.update(&self.version.to_le_bytes());
        h.update(&(self.dim as u32).to_le_bytes());
        h.update(&[u8::from(self.frozen)]);
        h.update(&(self.node_ids.len() as u32).to_le_bytes());
        for &id in &self.node_ids {
            h.update(&id.0.to_le_bytes());
        }
        for &theta in &self.node_thresholds {
            h.update(&theta.to_le_bytes());
        }
        for &s in &self.node_states {
            h.update(&s.to_le_bytes());
        }
        for &a in &self.last_node_activations {
            h.update(&a.to_le_bytes());
        }
        h.update(&(self.synapses.len() as u32).to_le_bytes());
        for syn in &self.synapses {
            h.update(&syn.id.0.to_le_bytes());
            h.update(&syn.source.0.to_le_bytes());
            h.update(&syn.target.0.to_le_bytes());
            h.update(&syn.weight.to_le_bytes());
            h.update(&syn.w_min.to_le_bytes());
            h.update(&syn.w_max.to_le_bytes());
            h.update(&syn.confidence.to_le_bytes());
            h.update(&syn.version.to_le_bytes());
        }
        for &c in &self.syn_activation_counts {
            h.update(&c.to_le_bytes());
        }
        for &c in &self.syn_success_counts {
            h.update(&c.to_le_bytes());
        }
        for &c in &self.syn_failure_counts {
            h.update(&c.to_le_bytes());
        }
        for &z in &self.syn_eligibility_traces {
            h.update(&z.to_le_bytes());
        }
        for p in &self.syn_provenance_hashes {
            h.update(p.as_bytes());
        }
        h.update(self.provenance_chain_head.as_bytes());
        Digest256::new(*h.finalize().as_bytes())
    }

    /// Returns a copy of this graph with all eligibility traces and last activations zeroed.
    pub fn with_reset_traces(&self) -> Self {
        let mut next = self.clone();
        next.syn_eligibility_traces.fill(0.0);
        next.last_node_activations.fill(0.0);
        next
    }

    /// Returns `(source_indices, weights)` for all incoming synapses targeting `node_idx`.
    #[inline]
    pub fn incoming_edges(&self, node_idx: usize) -> (&[usize], &[f32]) {
        let start = self.incoming_offsets[node_idx];
        let end = self.incoming_offsets[node_idx + 1];
        (
            &self.incoming_sources[start..end],
            &self.incoming_weights[start..end],
        )
    }

    /// Returns canonical synapse indices for incoming edges targeting `node_idx`.
    pub fn incoming_edge_indices(&self, node_idx: usize) -> &[usize] {
        let start = self.incoming_offsets[node_idx];
        let end = self.incoming_offsets[node_idx + 1];
        &self.incoming_edge_indices[start..end]
    }

    /// Returns outgoing target node indices and canonical synapse indices from `node_idx`.
    pub fn outgoing_edges(&self, node_idx: usize) -> (&[usize], &[usize]) {
        let start = self.outgoing_offsets[node_idx];
        let end = self.outgoing_offsets[node_idx + 1];
        (
            &self.outgoing_targets[start..end],
            &self.outgoing_edge_indices[start..end],
        )
    }

    /// Explicitly rejects automatic synaptic weight mutation in Phase P1.
    pub fn try_update_synapse_weight(
        &mut self,
        synapse_id: SynapseId,
        _delta: f32,
    ) -> Result<f32, GraphError> {
        if !self.synapse_id_to_idx.contains_key(&synapse_id) {
            return Err(GraphError::UnknownSynapseId(synapse_id));
        }
        Err(GraphError::WeightsFrozenInP1)
    }
}

/// Wait-free concurrent graph snapshot handle backed by `arc-swap`.
#[derive(Clone)]
pub struct SharedGraph {
    inner: Arc<ArcSwap<CognitiveGraph>>,
}

impl SharedGraph {
    pub fn new(graph: CognitiveGraph) -> Self {
        Self {
            inner: Arc::new(ArcSwap::from_pointee(graph)),
        }
    }

    /// Wait-free snapshot guard for read-mostly wave execution and traversals.
    #[inline]
    pub fn load(&self) -> Guard<Arc<CognitiveGraph>> {
        self.inner.load()
    }

    /// Wait-free cloned `Arc<CognitiveGraph>` snapshot handle.
    pub fn load_full(&self) -> Arc<CognitiveGraph> {
        self.inner.load_full()
    }

    /// Atomically publishes a new immutable graph snapshot (e.g., on rollback).
    pub fn swap(&self, next: CognitiveGraph) -> Arc<CognitiveGraph> {
        self.inner.swap(Arc::new(next))
    }

    pub fn current_version(&self) -> u64 {
        self.inner.load().version()
    }
}

/// Immutable per-node inputs passed to a synchronous `CognitiveNodeKernel`.
pub struct NodeContext<'a> {
    pub node_id: NodeId,
    pub node_index: usize,
    pub kind: NodeKind,
    pub threshold: f32,
    pub aggregated_input: &'a [f32],
    pub prior_state: &'a [f32],
}

/// Synchronous hot-path node kernel trait (must never perform async I/O).
///
/// Writes the updated node state vector into `out_state` (length == graph `dim`)
/// and returns the scalar activation score `Gamma(u_v)` used for conditional
/// wave firing `fire_v = 1[Gamma(u_v) >= theta_v]`.
pub trait CognitiveNodeKernel: Send + Sync {
    fn name(&self) -> &str;

    fn evaluate(
        &self,
        ctx: &NodeContext<'_>,
        out_state: &mut [f32],
        backend: &dyn ComputeBackend,
    ) -> f32;
}

/// Deterministic pass-through kernel that blends aggregated input with prior state.
#[derive(Debug, Clone, Copy)]
pub struct IdentityPassThroughKernel {
    pub residual_alpha: f32,
}

impl Default for IdentityPassThroughKernel {
    fn default() -> Self {
        Self {
            residual_alpha: 0.25,
        }
    }
}

impl CognitiveNodeKernel for IdentityPassThroughKernel {
    fn name(&self) -> &str {
        "identity-passthrough-v1"
    }

    fn evaluate(
        &self,
        ctx: &NodeContext<'_>,
        out_state: &mut [f32],
        backend: &dyn ComputeBackend,
    ) -> f32 {
        let keep = 1.0 - self.residual_alpha;
        for ((dst, &inp), &prev) in out_state
            .iter_mut()
            .zip(ctx.aggregated_input.iter())
            .zip(ctx.prior_state.iter())
        {
            *dst = keep * inp + self.residual_alpha * prev;
        }
        let norm = backend.l2_norm(out_state).unwrap_or(0.0);
        let denom = (out_state.len() as f32).sqrt().max(1.0);
        norm / denom
    }
}

/// Deterministic thresholded linear projection kernel using a fixed seeded gain/bias
/// and residual blending with `tanh` bounding.
#[derive(Debug, Clone)]
pub struct ThresholdLinearKernel {
    projection: DenseMat,
    bias: DenseVec,
    residual_alpha: f32,
}

impl ThresholdLinearKernel {
    pub fn new_seeded(dim: usize, seed: u64, residual_alpha: f32) -> Result<Self, GraphError> {
        let projection =
            DenseMat::seeded_projection(dim, dim, seed).map_err(|_| GraphError::ZeroDimension)?;
        let bias = DenseVec::seeded(dim, seed ^ 0x517c_c1b7_2722_0a95, 0.05)
            .map_err(|_| GraphError::ZeroDimension)?;
        Ok(Self {
            projection,
            bias,
            residual_alpha,
        })
    }

    pub fn dim(&self) -> usize {
        self.projection.cols()
    }
}

impl CognitiveNodeKernel for ThresholdLinearKernel {
    fn name(&self) -> &str {
        "threshold-linear-v1"
    }

    fn evaluate(
        &self,
        ctx: &NodeContext<'_>,
        out_state: &mut [f32],
        backend: &dyn ComputeBackend,
    ) -> f32 {
        if backend
            .matvec(&self.projection, ctx.aggregated_input, out_state)
            .is_err()
        {
            out_state.fill(0.0);
            return 0.0;
        }
        let _ = backend.axpy_in_place(1.0, self.bias.as_slice(), out_state);
        let _ = backend.axpy_in_place(self.residual_alpha, ctx.prior_state, out_state);
        backend.tanh_in_place(out_state);
        let norm = backend.l2_norm(out_state).unwrap_or(0.0);
        let denom = (out_state.len() as f32).sqrt().max(1.0);
        norm / denom
    }
}

/// Fast diagonal-gain thresholded linear kernel (`O(d)` per node) for high-throughput
/// deterministic wave propagation across large graphs.
#[derive(Debug, Clone)]
pub struct FastLinearGateKernel {
    gains: Vec<f32>,
    biases: Vec<f32>,
    residual_alpha: f32,
}

impl FastLinearGateKernel {
    pub fn new_seeded(dim: usize, seed: u64, residual_alpha: f32) -> Self {
        let mut rng = DeterministicRng::new(seed);
        let gains = (0..dim).map(|_| 0.5 + 0.5 * rng.next_f32_unit()).collect();
        let biases = (0..dim).map(|_| rng.next_f32_signed() * 0.05).collect();
        Self {
            gains,
            biases,
            residual_alpha,
        }
    }

    /// Branchless, auto-vectorizable Padé `[3,2]` `tanh` approximation bounded to `[-1.0, 1.0]`.
    #[inline]
    fn fast_tanh(x: f32) -> f32 {
        let c = x.clamp(-3.0, 3.0);
        let x2 = c * c;
        c * (27.0 + x2) / (27.0 + 9.0 * x2)
    }
}

impl CognitiveNodeKernel for FastLinearGateKernel {
    fn name(&self) -> &str {
        "fast-linear-gate-v1"
    }

    fn evaluate(
        &self,
        ctx: &NodeContext<'_>,
        out_state: &mut [f32],
        backend: &dyn ComputeBackend,
    ) -> f32 {
        let len = out_state
            .len()
            .min(self.gains.len())
            .min(self.biases.len())
            .min(ctx.aggregated_input.len())
            .min(ctx.prior_state.len());
        let gains = &self.gains[..len];
        let biases = &self.biases[..len];
        let agg = &ctx.aggregated_input[..len];
        let prior = &ctx.prior_state[..len];
        let out = &mut out_state[..len];
        let alpha = self.residual_alpha;
        for i in 0..len {
            let z = gains[i] * agg[i] + alpha * prior[i] + biases[i];
            out[i] = Self::fast_tanh(z);
        }
        let norm = backend.l2_norm(out).unwrap_or(0.0);
        let denom = (len as f32).sqrt().max(1.0);
        norm / denom
    }
}

/// Deterministic verifier stub kernel computing similarity against a seeded probe vector.
#[derive(Debug, Clone)]
pub struct DeterministicVerifierKernel {
    probe: DenseVec,
}

impl DeterministicVerifierKernel {
    pub fn new_seeded(
        dim: usize,
        seed: u64,
        backend: &dyn ComputeBackend,
    ) -> Result<Self, GraphError> {
        let probe =
            DenseVec::seeded_unit(dim, seed, backend).map_err(|_| GraphError::ZeroDimension)?;
        Ok(Self { probe })
    }
}

impl CognitiveNodeKernel for DeterministicVerifierKernel {
    fn name(&self) -> &str {
        "deterministic-verifier-stub-v1"
    }

    fn evaluate(
        &self,
        ctx: &NodeContext<'_>,
        out_state: &mut [f32],
        backend: &dyn ComputeBackend,
    ) -> f32 {
        for (dst, &inp) in out_state.iter_mut().zip(ctx.aggregated_input.iter()) {
            *dst = inp.clamp(-1.0, 1.0);
        }
        let raw = backend.dot(out_state, self.probe.as_slice()).unwrap_or(0.0);
        (0.5 * (raw.tanh() + 1.0)).clamp(0.0, 1.0)
    }
}

/// Deterministic synthetic cognitive graph builder used by tests, `azark-cogd`,
/// and the P1 falsification benchmark.
///
/// All P1 synthetic synapses use `LearningEligibility::Frozen`.
pub fn build_synthetic_graph(
    num_nodes: usize,
    num_synapses: usize,
    dim: usize,
    seed: u64,
) -> Result<CognitiveGraph, GraphError> {
    if dim == 0 {
        return Err(GraphError::ZeroDimension);
    }
    const KINDS: [NodeKind; 12] = [
        NodeKind::Perception,
        NodeKind::Classifier,
        NodeKind::Planner,
        NodeKind::Reasoner,
        NodeKind::MemoryReader,
        NodeKind::MemoryAdvisor,
        NodeKind::Retriever,
        NodeKind::Verifier,
        NodeKind::Critic,
        NodeKind::Synthesizer,
        NodeKind::Router,
        NodeKind::Coordinator,
    ];
    let mut rng = DeterministicRng::new(seed);
    let mut nodes = Vec::with_capacity(num_nodes);
    for i in 0..num_nodes {
        let initial_state: Vec<f32> = (0..dim).map(|_| rng.next_f32_signed() * 0.5).collect();
        let threshold = 0.15 + 0.35 * rng.next_f32_unit();
        nodes.push(NodeSpec {
            id: NodeId(i as u32),
            kind: KINDS[i % KINDS.len()],
            threshold,
            initial_state,
            label: format!("node-{i}"),
        });
    }

    let mut synapses = Vec::with_capacity(num_synapses);
    if num_nodes > 0 {
        for e in 0..num_synapses {
            // Deterministic connected ring backbone first, then seeded sparse edges.
            let (src, dst) = if e < num_nodes {
                (e, (e + 1) % num_nodes)
            } else {
                let s = (rng.next_u64() as usize) % num_nodes;
                let mut t = (rng.next_u64() as usize) % num_nodes;
                if num_nodes > 1 && t == s {
                    t = (t + 1) % num_nodes;
                }
                (s, t)
            };
            let weight = 0.1 + 0.8 * rng.next_f32_unit();
            let syn = Synapse::new(
                SynapseId(e as u32),
                NodeId(src as u32),
                NodeId(dst as u32),
                GraphDomain::CognitiveGraph,
                SynapseKind::Activation,
                weight,
                0.0,
                1.0,
                0.9,
                LearningEligibility::Frozen,
                1,
            )?;
            synapses.push(syn);
        }
    }

    CognitiveGraph::build(1, dim, nodes, synapses)
}

/// Deterministic cognitive routing graph builder for Phase P3.6 opt-in
/// `routing_plastic` daemon profile.
///
/// Includes both:
/// - Immutable structural edges (`Dependency`, `DataFlow`, `Feedback` -> `Frozen`)
/// - Capability-free plastic routing edges (`Activation`, `LearnedAssociation`,
///   `Delegation` -> `VerifiedThreeFactorPlastic`)
///
/// Plastic weights remain unchanged during `execute_wave` and only update
/// through `SynapseEngine::commit_verified_outcome` with a validated receipt.
pub fn build_routing_plastic_graph(
    num_nodes: usize,
    num_synapses: usize,
    dim: usize,
    seed: u64,
) -> Result<CognitiveGraph, GraphError> {
    if dim == 0 {
        return Err(GraphError::ZeroDimension);
    }
    const KINDS: [NodeKind; 12] = [
        NodeKind::Perception,
        NodeKind::Classifier,
        NodeKind::Planner,
        NodeKind::Reasoner,
        NodeKind::MemoryReader,
        NodeKind::MemoryAdvisor,
        NodeKind::Retriever,
        NodeKind::Verifier,
        NodeKind::Critic,
        NodeKind::Synthesizer,
        NodeKind::Router,
        NodeKind::Coordinator,
    ];
    let mut rng = DeterministicRng::new(seed ^ 0x5036_0001_u64);
    let mut nodes = Vec::with_capacity(num_nodes);
    for i in 0..num_nodes {
        let initial_state: Vec<f32> = (0..dim).map(|_| rng.next_f32_signed() * 0.5).collect();
        let threshold = 0.15 + 0.30 * rng.next_f32_unit();
        nodes.push(NodeSpec {
            id: NodeId(i as u32),
            kind: KINDS[i % KINDS.len()],
            threshold,
            initial_state,
            label: format!("route-node-{i}"),
        });
    }

    let mut synapses = Vec::with_capacity(num_synapses);
    if num_nodes > 0 {
        for e in 0..num_synapses {
            let (src, dst) = if e < num_nodes {
                (e, (e + 1) % num_nodes)
            } else {
                let s = (rng.next_u64() as usize) % num_nodes;
                let mut t = (rng.next_u64() as usize) % num_nodes;
                if num_nodes > 1 && t == s {
                    t = (t + 1) % num_nodes;
                }
                (s, t)
            };

            let (kind, eligibility, weight, w_min, w_max, confidence) = match e % 6 {
                0 => (
                    SynapseKind::Activation,
                    LearningEligibility::VerifiedThreeFactorPlastic,
                    0.25 + 0.50 * rng.next_f32_unit(),
                    0.05,
                    0.95,
                    0.5,
                ),
                1 => (
                    SynapseKind::LearnedAssociation,
                    LearningEligibility::VerifiedThreeFactorPlastic,
                    0.25 + 0.50 * rng.next_f32_unit(),
                    0.05,
                    0.95,
                    0.5,
                ),
                2 => (
                    SynapseKind::Delegation,
                    LearningEligibility::VerifiedThreeFactorPlastic,
                    0.25 + 0.50 * rng.next_f32_unit(),
                    0.10,
                    0.90,
                    0.5,
                ),
                3 => (
                    SynapseKind::Dependency,
                    LearningEligibility::Frozen,
                    0.30 + 0.40 * rng.next_f32_unit(),
                    0.0,
                    1.0,
                    1.0,
                ),
                4 => (
                    SynapseKind::DataFlow,
                    LearningEligibility::Frozen,
                    0.30 + 0.40 * rng.next_f32_unit(),
                    0.0,
                    1.0,
                    1.0,
                ),
                _ => (
                    SynapseKind::Feedback,
                    LearningEligibility::Frozen,
                    0.30 + 0.40 * rng.next_f32_unit(),
                    0.0,
                    1.0,
                    1.0,
                ),
            };

            let syn = Synapse::new(
                SynapseId(e as u32),
                NodeId(src as u32),
                NodeId(dst as u32),
                GraphDomain::CognitiveGraph,
                kind,
                weight,
                w_min,
                w_max,
                confidence,
                eligibility,
                1,
            )?;
            assert_synapse_capability_free(&syn)?;
            synapses.push(syn);
        }
    }

    CognitiveGraph::build(1, dim, nodes, synapses)
}

#[cfg(test)]
mod tests {
    use super::*;
    use azark_cog_compute::CpuSimdBackend;
    use std::thread;

    #[test]
    fn builds_valid_soa_graph_and_enforces_p1_frozen_weights() {
        let mut graph = build_synthetic_graph(16, 48, 32, 99).expect("build synthetic graph");
        assert_eq!(graph.num_nodes(), 16);
        assert_eq!(graph.num_synapses(), 48);
        assert_eq!(graph.dim(), 32);
        assert!(graph.is_frozen());
        assert_eq!(graph.node_states().len(), 16 * 32);

        let err = graph
            .try_update_synapse_weight(SynapseId(0), 0.1)
            .expect_err("P1 must reject weight mutations");
        assert_eq!(err, GraphError::WeightsFrozenInP1);

        let err = graph
            .try_update_synapse_weight(SynapseId(9999), 0.1)
            .expect_err("unknown synapse id");
        assert_eq!(err, GraphError::UnknownSynapseId(SynapseId(9999)));
    }

    #[test]
    fn rejects_invalid_synapse_endpoints_and_non_finite_state() {
        let bad_node = NodeSpec {
            id: NodeId(0),
            kind: NodeKind::Perception,
            threshold: 0.2,
            initial_state: vec![0.0, f32::NAN],
            label: "bad".into(),
        };
        let err = CognitiveGraph::build(1, 2, vec![bad_node], vec![]).expect_err("nan state");
        assert!(matches!(
            err,
            GraphError::InvalidStateValue { index: 1, .. }
        ));

        let ok_node = NodeSpec {
            id: NodeId(0),
            kind: NodeKind::Perception,
            threshold: 0.2,
            initial_state: vec![0.1, 0.2],
            label: "ok".into(),
        };
        let dangling = Synapse::new(
            SynapseId(1),
            NodeId(0),
            NodeId(42),
            GraphDomain::CognitiveGraph,
            SynapseKind::DataFlow,
            0.5,
            0.0,
            1.0,
            1.0,
            LearningEligibility::Frozen,
            1,
        )
        .expect("valid contract synapse");
        let err =
            CognitiveGraph::build(1, 2, vec![ok_node], vec![dangling]).expect_err("dangling edge");
        assert_eq!(err, GraphError::UnknownNodeId(NodeId(42)));
    }

    #[test]
    fn builtin_kernels_produce_finite_deterministic_scores() {
        let backend = CpuSimdBackend::new();
        let dim = 16;
        let inp = vec![0.5_f32; dim];
        let prior = vec![0.1_f32; dim];
        let ctx = NodeContext {
            node_id: NodeId(0),
            node_index: 0,
            kind: NodeKind::Reasoner,
            threshold: 0.3,
            aggregated_input: &inp,
            prior_state: &prior,
        };

        let mut out_a = vec![0.0_f32; dim];
        let id_kernel = IdentityPassThroughKernel::default();
        let s1 = id_kernel.evaluate(&ctx, &mut out_a, &backend);
        assert!(s1.is_finite() && s1 >= 0.0);

        let mut out_b = vec![0.0_f32; dim];
        let lin_kernel = ThresholdLinearKernel::new_seeded(dim, 123, 0.2).expect("lin kernel");
        let s2 = lin_kernel.evaluate(&ctx, &mut out_b, &backend);
        assert!(s2.is_finite() && (0.0..=1.01).contains(&s2));

        let mut out_c = vec![0.0_f32; dim];
        let gate_kernel = FastLinearGateKernel::new_seeded(dim, 456, 0.2);
        let s3 = gate_kernel.evaluate(&ctx, &mut out_c, &backend);
        assert!(s3.is_finite() && (0.0..=1.01).contains(&s3));

        let mut out_d = vec![0.0_f32; dim];
        let ver_kernel =
            DeterministicVerifierKernel::new_seeded(dim, 789, &backend).expect("verifier kernel");
        let s4 = ver_kernel.evaluate(&ctx, &mut out_d, &backend);
        assert!(s4.is_finite() && (0.0..=1.0).contains(&s4));
    }

    #[test]
    fn shared_graph_supports_wait_free_concurrent_reads_and_swaps() {
        let g1 = build_synthetic_graph(8, 16, 8, 1).expect("g1");
        let g2 = CognitiveGraph::from_snapshot_data(GraphSnapshotData {
            version: 2,
            ..g1.to_snapshot_data()
        })
        .expect("g2");
        let shared = SharedGraph::new(g1);

        let readers: Vec<_> = (0..4)
            .map(|_| {
                let handle = shared.clone();
                thread::spawn(move || {
                    let mut seen_v1 = false;
                    let mut seen_v2 = false;
                    for _ in 0..500 {
                        let snap = handle.load();
                        let v = snap.version();
                        assert!(v == 1 || v == 2);
                        assert_eq!(snap.num_nodes(), 8);
                        if v == 1 {
                            seen_v1 = true;
                        } else {
                            seen_v2 = true;
                        }
                    }
                    seen_v1 || seen_v2
                })
            })
            .collect();

        shared.swap(g2);
        assert_eq!(shared.current_version(), 2);

        for t in readers {
            assert!(t.join().expect("reader thread joined"));
        }
    }

    #[test]
    fn plasticity_engine_updates_plastic_edges_and_protects_immutable_edges() {
        use azark_cog_types::{SessionId, VerifiedOutcomeReceipt};

        let nodes = vec![
            NodeSpec {
                id: NodeId(0),
                kind: NodeKind::Perception,
                threshold: 0.2,
                initial_state: vec![0.4; 4],
                label: "src".into(),
            },
            NodeSpec {
                id: NodeId(1),
                kind: NodeKind::Reasoner,
                threshold: 0.2,
                initial_state: vec![0.3; 4],
                label: "dst".into(),
            },
        ];
        let synapses = vec![
            Synapse::new(
                SynapseId(1),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Activation,
                0.5,
                0.05,
                0.95,
                0.5,
                LearningEligibility::VerifiedThreeFactorPlastic,
                1,
            )
            .expect("activation"),
            Synapse::new(
                SynapseId(2),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::LearnedAssociation,
                0.5,
                0.05,
                0.95,
                0.5,
                LearningEligibility::VerifiedThreeFactorPlastic,
                1,
            )
            .expect("learned"),
            Synapse::new(
                SynapseId(3),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Delegation,
                0.5,
                0.1,
                0.9,
                0.5,
                LearningEligibility::VerifiedThreeFactorPlastic,
                1,
            )
            .expect("delegation"),
            Synapse::new(
                SynapseId(4),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Dependency,
                0.7,
                0.0,
                1.0,
                1.0,
                LearningEligibility::Frozen,
                1,
            )
            .expect("dependency"),
            Synapse::new(
                SynapseId(5),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::DataFlow,
                0.6,
                0.0,
                1.0,
                1.0,
                LearningEligibility::Frozen,
                1,
            )
            .expect("data_flow"),
            Synapse::new(
                SynapseId(6),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Feedback,
                0.4,
                0.0,
                1.0,
                1.0,
                LearningEligibility::Frozen,
                1,
            )
            .expect("feedback"),
        ];
        let g = CognitiveGraph::build(1, 4, nodes, synapses).expect("build");
        let mut traces = vec![0.0_f32; g.num_synapses()];
        accumulate_eligibility_traces(&g, 0.85, &[0.9, 0.8], &[0.8, 0.9], &mut traces, None)
            .expect("traces");
        assert!(traces[0] > 0.0 && traces[1] > 0.0 && traces[2] > 0.0);
        assert_eq!(traces[3], 0.0);
        assert_eq!(traces[4], 0.0);
        assert_eq!(traces[5], 0.0);

        let engine = SynapseEngine::new(PlasticityConfig::default()).expect("engine");
        let good_receipt = VerifiedOutcomeReceipt {
            receipt_id: "r-ok".into(),
            session_id: SessionId::new([0x11; 16]),
            trace_id: "t-ok".into(),
            reward_signal: 1.0,
            verifier_id: "pytest-verifier".into(),
            evidence_sha256: Digest256::new([0xAB; 32]),
            policy_clearance_id: "clr-1".into(),
            verified_at_unix_ms: 1_766_868_000_000,
        };

        // Zero evidence digest must fail closed.
        let zero_receipt = VerifiedOutcomeReceipt {
            evidence_sha256: Digest256::new([0u8; 32]),
            ..good_receipt.clone()
        };
        assert_eq!(
            engine
                .commit_verified_outcome(&g, &zero_receipt, &traces, &[0.8, 0.9], None)
                .expect_err("zero digest must fail")
                .to_string(),
            GraphError::ZeroEvidenceDigest.to_string()
        );

        // Explicitly targeting an immutable synapse must fail closed.
        assert!(matches!(
            engine.commit_verified_outcome(
                &g,
                &good_receipt,
                &traces,
                &[0.8, 0.9],
                Some(&[SynapseId(4)])
            ),
            Err(GraphError::NonPlasticSynapseImmutable(SynapseId(4)))
        ));

        let out = engine
            .commit_verified_outcome(&g, &good_receipt, &traces, &[0.8, 0.9], None)
            .expect("commit");
        assert_eq!(out.next_graph.version(), 2);
        assert_eq!(out.applied_updates.len(), 3);
        assert_ne!(out.new_provenance_head, Digest256::new([0u8; 32]));
        assert!(out.next_graph.synapse_by_id(SynapseId(1)).unwrap().weight > 0.5);
        assert!(out.next_graph.synapse_by_id(SynapseId(2)).unwrap().weight > 0.5);
        // Beta-Bernoulli confidence: (1+1)/(1+1+1+0) = 2/3
        let del = out.next_graph.synapse_by_id(SynapseId(3)).unwrap();
        assert!((del.confidence - (2.0 / 3.0)).abs() < 1e-5);
        // Immutable structural edges strictly untouched
        assert_eq!(
            out.next_graph.synapse_by_id(SynapseId(4)).unwrap().weight,
            0.7
        );
        assert_eq!(
            out.next_graph.synapse_by_id(SynapseId(5)).unwrap().weight,
            0.6
        );
        assert_eq!(
            out.next_graph.synapse_by_id(SynapseId(6)).unwrap().weight,
            0.4
        );
        assert_eq!(out.next_graph.syn_success_counts()[0], 1);
        assert_eq!(out.next_graph.syn_activation_counts()[0], 1);
        assert_eq!(out.next_graph.syn_failure_counts()[3], 0);
        for syn in out.next_graph.synapses() {
            assert_synapse_capability_free(syn).expect("capability-free");
        }
    }

    #[test]
    fn routing_plastic_graph_contains_frozen_and_plastic_capability_free_edges() {
        let g = build_routing_plastic_graph(24, 96, 64, 2026).expect("routing plastic graph");
        assert_eq!(g.num_nodes(), 24);
        assert_eq!(g.num_synapses(), 96);
        assert_eq!(g.dim(), 64);
        assert!(!g.is_frozen());

        let mut plastic_count = 0usize;
        let mut frozen_count = 0usize;
        for syn in g.synapses() {
            assert_synapse_capability_free(syn).expect("capability-free");
            match syn.eligibility {
                LearningEligibility::VerifiedThreeFactorPlastic => {
                    assert!(syn.kind.is_plastic());
                    plastic_count += 1;
                }
                LearningEligibility::Frozen => {
                    assert!(!syn.kind.is_plastic());
                    frozen_count += 1;
                }
                LearningEligibility::SessionWorkingMemoryOnly => {
                    panic!("unexpected SessionWorkingMemoryOnly eligibility in routing_plastic")
                }
            }
        }
        assert!(plastic_count > 0 && frozen_count > 0);
        assert_eq!(plastic_count + frozen_count, 96);
    }
}
