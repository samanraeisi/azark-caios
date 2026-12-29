#![forbid(unsafe_code)]

//! Pure zero-I/O contract types for the AZARK CAIOS cognitive network.
//!
//! Enforces compile-time three-graph domain separation, plasticity invariants,
//! bounded numeric signals, read-only memory priors, and capability-free
//! synaptic edges (no permissions, ACLs, credentials, or tool bindings).

use serde::{Deserialize, Deserializer, Serialize, Serializer};
use thiserror::Error;

/// Validation error returned when a cognitive contract invariant is violated.
#[derive(Debug, Error, Clone, PartialEq)]
pub enum ContractError {
    #[error("invalid digest hex length: expected 64 hex chars, got {0}")]
    InvalidDigestLength(usize),
    #[error("invalid hex character in digest: {0}")]
    InvalidDigestHex(char),
    #[error("synapse weight bounds invalid: w_min={w_min}, w_max={w_max}")]
    InvalidWeightBounds { w_min: f32, w_max: f32 },
    #[error("synapse weight {weight} out of bounds [{w_min}, {w_max}]")]
    WeightOutOfRange { weight: f32, w_min: f32, w_max: f32 },
    #[error("confidence {0} must be finite and within [0.0, 1.0]")]
    ConfidenceOutOfRange(f32),
    #[error("reward_signal {0} must be finite and within [-1.0, 1.0]")]
    RewardOutOfRange(f32),
    #[error("synapse kind {kind:?} is non-plastic and must use LearningEligibility::Frozen")]
    NonPlasticSynapseEligibility { kind: SynapseKind },
    #[error("non-monotonic learning update version: current={current}, proposed={proposed}")]
    NonMonotonicVersion { current: u64, proposed: u64 },
    #[error("memory prior must be explicitly marked read_only_advisory=true")]
    MutableMemoryPriorForbidden,
    #[error("memory prior must reference a read-only external graph domain, got {0:?}")]
    InvalidMemoryPriorDomain(GraphDomain),
    #[error("memory prior score {0} must be finite and within [0.0, 1.0]")]
    PriorScoreOutOfRange(f32),
    #[error("required string field '{0}' must not be empty")]
    EmptyField(&'static str),
    #[error("consolidation score {0} must be finite")]
    InvalidConsolidationScore(f32),
    #[error("invalid consolidation version transition: before={before}, after={after}")]
    InvalidConsolidationVersion { before: u64, after: u64 },
}

/// Strongly typed cognitive node identifier.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct NodeId(pub u32);

/// Strongly typed synaptic edge identifier.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct SynapseId(pub u32);

/// Strongly typed 128-bit execution session identifier.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct SessionId(pub [u8; 16]);

impl SessionId {
    pub const fn new(bytes: [u8; 16]) -> Self {
        Self(bytes)
    }

    pub const fn as_bytes(&self) -> &[u8; 16] {
        &self.0
    }

    pub fn to_hex(&self) -> String {
        encode_hex(&self.0)
    }
}

impl Serialize for SessionId {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.to_hex())
    }
}

impl<'de> Deserialize<'de> for SessionId {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let s = String::deserialize(deserializer)?;
        let bytes = decode_hex_fixed::<16>(&s).map_err(serde::de::Error::custom)?;
        Ok(Self(bytes))
    }
}

/// Strongly typed compiled cluster identifier.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct ClusterId(pub String);

impl ClusterId {
    pub fn new(value: impl Into<String>) -> Result<Self, ContractError> {
        let s = value.into();
        if s.trim().is_empty() {
            return Err(ContractError::EmptyField("cluster_id"));
        }
        Ok(Self(s))
    }

    pub fn as_str(&self) -> &str {
        &self.0
    }
}

/// Fixed 32-byte SHA-256 / BLAKE3 digest serialized as lowercase 64-char hex.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Digest256(pub [u8; 32]);

impl Digest256 {
    pub const fn new(bytes: [u8; 32]) -> Self {
        Self(bytes)
    }

    pub const fn as_bytes(&self) -> &[u8; 32] {
        &self.0
    }

    pub fn to_hex(&self) -> String {
        encode_hex(&self.0)
    }

    pub fn from_hex(s: &str) -> Result<Self, ContractError> {
        Ok(Self(decode_hex_fixed::<32>(s)?))
    }
}

impl Serialize for Digest256 {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.to_hex())
    }
}

impl<'de> Deserialize<'de> for Digest256 {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let s = String::deserialize(deserializer)?;
        Self::from_hex(&s).map_err(serde::de::Error::custom)
    }
}

fn encode_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

fn decode_hex_fixed<const N: usize>(s: &str) -> Result<[u8; N], ContractError> {
    if s.len() != N * 2 {
        return Err(ContractError::InvalidDigestLength(s.len()));
    }
    let mut out = [0u8; N];
    let mut chars = s.chars();
    for slot in &mut out {
        let hi = chars
            .next()
            .ok_or(ContractError::InvalidDigestLength(s.len()))?;
        let lo = chars
            .next()
            .ok_or(ContractError::InvalidDigestLength(s.len()))?;
        let hi_val = hi.to_digit(16).ok_or(ContractError::InvalidDigestHex(hi))?;
        let lo_val = lo.to_digit(16).ok_or(ContractError::InvalidDigestHex(lo))?;
        *slot = ((hi_val << 4) | lo_val) as u8;
    }
    Ok(out)
}

/// Compile-time three-graph isolation domain.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GraphDomain {
    KnowledgeGraphRef,
    CognitiveGraph,
    WorkflowGraphRef,
}

impl GraphDomain {
    /// Returns true if this domain is a read-only external graph reference.
    pub const fn is_read_only_ref(&self) -> bool {
        matches!(self, Self::KnowledgeGraphRef | Self::WorkflowGraphRef)
    }
}

/// Twelve functional categories for cognitive graph nodes.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum NodeKind {
    Perception,
    Classifier,
    Planner,
    Reasoner,
    MemoryReader,
    MemoryAdvisor,
    Retriever,
    Verifier,
    Critic,
    Synthesizer,
    Router,
    Coordinator,
}

/// Plasticity eligibility policy for a node or synapse.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LearningEligibility {
    Frozen,
    SessionWorkingMemoryOnly,
    VerifiedThreeFactorPlastic,
}

/// Directed edge semantics in the cognitive graph.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SynapseKind {
    Dependency,
    DataFlow,
    Activation,
    LearnedAssociation,
    MemoryAssociation,
    Delegation,
    Feedback,
}

impl SynapseKind {
    /// Returns whether edges of this kind are allowed to undergo plasticity updates.
    ///
    /// Structural control/verification edges (`Dependency`, `DataFlow`, `Feedback`)
    /// are strictly non-plastic.
    pub const fn is_plastic(&self) -> bool {
        matches!(
            self,
            Self::Activation
                | Self::LearnedAssociation
                | Self::MemoryAssociation
                | Self::Delegation
        )
    }
}

/// Capability-free directed edge connecting two cognitive nodes.
///
/// By invariant, `Synapse` carries NO permission, ACL, credential, or tool fields.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Synapse {
    pub id: SynapseId,
    pub source: NodeId,
    pub target: NodeId,
    pub domain: GraphDomain,
    pub kind: SynapseKind,
    pub weight: f32,
    pub w_min: f32,
    pub w_max: f32,
    pub confidence: f32,
    pub eligibility: LearningEligibility,
    pub version: u64,
}

impl Synapse {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        id: SynapseId,
        source: NodeId,
        target: NodeId,
        domain: GraphDomain,
        kind: SynapseKind,
        weight: f32,
        w_min: f32,
        w_max: f32,
        confidence: f32,
        eligibility: LearningEligibility,
        version: u64,
    ) -> Result<Self, ContractError> {
        let synapse = Self {
            id,
            source,
            target,
            domain,
            kind,
            weight,
            w_min,
            w_max,
            confidence,
            eligibility,
            version,
        };
        synapse.validate()?;
        Ok(synapse)
    }

    pub fn validate(&self) -> Result<(), ContractError> {
        if !self.w_min.is_finite() || !self.w_max.is_finite() || self.w_min > self.w_max {
            return Err(ContractError::InvalidWeightBounds {
                w_min: self.w_min,
                w_max: self.w_max,
            });
        }
        if !self.weight.is_finite() || self.weight < self.w_min || self.weight > self.w_max {
            return Err(ContractError::WeightOutOfRange {
                weight: self.weight,
                w_min: self.w_min,
                w_max: self.w_max,
            });
        }
        if !self.confidence.is_finite() || !(0.0..=1.0).contains(&self.confidence) {
            return Err(ContractError::ConfidenceOutOfRange(self.confidence));
        }
        if !self.kind.is_plastic() && self.eligibility != LearningEligibility::Frozen {
            return Err(ContractError::NonPlasticSynapseEligibility { kind: self.kind });
        }
        Ok(())
    }

    /// Applies a weight delta while enforcing bounds `[w_min, w_max]` and plasticity rules.
    pub fn apply_clamped_delta(&mut self, delta: f32) -> Result<f32, ContractError> {
        if !self.kind.is_plastic() || self.eligibility == LearningEligibility::Frozen {
            return Err(ContractError::NonPlasticSynapseEligibility { kind: self.kind });
        }
        if !delta.is_finite() {
            return Err(ContractError::WeightOutOfRange {
                weight: delta,
                w_min: self.w_min,
                w_max: self.w_max,
            });
        }
        let updated = (self.weight + delta).clamp(self.w_min, self.w_max);
        self.weight = updated;
        self.version = self.version.saturating_add(1);
        Ok(updated)
    }
}

/// Deterministic compute and memory budget attached to a wave or compiled agent.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ResourceBudget {
    pub max_wall_time_ms: u64,
    pub max_wave_steps: u32,
    pub max_active_nodes: u32,
    pub max_tokens: u64,
    pub max_memory_mib: u32,
}

/// Cryptographically referenced outcome receipt required for verified three-factor updates.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct VerifiedOutcomeReceipt {
    pub receipt_id: String,
    pub session_id: SessionId,
    pub trace_id: String,
    pub reward_signal: f32,
    pub verifier_id: String,
    pub evidence_sha256: Digest256,
    pub policy_clearance_id: String,
    pub verified_at_unix_ms: u64,
}

impl VerifiedOutcomeReceipt {
    pub fn validate(&self) -> Result<(), ContractError> {
        if self.receipt_id.trim().is_empty() {
            return Err(ContractError::EmptyField("receipt_id"));
        }
        if self.trace_id.trim().is_empty() {
            return Err(ContractError::EmptyField("trace_id"));
        }
        if self.verifier_id.trim().is_empty() {
            return Err(ContractError::EmptyField("verifier_id"));
        }
        if self.policy_clearance_id.trim().is_empty() {
            return Err(ContractError::EmptyField("policy_clearance_id"));
        }
        if !self.reward_signal.is_finite() || !(-1.0..=1.0).contains(&self.reward_signal) {
            return Err(ContractError::RewardOutOfRange(self.reward_signal));
        }
        Ok(())
    }
}

/// Provenance-bearing, versioned synaptic learning update record.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LearningUpdate {
    pub update_id: String,
    pub synapse_id: SynapseId,
    pub delta_weight: f32,
    pub new_weight: f32,
    pub new_confidence: f32,
    pub receipt_evidence_sha256: Digest256,
    pub provenance_sha256: Digest256,
    pub version: u64,
}

impl LearningUpdate {
    pub fn validate_against(&self, synapse: &Synapse) -> Result<(), ContractError> {
        if self.update_id.trim().is_empty() {
            return Err(ContractError::EmptyField("update_id"));
        }
        if !synapse.kind.is_plastic() || synapse.eligibility == LearningEligibility::Frozen {
            return Err(ContractError::NonPlasticSynapseEligibility { kind: synapse.kind });
        }
        if self.version <= synapse.version {
            return Err(ContractError::NonMonotonicVersion {
                current: synapse.version,
                proposed: self.version,
            });
        }
        if !self.new_weight.is_finite()
            || self.new_weight < synapse.w_min
            || self.new_weight > synapse.w_max
        {
            return Err(ContractError::WeightOutOfRange {
                weight: self.new_weight,
                w_min: synapse.w_min,
                w_max: synapse.w_max,
            });
        }
        if !self.new_confidence.is_finite() || !(0.0..=1.0).contains(&self.new_confidence) {
            return Err(ContractError::ConfidenceOutOfRange(self.new_confidence));
        }
        Ok(())
    }
}

/// Explicitly read-only advisory prior retrieved from an external graph reference.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MemoryPrior {
    pub prior_id: String,
    pub domain: GraphDomain,
    pub target_node: NodeId,
    pub score: f32,
    pub source_digest: Digest256,
    pub summary: String,
    pub read_only_advisory: bool,
}

impl MemoryPrior {
    pub fn new(
        prior_id: impl Into<String>,
        domain: GraphDomain,
        target_node: NodeId,
        score: f32,
        source_digest: Digest256,
        summary: impl Into<String>,
    ) -> Result<Self, ContractError> {
        let prior = Self {
            prior_id: prior_id.into(),
            domain,
            target_node,
            score,
            source_digest,
            summary: summary.into(),
            read_only_advisory: true,
        };
        prior.validate()?;
        Ok(prior)
    }

    pub fn validate(&self) -> Result<(), ContractError> {
        if self.prior_id.trim().is_empty() {
            return Err(ContractError::EmptyField("prior_id"));
        }
        if !self.read_only_advisory {
            return Err(ContractError::MutableMemoryPriorForbidden);
        }
        if !self.domain.is_read_only_ref() {
            return Err(ContractError::InvalidMemoryPriorDomain(self.domain));
        }
        if !self.score.is_finite() || !(0.0..=1.0).contains(&self.score) {
            return Err(ContractError::PriorScoreOutOfRange(self.score));
        }
        Ok(())
    }
}

/// Compiled agent promotion manifest (unsigned by default until FounderGate signs it).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AgentBuildManifest {
    pub schema_version: String,
    pub agent_id: String,
    pub source_cluster_id: ClusterId,
    pub role: String,
    pub domain: GraphDomain,
    pub capabilities: Vec<String>,
    pub input_schema_uri: String,
    pub output_schema_uri: String,
    pub runtime_adapter: String,
    pub memory_scope: String,
    pub approved_tools: Vec<String>,
    pub permission_scope: Vec<String>,
    pub resource_budget: ResourceBudget,
    pub evaluation_report_sha256: Digest256,
    pub provenance_hashes: Vec<Digest256>,
    pub version: u64,
    pub rollback_ref: String,
    #[serde(default)]
    pub founder_signature: Option<String>,
}

impl AgentBuildManifest {
    /// Returns true only when a non-empty FounderGate signature is attached.
    pub fn is_signed(&self) -> bool {
        self.founder_signature
            .as_deref()
            .is_some_and(|sig| !sig.trim().is_empty())
    }
}

/// Gate outcome status for offline homeostatic consolidation and `ReplayGate`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ConsolidationStatus {
    SkippedInsufficientData,
    DryRunPass,
    DryRunReject,
    DeniedFailClosed,
    Applied,
    RolledBack,
}

impl ConsolidationStatus {
    pub const fn as_str(&self) -> &'static str {
        match self {
            Self::SkippedInsufficientData => "SKIPPED_INSUFFICIENT_DATA",
            Self::DryRunPass => "DRY_RUN_PASS",
            Self::DryRunReject => "DRY_RUN_REJECT",
            Self::DeniedFailClosed => "DENIED_FAIL_CLOSED",
            Self::Applied => "APPLIED",
            Self::RolledBack => "ROLLED_BACK",
        }
    }
}

/// Capability-free provenance receipt recorded when consolidation promotes a new graph version.
///
/// Contains NO permission, ACL, credential, or tool fields.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ConsolidationReceipt {
    pub receipt_id: String,
    pub version_before: u64,
    pub version_after: u64,
    pub policy_clearance_id: String,
    pub reason: String,
    pub status: ConsolidationStatus,
    pub receipts_analyzed: u32,
    pub pruned_edges: u32,
    pub stabilized_edges: u32,
    pub baseline_score: f32,
    pub candidate_score: f32,
    pub regression_delta: f32,
    pub structural_invariants_ok: bool,
    pub rollback_verified: bool,
    pub pre_state_digest: Digest256,
    pub post_state_digest: Digest256,
    pub provenance_chain_head: Digest256,
    pub consolidated_at_unix_ms: u64,
}

impl ConsolidationReceipt {
    pub fn validate(&self) -> Result<(), ContractError> {
        if self.receipt_id.trim().is_empty() {
            return Err(ContractError::EmptyField("receipt_id"));
        }
        if self.status == ConsolidationStatus::Applied {
            if self.policy_clearance_id.trim().is_empty() {
                return Err(ContractError::EmptyField("policy_clearance_id"));
            }
            if self.version_after <= self.version_before {
                return Err(ContractError::InvalidConsolidationVersion {
                    before: self.version_before,
                    after: self.version_after,
                });
            }
        }
        for s in [
            self.baseline_score,
            self.candidate_score,
            self.regression_delta,
        ] {
            if !s.is_finite() {
                return Err(ContractError::InvalidConsolidationScore(s));
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_digest(byte: u8) -> Digest256 {
        Digest256::new([byte; 32])
    }

    fn sample_synapse(kind: SynapseKind, eligibility: LearningEligibility) -> Synapse {
        Synapse::new(
            SynapseId(7),
            NodeId(1),
            NodeId(2),
            GraphDomain::CognitiveGraph,
            kind,
            0.5,
            0.0,
            1.0,
            0.85,
            eligibility,
            1,
        )
        .expect("valid sample synapse")
    }

    #[test]
    fn non_plastic_synapse_kinds_enforce_frozen_eligibility() {
        for kind in [
            SynapseKind::Dependency,
            SynapseKind::DataFlow,
            SynapseKind::Feedback,
        ] {
            assert!(!kind.is_plastic(), "{kind:?} must be non-plastic");
            let frozen = sample_synapse(kind, LearningEligibility::Frozen);
            assert!(frozen.validate().is_ok());

            for bad_elig in [
                LearningEligibility::SessionWorkingMemoryOnly,
                LearningEligibility::VerifiedThreeFactorPlastic,
            ] {
                let err = Synapse::new(
                    SynapseId(1),
                    NodeId(1),
                    NodeId(2),
                    GraphDomain::CognitiveGraph,
                    kind,
                    0.5,
                    0.0,
                    1.0,
                    0.5,
                    bad_elig,
                    0,
                )
                .expect_err("non-plastic synapse must reject plastic eligibility");
                assert_eq!(err, ContractError::NonPlasticSynapseEligibility { kind });
            }
        }

        for kind in [
            SynapseKind::Activation,
            SynapseKind::LearnedAssociation,
            SynapseKind::MemoryAssociation,
            SynapseKind::Delegation,
        ] {
            assert!(kind.is_plastic(), "{kind:?} must be plastic");
        }
    }

    #[test]
    fn synapse_rejects_out_of_range_weights_and_confidence() {
        let bad_bounds = Synapse::new(
            SynapseId(2),
            NodeId(1),
            NodeId(2),
            GraphDomain::CognitiveGraph,
            SynapseKind::Activation,
            0.0,
            1.0,
            0.0,
            0.5,
            LearningEligibility::VerifiedThreeFactorPlastic,
            0,
        );
        assert!(matches!(
            bad_bounds,
            Err(ContractError::InvalidWeightBounds { .. })
        ));

        for weight in [-0.01_f32, 1.01, f32::NAN, f32::INFINITY] {
            let err = Synapse::new(
                SynapseId(3),
                NodeId(1),
                NodeId(2),
                GraphDomain::CognitiveGraph,
                SynapseKind::Activation,
                weight,
                0.0,
                1.0,
                0.5,
                LearningEligibility::VerifiedThreeFactorPlastic,
                0,
            );
            assert!(matches!(err, Err(ContractError::WeightOutOfRange { .. })));
        }

        for conf in [-0.1_f32, 1.1, f32::NAN, f32::NEG_INFINITY] {
            let err = Synapse::new(
                SynapseId(4),
                NodeId(1),
                NodeId(2),
                GraphDomain::CognitiveGraph,
                SynapseKind::Activation,
                0.5,
                0.0,
                1.0,
                conf,
                LearningEligibility::VerifiedThreeFactorPlastic,
                0,
            );
            assert!(matches!(err, Err(ContractError::ConfidenceOutOfRange(_))));
        }
    }

    #[test]
    fn synapse_clamped_delta_and_monotonic_learning_update() {
        let mut syn = sample_synapse(
            SynapseKind::LearnedAssociation,
            LearningEligibility::VerifiedThreeFactorPlastic,
        );
        let clamped = syn.apply_clamped_delta(5.0).expect("clamp upper bound");
        assert_eq!(clamped, 1.0);
        assert_eq!(syn.version, 2);

        let update_ok = LearningUpdate {
            update_id: "upd-1".into(),
            synapse_id: syn.id,
            delta_weight: -0.2,
            new_weight: 0.8,
            new_confidence: 0.9,
            receipt_evidence_sha256: sample_digest(0xaa),
            provenance_sha256: sample_digest(0xbb),
            version: 3,
        };
        assert!(update_ok.validate_against(&syn).is_ok());

        let update_stale = LearningUpdate {
            version: 2,
            ..update_ok.clone()
        };
        assert!(matches!(
            update_stale.validate_against(&syn),
            Err(ContractError::NonMonotonicVersion {
                current: 2,
                proposed: 2
            })
        ));
    }

    #[test]
    fn synapse_json_contains_no_permission_credential_acl_or_tool_keys() {
        let syn = sample_synapse(
            SynapseKind::MemoryAssociation,
            LearningEligibility::SessionWorkingMemoryOnly,
        );
        let value = serde_json::to_value(&syn).expect("serialize synapse");
        let obj = value
            .as_object()
            .expect("synapse must serialize as JSON object");
        let forbidden_fragments = [
            "perm", "acl", "cred", "secret", "token", "password", "auth", "tool", "scope", "role",
        ];
        for key in obj.keys() {
            let lower = key.to_ascii_lowercase();
            for fragment in forbidden_fragments {
                assert!(
                    !lower.contains(fragment),
                    "forbidden capability/security key '{key}' found on Synapse JSON"
                );
            }
        }
    }

    #[test]
    fn outcome_receipt_rejects_out_of_range_rewards() {
        let valid = VerifiedOutcomeReceipt {
            receipt_id: "rcpt-1".into(),
            session_id: SessionId::new([0x11; 16]),
            trace_id: "trace-123".into(),
            reward_signal: 1.0,
            verifier_id: "deterministic-pytest".into(),
            evidence_sha256: sample_digest(0xcc),
            policy_clearance_id: "clr-1".into(),
            verified_at_unix_ms: 1_766_868_000_000,
        };
        assert!(valid.validate().is_ok());

        for bad_reward in [-1.01_f32, 1.01, f32::NAN, f32::INFINITY] {
            let invalid = VerifiedOutcomeReceipt {
                reward_signal: bad_reward,
                ..valid.clone()
            };
            assert!(matches!(
                invalid.validate(),
                Err(ContractError::RewardOutOfRange(_))
            ));
        }
    }

    #[test]
    fn memory_prior_is_strictly_read_only_and_external_ref() {
        let prior = MemoryPrior::new(
            "prior-1",
            GraphDomain::KnowledgeGraphRef,
            NodeId(4),
            0.72,
            sample_digest(0xde),
            "advisory reference",
        )
        .expect("valid memory prior");
        assert!(prior.read_only_advisory);

        let mut mutable = prior.clone();
        mutable.read_only_advisory = false;
        assert_eq!(
            mutable.validate(),
            Err(ContractError::MutableMemoryPriorForbidden)
        );

        let mut bad_domain = prior;
        bad_domain.domain = GraphDomain::CognitiveGraph;
        assert_eq!(
            bad_domain.validate(),
            Err(ContractError::InvalidMemoryPriorDomain(
                GraphDomain::CognitiveGraph
            ))
        );
    }

    #[test]
    fn json_round_trip_and_manifest_unsigned_by_default() {
        let manifest = AgentBuildManifest {
            schema_version: "1.0.0".into(),
            agent_id: "azark-planner-v1".into(),
            source_cluster_id: ClusterId::new("cluster-alpha").expect("valid cluster id"),
            role: "planner".into(),
            domain: GraphDomain::CognitiveGraph,
            capabilities: vec!["plan".into(), "verify".into()],
            input_schema_uri: "azark://schemas/plan-in/v1".into(),
            output_schema_uri: "azark://schemas/plan-out/v1".into(),
            runtime_adapter: "rust-cognitive-v1".into(),
            memory_scope: "session_ro".into(),
            approved_tools: vec!["workspace_read".into()],
            permission_scope: vec!["read:workspace".into()],
            resource_budget: ResourceBudget {
                max_wall_time_ms: 5_000,
                max_wave_steps: 12,
                max_active_nodes: 32,
                max_tokens: 4_096,
                max_memory_mib: 256,
            },
            evaluation_report_sha256: sample_digest(0x01),
            provenance_hashes: vec![sample_digest(0x02), sample_digest(0x03)],
            version: 1,
            rollback_ref: "snapshot-0".into(),
            founder_signature: None,
        };
        assert!(!manifest.is_signed());
        let json = serde_json::to_string(&manifest).expect("serialize manifest");
        let decoded: AgentBuildManifest =
            serde_json::from_str(&json).expect("deserialize manifest");
        assert_eq!(decoded, manifest);
        assert!(!decoded.is_signed());

        let node_kinds = [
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
        assert_eq!(node_kinds.len(), 12);
        let kinds_json = serde_json::to_string(&node_kinds).expect("serialize node kinds");
        let kinds_back: Vec<NodeKind> =
            serde_json::from_str(&kinds_json).expect("deserialize node kinds");
        assert_eq!(kinds_back.as_slice(), node_kinds.as_slice());

        let receipt = VerifiedOutcomeReceipt {
            receipt_id: "rcpt-rt".into(),
            session_id: SessionId::new([0x42; 16]),
            trace_id: "trace-rt".into(),
            reward_signal: -0.25,
            verifier_id: "verifier-1".into(),
            evidence_sha256: sample_digest(0x99),
            policy_clearance_id: "clearance-7".into(),
            verified_at_unix_ms: 1_766_868_123_456,
        };
        let receipt_json = serde_json::to_string(&receipt).expect("serialize receipt");
        let receipt_back: VerifiedOutcomeReceipt =
            serde_json::from_str(&receipt_json).expect("deserialize receipt");
        assert_eq!(receipt_back, receipt);
    }

    #[test]
    fn consolidation_receipt_is_capability_free_and_validates() {
        let receipt = ConsolidationReceipt {
            receipt_id: "cons-v5-123".into(),
            version_before: 4,
            version_after: 5,
            policy_clearance_id: "clr-p5".into(),
            reason: "nightly-consolidation".into(),
            status: ConsolidationStatus::Applied,
            receipts_analyzed: 3,
            pruned_edges: 2,
            stabilized_edges: 8,
            baseline_score: 0.62,
            candidate_score: 0.66,
            regression_delta: -0.04,
            structural_invariants_ok: true,
            rollback_verified: false,
            pre_state_digest: sample_digest(0x11),
            post_state_digest: sample_digest(0x22),
            provenance_chain_head: sample_digest(0x33),
            consolidated_at_unix_ms: 1_766_868_500_000,
        };
        assert!(receipt.validate().is_ok());
        assert_eq!(receipt.status.as_str(), "APPLIED");

        let value = serde_json::to_value(&receipt).expect("serialize receipt");
        let obj = value.as_object().expect("json object");
        let forbidden = [
            "perm", "acl", "cred", "secret", "token", "password", "auth", "tool", "scope", "role",
        ];
        for key in obj.keys() {
            let lower = key.to_ascii_lowercase();
            for frag in forbidden {
                assert!(
                    !lower.contains(frag),
                    "forbidden key '{key}' in ConsolidationReceipt JSON"
                );
            }
        }

        let no_clearance = ConsolidationReceipt {
            policy_clearance_id: String::new(),
            ..receipt.clone()
        };
        assert_eq!(
            no_clearance.validate(),
            Err(ContractError::EmptyField("policy_clearance_id"))
        );

        let bad_ver = ConsolidationReceipt {
            version_after: 4,
            ..receipt
        };
        assert_eq!(
            bad_ver.validate(),
            Err(ContractError::InvalidConsolidationVersion {
                before: 4,
                after: 4
            })
        );
    }
}
