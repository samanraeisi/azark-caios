#![forbid(unsafe_code)]

//! Experimental Phase P4 session-scoped 2-layer Test-Time Training MLP (`TTT-MLP`).
//!
//! Strictly opt-in and isolated from `azark-cogd`'s live default `FastWeightBank`.
//! Pure-Rust CPU implementation with exact analytical backpropagation (zero
//! external autograd/GPU crates, `0.0 MiB` VRAM).
//!
//! Architecture (default `d_in = 64, d_hid = 32, d_out = 64`):
//!   `z1 = W1 * k + b1`
//!   `h1 = tanh(z1)`
//!   `y  = W2 * h1 + b2`
//!
//! Inner test-time training objective per `(k_t, v_t)` write:
//!   `L(W) = 0.5 * ||y(k_t; W) - v_t||^2 + 0.5 * lambda * (||W1||^2 + ||W2||^2)`
//! updated via `inner_steps` bounded gradient-descent steps with global L2
//! gradient clipping (`max_grad_norm`).
//!
//! Default footprint: `(32*64 + 32 + 64*32 + 64) * 4 = 16,768 bytes`
//! (`16.375 KiB` per session).

use std::collections::HashMap;

use azark_cog_compute::DeterministicRng;
use azark_cog_types::SessionId;
use serde::{Deserialize, Serialize};

use crate::{MemoryError, DEFAULT_MAX_SESSIONS};

pub const DEFAULT_TTT_INPUT_DIM: usize = 64;
pub const DEFAULT_TTT_HIDDEN_DIM: usize = 32;
pub const DEFAULT_TTT_OUTPUT_DIM: usize = 64;
pub const DEFAULT_TTT_INNER_STEPS: usize = 2;
pub const DEFAULT_TTT_INIT_SEED: u64 = 0x5454_545F_4D4C_5004;

/// Configuration for the experimental 2-layer `TTT-MLP` working memory.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TttMlpConfig {
    pub input_dim: usize,
    pub hidden_dim: usize,
    pub output_dim: usize,
    /// Inner test-time learning rate `eta` (> 0).
    pub learning_rate: f32,
    /// L2 weight decay coefficient `lambda` (>= 0).
    pub weight_decay: f32,
    /// Maximum global L2 gradient norm per inner step (> 0).
    pub max_grad_norm: f32,
    /// Number of inner gradient-descent steps per write (`1..=16`).
    pub inner_steps: usize,
    /// Maximum concurrently resident sessions before LRU eviction.
    pub max_sessions: usize,
    /// Deterministic initialization seed for symmetry breaking.
    pub init_seed: u64,
}

impl Default for TttMlpConfig {
    fn default() -> Self {
        Self {
            input_dim: DEFAULT_TTT_INPUT_DIM,
            hidden_dim: DEFAULT_TTT_HIDDEN_DIM,
            output_dim: DEFAULT_TTT_OUTPUT_DIM,
            learning_rate: 0.05,
            weight_decay: 1e-4,
            max_grad_norm: 5.0,
            inner_steps: 2,
            max_sessions: DEFAULT_MAX_SESSIONS,
            init_seed: DEFAULT_TTT_INIT_SEED,
        }
    }
}

impl TttMlpConfig {
    pub fn validate(&self) -> Result<(), MemoryError> {
        if self.input_dim == 0 || self.hidden_dim == 0 || self.output_dim == 0 {
            return Err(MemoryError::InvalidConfig(
                "TTT-MLP dimensions must all be >= 1",
            ));
        }
        if !self.learning_rate.is_finite() || self.learning_rate <= 0.0 || self.learning_rate > 2.0
        {
            return Err(MemoryError::InvalidConfig(
                "TTT-MLP learning_rate must be finite and in (0.0, 2.0]",
            ));
        }
        if !self.weight_decay.is_finite() || self.weight_decay < 0.0 || self.weight_decay > 1.0 {
            return Err(MemoryError::InvalidConfig(
                "TTT-MLP weight_decay must be finite and in [0.0, 1.0]",
            ));
        }
        if !self.max_grad_norm.is_finite() || self.max_grad_norm <= 0.0 {
            return Err(MemoryError::InvalidConfig(
                "TTT-MLP max_grad_norm must be finite and > 0.0",
            ));
        }
        if self.inner_steps == 0 || self.inner_steps > 16 {
            return Err(MemoryError::InvalidConfig(
                "TTT-MLP inner_steps must be in 1..=16",
            ));
        }
        if self.max_sessions == 0 {
            return Err(MemoryError::InvalidConfig(
                "TTT-MLP max_sessions must be >= 1",
            ));
        }
        Ok(())
    }

    #[inline]
    pub const fn param_count_per_session(&self) -> usize {
        self.hidden_dim * self.input_dim
            + self.hidden_dim
            + self.output_dim * self.hidden_dim
            + self.output_dim
    }

    /// Exact parameter bytes per session (`16,768` bytes for `64 -> 32 -> 64`).
    #[inline]
    pub const fn param_bytes_per_session(&self) -> usize {
        self.param_count_per_session() * std::mem::size_of::<f32>()
    }
}

/// Per-session 2-layer `TTT-MLP` parameter state (`W1, b1, W2, b2`).
pub struct TttMlpState {
    w1: Vec<f32>,
    b1: Vec<f32>,
    w2: Vec<f32>,
    b2: Vec<f32>,
    writes: u64,
    queries: u64,
    last_access_tick: u64,
}

impl TttMlpState {
    pub fn new(cfg: &TttMlpConfig, tick: u64) -> Self {
        let mut rng = DeterministicRng::new(cfg.init_seed);
        let scale1 = (1.0 / (cfg.input_dim as f32)).sqrt();
        let scale2 = (1.0 / (cfg.hidden_dim as f32)).sqrt();
        let w1: Vec<f32> = (0..cfg.hidden_dim * cfg.input_dim)
            .map(|_| rng.next_f32_approx_normal() * scale1)
            .collect();
        let b1: Vec<f32> = (0..cfg.hidden_dim)
            .map(|_| rng.next_f32_approx_normal() * 0.2)
            .collect();
        let w2: Vec<f32> = (0..cfg.output_dim * cfg.hidden_dim)
            .map(|_| rng.next_f32_approx_normal() * scale2)
            .collect();
        let b2 = vec![0.0_f32; cfg.output_dim];
        Self {
            w1,
            b1,
            w2,
            b2,
            writes: 0,
            queries: 0,
            last_access_tick: tick,
        }
    }

    pub fn writes(&self) -> u64 {
        self.writes
    }

    pub fn queries(&self) -> u64 {
        self.queries
    }

    /// Forward pass `y = W2 * tanh(W1 * k + b1) + b2`, optionally recording `h1`.
    fn forward_with_hidden(
        &self,
        cfg: &TttMlpConfig,
        input: &[f32],
        h1: &mut [f32],
        out: &mut [f32],
    ) {
        let d_in = cfg.input_dim;
        let d_hid = cfg.hidden_dim;
        let d_out = cfg.output_dim;

        for (i, h_slot) in h1.iter_mut().enumerate().take(d_hid) {
            let row = &self.w1[i * d_in..(i + 1) * d_in];
            let z = dot_slice(row, input) + self.b1[i];
            *h_slot = z.tanh();
        }
        for (j, o_slot) in out.iter_mut().enumerate().take(d_out) {
            let row = &self.w2[j * d_hid..(j + 1) * d_hid];
            *o_slot = dot_slice(row, h1) + self.b2[j];
        }
    }

    /// Executes `cfg.inner_steps` analytical SGD steps minimizing
    /// `0.5 * ||f(k; W) - v||^2 + 0.5 * lambda * (||W1||^2 + ||W2||^2)`.
    pub fn update(
        &mut self,
        cfg: &TttMlpConfig,
        key: &[f32],
        value: &[f32],
    ) -> Result<(), MemoryError> {
        validate_pair(cfg, key, value)?;
        let d_in = cfg.input_dim;
        let d_hid = cfg.hidden_dim;
        let d_out = cfg.output_dim;
        let eta = cfg.learning_rate;
        let decay = 1.0 - eta * cfg.weight_decay;
        let max_norm = cfg.max_grad_norm;

        let mut h1 = vec![0.0_f32; d_hid];
        let mut pred = vec![0.0_f32; d_out];
        let mut d_pred = vec![0.0_f32; d_out];
        let mut d_z1 = vec![0.0_f32; d_hid];

        for _ in 0..cfg.inner_steps {
            self.forward_with_hidden(cfg, key, &mut h1, &mut pred);

            // dL/dpred = pred - value
            for j in 0..d_out {
                d_pred[j] = pred[j] - value[j];
            }

            // Backprop into hidden layer: d_z1 = (W2^T * d_pred) * (1 - h1^2)
            for i in 0..d_hid {
                let mut acc = 0.0_f32;
                for j in 0..d_out {
                    acc += self.w2[j * d_hid + i] * d_pred[j];
                }
                let h = h1[i];
                d_z1[i] = acc * (1.0 - h * h);
            }

            // Compute exact global gradient L2 norm for bounded clipping (no large allocs).
            let h1_sq = dot_slice(&h1, &h1);
            let k_sq = dot_slice(key, key);
            let d_pred_sq = dot_slice(&d_pred, &d_pred);
            let d_z1_sq = dot_slice(&d_z1, &d_z1);
            let grad_norm_sq = d_pred_sq * (1.0 + h1_sq) + d_z1_sq * (1.0 + k_sq);
            if !grad_norm_sq.is_finite() {
                return Err(MemoryError::NonFiniteInput);
            }
            let scale = if grad_norm_sq > max_norm * max_norm {
                max_norm / grad_norm_sq.sqrt()
            } else {
                1.0
            };
            let step = eta * scale;

            // Update W2, b2
            for j in 0..d_out {
                let g_j = d_pred[j];
                let row = &mut self.w2[j * d_hid..(j + 1) * d_hid];
                let coeff = step * g_j;
                for (w, &hv) in row.iter_mut().zip(h1.iter()) {
                    *w = decay * *w - coeff * hv;
                }
                self.b2[j] -= coeff;
            }

            // Update W1, b1
            for i in 0..d_hid {
                let g_i = d_z1[i];
                let row = &mut self.w1[i * d_in..(i + 1) * d_in];
                let coeff = step * g_i;
                for (w, &kv) in row.iter_mut().zip(key.iter()) {
                    *w = decay * *w - coeff * kv;
                }
                self.b1[i] -= coeff;
            }
        }
        self.writes = self.writes.saturating_add(1);
        Ok(())
    }

    /// Queries the session MLP into `out` (zero mutation to weights).
    pub fn query_into(
        &mut self,
        cfg: &TttMlpConfig,
        query: &[f32],
        out: &mut [f32],
    ) -> Result<(), MemoryError> {
        if query.len() != cfg.input_dim {
            return Err(MemoryError::DimensionMismatch {
                expected: cfg.input_dim,
                actual: query.len(),
            });
        }
        if out.len() != cfg.output_dim {
            return Err(MemoryError::DimensionMismatch {
                expected: cfg.output_dim,
                actual: out.len(),
            });
        }
        if !query.iter().all(|v| v.is_finite()) {
            return Err(MemoryError::NonFiniteInput);
        }
        let mut h1 = vec![0.0_f32; cfg.hidden_dim];
        self.forward_with_hidden(cfg, query, &mut h1, out);
        self.queries = self.queries.saturating_add(1);
        Ok(())
    }

    /// Explicitly zeroes all parameter buffers before eviction/reset.
    pub fn zero_clear(&mut self) {
        self.w1.fill(0.0);
        self.b1.fill(0.0);
        self.w2.fill(0.0);
        self.b2.fill(0.0);
    }
}

/// Bounded session-keyed experimental `TTT-MLP` working-memory bank.
pub struct TttMlpBank {
    config: TttMlpConfig,
    sessions: HashMap<SessionId, TttMlpState>,
    tick: u64,
    evictions: u64,
}

impl TttMlpBank {
    pub fn new(config: TttMlpConfig) -> Result<Self, MemoryError> {
        config.validate()?;
        Ok(Self {
            sessions: HashMap::with_capacity(config.max_sessions.min(64)),
            config,
            tick: 0,
            evictions: 0,
        })
    }

    pub fn config(&self) -> &TttMlpConfig {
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

    pub const fn session_bytes(&self) -> usize {
        self.config.param_bytes_per_session()
    }

    pub fn total_bytes(&self) -> usize {
        self.sessions.len() * self.config.param_bytes_per_session()
    }

    pub fn write(
        &mut self,
        session_id: SessionId,
        key: &[f32],
        value: &[f32],
    ) -> Result<(), MemoryError> {
        validate_pair(&self.config, key, value)?;
        self.tick = self.tick.saturating_add(1);
        let tick = self.tick;
        if !self.sessions.contains_key(&session_id)
            && self.sessions.len() >= self.config.max_sessions
        {
            self.evict_lru();
        }
        let cfg = &self.config;
        let state = self
            .sessions
            .entry(session_id)
            .or_insert_with(|| TttMlpState::new(cfg, tick));
        state.last_access_tick = tick;
        state.update(cfg, key, value)
    }

    pub fn query_into(
        &mut self,
        session_id: SessionId,
        query: &[f32],
        out: &mut [f32],
    ) -> Result<bool, MemoryError> {
        if query.len() != self.config.input_dim {
            return Err(MemoryError::DimensionMismatch {
                expected: self.config.input_dim,
                actual: query.len(),
            });
        }
        if out.len() != self.config.output_dim {
            return Err(MemoryError::DimensionMismatch {
                expected: self.config.output_dim,
                actual: out.len(),
            });
        }
        if !query.iter().all(|v| v.is_finite()) {
            return Err(MemoryError::NonFiniteInput);
        }
        self.tick = self.tick.saturating_add(1);
        let tick = self.tick;
        let Some(state) = self.sessions.get_mut(&session_id) else {
            return Ok(false);
        };
        state.last_access_tick = tick;
        state.query_into(&self.config, query, out)?;
        Ok(true)
    }

    pub fn query(
        &mut self,
        session_id: SessionId,
        query: &[f32],
    ) -> Result<Option<Vec<f32>>, MemoryError> {
        let mut out = vec![0.0_f32; self.config.output_dim];
        if self.query_into(session_id, query, &mut out)? {
            Ok(Some(out))
        } else {
            Ok(None)
        }
    }

    /// O(1) amortized session reset: zeroes and drops the session's MLP state.
    pub fn reset_session(&mut self, session_id: SessionId) -> bool {
        if let Some(mut state) = self.sessions.remove(&session_id) {
            state.zero_clear();
            true
        } else {
            false
        }
    }

    fn evict_lru(&mut self) {
        if let Some((&oldest_id, _)) = self
            .sessions
            .iter()
            .min_by_key(|(_, state)| state.last_access_tick)
        {
            if let Some(mut evicted) = self.sessions.remove(&oldest_id) {
                evicted.zero_clear();
            }
            self.evictions = self.evictions.saturating_add(1);
        }
    }
}

fn validate_pair(cfg: &TttMlpConfig, key: &[f32], value: &[f32]) -> Result<(), MemoryError> {
    if key.len() != cfg.input_dim {
        return Err(MemoryError::DimensionMismatch {
            expected: cfg.input_dim,
            actual: key.len(),
        });
    }
    if value.len() != cfg.output_dim {
        return Err(MemoryError::DimensionMismatch {
            expected: cfg.output_dim,
            actual: value.len(),
        });
    }
    if !key.iter().all(|v| v.is_finite()) || !value.iter().all(|v| v.is_finite()) {
        return Err(MemoryError::NonFiniteInput);
    }
    Ok(())
}

#[inline]
fn dot_slice(lhs: &[f32], rhs: &[f32]) -> f32 {
    let mut acc = 0.0_f32;
    for (&l, &r) in lhs.iter().zip(rhs.iter()) {
        acc += l * r;
    }
    acc
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cosine_sim(a: &[f32], b: &[f32]) -> f32 {
        let num = dot_slice(a, b);
        let den = (dot_slice(a, a) * dot_slice(b, b)).sqrt();
        if den < 1e-12 {
            0.0
        } else {
            num / den
        }
    }

    #[test]
    fn default_ttt_mlp_footprint_is_exact_16768_bytes() {
        let cfg = TttMlpConfig::default();
        assert_eq!(cfg.input_dim, 64);
        assert_eq!(cfg.hidden_dim, 32);
        assert_eq!(cfg.output_dim, 64);
        assert_eq!(cfg.param_count_per_session(), 4_192);
        assert_eq!(cfg.param_bytes_per_session(), 16_768);
    }

    #[test]
    fn ttt_mlp_rejects_non_finite_and_dimension_mismatch() {
        let mut bank = TttMlpBank::new(TttMlpConfig::default()).expect("bank");
        let sid = SessionId::new([0x10; 16]);
        let bad_dim = vec![0.1_f32; 8];
        assert!(matches!(
            bank.write(sid, &bad_dim, &bad_dim),
            Err(MemoryError::DimensionMismatch {
                expected: 64,
                actual: 8
            })
        ));
        let mut bad_val = vec![0.1_f32; 64];
        bad_val[3] = f32::INFINITY;
        assert_eq!(
            bank.write(sid, &vec![0.1_f32; 64], &bad_val),
            Err(MemoryError::NonFiniteInput)
        );
        let mut bad_q = vec![0.1_f32; 64];
        bad_q[0] = f32::NAN;
        assert_eq!(bank.query(sid, &bad_q), Err(MemoryError::NonFiniteInput));
    }

    #[test]
    fn ttt_mlp_strict_isolation_reset_and_lru_eviction() {
        let cfg = TttMlpConfig {
            max_sessions: 2,
            ..TttMlpConfig::default()
        };
        let mut bank = TttMlpBank::new(cfg).expect("bank");
        let s_a = SessionId::new([0xAA; 16]);
        let s_b = SessionId::new([0xBB; 16]);
        let s_c = SessionId::new([0xCC; 16]);
        let k = vec![0.125_f32; 64];
        let v_a: Vec<f32> = (0..64)
            .map(|i| if i % 2 == 0 { 1.0 } else { -1.0 })
            .collect();
        let v_b: Vec<f32> = (0..64)
            .map(|i| if i % 2 == 0 { -1.0 } else { 1.0 })
            .collect();

        for _ in 0..4 {
            bank.write(s_a, &k, &v_a).expect("write A");
            bank.write(s_b, &k, &v_b).expect("write B");
        }
        let r_a = bank.query(s_a, &k).expect("qA").expect("A exists");
        let r_b = bank.query(s_b, &k).expect("qB").expect("B exists");
        assert!(cosine_sim(&r_a, &v_a) > 0.9);
        assert!(cosine_sim(&r_b, &v_b) > 0.9);

        bank.write(s_c, &k, &v_a).expect("write C");
        assert_eq!(bank.active_session_count(), 2);
        assert_eq!(bank.eviction_count(), 1);
        assert!(!bank.has_session(s_a));

        assert!(bank.reset_session(s_b));
        assert!(!bank.reset_session(s_b));
        assert!(bank.query(s_b, &k).expect("qB post-reset").is_none());
    }

    #[test]
    fn ttt_mlp_analytical_gradient_matches_finite_difference() {
        let cfg = TttMlpConfig {
            input_dim: 8,
            hidden_dim: 6,
            output_dim: 4,
            learning_rate: 1e-3,
            weight_decay: 0.0,
            max_grad_norm: 100.0,
            inner_steps: 1,
            max_sessions: 4,
            init_seed: 12345,
        };
        let loss_fn = |st: &TttMlpState, k: &[f32], v: &[f32]| -> f32 {
            let mut h1 = vec![0.0_f32; cfg.hidden_dim];
            let mut pred = vec![0.0_f32; cfg.output_dim];
            st.forward_with_hidden(&cfg, k, &mut h1, &mut pred);
            0.5 * pred
                .iter()
                .zip(v.iter())
                .map(|(p, t)| (p - t) * (p - t))
                .sum::<f32>()
        };
        let k = vec![0.3, -0.5, 0.2, 0.7, -0.1, 0.4, -0.6, 0.25];
        let v = vec![0.8, -0.4, 0.2, -0.6];
        let base = TttMlpState::new(&cfg, 1);
        let loss_before = loss_fn(&base, &k, &v);

        // Estimate directional derivative along W1[0] and W2[0] via central differences.
        let eps = 1e-3_f32;
        let mut plus_w1 = TttMlpState::new(&cfg, 1);
        plus_w1.w1[0] += eps;
        let mut minus_w1 = TttMlpState::new(&cfg, 1);
        minus_w1.w1[0] -= eps;
        let fd_w1_0 = (loss_fn(&plus_w1, &k, &v) - loss_fn(&minus_w1, &k, &v)) / (2.0 * eps);

        let mut plus_w2 = TttMlpState::new(&cfg, 1);
        plus_w2.w2[0] += eps;
        let mut minus_w2 = TttMlpState::new(&cfg, 1);
        minus_w2.w2[0] -= eps;
        let fd_w2_0 = (loss_fn(&plus_w2, &k, &v) - loss_fn(&minus_w2, &k, &v)) / (2.0 * eps);

        let mut updated = TttMlpState::new(&cfg, 1);
        updated.update(&cfg, &k, &v).expect("update");
        let loss_after = loss_fn(&updated, &k, &v);
        assert!(loss_after < loss_before, "MSE must strictly decrease");

        let step_w1_0 = (base.w1[0] - updated.w1[0]) / cfg.learning_rate;
        let step_w2_0 = (base.w2[0] - updated.w2[0]) / cfg.learning_rate;
        assert!(
            (step_w1_0 - fd_w1_0).abs() < 1e-3,
            "W1[0] grad mismatch: analytic={step_w1_0} fd={fd_w1_0}"
        );
        assert!(
            (step_w2_0 - fd_w2_0).abs() < 1e-3,
            "W2[0] grad mismatch: analytic={step_w2_0} fd={fd_w2_0}"
        );
    }

    #[test]
    fn ttt_mlp_mse_decreases_and_binds_multiple_pairs() {
        let cfg = TttMlpConfig {
            learning_rate: 0.05,
            inner_steps: 2,
            ..TttMlpConfig::default()
        };
        let mut bank = TttMlpBank::new(cfg).expect("bank");
        let sid = SessionId::new([0x42; 16]);

        let mut k_a = vec![0.0_f32; 64];
        k_a[0] = 1.0;
        let mut k_b = vec![0.0_f32; 64];
        k_b[1] = 1.0;

        let inv_sqrt_d = 1.0_f32 / (64.0_f32).sqrt();
        let v_a: Vec<f32> = (0..64)
            .map(|i| if i % 2 == 0 { inv_sqrt_d } else { -inv_sqrt_d })
            .collect();
        let v_b: Vec<f32> = v_a.iter().map(|&v| -v).collect();

        for _ in 0..20 {
            bank.write(sid, &k_a, &v_a).expect("write A");
            bank.write(sid, &k_b, &v_b).expect("write B");
        }
        let p_a = bank.query(sid, &k_a).expect("qA").expect("present");
        let p_b = bank.query(sid, &k_b).expect("qB").expect("present");
        assert!(cosine_sim(&p_a, &v_a) > 0.9);
        assert!(cosine_sim(&p_b, &v_b) > 0.9);
    }
}
