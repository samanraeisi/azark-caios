#![forbid(unsafe_code)]

//! Verified three-factor plasticity engine for Phase P2.
//!
//! Safety invariants:
//! - `Dependency`, `DataFlow`, and `Feedback` synapses and `Frozen` edges are
//!   strictly immutable.
//! - Persistent weight commits require a validated `VerifiedOutcomeReceipt`
//!   (non-empty `verifier_id`, `policy_clearance_id`, `receipt_id`, `trace_id`,
//!   finite `reward_signal` in `[-1.0, 1.0]`, and non-zero `evidence_sha256`).
//! - All updates clamp strictly to `[w_min, w_max]` and confidence to `[0.0, 1.0]`.
//! - Zero permission/ACL/credential/tool fields exist on `Synapse`.

use azark_cog_types::{
    Digest256, LearningEligibility, LearningUpdate, Synapse, SynapseId, SynapseKind,
    VerifiedOutcomeReceipt,
};
use serde::{Deserialize, Serialize};

use crate::{CognitiveGraph, GraphError};

/// Rule governing whether and how a synapse updates during verified plasticity commits.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PlasticityRule {
    /// Non-plastic structural/verification edge (never modified).
    Immutable,
    /// Three-factor eligibility-trace update with Oja subtractive bound.
    ThreeFactorOja,
    /// Bounded Oja normalization plus explicit failure decay on negative reward.
    BoundedOjaFailureDecay,
    /// Statistical Beta-Bernoulli Bayesian confidence update (never raw gradient drift).
    BetaBernoulliConfidence,
}

impl PlasticityRule {
    /// Maps a synapse's kind and eligibility policy to its compile-time plasticity rule.
    pub const fn for_synapse(kind: SynapseKind, eligibility: LearningEligibility) -> Self {
        if !kind.is_plastic() || matches!(eligibility, LearningEligibility::Frozen) {
            return Self::Immutable;
        }
        match kind {
            SynapseKind::Activation => Self::ThreeFactorOja,
            SynapseKind::LearnedAssociation | SynapseKind::MemoryAssociation => {
                Self::BoundedOjaFailureDecay
            }
            SynapseKind::Delegation => Self::BetaBernoulliConfidence,
            SynapseKind::Dependency | SynapseKind::DataFlow | SynapseKind::Feedback => {
                Self::Immutable
            }
        }
    }
}

/// Hyperparameters for deterministic verified three-factor plasticity.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PlasticityConfig {
    /// Learning rate `lr` (`0.0` produces a frozen static ablation baseline).
    pub learning_rate: f32,
    /// Oja subtractive bounding decay factor.
    pub oja_decay: f32,
    /// Additional multiplicative decay applied when `reward_signal < 0.0`.
    pub failure_decay: f32,
    /// Eligibility trace retention factor `gamma` in `[0.0, 1.0)`.
    pub trace_gamma: f32,
    /// Beta prior pseudo-successes `alpha_0 > 0` for `Delegation` synapses.
    pub alpha_0: f32,
    /// Beta prior pseudo-failures `beta_0 > 0` for `Delegation` synapses.
    pub beta_0: f32,
    /// Minimum `|z_e|` required before a trace-eligible synapse receives an update.
    pub min_trace_magnitude: f32,
}

impl Default for PlasticityConfig {
    fn default() -> Self {
        Self {
            learning_rate: 0.15,
            oja_decay: 0.01,
            failure_decay: 0.08,
            trace_gamma: 0.85,
            alpha_0: 1.0,
            beta_0: 1.0,
            min_trace_magnitude: 1e-5,
        }
    }
}

impl PlasticityConfig {
    pub fn static_frozen() -> Self {
        Self {
            learning_rate: 0.0,
            oja_decay: 0.0,
            failure_decay: 0.0,
            ..Self::default()
        }
    }

    pub fn validate(&self) -> Result<(), GraphError> {
        if !self.learning_rate.is_finite() || self.learning_rate < 0.0 {
            return Err(GraphError::InvalidPlasticityConfig(
                "learning_rate must be finite and >= 0.0",
            ));
        }
        if !self.oja_decay.is_finite() || self.oja_decay < 0.0 {
            return Err(GraphError::InvalidPlasticityConfig(
                "oja_decay must be finite and >= 0.0",
            ));
        }
        if !self.failure_decay.is_finite() || self.failure_decay < 0.0 {
            return Err(GraphError::InvalidPlasticityConfig(
                "failure_decay must be finite and >= 0.0",
            ));
        }
        if !self.trace_gamma.is_finite() || !(0.0..1.0).contains(&self.trace_gamma) {
            return Err(GraphError::InvalidPlasticityConfig(
                "trace_gamma must be finite and in [0.0, 1.0)",
            ));
        }
        if !self.alpha_0.is_finite() || self.alpha_0 <= 0.0 {
            return Err(GraphError::InvalidPlasticityConfig(
                "alpha_0 must be finite and > 0.0",
            ));
        }
        if !self.beta_0.is_finite() || self.beta_0 <= 0.0 {
            return Err(GraphError::InvalidPlasticityConfig(
                "beta_0 must be finite and > 0.0",
            ));
        }
        if !self.min_trace_magnitude.is_finite() || self.min_trace_magnitude < 0.0 {
            return Err(GraphError::InvalidPlasticityConfig(
                "min_trace_magnitude must be finite and >= 0.0",
            ));
        }
        Ok(())
    }
}

/// Bounded nonnegative firing feature `phi(a)` used in eligibility trace updates.
#[inline]
pub fn activation_phi(raw_score: f32) -> f32 {
    if !raw_score.is_finite() {
        return 0.0;
    }
    raw_score.clamp(0.0, 1.0)
}

/// Validates a `VerifiedOutcomeReceipt` fail-closed before any persistent commit.
pub fn validate_receipt_for_commit(receipt: &VerifiedOutcomeReceipt) -> Result<(), GraphError> {
    receipt.validate()?;
    if receipt.evidence_sha256.as_bytes() == &[0u8; 32] {
        return Err(GraphError::ZeroEvidenceDigest);
    }
    Ok(())
}

/// Updates an eligibility trace vector in-place using SoA graph adjacency:
/// `z_e^(t) = gamma * z_e^(t-1) + phi(a_u^(t-1)) * phi(a_v^(t))`.
pub fn accumulate_eligibility_traces(
    graph: &CognitiveGraph,
    gamma: f32,
    prev_activations: &[f32],
    curr_activations: &[f32],
    traces: &mut [f32],
    activation_hits: Option<&mut [u64]>,
) -> Result<(), GraphError> {
    let n = graph.num_nodes();
    if prev_activations.len() != n || curr_activations.len() != n {
        return Err(GraphError::ArrayLengthMismatch("activation vectors"));
    }
    if traces.len() != graph.num_synapses() {
        return Err(GraphError::ArrayLengthMismatch("eligibility traces"));
    }
    let mut hits_opt = activation_hits;
    if let Some(ref hits) = hits_opt {
        if hits.len() != graph.num_synapses() {
            return Err(GraphError::ArrayLengthMismatch("activation_hits"));
        }
    }

    let safe_gamma = gamma.clamp(0.0, 0.9999);
    for (edge_idx, syn) in graph.synapses().iter().enumerate() {
        let rule = PlasticityRule::for_synapse(syn.kind, syn.eligibility);
        if rule == PlasticityRule::Immutable {
            traces[edge_idx] = 0.0;
            continue;
        }
        let (Some(src_idx), Some(dst_idx)) =
            (graph.node_index(syn.source), graph.node_index(syn.target))
        else {
            continue;
        };
        let delta =
            activation_phi(prev_activations[src_idx]) * activation_phi(curr_activations[dst_idx]);
        let updated = (safe_gamma * traces[edge_idx] + delta).clamp(-10.0, 10.0);
        traces[edge_idx] = if updated.is_finite() { updated } else { 0.0 };
        if delta > 1e-6 {
            if let Some(ref mut hits) = hits_opt {
                hits[edge_idx] = hits[edge_idx].saturating_add(1);
            }
        }
    }
    Ok(())
}

/// Result produced by `SynapseEngine::commit_verified_outcome`.
#[derive(Debug, Clone)]
pub struct PlasticityCommitOutput {
    pub next_graph: CognitiveGraph,
    pub applied_updates: Vec<LearningUpdate>,
    pub new_provenance_head: Digest256,
    pub new_state_digest: Digest256,
}

/// Deterministic verified three-factor plasticity engine.
#[derive(Debug, Clone)]
pub struct SynapseEngine {
    config: PlasticityConfig,
}

impl SynapseEngine {
    pub fn new(config: PlasticityConfig) -> Result<Self, GraphError> {
        config.validate()?;
        Ok(Self { config })
    }

    pub fn config(&self) -> &PlasticityConfig {
        &self.config
    }

    /// Applies verified plasticity updates to eligible synapses and returns a new
    /// immutable `CognitiveGraph` snapshot ready for atomic `redb` commit + `arc-swap`.
    ///
    /// If `target_synapse_ids` is `Some`, every explicitly targeted ID must exist
    /// and be plastic (non-plastic/frozen edges fail closed with an error).
    pub fn commit_verified_outcome(
        &self,
        graph: &CognitiveGraph,
        receipt: &VerifiedOutcomeReceipt,
        active_traces: &[f32],
        curr_activations: &[f32],
        target_synapse_ids: Option<&[SynapseId]>,
    ) -> Result<PlasticityCommitOutput, GraphError> {
        validate_receipt_for_commit(receipt)?;
        if active_traces.len() != graph.num_synapses() {
            return Err(GraphError::ArrayLengthMismatch("active_traces"));
        }
        if curr_activations.len() != graph.num_nodes() {
            return Err(GraphError::ArrayLengthMismatch("curr_activations"));
        }

        // Resolve target edge indices fail-closed.
        let candidate_indices: Vec<usize> = match target_synapse_ids {
            Some(ids) => {
                let mut indices = Vec::with_capacity(ids.len());
                for &id in ids {
                    let idx = graph
                        .synapse_index(id)
                        .ok_or(GraphError::UnknownSynapseId(id))?;
                    let syn = &graph.synapses()[idx];
                    if PlasticityRule::for_synapse(syn.kind, syn.eligibility)
                        == PlasticityRule::Immutable
                    {
                        return Err(GraphError::NonPlasticSynapseImmutable(id));
                    }
                    indices.push(idx);
                }
                indices.sort_unstable();
                indices.dedup();
                indices
            }
            None => (0..graph.num_synapses()).collect(),
        };

        let mut data = graph.to_snapshot_data();
        let next_graph_version = data.version.saturating_add(1);
        data.version = next_graph_version;
        data.syn_eligibility_traces = active_traces.to_vec();
        data.last_node_activations = curr_activations.to_vec();

        let reward = receipt.reward_signal;
        let lr = self.config.learning_rate;
        let oja_decay = self.config.oja_decay;
        let fail_decay = self.config.failure_decay;
        let min_trace = self.config.min_trace_magnitude;

        let mut applied_updates = Vec::new();
        let mut chain_hasher = blake3::Hasher::new();
        chain_hasher.update(graph.provenance_chain_head().as_bytes());
        chain_hasher.update(receipt.evidence_sha256.as_bytes());
        chain_hasher.update(&next_graph_version.to_le_bytes());

        for edge_idx in candidate_indices {
            let syn = &mut data.synapses[edge_idx];
            let rule = PlasticityRule::for_synapse(syn.kind, syn.eligibility);
            if rule == PlasticityRule::Immutable {
                continue;
            }
            let z_e = active_traces[edge_idx];
            if !z_e.is_finite() || z_e.abs() < min_trace {
                continue;
            }

            let dst_idx = graph
                .node_index(syn.target)
                .ok_or(GraphError::UnknownNodeId(syn.target))?;
            let a_v = activation_phi(curr_activations[dst_idx]);
            let old_weight = syn.weight;
            let old_conf = syn.confidence;

            // Update outcome counters deterministically.
            if reward > 0.0 {
                data.syn_success_counts[edge_idx] =
                    data.syn_success_counts[edge_idx].saturating_add(1);
            } else if reward < 0.0 {
                data.syn_failure_counts[edge_idx] =
                    data.syn_failure_counts[edge_idx].saturating_add(1);
            }
            data.syn_activation_counts[edge_idx] =
                data.syn_activation_counts[edge_idx].saturating_add(1);

            let (new_weight, new_conf) = match rule {
                PlasticityRule::Immutable => unreachable!(),
                PlasticityRule::ThreeFactorOja => {
                    let delta = lr * reward * z_e - oja_decay * (a_v * a_v) * old_weight;
                    let w = (old_weight + delta).clamp(syn.w_min, syn.w_max);
                    let conf_delta = lr * 0.25 * reward * z_e.abs().min(1.0);
                    let c = (old_conf + conf_delta).clamp(0.0, 1.0);
                    (w, c)
                }
                PlasticityRule::BoundedOjaFailureDecay => {
                    let fail_term = if reward < 0.0 {
                        fail_decay * (-reward) * old_weight
                    } else {
                        0.0
                    };
                    let delta =
                        lr * reward * z_e - oja_decay * (a_v * a_v) * old_weight - fail_term;
                    let w = (old_weight + delta).clamp(syn.w_min, syn.w_max);
                    let conf_delta = lr * 0.30 * reward * z_e.abs().min(1.0);
                    let c = (old_conf + conf_delta).clamp(0.0, 1.0);
                    (w, c)
                }
                PlasticityRule::BetaBernoulliConfidence => {
                    let s = data.syn_success_counts[edge_idx] as f32;
                    let f = data.syn_failure_counts[edge_idx] as f32;
                    let c = ((self.config.alpha_0 + s)
                        / (self.config.alpha_0 + self.config.beta_0 + s + f))
                        .clamp(0.0, 1.0);
                    let w = if lr == 0.0 {
                        old_weight
                    } else {
                        (syn.w_min + c * (syn.w_max - syn.w_min)).clamp(syn.w_min, syn.w_max)
                    };
                    (w, c)
                }
            };

            let actual_delta = new_weight - old_weight;
            let next_syn_version = syn.version.saturating_add(1);
            let prov_digest = hash_synapse_provenance(
                &data.syn_provenance_hashes[edge_idx],
                &receipt.evidence_sha256,
                syn.id,
                actual_delta,
                new_weight,
                new_conf,
                next_syn_version,
            );

            syn.weight = new_weight;
            syn.confidence = new_conf;
            syn.version = next_syn_version;
            data.syn_provenance_hashes[edge_idx] = prov_digest;

            chain_hasher.update(prov_digest.as_bytes());
            applied_updates.push(LearningUpdate {
                update_id: format!("upd-v{next_graph_version}-e{}", syn.id.0),
                synapse_id: syn.id,
                delta_weight: actual_delta,
                new_weight,
                new_confidence: new_conf,
                receipt_evidence_sha256: receipt.evidence_sha256,
                provenance_sha256: prov_digest,
                version: next_syn_version,
            });
        }

        // Decay eligibility trace cleanly after commit to prevent double-crediting.
        for z in &mut data.syn_eligibility_traces {
            *z *= 0.25;
        }

        chain_hasher.update(&(applied_updates.len() as u32).to_le_bytes());
        let new_provenance_head = Digest256::new(*chain_hasher.finalize().as_bytes());
        data.provenance_chain_head = new_provenance_head;

        let next_graph = CognitiveGraph::from_snapshot_data(data)?;
        let new_state_digest = next_graph.compute_canonical_digest();

        Ok(PlasticityCommitOutput {
            next_graph,
            applied_updates,
            new_provenance_head,
            new_state_digest,
        })
    }
}

fn hash_synapse_provenance(
    prior: &Digest256,
    evidence: &Digest256,
    synapse_id: SynapseId,
    delta_weight: f32,
    new_weight: f32,
    new_confidence: f32,
    new_version: u64,
) -> Digest256 {
    let mut h = blake3::Hasher::new();
    h.update(prior.as_bytes());
    h.update(evidence.as_bytes());
    h.update(&synapse_id.0.to_le_bytes());
    h.update(&delta_weight.to_le_bytes());
    h.update(&new_weight.to_le_bytes());
    h.update(&new_confidence.to_le_bytes());
    h.update(&new_version.to_le_bytes());
    Digest256::new(*h.finalize().as_bytes())
}

/// Helper verifying a `Synapse` carries zero forbidden permission/ACL/credential/tool keys.
pub fn assert_synapse_capability_free(syn: &Synapse) -> Result<(), GraphError> {
    let value = serde_json::to_value(syn)
        .map_err(|_| GraphError::InvalidPlasticityConfig("synapse serialization failed"))?;
    let Some(obj) = value.as_object() else {
        return Err(GraphError::InvalidPlasticityConfig(
            "synapse JSON must be an object",
        ));
    };
    const FORBIDDEN: [&str; 10] = [
        "perm", "acl", "cred", "secret", "token", "password", "auth", "tool", "scope", "role",
    ];
    for key in obj.keys() {
        let lower = key.to_ascii_lowercase();
        for frag in FORBIDDEN {
            if lower.contains(frag) {
                return Err(GraphError::InvalidPlasticityConfig(
                    "forbidden capability field detected on Synapse",
                ));
            }
        }
    }
    Ok(())
}
