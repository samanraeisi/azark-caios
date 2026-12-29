#![forbid(unsafe_code)]

//! Deterministic wave activation runtime for the AZARK CAIOS cognitive graph.
//!
//! Key guarantees:
//! - Explicitly bounded `rayon` thread pool (default 4 threads).
//! - Wait-free snapshot acquisition via `arc-swap` (`SharedGraph`).
//! - Strict `ResourceBudget` enforcement (memory, wall-time, steps, active nodes).
//! - Per-node panic isolation via `std::panic::catch_unwind`.
//! - Session-scoped eligibility traces (`TraceBank`) and Delta-Rule Fast Weights
//!   (`FastWeightBank`) with bounded LRU eviction and zero cross-session bleed.
//! - Plasticity updates happen exclusively via `prepare_verified_commit` /
//!   `publish_committed_graph` after receipt verification and `redb` persistence.
//! - Bit-exact deterministic output across runs and process restarts.

use std::collections::HashMap;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use azark_cog_compute::{ComputeBackend, CpuSimdBackend};
use azark_cog_graph::{
    accumulate_eligibility_traces, build_consolidation_candidate, CognitiveGraph,
    CognitiveNodeKernel, ConsolidationCandidate, ConsolidationConfig, FastLinearGateKernel,
    GraphError, NodeContext, PlasticityConfig, ProvenanceSignal, SharedGraph, SynapseEngine,
};
use azark_cog_memory::{
    FastWeightBank, FastWeightConfig, MemoryError, SessionMemoryPrior, SessionScope,
};
use azark_cog_types::{
    ContractError, Digest256, LearningUpdate, MemoryPrior, NodeId, ResourceBudget, SessionId,
    SynapseId, VerifiedOutcomeReceipt,
};
use rayon::prelude::*;
use rayon::{ThreadPool, ThreadPoolBuilder};
use serde::{Deserialize, Serialize};
use thiserror::Error;

/// Errors returned by `CognitiveRuntime`.
#[derive(Debug, Error)]
pub enum RuntimeError {
    #[error("thread pool initialization failed: {0}")]
    ThreadPoolBuild(String),
    #[error("invalid runtime configuration: {0}")]
    InvalidConfig(&'static str),
    #[error("contract validation failed: {0}")]
    Contract(#[from] ContractError),
    #[error("graph error: {0}")]
    Graph(#[from] GraphError),
    #[error("working-memory error: {0}")]
    Memory(#[from] MemoryError),
    #[error("unknown entry node id: {0:?}")]
    UnknownEntryNode(NodeId),
    #[error("input vector length {actual} exceeds graph dimension {dim}")]
    InputVectorTooLarge { actual: usize, dim: usize },
    #[error("non-finite value in input vector at index {index}: {value}")]
    NonFiniteInput { index: usize, value: f32 },
}

/// Runtime configuration for `CognitiveRuntime`.
#[derive(Debug, Clone)]
pub struct RuntimeConfig {
    pub thread_pool_size: usize,
    pub default_budget: ResourceBudget,
    pub plasticity: PlasticityConfig,
    pub memory: FastWeightConfig,
}

impl Default for RuntimeConfig {
    fn default() -> Self {
        Self {
            thread_pool_size: 4,
            default_budget: ResourceBudget {
                max_wall_time_ms: 500,
                max_wave_steps: 4,
                max_active_nodes: 256,
                max_tokens: 0,
                max_memory_mib: 64,
            },
            plasticity: PlasticityConfig::default(),
            memory: FastWeightConfig::default(),
        }
    }
}

/// Prepared immutable transition ready for atomic `redb` commit before `arc-swap`.
#[derive(Debug, Clone)]
pub struct PreparedPlasticCommit {
    pub pre_graph: Arc<CognitiveGraph>,
    pub post_graph: CognitiveGraph,
    pub applied_updates: Vec<LearningUpdate>,
    pub new_provenance_head: Digest256,
    pub new_state_digest: Digest256,
}

/// Prepared homeostatic consolidation candidate ready for gate check + `redb` commit.
#[derive(Debug, Clone)]
pub struct PreparedConsolidation {
    pub pre_graph: Arc<CognitiveGraph>,
    pub candidate: ConsolidationCandidate,
    pub pre_state_digest: Digest256,
    pub post_state_digest: Digest256,
}

#[derive(Debug, Clone)]
struct TraceSlot {
    traces: Vec<f32>,
    last_activations: Vec<f32>,
    last_access_tick: u64,
}

const DEFAULT_TRACE_SESSION: SessionId = SessionId::new([0u8; 16]);

/// Session-scoped eligibility trace bank with bounded LRU capacity matching `FastWeightBank`.
struct TraceBank {
    max_sessions: usize,
    slots: HashMap<SessionId, TraceSlot>,
    tick: u64,
}

impl TraceBank {
    fn new(max_sessions: usize) -> Self {
        Self {
            max_sessions: max_sessions.max(1),
            slots: HashMap::with_capacity(max_sessions.min(64)),
            tick: 0,
        }
    }

    fn slot_mut(&mut self, session_id: SessionId, graph: &CognitiveGraph) -> &mut TraceSlot {
        self.tick = self.tick.saturating_add(1);
        let tick = self.tick;
        if !self.slots.contains_key(&session_id) && self.slots.len() >= self.max_sessions {
            self.evict_lru();
        }
        let slot = self.slots.entry(session_id).or_insert_with(|| TraceSlot {
            traces: graph.syn_eligibility_traces().to_vec(),
            last_activations: graph.last_node_activations().to_vec(),
            last_access_tick: tick,
        });
        slot.last_access_tick = tick;
        if slot.traces.len() != graph.num_synapses() {
            slot.traces = vec![0.0_f32; graph.num_synapses()];
        }
        if slot.last_activations.len() != graph.num_nodes() {
            slot.last_activations = vec![0.0_f32; graph.num_nodes()];
        }
        slot
    }

    fn read_for_commit(
        &self,
        session_id: SessionId,
        graph: &CognitiveGraph,
    ) -> (Vec<f32>, Vec<f32>) {
        match self.slots.get(&session_id) {
            Some(slot) => (
                if slot.traces.len() == graph.num_synapses() {
                    slot.traces.clone()
                } else {
                    vec![0.0_f32; graph.num_synapses()]
                },
                if slot.last_activations.len() == graph.num_nodes() {
                    slot.last_activations.clone()
                } else {
                    vec![0.0_f32; graph.num_nodes()]
                },
            ),
            None => (
                graph.syn_eligibility_traces().to_vec(),
                graph.last_node_activations().to_vec(),
            ),
        }
    }

    fn reset_session(&mut self, session_id: SessionId) -> bool {
        if let Some(mut slot) = self.slots.remove(&session_id) {
            slot.traces.fill(0.0);
            slot.last_activations.fill(0.0);
            true
        } else {
            false
        }
    }

    fn clear_all(&mut self) {
        for slot in self.slots.values_mut() {
            slot.traces.fill(0.0);
            slot.last_activations.fill(0.0);
        }
        self.slots.clear();
    }

    fn evict_lru(&mut self) {
        if let Some((&oldest_id, _)) = self
            .slots
            .iter()
            .min_by_key(|(_, slot)| slot.last_access_tick)
        {
            if let Some(mut evicted) = self.slots.remove(&oldest_id) {
                evicted.traces.fill(0.0);
                evicted.last_activations.fill(0.0);
            }
        }
    }
}

/// Input parameters for a single deterministic wave execution.
#[derive(Debug, Clone)]
pub struct WaveInput {
    pub session_id: SessionId,
    pub trace_id: String,
    pub entry_node_id: Option<NodeId>,
    pub input_vector: Vec<f32>,
    pub budget: ResourceBudget,
    pub advisory_priors: Vec<MemoryPrior>,
}

impl WaveInput {
    pub fn minimal(
        session_id: SessionId,
        trace_id: impl Into<String>,
        budget: ResourceBudget,
    ) -> Self {
        Self {
            session_id,
            trace_id: trace_id.into(),
            entry_node_id: None,
            input_vector: Vec::new(),
            budget,
            advisory_priors: Vec::new(),
        }
    }
}

/// Deterministic output produced by a wave execution.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WaveResult {
    pub session_id: SessionId,
    pub trace_id: String,
    pub steps_executed: u32,
    pub activated_node_ids: Vec<NodeId>,
    pub node_scores: Vec<f32>,
    pub final_states: Vec<f32>,
    pub graph_version: u64,
    pub budget_exhausted: bool,
    pub budget_exhaustion_reason: Option<String>,
    pub panicked_nodes: Vec<NodeId>,
    pub state_digest_hex: String,
    pub estimated_memory_bytes: usize,
    pub elapsed_us: u64,
}

/// Deterministic bounded-pool cognitive wave scheduler with verified P2 plasticity.
pub struct CognitiveRuntime {
    shared_graph: SharedGraph,
    pool: ThreadPool,
    thread_pool_size: usize,
    default_budget: ResourceBudget,
    backend: Arc<dyn ComputeBackend>,
    kernel: Arc<dyn CognitiveNodeKernel>,
    synapse_engine: SynapseEngine,
    trace_bank: Mutex<TraceBank>,
    session_memory: Mutex<FastWeightBank>,
}

impl CognitiveRuntime {
    /// Creates a runtime with the default deterministic CPU SIMD backend and fast linear gate kernel.
    pub fn new(shared_graph: SharedGraph, config: RuntimeConfig) -> Result<Self, RuntimeError> {
        let dim = shared_graph.load().dim();
        let backend: Arc<dyn ComputeBackend> = Arc::new(CpuSimdBackend::new());
        let kernel: Arc<dyn CognitiveNodeKernel> =
            Arc::new(FastLinearGateKernel::new_seeded(dim, 0xA2A7_0001, 0.25));
        Self::with_backend_and_kernel(shared_graph, config, backend, kernel)
    }

    /// Creates a runtime with explicit compute backend and synchronous node kernel.
    pub fn with_backend_and_kernel(
        shared_graph: SharedGraph,
        config: RuntimeConfig,
        backend: Arc<dyn ComputeBackend>,
        kernel: Arc<dyn CognitiveNodeKernel>,
    ) -> Result<Self, RuntimeError> {
        if config.thread_pool_size == 0 {
            return Err(RuntimeError::InvalidConfig("thread_pool_size must be >= 1"));
        }
        let max_sessions = config.memory.max_sessions;
        let synapse_engine = SynapseEngine::new(config.plasticity)?;
        let session_memory = FastWeightBank::new(config.memory)?;
        let trace_bank = TraceBank::new(max_sessions);
        let pool = ThreadPoolBuilder::new()
            .num_threads(config.thread_pool_size)
            .thread_name(|idx| format!("azark-cog-w{idx}"))
            .build()
            .map_err(|e| RuntimeError::ThreadPoolBuild(e.to_string()))?;

        Ok(Self {
            shared_graph,
            pool,
            thread_pool_size: config.thread_pool_size,
            default_budget: config.default_budget,
            backend,
            kernel,
            synapse_engine,
            trace_bank: Mutex::new(trace_bank),
            session_memory: Mutex::new(session_memory),
        })
    }

    pub fn synapse_engine(&self) -> &SynapseEngine {
        &self.synapse_engine
    }

    /// Writes a `(key, value)` binding into the session-scoped Delta-Rule Fast Weights bank.
    pub fn record_session_memory(
        &self,
        session_id: SessionId,
        key: &[f32],
        value: &[f32],
    ) -> Result<(), RuntimeError> {
        let mut bank = self
            .session_memory
            .lock()
            .map_err(|_| RuntimeError::InvalidConfig("session memory mutex poisoned"))?;
        bank.write(session_id, key, value)?;
        Ok(())
    }

    /// Queries the session-scoped fast-weight bank for a strictly read-only advisory prior.
    pub fn query_memory_prior(
        &self,
        session_id: SessionId,
        target_node: NodeId,
        query_text: &str,
        max_priors: u32,
    ) -> Result<Vec<SessionMemoryPrior>, RuntimeError> {
        let mut bank = self
            .session_memory
            .lock()
            .map_err(|_| RuntimeError::InvalidConfig("session memory mutex poisoned"))?;
        Ok(bank.query_memory_prior(session_id, target_node, query_text, max_priors)?)
    }

    /// Clears and zeroes both the session's fast-weight slot and eligibility trace slot.
    pub fn reset_session_memory(&self, session_id: SessionId) -> bool {
        let mem_cleared = self
            .session_memory
            .lock()
            .map(|mut bank| bank.reset_session(session_id))
            .unwrap_or(false);
        let trace_cleared = self
            .trace_bank
            .lock()
            .map(|mut bank| bank.reset_session(session_id))
            .unwrap_or(false);
        mem_cleared || trace_cleared
    }

    /// Returns the number of active sessions currently resident in working memory.
    pub fn active_memory_sessions(&self) -> usize {
        self.session_memory
            .lock()
            .map(|bank| bank.active_session_count())
            .unwrap_or(0)
    }

    /// Returns the number of active sessions currently holding eligibility traces.
    pub fn active_trace_sessions(&self) -> usize {
        self.trace_bank
            .lock()
            .map(|bank| bank.slots.len())
            .unwrap_or(0)
    }

    /// Clears all active session eligibility trace buffers.
    pub fn reset_traces(&self) {
        if let Ok(mut bank) = self.trace_bank.lock() {
            bank.clear_all();
        }
    }

    /// Clears all active session eligibility trace buffers after rollback so
    /// subsequent waves inherit the restored graph snapshot cleanly.
    pub fn restore_traces_from_graph(&self) {
        if let Ok(mut bank) = self.trace_bank.lock() {
            bank.clear_all();
        }
    }

    /// Returns a snapshot copy of the default session's eligibility traces.
    pub fn current_traces(&self) -> Vec<f32> {
        self.current_traces_for_session(DEFAULT_TRACE_SESSION)
    }

    /// Returns a snapshot copy of a specific session's eligibility traces.
    pub fn current_traces_for_session(&self, session_id: SessionId) -> Vec<f32> {
        let g = self.shared_graph.load();
        self.trace_bank
            .lock()
            .map(|bank| bank.read_for_commit(session_id, &g).0)
            .unwrap_or_default()
    }

    /// Prepares a verified three-factor plasticity commit against the current
    /// wait-free graph snapshot and `receipt.session_id`'s eligibility traces
    /// without mutating live state yet (so callers can persist to `redb` first).
    pub fn prepare_verified_commit(
        &self,
        receipt: &VerifiedOutcomeReceipt,
        target_synapse_ids: Option<&[SynapseId]>,
    ) -> Result<PreparedPlasticCommit, RuntimeError> {
        let pre_graph = self.shared_graph.load_full();
        let (traces, last_act) = match self.trace_bank.lock() {
            Ok(guard) => guard.read_for_commit(receipt.session_id, &pre_graph),
            Err(_) => (
                vec![0.0_f32; pre_graph.num_synapses()],
                vec![0.0_f32; pre_graph.num_nodes()],
            ),
        };
        let output = self.synapse_engine.commit_verified_outcome(
            &pre_graph,
            receipt,
            &traces,
            &last_act,
            target_synapse_ids,
        )?;
        Ok(PreparedPlasticCommit {
            pre_graph,
            post_graph: output.next_graph,
            applied_updates: output.applied_updates,
            new_provenance_head: output.new_provenance_head,
            new_state_digest: output.new_state_digest,
        })
    }

    /// Atomically publishes a persisted plasticity commit via `arc-swap` and
    /// clears active session eligibility trace buffers.
    pub fn publish_committed_graph(&self, post_graph: CognitiveGraph) {
        self.shared_graph.swap(post_graph);
        if let Ok(mut bank) = self.trace_bank.lock() {
            bank.clear_all();
        }
    }

    /// Prepares a consolidation candidate and evaluates the offline deterministic
    /// `ReplayGate` against the current wait-free snapshot without mutating live state.
    pub fn prepare_consolidation_candidate(
        &self,
        config: &ConsolidationConfig,
        receipts_analyzed: usize,
        signals: &[ProvenanceSignal],
    ) -> Result<PreparedConsolidation, RuntimeError> {
        let pre_graph = self.shared_graph.load_full();
        let pre_state_digest = pre_graph.compute_canonical_digest();
        let candidate =
            build_consolidation_candidate(&pre_graph, config, receipts_analyzed, signals)?;
        let post_state_digest = candidate.candidate_graph.compute_canonical_digest();
        Ok(PreparedConsolidation {
            pre_graph,
            candidate,
            pre_state_digest,
            post_state_digest,
        })
    }

    pub fn shared_graph(&self) -> &SharedGraph {
        &self.shared_graph
    }

    pub fn thread_pool_size(&self) -> usize {
        self.thread_pool_size
    }

    pub fn default_budget(&self) -> &ResourceBudget {
        &self.default_budget
    }

    pub fn backend_name(&self) -> &str {
        self.backend.name()
    }

    pub fn kernel_name(&self) -> &str {
        self.kernel.name()
    }

    /// Executes a deterministic multi-step activation wave over a wait-free graph snapshot.
    ///
    /// Never mutates synaptic weights directly; updates only the caller's session-scoped
    /// eligibility traces and (when `input_vector` is non-empty) working-memory slot.
    pub fn execute_wave(&self, input: &WaveInput) -> Result<WaveResult, RuntimeError> {
        let start = Instant::now();

        // Validate all advisory priors are strictly read-only external references.
        for prior in &input.advisory_priors {
            prior.validate()?;
        }

        // Wait-free immutable snapshot read via arc-swap.
        let graph_guard = self.shared_graph.load();
        let graph = &**graph_guard;
        let n = graph.num_nodes();
        let dim = graph.dim();
        let total_elems = n.saturating_mul(dim);

        if input.input_vector.len() > dim {
            return Err(RuntimeError::InputVectorTooLarge {
                actual: input.input_vector.len(),
                dim,
            });
        }
        for (index, &value) in input.input_vector.iter().enumerate() {
            if !value.is_finite() {
                return Err(RuntimeError::NonFiniteInput { index, value });
            }
        }

        let entry_idx = match input.entry_node_id {
            Some(node_id) => Some(
                graph
                    .node_index(node_id)
                    .ok_or(RuntimeError::UnknownEntryNode(node_id))?,
            ),
            None => None,
        };

        // Estimate working buffer footprint (double-buffered states + scores + flags + per-thread agg).
        let estimated_memory_bytes = total_elems
            .saturating_mul(std::mem::size_of::<f32>())
            .saturating_mul(2)
            .saturating_add(n.saturating_mul(std::mem::size_of::<f32>() + 2))
            .saturating_add(
                self.thread_pool_size
                    .saturating_mul(dim)
                    .saturating_mul(std::mem::size_of::<f32>()),
            );

        if input.budget.max_memory_mib > 0 {
            let max_bytes = (input.budget.max_memory_mib as usize).saturating_mul(1024 * 1024);
            if estimated_memory_bytes > max_bytes {
                tracing::warn!(
                    trace_id = %input.trace_id,
                    session_id = %input.session_id.to_hex(),
                    estimated_memory_bytes,
                    max_bytes,
                    "wave rejected before execution: memory budget exceeded"
                );
                let digest = compute_state_digest(graph.version(), 0, &[], &[], &[]);
                return Ok(WaveResult {
                    session_id: input.session_id,
                    trace_id: input.trace_id.clone(),
                    steps_executed: 0,
                    activated_node_ids: Vec::new(),
                    node_scores: Vec::new(),
                    final_states: Vec::new(),
                    graph_version: graph.version(),
                    budget_exhausted: true,
                    budget_exhaustion_reason: Some("max_memory_mib_exceeded".to_string()),
                    panicked_nodes: Vec::new(),
                    state_digest_hex: digest,
                    estimated_memory_bytes,
                    elapsed_us: start.elapsed().as_micros() as u64,
                });
            }
        }

        let mut curr_states = graph.node_states().to_vec();
        let mut next_states = vec![0.0_f32; total_elems];
        let mut scores = vec![0.0_f32; n];
        let mut fired_flags = vec![false; n];
        let mut panicked_flags = vec![false; n];

        if let (Some(idx), false) = (entry_idx, input.input_vector.is_empty()) {
            let start_off = idx * dim;
            for (dst, &val) in curr_states[start_off..start_off + input.input_vector.len()]
                .iter_mut()
                .zip(input.input_vector.iter())
            {
                *dst += val;
            }
        }

        // Advisory priors gently bias target node input states without touching any synapse weights.
        for prior in &input.advisory_priors {
            if let Some(target_idx) = graph.node_index(prior.target_node) {
                let offset = target_idx * dim;
                let boost = prior.score * 0.05;
                for v in &mut curr_states[offset..offset + dim] {
                    *v += boost;
                }
            }
        }

        // Read-only consultation of session-scoped Delta-Rule Fast Weights (never mutates graph or KG).
        if let Some(idx) = entry_idx {
            if let Ok(mut bank) = self.session_memory.lock() {
                if bank.has_session(input.session_id) {
                    let q_vec = SessionScope::encode_query_vector(
                        &input.trace_id,
                        bank.config().model_dim(),
                    );
                    if let Ok(Some(recall)) = bank.query(input.session_id, &q_vec) {
                        let offset = idx * dim;
                        let copy_len = dim.min(recall.len());
                        for j in 0..copy_len {
                            let val = recall[j];
                            if val.is_finite() {
                                curr_states[offset + j] += 0.05 * val;
                            }
                        }
                    }
                }
            }
        }

        let deadline = if input.budget.max_wall_time_ms > 0 {
            Some(start + Duration::from_millis(input.budget.max_wall_time_ms))
        } else {
            None
        };

        let mut steps_executed = 0u32;
        let mut budget_exhausted = false;
        let mut budget_exhaustion_reason: Option<String> = None;
        let mut panicked_seen = vec![false; n];
        let mut prev_step_scores: Option<Vec<f32>> = None;

        let node_ids = graph.node_ids();
        let node_kinds = graph.node_kinds();
        let node_thresholds = graph.node_thresholds();
        let backend_ref = self.backend.as_ref();
        let kernel_ref = self.kernel.as_ref();

        for step in 0..input.budget.max_wave_steps {
            if let Some(dl) = deadline {
                if Instant::now() >= dl {
                    budget_exhausted = true;
                    budget_exhaustion_reason = Some("max_wall_time_ms_exceeded".to_string());
                    break;
                }
            }
            if step > 0 {
                prev_step_scores = Some(scores.clone());
            }

            let curr_ref = curr_states.as_slice();
            self.pool.install(|| {
                next_states
                    .par_chunks_mut(dim)
                    .zip(scores.par_iter_mut())
                    .zip(fired_flags.par_iter_mut())
                    .zip(panicked_flags.par_iter_mut())
                    .enumerate()
                    .for_each_init(
                        || vec![0.0_f32; dim],
                        |agg, (node_idx, (((out_slice, score_slot), fired_slot), panic_slot))| {
                            let (src_indices, weights) = graph.incoming_edges(node_idx);
                            if src_indices.is_empty() {
                                agg.fill(0.0);
                            } else {
                                let first_src = src_indices[0] * dim;
                                let first_w = weights[0];
                                let first_slice = &curr_ref[first_src..first_src + dim];
                                for (dst, &s) in agg.iter_mut().zip(first_slice.iter()) {
                                    *dst = first_w * s;
                                }
                                // Deterministic sorted source iteration ensures bit-exact reductions.
                                for (&src_idx, &w) in
                                    src_indices[1..].iter().zip(weights[1..].iter())
                                {
                                    let off = src_idx * dim;
                                    let src_slice = &curr_ref[off..off + dim];
                                    for (dst, &s) in agg.iter_mut().zip(src_slice.iter()) {
                                        *dst += w * s;
                                    }
                                }
                            }

                            let prior_off = node_idx * dim;
                            let prior_slice = &curr_ref[prior_off..prior_off + dim];
                            let threshold = node_thresholds[node_idx];
                            let ctx = NodeContext {
                                node_id: node_ids[node_idx],
                                node_index: node_idx,
                                kind: node_kinds[node_idx],
                                threshold,
                                aggregated_input: agg.as_slice(),
                                prior_state: prior_slice,
                            };

                            let eval_result = catch_unwind(AssertUnwindSafe(|| {
                                kernel_ref.evaluate(&ctx, out_slice, backend_ref)
                            }));

                            match eval_result {
                                Ok(raw_score) => {
                                    let mut safe_score = raw_score;
                                    if !safe_score.is_finite()
                                        || out_slice.iter().any(|v| !v.is_finite())
                                    {
                                        out_slice.fill(0.0);
                                        safe_score = 0.0;
                                    }
                                    *score_slot = safe_score;
                                    *fired_slot = safe_score >= threshold;
                                    *panic_slot = false;
                                }
                                Err(_) => {
                                    // Panic isolated: preserve prior state, zero score, do not crash daemon.
                                    out_slice.copy_from_slice(prior_slice);
                                    *score_slot = 0.0;
                                    *fired_slot = false;
                                    *panic_slot = true;
                                }
                            }
                        },
                    );
            });

            std::mem::swap(&mut curr_states, &mut next_states);
            steps_executed = steps_executed.saturating_add(1);

            for (idx, &p) in panicked_flags.iter().enumerate() {
                if p {
                    panicked_seen[idx] = true;
                }
            }

            let active_count = fired_flags.iter().filter(|&&f| f).count();
            if input.budget.max_active_nodes > 0
                && active_count > input.budget.max_active_nodes as usize
            {
                budget_exhausted = true;
                budget_exhaustion_reason = Some("max_active_nodes_exceeded".to_string());
                break;
            }
        }

        // Collect activated and panicked node IDs in deterministic index order.
        let mut activated_node_ids = Vec::new();
        let max_active = if input.budget.max_active_nodes > 0 {
            input.budget.max_active_nodes as usize
        } else {
            usize::MAX
        };
        for (idx, &fired) in fired_flags.iter().enumerate() {
            if fired && activated_node_ids.len() < max_active {
                activated_node_ids.push(node_ids[idx]);
            }
        }

        let panicked_nodes: Vec<NodeId> = panicked_seen
            .iter()
            .enumerate()
            .filter_map(|(idx, &p)| if p { Some(node_ids[idx]) } else { None })
            .collect();

        if !panicked_nodes.is_empty() {
            tracing::warn!(
                trace_id = %input.trace_id,
                panicked_count = panicked_nodes.len(),
                "isolated node kernel panic(s) during wave execution"
            );
        }

        let state_digest_hex = compute_state_digest(
            graph.version(),
            steps_executed,
            &activated_node_ids,
            &scores,
            &curr_states,
        );

        // Update session-scoped eligibility traces (never mutates graph weights).
        if let Ok(mut bank) = self.trace_bank.lock() {
            let slot = bank.slot_mut(input.session_id, graph);
            let prev = if slot.last_activations.iter().any(|&v| v > 0.0) {
                slot.last_activations.clone()
            } else if let Some(step_prev) = prev_step_scores.as_deref() {
                step_prev.to_vec()
            } else {
                slot.last_activations.clone()
            };
            let _ = accumulate_eligibility_traces(
                graph,
                self.synapse_engine.config().trace_gamma,
                &prev,
                &scores,
                &mut slot.traces,
                None,
            );
            slot.last_activations.copy_from_slice(&scores);
        }

        // Record wave projection into strictly session-scoped working memory when
        // input_vector is non-empty (zero write handle to graph weights or KG).
        if !input.input_vector.is_empty() {
            if let Ok(mut bank) = self.session_memory.lock() {
                let mem_dim = bank.config().model_dim();
                let key = if !input.trace_id.is_empty() {
                    SessionScope::encode_query_vector(&input.trace_id, mem_dim)
                } else {
                    project_vector(&input.input_vector, mem_dim)
                };
                let value = if !scores.is_empty() {
                    project_vector(&scores, mem_dim)
                } else {
                    project_vector(&input.input_vector, mem_dim)
                };
                if let Err(err) = bank.write(input.session_id, &key, &value) {
                    tracing::warn!(
                        trace_id = %input.trace_id,
                        session_id = %input.session_id.to_hex(),
                        error = %err,
                        "failed to record wave fast-weight memory binding"
                    );
                }
            }
        }

        let elapsed_us = start.elapsed().as_micros() as u64;

        tracing::info!(
            trace_id = %input.trace_id,
            session_id = %input.session_id.to_hex(),
            graph_version = graph.version(),
            steps_executed,
            active_nodes = activated_node_ids.len(),
            panicked_nodes = panicked_nodes.len(),
            budget_exhausted,
            elapsed_us,
            "cognitive wave executed"
        );

        Ok(WaveResult {
            session_id: input.session_id,
            trace_id: input.trace_id.clone(),
            steps_executed,
            activated_node_ids,
            node_scores: scores,
            final_states: curr_states,
            graph_version: graph.version(),
            budget_exhausted,
            budget_exhaustion_reason,
            panicked_nodes,
            state_digest_hex,
            estimated_memory_bytes,
            elapsed_us,
        })
    }
}

fn project_vector(src: &[f32], target_dim: usize) -> Vec<f32> {
    let mut out = vec![0.0_f32; target_dim];
    let copy_len = src.len().min(target_dim);
    for (dst, &val) in out[..copy_len].iter_mut().zip(src[..copy_len].iter()) {
        *dst = if val.is_finite() { val } else { 0.0 };
    }
    out
}

fn hash_f32_slice(hasher: &mut blake3::Hasher, values: &[f32]) {
    let mut chunk_buf = [0u8; 4096];
    let mut chunks = values.chunks_exact(1024);
    for chunk in chunks.by_ref() {
        for (slot, &val) in chunk_buf.chunks_exact_mut(4).zip(chunk.iter()) {
            slot.copy_from_slice(&val.to_le_bytes());
        }
        hasher.update(&chunk_buf);
    }
    let rem = chunks.remainder();
    if !rem.is_empty() {
        let byte_len = rem.len() * 4;
        for (slot, &val) in chunk_buf[..byte_len].chunks_exact_mut(4).zip(rem.iter()) {
            slot.copy_from_slice(&val.to_le_bytes());
        }
        hasher.update(&chunk_buf[..byte_len]);
    }
}

fn compute_state_digest(
    graph_version: u64,
    steps_executed: u32,
    activated: &[NodeId],
    scores: &[f32],
    states: &[f32],
) -> String {
    let mut hasher = blake3::Hasher::new();
    hasher.update(&graph_version.to_le_bytes());
    hasher.update(&steps_executed.to_le_bytes());
    hasher.update(&(activated.len() as u32).to_le_bytes());
    let mut id_buf = [0u8; 1024];
    let mut id_chunks = activated.chunks_exact(256);
    for chunk in id_chunks.by_ref() {
        for (slot, id) in id_buf.chunks_exact_mut(4).zip(chunk.iter()) {
            slot.copy_from_slice(&id.0.to_le_bytes());
        }
        hasher.update(&id_buf);
    }
    let id_rem = id_chunks.remainder();
    if !id_rem.is_empty() {
        let byte_len = id_rem.len() * 4;
        for (slot, id) in id_buf[..byte_len].chunks_exact_mut(4).zip(id_rem.iter()) {
            slot.copy_from_slice(&id.0.to_le_bytes());
        }
        hasher.update(&id_buf[..byte_len]);
    }
    hash_f32_slice(&mut hasher, scores);
    hash_f32_slice(&mut hasher, states);
    hasher.finalize().to_hex().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use azark_cog_graph::build_synthetic_graph;
    use azark_cog_types::Digest256;
    use azark_cog_types::GraphDomain;

    struct PanickingKernel;

    impl CognitiveNodeKernel for PanickingKernel {
        fn name(&self) -> &str {
            "panicking-test-kernel"
        }

        fn evaluate(
            &self,
            ctx: &NodeContext<'_>,
            out_state: &mut [f32],
            _backend: &dyn ComputeBackend,
        ) -> f32 {
            if ctx.node_index == 3 {
                panic!("simulated kernel panic on node 3");
            }
            out_state.copy_from_slice(ctx.aggregated_input);
            0.5
        }
    }

    #[test]
    fn wave_execution_is_bit_exact_and_leaves_weights_frozen() {
        let g = build_synthetic_graph(64, 256, 64, 4242).expect("graph");
        let weights_before: Vec<f32> = g.synapses().iter().map(|s| s.weight).collect();
        let shared = SharedGraph::new(g);
        let rt1 = CognitiveRuntime::new(shared.clone(), RuntimeConfig::default()).expect("rt1");
        let rt2 = CognitiveRuntime::new(shared.clone(), RuntimeConfig::default()).expect("rt2");

        let input = WaveInput {
            session_id: SessionId::new([0x11; 16]),
            trace_id: "trace-det".into(),
            entry_node_id: Some(NodeId(0)),
            input_vector: vec![0.25_f32; 64],
            budget: RuntimeConfig::default().default_budget,
            advisory_priors: vec![MemoryPrior::new(
                "p-1",
                GraphDomain::KnowledgeGraphRef,
                NodeId(5),
                0.6,
                Digest256::new([0xAA; 32]),
                "ro prior",
            )
            .expect("prior")],
        };

        let r1 = rt1.execute_wave(&input).expect("run 1");
        let r2 = rt2.execute_wave(&input).expect("run 2");
        assert_eq!(r1.state_digest_hex, r2.state_digest_hex);
        assert_eq!(r1.activated_node_ids, r2.activated_node_ids);
        assert_eq!(r1.node_scores, r2.node_scores);
        assert_eq!(r1.final_states, r2.final_states);
        assert!(!r1.budget_exhausted);
        assert!(r1.panicked_nodes.is_empty());

        let weights_after: Vec<f32> = shared.load().synapses().iter().map(|s| s.weight).collect();
        assert_eq!(weights_before, weights_after);
    }

    #[test]
    fn isolates_panicking_node_without_crashing_runtime() {
        let g = build_synthetic_graph(8, 16, 16, 9).expect("graph");
        let shared = SharedGraph::new(g);
        let backend: Arc<dyn ComputeBackend> = Arc::new(CpuSimdBackend::new());
        let kernel: Arc<dyn CognitiveNodeKernel> = Arc::new(PanickingKernel);
        let rt = CognitiveRuntime::with_backend_and_kernel(
            shared,
            RuntimeConfig::default(),
            backend,
            kernel,
        )
        .expect("rt");

        let input = WaveInput::minimal(
            SessionId::new([0x22; 16]),
            "trace-panic",
            ResourceBudget {
                max_wall_time_ms: 500,
                max_wave_steps: 2,
                max_active_nodes: 8,
                max_tokens: 0,
                max_memory_mib: 64,
            },
        );
        let res = rt.execute_wave(&input).expect("panic isolated cleanly");
        assert_eq!(res.panicked_nodes, vec![NodeId(3)]);
        assert!(!res.activated_node_ids.contains(&NodeId(3)));
        assert_eq!(res.node_scores[3], 0.0);
        assert!(res.final_states.iter().all(|v| v.is_finite()));
    }

    #[test]
    fn enforces_memory_and_active_node_budgets() {
        let g = build_synthetic_graph(32, 64, 256, 5).expect("graph");
        let shared = SharedGraph::new(g);
        let rt = CognitiveRuntime::new(shared, RuntimeConfig::default()).expect("rt");

        // Trigger memory budget failure via explicit huge dimension-like test? No, check small
        // budget via 1024-node graph -> 1024*512*4*2 = 4 MiB > 1 MiB.
        let big = build_synthetic_graph(1024, 1024, 512, 1).expect("big");
        let big_rt =
            CognitiveRuntime::new(SharedGraph::new(big), RuntimeConfig::default()).expect("big rt");
        let mem_res = big_rt
            .execute_wave(&WaveInput::minimal(
                SessionId::new([0x33; 16]),
                "trace-mem",
                ResourceBudget {
                    max_wall_time_ms: 500,
                    max_wave_steps: 2,
                    max_active_nodes: 1024,
                    max_tokens: 0,
                    max_memory_mib: 1,
                },
            ))
            .expect("mem budget handled");
        assert!(mem_res.budget_exhausted);
        assert_eq!(
            mem_res.budget_exhaustion_reason.as_deref(),
            Some("max_memory_mib_exceeded")
        );

        let active_res = rt
            .execute_wave(&WaveInput::minimal(
                SessionId::new([0x44; 16]),
                "trace-active",
                ResourceBudget {
                    max_wall_time_ms: 500,
                    max_wave_steps: 2,
                    max_active_nodes: 2,
                    max_tokens: 0,
                    max_memory_mib: 64,
                },
            ))
            .expect("active budget handled");
        assert!(active_res.activated_node_ids.len() <= 2);
    }

    #[test]
    fn eligibility_traces_are_session_scoped_and_cleared_on_reset() {
        let g = azark_cog_graph::build_routing_plastic_graph(12, 36, 16, 77).expect("graph");
        let rt = CognitiveRuntime::new(SharedGraph::new(g), RuntimeConfig::default()).expect("rt");
        let sid_a = SessionId::new([0xA1; 16]);
        let sid_b = SessionId::new([0xB2; 16]);

        let wave_a = WaveInput {
            session_id: sid_a,
            trace_id: "trace-iso-a".into(),
            entry_node_id: Some(NodeId(0)),
            input_vector: vec![0.4_f32; 16],
            budget: RuntimeConfig::default().default_budget,
            advisory_priors: Vec::new(),
        };
        let _ = rt.execute_wave(&wave_a).expect("wave a");
        let traces_a = rt.current_traces_for_session(sid_a);
        let traces_b = rt.current_traces_for_session(sid_b);
        assert!(traces_a.iter().any(|&t| t > 0.0));
        assert!(traces_b.iter().all(|&t| t == 0.0));

        assert!(rt.reset_session_memory(sid_a));
        assert!(rt
            .current_traces_for_session(sid_a)
            .iter()
            .all(|&t| t == 0.0));
        assert_eq!(rt.active_trace_sessions(), 0);
        assert_eq!(rt.active_memory_sessions(), 0);

        let _ = rt.execute_wave(&wave_a).expect("wave a2");
        assert_eq!(rt.active_trace_sessions(), 1);
        rt.restore_traces_from_graph();
        assert_eq!(rt.active_trace_sessions(), 0);
    }
}
