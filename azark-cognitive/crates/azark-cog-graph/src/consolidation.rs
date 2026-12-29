#![forbid(unsafe_code)]

//! Deterministic homeostatic consolidation, pruning, and offline `ReplayGate` (Phase P5).
//!
//! Safety invariants:
//! - Operates strictly on `VerifiedThreeFactorPlastic` routing synapses ONLY.
//! - Never mutates `Frozen` structural edges (`Dependency`, `DataFlow`, `Feedback`);
//!   bit-exact equality is asserted for every frozen edge before and after consolidation.
//! - All weights remain finite and clamped within `[w_min, w_max]`, and confidences
//!   within `[0.0, 1.0]`.
//! - Pure CPU, reproducible bit-for-bit golden replay wave benchmark.

use std::collections::BTreeMap;

use azark_cog_compute::{CpuSimdBackend, DeterministicRng};
use azark_cog_types::{
    ConsolidationReceipt, ConsolidationStatus, Digest256, LearningEligibility, SynapseId,
};
use serde::{Deserialize, Serialize};

use crate::plasticity::{assert_synapse_capability_free, PlasticityRule};
use crate::{CognitiveGraph, CognitiveNodeKernel, FastLinearGateKernel, GraphError, NodeContext};

/// Hyperparameters and gate policy for deterministic homeostatic consolidation.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConsolidationConfig {
    /// When `true` (default), evaluates candidate and `ReplayGate` with zero mutations.
    pub dry_run: bool,
    /// Minimum verified provenance receipts required before running consolidation.
    pub min_verified_receipts: usize,
    /// Gentle homeostatic decay factor in `[0.0, 1.0]` toward neutral weight.
    pub decay_factor: f32,
    /// Dead-edge pruning threshold (`|w| < prune_epsilon`).
    pub prune_epsilon: f32,
    /// Maximum tolerated `regression_delta = baseline_score - candidate_score`.
    pub max_allowed_regression: f32,
    /// Required non-empty clearance ID when `dry_run == false`.
    pub policy_clearance_id: String,
    /// Audit reason recorded in the receipt and snapshot metadata.
    pub reason: String,
    /// Deterministic test hook forcing `ReplayGate` rejection (used to verify rollback).
    pub force_reject_for_test: bool,
}

impl Default for ConsolidationConfig {
    fn default() -> Self {
        Self {
            dry_run: true,
            min_verified_receipts: 3,
            decay_factor: 0.05,
            prune_epsilon: 0.05,
            max_allowed_regression: 0.0,
            policy_clearance_id: String::new(),
            reason: "homeostatic-consolidation".to_string(),
            force_reject_for_test: false,
        }
    }
}

impl ConsolidationConfig {
    pub fn validate(&self) -> Result<(), GraphError> {
        if !self.decay_factor.is_finite() || !(0.0..=1.0).contains(&self.decay_factor) {
            return Err(GraphError::InvalidPlasticityConfig(
                "decay_factor must be finite and in [0.0, 1.0]",
            ));
        }
        if !self.prune_epsilon.is_finite() || !(0.0..=1.0).contains(&self.prune_epsilon) {
            return Err(GraphError::InvalidPlasticityConfig(
                "prune_epsilon must be finite and in [0.0, 1.0]",
            ));
        }
        if !self.max_allowed_regression.is_finite() {
            return Err(GraphError::InvalidPlasticityConfig(
                "max_allowed_regression must be finite",
            ));
        }
        Ok(())
    }
}

/// Verified provenance signal extracted from a single `LearningUpdate` + its receipt.
#[derive(Debug, Clone, PartialEq)]
pub struct ProvenanceSignal {
    pub synapse_id: SynapseId,
    pub reward_signal: f32,
    pub delta_weight: f32,
    pub evidence_sha256: Digest256,
}

/// Result of deterministic offline `ReplayGate` comparison between baseline and candidate.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReplayGateEvaluation {
    pub baseline_score: f32,
    pub candidate_score: f32,
    /// `baseline_score - candidate_score` (positive values indicate regression).
    pub regression_delta: f32,
    pub structural_invariants_ok: bool,
    pub frozen_edges_unchanged: bool,
    pub all_weights_finite_and_bounded: bool,
    pub all_edges_capability_free: bool,
}

/// Candidate consolidated graph plus replay evaluation (never mutates live state).
#[derive(Debug, Clone)]
pub struct ConsolidationCandidate {
    pub candidate_graph: CognitiveGraph,
    pub pruned_edges: usize,
    pub stabilized_edges: usize,
    pub receipts_analyzed: usize,
    pub replay_gate: ReplayGateEvaluation,
}

/// Structured outcome report for a consolidation run.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConsolidationReport {
    pub status: ConsolidationStatus,
    pub applied: bool,
    pub dry_run: bool,
    pub version_before: u64,
    pub version_after: u64,
    pub receipts_analyzed: usize,
    pub pruned_edges: usize,
    pub stabilized_edges: usize,
    pub baseline_score: f32,
    pub candidate_score: f32,
    pub regression_delta: f32,
    pub structural_invariants_ok: bool,
    pub rollback_verified: bool,
    pub rejection_reason: String,
    pub pre_state_digest: Digest256,
    pub post_state_digest: Digest256,
    pub receipt: Option<ConsolidationReceipt>,
}

#[derive(Default)]
struct EdgeRewardStats {
    count: usize,
    sum_reward: f64,
    sum_sq_reward: f64,
}

impl EdgeRewardStats {
    fn record(&mut self, reward: f32) {
        if !reward.is_finite() {
            return;
        }
        let r = reward.clamp(-1.0, 1.0) as f64;
        self.count += 1;
        self.sum_reward += r;
        self.sum_sq_reward += r * r;
    }

    fn mean_reward(&self) -> f32 {
        if self.count == 0 {
            return 0.0;
        }
        (self.sum_reward / self.count as f64) as f32
    }

    fn variance(&self) -> f32 {
        if self.count < 2 {
            return 1.0;
        }
        let mean = self.sum_reward / self.count as f64;
        let var = (self.sum_sq_reward / self.count as f64 - mean * mean).max(0.0);
        var as f32
    }
}

/// Returns the valid pruning floor for a plastic synapse without violating `[w_min, w_max]`.
///
/// - When `0.0` is within `[w_min, w_max]` (e.g. `w_min == 0.0`), dead near-zero edges are
///   pruned to exact `0.0`.
/// - When `w_min > 0.0` (e.g. routing edges bounded to `[0.05, 0.95]`), pruning clamps
///   strictly to `w_min` so `Synapse::validate()` bounds invariants remain satisfied.
#[inline]
pub fn compute_prune_floor(w_min: f32, w_max: f32) -> f32 {
    0.0_f32.clamp(w_min, w_max)
}

/// Builds a deterministic candidate consolidated graph from verified provenance history
/// and scores it against `baseline` using the offline golden replay wave benchmark.
pub fn build_consolidation_candidate(
    baseline: &CognitiveGraph,
    config: &ConsolidationConfig,
    receipts_analyzed: usize,
    signals: &[ProvenanceSignal],
) -> Result<ConsolidationCandidate, GraphError> {
    config.validate()?;

    let mut stats_by_syn: BTreeMap<SynapseId, EdgeRewardStats> = BTreeMap::new();
    for sig in signals {
        stats_by_syn
            .entry(sig.synapse_id)
            .or_default()
            .record(sig.reward_signal);
    }

    let mut data = baseline.to_snapshot_data();
    let next_version = data.version.saturating_add(1);
    data.version = next_version;

    let mut pruned_edges = 0usize;
    let mut stabilized_edges = 0usize;
    let mut chain_hasher = blake3::Hasher::new();
    chain_hasher.update(baseline.provenance_chain_head().as_bytes());
    chain_hasher.update(b"AZARK_CONSOLIDATION_V1");
    chain_hasher.update(&next_version.to_le_bytes());

    for (idx, syn) in data.synapses.iter_mut().enumerate() {
        // Strictly skip non-plastic / Frozen edges — NEVER mutate them.
        if PlasticityRule::for_synapse(syn.kind, syn.eligibility) == PlasticityRule::Immutable
            || syn.eligibility != LearningEligibility::VerifiedThreeFactorPlastic
        {
            continue;
        }

        let old_weight = syn.weight;
        let old_conf = syn.confidence;
        let prune_floor = compute_prune_floor(syn.w_min, syn.w_max);
        let neutral = 0.5 * (syn.w_min + syn.w_max);

        let (mut new_weight, mut new_conf, was_pruned, was_stabilized) =
            if old_weight.abs() < config.prune_epsilon {
                // Prune dead near-zero plastic weight: exact 0.0 when 0.0 in [w_min, w_max],
                // otherwise strictly clamped to w_min to preserve Synapse::validate bounds.
                let changed = prune_floor.to_bits() != old_weight.to_bits()
                    || (prune_floor == 0.0 && old_weight.abs() > 0.0);
                let pruned_conf = if changed && prune_floor < old_weight {
                    (old_conf * 0.5).clamp(0.0, 1.0)
                } else {
                    old_conf
                };
                (prune_floor, pruned_conf, changed, false)
            } else if let Some(edge_stats) = stats_by_syn.get(&syn.id) {
                let mean_r = edge_stats.mean_reward();
                let var_r = edge_stats.variance();
                if edge_stats.count >= 2 && mean_r > 0.1 && var_r <= 0.25 {
                    // Reinforce consistently positive verified plastic edge.
                    let stability_gain = (1.0 - var_r).clamp(0.0, 1.0);
                    let delta = config.decay_factor * 0.5 * mean_r.clamp(0.0, 1.0) * stability_gain;
                    let w = (old_weight + delta).clamp(syn.w_min, syn.w_max);
                    let c = (old_conf + 0.02 * mean_r.clamp(0.0, 1.0)).clamp(0.0, 1.0);
                    let changed =
                        w.to_bits() != old_weight.to_bits() || c.to_bits() != old_conf.to_bits();
                    (w, c, false, changed)
                } else {
                    // Low-support, negative, or high-variance edge: gently decay toward neutral.
                    let w = (old_weight + config.decay_factor * (neutral - old_weight))
                        .clamp(syn.w_min, syn.w_max);
                    if w.abs() < config.prune_epsilon {
                        let c = (old_conf * 0.5).clamp(0.0, 1.0);
                        (prune_floor, c, true, false)
                    } else {
                        let c = (old_conf + config.decay_factor * (0.5 - old_conf)).clamp(0.0, 1.0);
                        let changed = w.to_bits() != old_weight.to_bits()
                            || c.to_bits() != old_conf.to_bits();
                        (w, c, false, changed)
                    }
                }
            } else {
                // Zero verified support: gently decay toward neutral weight.
                let w = (old_weight + config.decay_factor * (neutral - old_weight))
                    .clamp(syn.w_min, syn.w_max);
                if w.abs() < config.prune_epsilon {
                    let c = (old_conf * 0.5).clamp(0.0, 1.0);
                    (prune_floor, c, true, false)
                } else {
                    let c = (old_conf + config.decay_factor * (0.5 - old_conf)).clamp(0.0, 1.0);
                    let changed =
                        w.to_bits() != old_weight.to_bits() || c.to_bits() != old_conf.to_bits();
                    (w, c, false, changed)
                }
            };

        // Strict finite + bounds guard before applying.
        if !new_weight.is_finite() {
            new_weight = old_weight;
        }
        new_weight = new_weight.clamp(syn.w_min, syn.w_max);
        if !new_conf.is_finite() {
            new_conf = old_conf;
        }
        new_conf = new_conf.clamp(0.0, 1.0);

        if was_pruned {
            pruned_edges = pruned_edges.saturating_add(1);
        } else if was_stabilized {
            stabilized_edges = stabilized_edges.saturating_add(1);
        }

        if new_weight.to_bits() != old_weight.to_bits() || new_conf.to_bits() != old_conf.to_bits()
        {
            syn.weight = new_weight;
            syn.confidence = new_conf;
            syn.version = syn.version.saturating_add(1);
            let mut eh = blake3::Hasher::new();
            eh.update(data.syn_provenance_hashes[idx].as_bytes());
            eh.update(b"consolidation");
            eh.update(&syn.id.0.to_le_bytes());
            eh.update(&new_weight.to_le_bytes());
            eh.update(&new_conf.to_le_bytes());
            eh.update(&syn.version.to_le_bytes());
            data.syn_provenance_hashes[idx] = Digest256::new(*eh.finalize().as_bytes());

            chain_hasher.update(data.syn_provenance_hashes[idx].as_bytes());
        }
    }

    // Clear residual eligibility traces in the consolidated candidate.
    data.syn_eligibility_traces.fill(0.0);
    data.last_node_activations.fill(0.0);

    chain_hasher.update(&(pruned_edges as u32).to_le_bytes());
    chain_hasher.update(&(stabilized_edges as u32).to_le_bytes());
    data.provenance_chain_head = Digest256::new(*chain_hasher.finalize().as_bytes());

    let candidate_graph = CognitiveGraph::from_snapshot_data(data)?;
    let replay_gate = evaluate_replay_gate(baseline, &candidate_graph, signals, &stats_by_syn);

    Ok(ConsolidationCandidate {
        candidate_graph,
        pruned_edges,
        stabilized_edges,
        receipts_analyzed,
        replay_gate,
    })
}

/// Evaluates structural invariants and deterministic golden replay wave benchmark scores.
pub fn evaluate_replay_gate_for_graphs(
    baseline: &CognitiveGraph,
    candidate: &CognitiveGraph,
    signals: &[ProvenanceSignal],
) -> ReplayGateEvaluation {
    let mut stats_by_syn: BTreeMap<SynapseId, EdgeRewardStats> = BTreeMap::new();
    for sig in signals {
        stats_by_syn
            .entry(sig.synapse_id)
            .or_default()
            .record(sig.reward_signal);
    }
    evaluate_replay_gate(baseline, candidate, signals, &stats_by_syn)
}

fn evaluate_replay_gate(
    baseline: &CognitiveGraph,
    candidate: &CognitiveGraph,
    _signals: &[ProvenanceSignal],
    stats_by_syn: &BTreeMap<SynapseId, EdgeRewardStats>,
) -> ReplayGateEvaluation {
    let mut frozen_edges_unchanged = baseline.num_nodes() == candidate.num_nodes()
        && baseline.num_synapses() == candidate.num_synapses()
        && baseline.dim() == candidate.dim()
        && baseline.node_ids() == candidate.node_ids()
        && baseline.node_kinds() == candidate.node_kinds();
    let mut all_weights_finite_and_bounded = true;
    let mut all_edges_capability_free = true;

    if frozen_edges_unchanged {
        for (base_syn, cand_syn) in baseline.synapses().iter().zip(candidate.synapses().iter()) {
            if cand_syn.validate().is_err()
                || !cand_syn.weight.is_finite()
                || !cand_syn.confidence.is_finite()
            {
                all_weights_finite_and_bounded = false;
            }
            if assert_synapse_capability_free(cand_syn).is_err() {
                all_edges_capability_free = false;
            }
            let is_frozen = PlasticityRule::for_synapse(base_syn.kind, base_syn.eligibility)
                == PlasticityRule::Immutable
                || base_syn.eligibility == LearningEligibility::Frozen;
            if is_frozen
                && (base_syn.id != cand_syn.id
                    || base_syn.source != cand_syn.source
                    || base_syn.target != cand_syn.target
                    || base_syn.domain != cand_syn.domain
                    || base_syn.kind != cand_syn.kind
                    || base_syn.eligibility != cand_syn.eligibility
                    || base_syn.weight.to_bits() != cand_syn.weight.to_bits()
                    || base_syn.confidence.to_bits() != cand_syn.confidence.to_bits()
                    || base_syn.version != cand_syn.version)
            {
                frozen_edges_unchanged = false;
            }
        }
    }

    let structural_invariants_ok =
        frozen_edges_unchanged && all_weights_finite_and_bounded && all_edges_capability_free;

    let baseline_score = score_golden_replay(baseline, stats_by_syn);
    let candidate_score = if structural_invariants_ok {
        score_golden_replay(candidate, stats_by_syn)
    } else {
        0.0
    };
    let regression_delta = baseline_score - candidate_score;

    ReplayGateEvaluation {
        baseline_score,
        candidate_score,
        regression_delta,
        structural_invariants_ok,
        frozen_edges_unchanged,
        all_weights_finite_and_bounded,
        all_edges_capability_free,
    }
}

/// Pure-CPU deterministic golden replay wave benchmark (bit-exact across runs).
fn score_golden_replay(
    graph: &CognitiveGraph,
    stats_by_syn: &BTreeMap<SynapseId, EdgeRewardStats>,
) -> f32 {
    let n = graph.num_nodes();
    let dim = graph.dim();
    if n == 0 || dim == 0 {
        return 0.0;
    }

    let backend = CpuSimdBackend::new();
    let kernel = FastLinearGateKernel::new_seeded(dim, 0xA2A7_0001, 0.25);

    // Three deterministic golden probe waves across the graph (2 steps each).
    let probe_entries = [0usize, n / 3, (2 * n) / 3];
    let mut wave_total = 0.0_f64;
    let mut agg = vec![0.0_f32; dim];
    let mut curr = vec![0.0_f32; n * dim];
    let mut next = vec![0.0_f32; n * dim];

    for (probe_idx, &entry_idx) in probe_entries.iter().enumerate() {
        curr.copy_from_slice(graph.node_states());
        let mut rng = DeterministicRng::new(0xC050_1DA7_0000_u64 ^ (probe_idx as u64 + 1));
        let off = entry_idx * dim;
        for slot in &mut curr[off..off + dim] {
            *slot += 0.35 * rng.next_f32_signed();
        }

        let mut last_mean_score = 0.0_f64;
        for _step in 0..2 {
            let mut step_sum = 0.0_f64;
            for node_idx in 0..n {
                let (src_indices, weights) = graph.incoming_edges(node_idx);
                if src_indices.is_empty() {
                    agg.fill(0.0);
                } else {
                    agg.fill(0.0);
                    for (&src_idx, &w) in src_indices.iter().zip(weights.iter()) {
                        let s_off = src_idx * dim;
                        for (dst, &val) in agg.iter_mut().zip(curr[s_off..s_off + dim].iter()) {
                            *dst += w * val;
                        }
                    }
                }
                let p_off = node_idx * dim;
                let ctx = NodeContext {
                    node_id: graph.node_ids()[node_idx],
                    node_index: node_idx,
                    kind: graph.node_kinds()[node_idx],
                    threshold: graph.node_thresholds()[node_idx],
                    aggregated_input: &agg,
                    prior_state: &curr[p_off..p_off + dim],
                };
                let score = kernel.evaluate(&ctx, &mut next[p_off..p_off + dim], &backend);
                let safe = if score.is_finite() {
                    score.clamp(0.0, 1.0)
                } else {
                    0.0
                };
                step_sum += safe as f64;
            }
            std::mem::swap(&mut curr, &mut next);
            last_mean_score = step_sum / n as f64;
        }
        wave_total += last_mean_score;
    }
    let wave_signal = (wave_total / probe_entries.len() as f64).clamp(0.0, 1.0);

    // Alignment with verified provenance outcomes & plastic confidence health.
    let mut align_sum = 0.0_f64;
    let mut align_count = 0usize;
    let mut conf_sum = 0.0_f64;
    let mut plastic_count = 0usize;
    for syn in graph.synapses() {
        if syn.eligibility != LearningEligibility::VerifiedThreeFactorPlastic {
            continue;
        }
        plastic_count += 1;
        conf_sum += syn.confidence.clamp(0.0, 1.0) as f64;
        let span = (syn.w_max - syn.w_min).max(1e-6);
        let norm_w = ((syn.weight - syn.w_min) / span).clamp(0.0, 1.0) as f64;
        if let Some(st) = stats_by_syn.get(&syn.id) {
            let mean_r = st.mean_reward();
            if mean_r > 0.1 {
                align_sum += norm_w;
                align_count += 1;
            } else if mean_r < -0.1 {
                align_sum += 1.0 - norm_w;
                align_count += 1;
            }
        }
    }

    let provenance_alignment = if align_count > 0 {
        align_sum / align_count as f64
    } else {
        wave_signal
    };
    let confidence_mean = if plastic_count > 0 {
        conf_sum / plastic_count as f64
    } else {
        0.5
    };

    let composite =
        (0.35 * wave_signal + 0.50 * provenance_alignment + 0.15 * confidence_mean).clamp(0.0, 1.0);
    composite as f32
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{build_routing_plastic_graph, NodeSpec};
    use azark_cog_types::{GraphDomain, NodeId, NodeKind, Synapse, SynapseKind};

    #[test]
    fn consolidation_preserves_frozen_edges_bit_exact_and_prunes_dead_plastic_edges() {
        let nodes = vec![
            NodeSpec {
                id: NodeId(0),
                kind: NodeKind::Perception,
                threshold: 0.2,
                initial_state: vec![0.4; 8],
                label: "n0".into(),
            },
            NodeSpec {
                id: NodeId(1),
                kind: NodeKind::Reasoner,
                threshold: 0.2,
                initial_state: vec![0.25; 8],
                label: "n1".into(),
            },
        ];
        let synapses = vec![
            // Dead near-zero plastic edge (w_min = 0.0 -> must prune to exact 0.0).
            Synapse::new(
                SynapseId(1),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Activation,
                0.02,
                0.0,
                1.0,
                0.3,
                LearningEligibility::VerifiedThreeFactorPlastic,
                1,
            )
            .expect("dead plastic"),
            // Consistently positive plastic edge -> must reinforce.
            Synapse::new(
                SynapseId(2),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::LearnedAssociation,
                0.45,
                0.05,
                0.95,
                0.5,
                LearningEligibility::VerifiedThreeFactorPlastic,
                1,
            )
            .expect("positive plastic"),
            // Frozen structural edges -> MUST stay bit-exact untouched.
            Synapse::new(
                SynapseId(3),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Dependency,
                0.3333_f32,
                0.0,
                1.0,
                1.0,
                LearningEligibility::Frozen,
                1,
            )
            .expect("dep"),
            Synapse::new(
                SynapseId(4),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::DataFlow,
                0.6666_f32,
                0.0,
                1.0,
                1.0,
                LearningEligibility::Frozen,
                1,
            )
            .expect("flow"),
            Synapse::new(
                SynapseId(5),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Feedback,
                0.1234_f32,
                0.0,
                1.0,
                1.0,
                LearningEligibility::Frozen,
                1,
            )
            .expect("fb"),
        ];

        let g = CognitiveGraph::build(4, 8, nodes, synapses).expect("graph");
        let signals = vec![
            ProvenanceSignal {
                synapse_id: SynapseId(2),
                reward_signal: 0.9,
                delta_weight: 0.05,
                evidence_sha256: Digest256::new([0x11; 32]),
            },
            ProvenanceSignal {
                synapse_id: SynapseId(2),
                reward_signal: 0.85,
                delta_weight: 0.04,
                evidence_sha256: Digest256::new([0x22; 32]),
            },
            ProvenanceSignal {
                synapse_id: SynapseId(2),
                reward_signal: 0.95,
                delta_weight: 0.06,
                evidence_sha256: Digest256::new([0x33; 32]),
            },
        ];
        let cfg = ConsolidationConfig {
            dry_run: true,
            min_verified_receipts: 3,
            decay_factor: 0.08,
            prune_epsilon: 0.05,
            max_allowed_regression: 0.0,
            policy_clearance_id: String::new(),
            reason: "unit-test".into(),
            force_reject_for_test: false,
        };

        let cand = build_consolidation_candidate(&g, &cfg, 3, &signals).expect("candidate");
        assert_eq!(cand.pruned_edges, 1);
        assert_eq!(cand.stabilized_edges, 1);
        assert!(cand.replay_gate.structural_invariants_ok);
        assert!(cand.replay_gate.frozen_edges_unchanged);
        assert!(cand.replay_gate.all_weights_finite_and_bounded);
        assert!(cand.replay_gate.all_edges_capability_free);
        assert_eq!(cand.candidate_graph.version(), 5);
        assert_eq!(
            cand.candidate_graph
                .synapse_by_id(SynapseId(1))
                .unwrap()
                .weight,
            0.0
        );
        assert!(
            cand.candidate_graph
                .synapse_by_id(SynapseId(2))
                .unwrap()
                .weight
                > 0.45
        );
        for frozen_id in [3u32, 4, 5] {
            let b = g.synapse_by_id(SynapseId(frozen_id)).unwrap();
            let c = cand
                .candidate_graph
                .synapse_by_id(SynapseId(frozen_id))
                .unwrap();
            assert_eq!(b.weight.to_bits(), c.weight.to_bits());
            assert_eq!(b.confidence.to_bits(), c.confidence.to_bits());
            assert_eq!(b.version, c.version);
        }
    }

    #[test]
    fn replay_gate_is_bit_exact_reproducible_and_detects_frozen_mutation() {
        let g = build_routing_plastic_graph(16, 48, 32, 2026).expect("graph");
        let signals: Vec<ProvenanceSignal> = g
            .synapses()
            .iter()
            .filter(|s| s.eligibility == LearningEligibility::VerifiedThreeFactorPlastic)
            .flat_map(|s| {
                [0.8_f32, 0.9, 0.85]
                    .into_iter()
                    .map(move |r| ProvenanceSignal {
                        synapse_id: s.id,
                        reward_signal: r,
                        delta_weight: 0.02,
                        evidence_sha256: Digest256::new([0xAA; 32]),
                    })
            })
            .collect();
        let cfg = ConsolidationConfig::default();

        let c1 = build_consolidation_candidate(&g, &cfg, 3, &signals).expect("c1");
        let c2 = build_consolidation_candidate(&g, &cfg, 3, &signals).expect("c2");
        assert_eq!(
            c1.candidate_graph.compute_canonical_digest(),
            c2.candidate_graph.compute_canonical_digest()
        );
        assert_eq!(
            c1.replay_gate.baseline_score.to_bits(),
            c2.replay_gate.baseline_score.to_bits()
        );
        assert_eq!(
            c1.replay_gate.candidate_score.to_bits(),
            c2.replay_gate.candidate_score.to_bits()
        );
        assert!(c1.replay_gate.structural_invariants_ok);
        assert!(
            c1.replay_gate.regression_delta <= 0.0,
            "positive verified consolidation should not regress: delta={}",
            c1.replay_gate.regression_delta
        );

        // Mutating a Frozen edge in a tampered candidate must fail structural invariants.
        let mut tampered_data = g.to_snapshot_data();
        let frozen_idx = tampered_data
            .synapses
            .iter()
            .position(|s| s.eligibility == LearningEligibility::Frozen)
            .expect("has frozen");
        tampered_data.synapses[frozen_idx].weight += 0.01;
        let tampered = CognitiveGraph::from_snapshot_data(tampered_data).expect("tampered");
        let eval = evaluate_replay_gate_for_graphs(&g, &tampered, &signals);
        assert!(!eval.structural_invariants_ok);
        assert!(!eval.frozen_edges_unchanged);
    }

    #[test]
    fn pruning_zeroes_when_w_min_is_zero_and_clamps_strictly_when_w_min_positive() {
        assert_eq!(compute_prune_floor(0.0, 1.0), 0.0);
        assert_eq!(compute_prune_floor(-0.5, 0.5), 0.0);
        assert_eq!(compute_prune_floor(0.05, 0.95), 0.05);
        assert_eq!(compute_prune_floor(0.10, 0.90), 0.10);

        let nodes = vec![
            NodeSpec {
                id: NodeId(0),
                kind: NodeKind::Perception,
                threshold: 0.2,
                initial_state: vec![0.3; 4],
                label: "n0".into(),
            },
            NodeSpec {
                id: NodeId(1),
                kind: NodeKind::Reasoner,
                threshold: 0.2,
                initial_state: vec![0.2; 4],
                label: "n1".into(),
            },
        ];
        let synapses = vec![
            // w_min == 0.0: must prune to exact 0.0.
            Synapse::new(
                SynapseId(1),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Activation,
                0.03,
                0.0,
                1.0,
                0.4,
                LearningEligibility::VerifiedThreeFactorPlastic,
                1,
            )
            .expect("zero-floor edge"),
            // w_min > 0.0: must clamp strictly to w_min (0.05) and remain valid.
            Synapse::new(
                SynapseId(2),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::LearnedAssociation,
                0.07,
                0.05,
                0.95,
                0.6,
                LearningEligibility::VerifiedThreeFactorPlastic,
                1,
            )
            .expect("positive-floor edge"),
            // Already at positive w_min: idempotent, not re-counted as pruned.
            Synapse::new(
                SynapseId(3),
                NodeId(0),
                NodeId(1),
                GraphDomain::CognitiveGraph,
                SynapseKind::Delegation,
                0.05,
                0.05,
                0.90,
                0.5,
                LearningEligibility::VerifiedThreeFactorPlastic,
                1,
            )
            .expect("already-at-floor edge"),
        ];
        let g = CognitiveGraph::build(1, 4, nodes, synapses).expect("graph");
        let cfg = ConsolidationConfig {
            dry_run: true,
            min_verified_receipts: 0,
            decay_factor: 0.05,
            prune_epsilon: 0.08,
            ..ConsolidationConfig::default()
        };

        let cand1 = build_consolidation_candidate(&g, &cfg, 0, &[]).expect("pass 1");
        assert_eq!(cand1.pruned_edges, 2);
        let e1 = cand1.candidate_graph.synapse_by_id(SynapseId(1)).unwrap();
        let e2 = cand1.candidate_graph.synapse_by_id(SynapseId(2)).unwrap();
        let e3 = cand1.candidate_graph.synapse_by_id(SynapseId(3)).unwrap();
        assert_eq!(e1.weight, 0.0);
        assert_eq!(e2.weight, 0.05);
        assert_eq!(e3.weight, 0.05);
        assert!(e1.weight.is_finite() && e2.weight.is_finite() && e3.weight.is_finite());
        assert!(e1.validate().is_ok() && e2.validate().is_ok() && e3.validate().is_ok());

        // Second pass on already-pruned graph is idempotent (0 newly pruned edges).
        let cand2 =
            build_consolidation_candidate(&cand1.candidate_graph, &cfg, 0, &[]).expect("pass 2");
        assert_eq!(cand2.pruned_edges, 0);
        assert_eq!(
            cand2
                .candidate_graph
                .synapse_by_id(SynapseId(1))
                .unwrap()
                .weight,
            0.0
        );
        assert_eq!(
            cand2
                .candidate_graph
                .synapse_by_id(SynapseId(2))
                .unwrap()
                .weight,
            0.05
        );
    }
}
