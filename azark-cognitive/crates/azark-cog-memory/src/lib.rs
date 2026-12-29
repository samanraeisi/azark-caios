#![forbid(unsafe_code)]

//! Session-scoped multi-head Delta-Rule Fast Weights working memory (Phase P3).
//!
//! Implements Schlag et al. (ICML 2021) linear fast weights strictly in pure Rust:
//!   `A_t = lambda * A_{t-1} + beta * (v_t - A_{t-1} k_t) k_t^T`
//! with L2-normalized keys `k_t`, bounded decay `lambda in (0, 1]`, learning
//! rate `beta in (0, 1]`, and per-head LayerNorm retrieval `r_t = LayerNorm(A_t q_t)`.
//!
//! Default footprint: `H = 4`, `d_h = 64` -> `4 * 64 * 64 * 4 = 65,536 bytes`
//! (exact 64 KiB per session, 0.0 MiB GPU VRAM).
//!
//! Security & isolation invariants:
//! - Strictly keyed by `SessionId` with O(1) slot removal & zeroing on reset.
//! - Zero write handle to KnowledgeGraph or WorkflowGraph.
//! - Bounded `max_sessions` capacity with deterministic LRU eviction.
//! - Emits strictly read-only advisory `SessionMemoryPrior` records.

use std::collections::HashMap;

use azark_cog_compute::DeterministicRng;
use azark_cog_types::{Digest256, GraphDomain, NodeId, SessionId};
use serde::{Deserialize, Serialize};
use thiserror::Error;

pub mod ttt_mlp;
pub use ttt_mlp::{
    TttMlpBank, TttMlpConfig, TttMlpState, DEFAULT_TTT_HIDDEN_DIM, DEFAULT_TTT_INIT_SEED,
    DEFAULT_TTT_INNER_STEPS, DEFAULT_TTT_INPUT_DIM, DEFAULT_TTT_OUTPUT_DIM,
};

pub const DEFAULT_NUM_HEADS: usize = 4;
pub const DEFAULT_HEAD_DIM: usize = 64;
pub const DEFAULT_MAX_SESSIONS: usize = 256;

/// Errors returned by `FastWeightBank` and `SessionScope`.
#[derive(Debug, Error, Clone, PartialEq)]
pub enum MemoryError {
    #[error("invalid fast-weight configuration: {0}")]
    InvalidConfig(&'static str),
    #[error("vector dimension mismatch: expected {expected}, got {actual}")]
    DimensionMismatch { expected: usize, actual: usize },
    #[error("non-finite floating-point value in memory vector")]
    NonFiniteInput,
    #[error("read-only memory invariant violated")]
    ReadOnlyViolation,
}

/// Configuration for the multi-head Delta-Rule Fast Weights bank.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FastWeightConfig {
    /// Number of fast-weight attention heads `H` (default 4).
    pub num_heads: usize,
    /// Per-head dimension `d_h` (default 64).
    pub head_dim: usize,
    /// Retention decay factor `lambda in (0.0, 1.0]` (default 0.99).
    pub decay_lambda: f32,
    /// Delta-rule write step size `beta in (0.0, 1.0]` (default 0.95).
    pub learning_rate_beta: f32,
    /// Maximum concurrently active sessions before LRU eviction (default 256).
    pub max_sessions: usize,
    /// Epsilon added to variance during per-head LayerNorm retrieval.
    pub layer_norm_eps: f32,
}

impl Default for FastWeightConfig {
    fn default() -> Self {
        Self {
            num_heads: DEFAULT_NUM_HEADS,
            head_dim: DEFAULT_HEAD_DIM,
            decay_lambda: 0.99,
            learning_rate_beta: 0.95,
            max_sessions: DEFAULT_MAX_SESSIONS,
            layer_norm_eps: 1e-5,
        }
    }
}

impl FastWeightConfig {
    pub fn validate(&self) -> Result<(), MemoryError> {
        if self.num_heads == 0 {
            return Err(MemoryError::InvalidConfig("num_heads must be >= 1"));
        }
        if self.head_dim == 0 {
            return Err(MemoryError::InvalidConfig("head_dim must be >= 1"));
        }
        if !self.decay_lambda.is_finite() || self.decay_lambda <= 0.0 || self.decay_lambda > 1.0 {
            return Err(MemoryError::InvalidConfig(
                "decay_lambda must be finite and in (0.0, 1.0]",
            ));
        }
        if !self.learning_rate_beta.is_finite()
            || self.learning_rate_beta <= 0.0
            || self.learning_rate_beta > 1.0
        {
            return Err(MemoryError::InvalidConfig(
                "learning_rate_beta must be finite and in (0.0, 1.0]",
            ));
        }
        if self.max_sessions == 0 {
            return Err(MemoryError::InvalidConfig("max_sessions must be >= 1"));
        }
        if !self.layer_norm_eps.is_finite() || self.layer_norm_eps <= 0.0 {
            return Err(MemoryError::InvalidConfig(
                "layer_norm_eps must be finite and > 0.0",
            ));
        }
        Ok(())
    }

    #[inline]
    pub const fn model_dim(&self) -> usize {
        self.num_heads * self.head_dim
    }

    #[inline]
    pub const fn matrix_elems_per_session(&self) -> usize {
        self.num_heads * self.head_dim * self.head_dim
    }

    /// Exact fast-weight matrix state bytes per session (`65,536` for `H=4, d_h=64`).
    #[inline]
    pub const fn matrix_bytes_per_session(&self) -> usize {
        self.matrix_elems_per_session() * std::mem::size_of::<f32>()
    }
}

/// Strictly session-scoped identifier and deterministic text-to-vector encoder.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct SessionScope {
    session_id: SessionId,
}

impl SessionScope {
    pub const fn new(session_id: SessionId) -> Self {
        Self { session_id }
    }

    pub const fn session_id(&self) -> SessionId {
        self.session_id
    }

    /// Deterministically encodes text into a unit-scaled dense vector using BLAKE3
    /// seeded SplitMix64 projections (pure Rust, cross-platform bit-exact).
    pub fn encode_query_vector(text: &str, dim: usize) -> Vec<f32> {
        let mut out = vec![0.0_f32; dim];
        if dim == 0 {
            return out;
        }
        let hash = blake3::hash(text.as_bytes());
        let hbytes = hash.as_bytes();
        let seed = u64::from_le_bytes([
            hbytes[0], hbytes[1], hbytes[2], hbytes[3], hbytes[4], hbytes[5], hbytes[6], hbytes[7],
        ]);
        let mut rng = DeterministicRng::new(seed);
        for slot in &mut out {
            *slot = rng.next_f32_approx_normal();
        }
        out
    }
}

/// Read-only working-memory prior emitted by `FastWeightBank::query_memory_prior`.
///
/// Scoped strictly to `GraphDomain::CognitiveGraph` with `read_only_advisory = true`
/// and zero write capability to KnowledgeGraph or WorkflowGraph.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionMemoryPrior {
    pub prior_id: String,
    pub domain: GraphDomain,
    pub target_node: NodeId,
    pub score: f32,
    pub source_digest: Digest256,
    pub summary: String,
    pub read_only_advisory: bool,
    pub recall_vector: Vec<f32>,
}

impl SessionMemoryPrior {
    pub fn validate(&self) -> Result<(), MemoryError> {
        if !self.read_only_advisory || self.domain != GraphDomain::CognitiveGraph {
            return Err(MemoryError::ReadOnlyViolation);
        }
        if !self.score.is_finite() || !(0.0..=1.0).contains(&self.score) {
            return Err(MemoryError::NonFiniteInput);
        }
        Ok(())
    }
}

/// Single session's contiguous multi-head fast-weight matrix bank.
struct FastWeightSlot {
    /// Contiguous `[H][d_h][d_h]` row-major `f32` matrices (`65,536` bytes for default).
    matrices: Vec<f32>,
    writes: u64,
    queries: u64,
    last_access_tick: u64,
}

impl FastWeightSlot {
    fn new(config: &FastWeightConfig, tick: u64) -> Self {
        Self {
            matrices: vec![0.0_f32; config.matrix_elems_per_session()],
            writes: 0,
            queries: 0,
            last_access_tick: tick,
        }
    }

    /// Applies `A_t = lambda * A_{t-1} + beta * (v_t - A_{t-1} k_t) k_t^T` per head.
    fn update(
        &mut self,
        cfg: &FastWeightConfig,
        key: &[f32],
        value: &[f32],
    ) -> Result<(), MemoryError> {
        let d = cfg.head_dim;
        let stride = d * d;
        let lambda = cfg.decay_lambda;
        let beta = cfg.learning_rate_beta;

        // Stack-allocated scratch for standard head dims (zero heap allocation on hot path).
        let mut k_stack = [0.0_f32; 128];
        let mut k_heap;
        let k_norm: &mut [f32] = if d <= 128 {
            &mut k_stack[..d]
        } else {
            k_heap = vec![0.0_f32; d];
            &mut k_heap[..d]
        };

        for h in 0..cfg.num_heads {
            let v_offset = h * d;
            let k_h = &key[v_offset..v_offset + d];
            let v_h = &value[v_offset..v_offset + d];
            let mat = &mut self.matrices[h * stride..(h + 1) * stride];

            let sq_norm = dot_lanes(k_h, k_h);
            if !sq_norm.is_finite() {
                return Err(MemoryError::NonFiniteInput);
            }
            if sq_norm < 1e-12 {
                // Decay only if key has negligible norm.
                for x in mat.iter_mut() {
                    *x *= lambda;
                }
                continue;
            }
            let inv_norm = 1.0 / sq_norm.sqrt();
            for (dst, &src) in k_norm.iter_mut().zip(k_h.iter()) {
                *dst = src * inv_norm;
            }

            // Single row-major pass: compute pred = dot(row, k_norm), err = v_i - pred,
            // then update row_j = lambda * row_j + (beta * err) * k_norm_j.
            for (i, &vi) in v_h.iter().enumerate() {
                let row = &mut mat[i * d..(i + 1) * d];
                let pred = dot_lanes(row, k_norm);
                let coeff = beta * (vi - pred);
                axpy_scaled_lanes(row, lambda, coeff, k_norm);
            }
        }
        self.writes = self.writes.saturating_add(1);
        Ok(())
    }

    /// Computes `r_t = LayerNorm(A_t q_t)` per head into `out`.
    fn retrieve(
        &mut self,
        cfg: &FastWeightConfig,
        query: &[f32],
        out: &mut [f32],
    ) -> Result<(), MemoryError> {
        let d = cfg.head_dim;
        let stride = d * d;
        let eps = cfg.layer_norm_eps;

        let mut q_stack = [0.0_f32; 128];
        let mut q_heap;
        let q_norm: &mut [f32] = if d <= 128 {
            &mut q_stack[..d]
        } else {
            q_heap = vec![0.0_f32; d];
            &mut q_heap[..d]
        };

        for h in 0..cfg.num_heads {
            let v_offset = h * d;
            let q_h = &query[v_offset..v_offset + d];
            let out_h = &mut out[v_offset..v_offset + d];
            let mat = &self.matrices[h * stride..(h + 1) * stride];

            let sq_norm = dot_lanes(q_h, q_h);
            if !sq_norm.is_finite() {
                return Err(MemoryError::NonFiniteInput);
            }
            if sq_norm < 1e-12 {
                out_h.fill(0.0);
                continue;
            }
            let inv_norm = 1.0 / sq_norm.sqrt();
            for (dst, &src) in q_norm.iter_mut().zip(q_h.iter()) {
                *dst = src * inv_norm;
            }

            let mut sum = 0.0_f32;
            for (i, slot) in out_h.iter_mut().enumerate() {
                let row = &mat[i * d..(i + 1) * d];
                let val = dot_lanes(row, q_norm);
                *slot = val;
                sum += val;
            }
            let inv_d = 1.0 / (d as f32);
            let mean = sum * inv_d;
            let mut var_sum = 0.0_f32;
            for &val in out_h.iter() {
                let diff = val - mean;
                var_sum += diff * diff;
            }
            let inv_std = 1.0 / (var_sum * inv_d + eps).sqrt();
            for slot in out_h.iter_mut() {
                *slot = (*slot - mean) * inv_std;
            }
        }
        self.queries = self.queries.saturating_add(1);
        Ok(())
    }

    /// Explicitly zeroes the backing fast-weight buffer before eviction/reset.
    fn zero_clear(&mut self) {
        self.matrices.fill(0.0);
    }
}

/// Deterministic 8-lane unrolled dot product structured for LLVM auto-vectorization.
#[inline]
fn dot_lanes(lhs: &[f32], rhs: &[f32]) -> f32 {
    let mut acc = [0.0_f32; 8];
    let mut l_chunks = lhs.chunks_exact(8);
    let mut r_chunks = rhs.chunks_exact(8);
    for (lc, rc) in l_chunks.by_ref().zip(r_chunks.by_ref()) {
        acc[0] += lc[0] * rc[0];
        acc[1] += lc[1] * rc[1];
        acc[2] += lc[2] * rc[2];
        acc[3] += lc[3] * rc[3];
        acc[4] += lc[4] * rc[4];
        acc[5] += lc[5] * rc[5];
        acc[6] += lc[6] * rc[6];
        acc[7] += lc[7] * rc[7];
    }
    let mut tail = 0.0_f32;
    for (&l, &r) in l_chunks.remainder().iter().zip(r_chunks.remainder().iter()) {
        tail += l * r;
    }
    ((acc[0] + acc[1]) + (acc[2] + acc[3])) + ((acc[4] + acc[5]) + (acc[6] + acc[7])) + tail
}

/// Computes `row[j] = lambda * row[j] + coeff * k[j]` with 8-lane auto-vectorization.
#[inline]
fn axpy_scaled_lanes(row: &mut [f32], lambda: f32, coeff: f32, k: &[f32]) {
    let mut r_chunks = row.chunks_exact_mut(8);
    let mut k_chunks = k.chunks_exact(8);
    for (rc, kc) in r_chunks.by_ref().zip(k_chunks.by_ref()) {
        rc[0] = lambda * rc[0] + coeff * kc[0];
        rc[1] = lambda * rc[1] + coeff * kc[1];
        rc[2] = lambda * rc[2] + coeff * kc[2];
        rc[3] = lambda * rc[3] + coeff * kc[3];
        rc[4] = lambda * rc[4] + coeff * kc[4];
        rc[5] = lambda * rc[5] + coeff * kc[5];
        rc[6] = lambda * rc[6] + coeff * kc[6];
        rc[7] = lambda * rc[7] + coeff * kc[7];
    }
    for (r, &kv) in r_chunks
        .into_remainder()
        .iter_mut()
        .zip(k_chunks.remainder().iter())
    {
        *r = lambda * *r + coeff * kv;
    }
}

fn ensure_finite(values: &[f32]) -> Result<(), MemoryError> {
    if values.iter().all(|v| v.is_finite()) {
        Ok(())
    } else {
        Err(MemoryError::NonFiniteInput)
    }
}

/// Bounded session-keyed Delta-Rule Fast Weights working-memory bank.
pub struct FastWeightBank {
    config: FastWeightConfig,
    sessions: HashMap<SessionId, FastWeightSlot>,
    tick: u64,
    evictions: u64,
}

impl FastWeightBank {
    pub fn new(config: FastWeightConfig) -> Result<Self, MemoryError> {
        config.validate()?;
        Ok(Self {
            sessions: HashMap::with_capacity(config.max_sessions.min(64)),
            config,
            tick: 0,
            evictions: 0,
        })
    }

    pub fn config(&self) -> &FastWeightConfig {
        &self.config
    }

    pub fn has_session(&self, session_id: SessionId) -> bool {
        self.sessions.contains_key(&session_id)
    }

    pub fn active_session_count(&self) -> usize {
        self.sessions.len()
    }

    pub fn eviction_count(&self) -> u64 {
        self.evictions
    }

    pub const fn session_matrix_bytes(&self) -> usize {
        self.config.matrix_bytes_per_session()
    }

    pub fn total_matrix_bytes(&self) -> usize {
        self.sessions.len() * self.config.matrix_bytes_per_session()
    }

    /// Writes a `(key, value)` association into `session_id`'s fast-weight slot,
    /// evicting the least-recently-used session if `max_sessions` is reached.
    pub fn write(
        &mut self,
        session_id: SessionId,
        key: &[f32],
        value: &[f32],
    ) -> Result<(), MemoryError> {
        let expected = self.config.model_dim();
        if key.len() != expected {
            return Err(MemoryError::DimensionMismatch {
                expected,
                actual: key.len(),
            });
        }
        if value.len() != expected {
            return Err(MemoryError::DimensionMismatch {
                expected,
                actual: value.len(),
            });
        }
        ensure_finite(key)?;
        ensure_finite(value)?;

        self.tick = self.tick.saturating_add(1);
        let tick = self.tick;

        if !self.sessions.contains_key(&session_id)
            && self.sessions.len() >= self.config.max_sessions
        {
            self.evict_lru();
        }

        let cfg = &self.config;
        let slot = self
            .sessions
            .entry(session_id)
            .or_insert_with(|| FastWeightSlot::new(cfg, tick));
        slot.last_access_tick = tick;
        slot.update(cfg, key, value)
    }

    /// Retrieves `LayerNorm(A_t q_t)` into `out` for `session_id`.
    /// Returns `Ok(false)` when `session_id` has no active slot (zero cross-session bleed).
    pub fn query_into(
        &mut self,
        session_id: SessionId,
        query: &[f32],
        out: &mut [f32],
    ) -> Result<bool, MemoryError> {
        let expected = self.config.model_dim();
        if query.len() != expected {
            return Err(MemoryError::DimensionMismatch {
                expected,
                actual: query.len(),
            });
        }
        if out.len() != expected {
            return Err(MemoryError::DimensionMismatch {
                expected,
                actual: out.len(),
            });
        }
        ensure_finite(query)?;

        self.tick = self.tick.saturating_add(1);
        let tick = self.tick;
        let Some(slot) = self.sessions.get_mut(&session_id) else {
            return Ok(false);
        };
        slot.last_access_tick = tick;
        slot.retrieve(&self.config, query, out)?;
        Ok(true)
    }

    /// Convenience wrapper allocating a fresh output vector for `query_into`.
    pub fn query(
        &mut self,
        session_id: SessionId,
        query: &[f32],
    ) -> Result<Option<Vec<f32>>, MemoryError> {
        let mut out = vec![0.0_f32; self.config.model_dim()];
        if self.query_into(session_id, query, &mut out)? {
            Ok(Some(out))
        } else {
            Ok(None)
        }
    }

    /// Emits a strictly read-only `SessionMemoryPrior` scoped to `GraphDomain::CognitiveGraph`
    /// with zero write capability to KnowledgeGraph or WorkflowGraph.
    pub fn query_memory_prior(
        &mut self,
        session_id: SessionId,
        target_node: NodeId,
        query_text: &str,
        max_priors: u32,
    ) -> Result<Vec<SessionMemoryPrior>, MemoryError> {
        if max_priors == 0 || !self.sessions.contains_key(&session_id) {
            return Ok(Vec::new());
        }
        let q_vec = SessionScope::encode_query_vector(query_text, self.config.model_dim());
        let Some(recall) = self.query(session_id, &q_vec)? else {
            return Ok(Vec::new());
        };
        let energy = dot_lanes(&recall, &recall) / (recall.len() as f32).max(1.0);
        let score = (energy.sqrt() / 2.0).clamp(0.0, 1.0);

        let mut hasher = blake3::Hasher::new();
        hasher.update(session_id.as_bytes());
        hasher.update(query_text.as_bytes());
        for &v in &recall {
            hasher.update(&v.to_le_bytes());
        }
        let digest = Digest256::new(*hasher.finalize().as_bytes());
        let prior = SessionMemoryPrior {
            prior_id: format!("wm-{}-n{}", &digest.to_hex()[..12], target_node.0),
            domain: GraphDomain::CognitiveGraph,
            target_node,
            score,
            source_digest: digest,
            summary: format!(
                "read-only session working-memory prior ({} dims)",
                recall.len()
            ),
            read_only_advisory: true,
            recall_vector: recall,
        };
        prior.validate()?;
        Ok(vec![prior])
    }

    /// O(1) amortized session reset: zeroes and drops the session's fast-weight slot.
    pub fn reset_session(&mut self, session_id: SessionId) -> bool {
        if let Some(mut slot) = self.sessions.remove(&session_id) {
            slot.zero_clear();
            true
        } else {
            false
        }
    }

    fn evict_lru(&mut self) {
        if let Some((&oldest_id, _)) = self
            .sessions
            .iter()
            .min_by_key(|(_, slot)| slot.last_access_tick)
        {
            if let Some(mut evicted) = self.sessions.remove(&oldest_id) {
                evicted.zero_clear();
            }
            self.evictions = self.evictions.saturating_add(1);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cosine_sim(a: &[f32], b: &[f32]) -> f32 {
        let num = dot_lanes(a, b);
        let den = (dot_lanes(a, a) * dot_lanes(b, b)).sqrt();
        if den < 1e-12 {
            0.0
        } else {
            num / den
        }
    }

    #[test]
    fn default_session_footprint_is_exact_64_kib() {
        let cfg = FastWeightConfig::default();
        assert_eq!(cfg.num_heads, 4);
        assert_eq!(cfg.head_dim, 64);
        assert_eq!(cfg.model_dim(), 256);
        assert_eq!(cfg.matrix_bytes_per_session(), 65_536);
    }

    fn layer_norm_per_head(vec: &mut [f32], num_heads: usize, head_dim: usize) {
        for h in 0..num_heads {
            let slice = &mut vec[h * head_dim..(h + 1) * head_dim];
            let inv_d = 1.0 / (head_dim as f32);
            let mean = slice.iter().sum::<f32>() * inv_d;
            let var = slice.iter().map(|v| (v - mean) * (v - mean)).sum::<f32>() * inv_d;
            let inv_std = 1.0 / (var + 1e-5).sqrt();
            for v in slice {
                *v = (*v - mean) * inv_std;
            }
        }
    }

    #[test]
    fn delta_rule_binds_and_exact_overwrites_values() {
        let cfg = FastWeightConfig {
            decay_lambda: 1.0,
            learning_rate_beta: 1.0,
            ..FastWeightConfig::default()
        };
        let mut bank = FastWeightBank::new(cfg.clone()).expect("bank");
        let sid = SessionId::new([0x11; 16]);
        let dim = cfg.model_dim();

        let mut rng = DeterministicRng::new(77);
        let key: Vec<f32> = (0..dim).map(|_| rng.next_f32_approx_normal()).collect();
        let mut val_old: Vec<f32> = (0..dim).map(|_| rng.next_f32_approx_normal()).collect();
        let mut val_new: Vec<f32> = (0..dim).map(|_| rng.next_f32_approx_normal()).collect();
        layer_norm_per_head(&mut val_old, cfg.num_heads, cfg.head_dim);
        layer_norm_per_head(&mut val_new, cfg.num_heads, cfg.head_dim);

        bank.write(sid, &key, &val_old).expect("bind old");
        let r1 = bank.query(sid, &key).expect("q1").expect("present");
        assert!(cosine_sim(&r1, &val_old) > 0.999);

        bank.write(sid, &key, &val_new).expect("overwrite new");
        let r2 = bank.query(sid, &key).expect("q2").expect("present");
        assert!(cosine_sim(&r2, &val_new) > 0.999);
        assert!(cosine_sim(&r2, &val_old).abs() < 0.35);
    }

    #[test]
    fn strict_session_isolation_reset_and_lru_eviction() {
        let cfg = FastWeightConfig {
            max_sessions: 2,
            ..FastWeightConfig::default()
        };
        let mut bank = FastWeightBank::new(cfg.clone()).expect("bank");
        let dim = cfg.model_dim();
        let s_a = SessionId::new([0xAA; 16]);
        let s_b = SessionId::new([0xBB; 16]);
        let s_c = SessionId::new([0xCC; 16]);

        let k = vec![1.0_f32; dim];
        let v_a: Vec<f32> = (0..dim)
            .map(|i| if i % 2 == 0 { 1.0 } else { -1.0 })
            .collect();
        let v_b: Vec<f32> = (0..dim)
            .map(|i| if i % 2 == 0 { -1.0 } else { 1.0 })
            .collect();

        bank.write(s_a, &k, &v_a).expect("write A");
        bank.write(s_b, &k, &v_b).expect("write B");

        let r_a = bank.query(s_a, &k).expect("qA").expect("A exists");
        let r_b = bank.query(s_b, &k).expect("qB").expect("B exists");
        assert!(cosine_sim(&r_a, &v_a) > 0.95);
        assert!(cosine_sim(&r_b, &v_b) > 0.95);
        assert!(cosine_sim(&r_a, &r_b) < -0.95);

        // Read-only MemoryPrior must be CognitiveGraph + read_only_advisory = true.
        let priors = bank
            .query_memory_prior(s_a, NodeId(3), "test query", 4)
            .expect("prior");
        assert_eq!(priors.len(), 1);
        assert!(priors[0].read_only_advisory);
        assert_eq!(priors[0].domain, GraphDomain::CognitiveGraph);
        assert!(priors[0].validate().is_ok());

        // Touch A so B is LRU; writing C must evict B and keep capacity == 2.
        bank.write(s_c, &k, &v_a).expect("write C");
        assert_eq!(bank.active_session_count(), 2);
        assert_eq!(bank.eviction_count(), 1);
        assert!(bank.has_session(s_a));
        assert!(!bank.has_session(s_b));
        assert!(bank.has_session(s_c));

        // Reset clears A in O(1) and returns None on subsequent query.
        assert!(bank.reset_session(s_a));
        assert!(!bank.reset_session(s_a));
        assert!(bank.query(s_a, &k).expect("qA post-reset").is_none());
        assert!(bank.has_session(s_c));
    }

    #[test]
    fn rejects_dimension_mismatch_and_non_finite_vectors() {
        let mut bank = FastWeightBank::new(FastWeightConfig::default()).expect("bank");
        let sid = SessionId::new([0x01; 16]);
        let bad_dim = vec![1.0_f32; 8];
        assert!(matches!(
            bank.write(sid, &bad_dim, &bad_dim),
            Err(MemoryError::DimensionMismatch {
                expected: 256,
                actual: 8
            })
        ));
        let mut bad_val = vec![0.1_f32; 256];
        bad_val[5] = f32::NAN;
        assert_eq!(
            bank.write(sid, &vec![0.1_f32; 256], &bad_val),
            Err(MemoryError::NonFiniteInput)
        );
    }
}
