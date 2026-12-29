#![forbid(unsafe_code)]

//! Reproducible Phase P2 Falsification Ablation Benchmark:
//! 1. Controlled A/B ablation (Static `lr=0` vs Plastic verified three-factor + Oja
//!    + failure decay + Beta-Bernoulli confidence) starting from identical shuffled
//!      initial weights across 6 recurring debugging/fix routing patterns.
//! 2. Bit-exact rollback verification across 50 committed plastic updates in `redb`.
//! 3. Zero permission-drift fuzz check across 1,000 random verified receipt updates.

use std::sync::Arc;

use azark_cog_compute::DeterministicRng;
use azark_cog_graph::{
    assert_synapse_capability_free, CognitiveGraph, NodeSpec, PlasticityConfig, PlasticityRule,
    SharedGraph,
};
use azark_cog_persistence::{RollbackManager, SnapshotStore};
use azark_cog_runtime::{CognitiveRuntime, RuntimeConfig, WaveInput};
use azark_cog_types::{
    Digest256, GraphDomain, LearningEligibility, NodeId, NodeKind, ResourceBudget, SessionId,
    Synapse, SynapseId, SynapseKind, VerifiedOutcomeReceipt,
};
use serde_json::json;
use tempfile::tempdir;

const NUM_PATTERNS: usize = 6;
const DIM: usize = 64;
const ADAPT_EPISODES: usize = 30;
const EVAL_EPISODES: usize = 60;
const ROLLBACK_UPDATES: usize = 50;
const FUZZ_UPDATES: usize = 1_000;

struct PatternEdges {
    entry_node: NodeId,
    good_entry_syn: SynapseId,
    bad_entry_syn: SynapseId,
    good_del_syn: SynapseId,
    bad_del_syn: SynapseId,
}

fn read_rss_mib() -> f64 {
    #[cfg(target_os = "linux")]
    {
        if let Ok(text) = std::fs::read_to_string("/proc/self/status") {
            for line in text.lines() {
                if let Some(rest) = line.strip_prefix("VmRSS:") {
                    if let Some(kb_str) = rest.split_whitespace().next() {
                        if let Ok(kb) = kb_str.parse::<f64>() {
                            return kb / 1024.0;
                        }
                    }
                }
            }
        }
        0.0
    }
    #[cfg(not(target_os = "linux"))]
    {
        0.0
    }
}

fn build_ablation_graph(
    seed: u64,
) -> Result<(CognitiveGraph, Vec<PatternEdges>), Box<dyn std::error::Error>> {
    let mut rng = DeterministicRng::new(seed);
    let mut nodes = Vec::new();
    let mut synapses = Vec::new();
    let mut patterns = Vec::new();
    let mut next_syn_id = 1u32;

    for p in 0..NUM_PATTERNS {
        let base = (p * 4) as u32;
        let entry_id = NodeId(base);
        let good_id = NodeId(base + 1);
        let bad_id = NodeId(base + 2);
        let ver_id = NodeId(base + 3);

        for (id, kind, tag) in [
            (entry_id, NodeKind::Perception, "entry"),
            (good_id, NodeKind::Reasoner, "good"),
            (bad_id, NodeKind::Reasoner, "bad"),
            (ver_id, NodeKind::Verifier, "ver"),
        ] {
            let state: Vec<f32> = (0..DIM).map(|_| rng.next_f32_signed() * 0.4).collect();
            nodes.push(NodeSpec {
                id,
                kind,
                threshold: 0.15,
                initial_state: state,
                label: format!("p{p}-{tag}"),
            });
        }

        // Start intentionally deceptive/shuffled: 4 of 6 patterns initially favor the wrong path.
        let (w_good_init, w_bad_init) = if p < 4 {
            (
                0.32 + 0.05 * rng.next_f32_unit(),
                0.58 + 0.08 * rng.next_f32_unit(),
            )
        } else {
            (
                0.54 + 0.05 * rng.next_f32_unit(),
                0.46 + 0.05 * rng.next_f32_unit(),
            )
        };

        let good_entry_syn = SynapseId(next_syn_id);
        next_syn_id += 1;
        synapses.push(Synapse::new(
            good_entry_syn,
            entry_id,
            good_id,
            GraphDomain::CognitiveGraph,
            SynapseKind::Activation,
            w_good_init,
            0.05,
            0.95,
            0.5,
            LearningEligibility::VerifiedThreeFactorPlastic,
            1,
        )?);

        let bad_entry_syn = SynapseId(next_syn_id);
        next_syn_id += 1;
        synapses.push(Synapse::new(
            bad_entry_syn,
            entry_id,
            bad_id,
            GraphDomain::CognitiveGraph,
            SynapseKind::LearnedAssociation,
            w_bad_init,
            0.05,
            0.95,
            0.5,
            LearningEligibility::VerifiedThreeFactorPlastic,
            1,
        )?);

        let good_del_syn = SynapseId(next_syn_id);
        next_syn_id += 1;
        synapses.push(Synapse::new(
            good_del_syn,
            good_id,
            ver_id,
            GraphDomain::CognitiveGraph,
            SynapseKind::Delegation,
            0.5,
            0.1,
            0.9,
            0.5,
            LearningEligibility::VerifiedThreeFactorPlastic,
            1,
        )?);

        let bad_del_syn = SynapseId(next_syn_id);
        next_syn_id += 1;
        synapses.push(Synapse::new(
            bad_del_syn,
            bad_id,
            ver_id,
            GraphDomain::CognitiveGraph,
            SynapseKind::Delegation,
            0.5,
            0.1,
            0.9,
            0.5,
            LearningEligibility::VerifiedThreeFactorPlastic,
            1,
        )?);

        // Strictly immutable structural edges (must NEVER change under any receipt).
        for (src, dst, kind, w) in [
            (entry_id, ver_id, SynapseKind::Dependency, 0.70_f32),
            (good_id, ver_id, SynapseKind::DataFlow, 0.65_f32),
            (ver_id, entry_id, SynapseKind::Feedback, 0.40_f32),
        ] {
            let sid = SynapseId(next_syn_id);
            next_syn_id += 1;
            synapses.push(Synapse::new(
                sid,
                src,
                dst,
                GraphDomain::CognitiveGraph,
                kind,
                w,
                0.0,
                1.0,
                1.0,
                LearningEligibility::Frozen,
                1,
            )?);
        }

        patterns.push(PatternEdges {
            entry_node: entry_id,
            good_entry_syn,
            bad_entry_syn,
            good_del_syn,
            bad_del_syn,
        });
    }

    let graph = CognitiveGraph::build(1, DIM, nodes, synapses)?;
    Ok((graph, patterns))
}

struct ArmMetrics {
    post_warmup_correct: usize,
    post_warmup_total: usize,
    accuracy_pct: f64,
    mean_retries: f64,
    mean_weight_margin: f64,
}

fn make_receipt(ep: usize, reward: f32, tag: &str) -> VerifiedOutcomeReceipt {
    let mut hasher = blake3::Hasher::new();
    hasher.update(tag.as_bytes());
    hasher.update(&(ep as u64).to_le_bytes());
    hasher.update(&reward.to_le_bytes());
    let mut digest = *hasher.finalize().as_bytes();
    if digest == [0u8; 32] {
        digest[0] = 1;
    }
    VerifiedOutcomeReceipt {
        receipt_id: format!("rcpt-{tag}-{ep}"),
        session_id: SessionId::new([0x22; 16]),
        trace_id: format!("trace-{tag}-{ep}"),
        reward_signal: reward,
        verifier_id: "deterministic-pytest-verifier".to_string(),
        evidence_sha256: Digest256::new(digest),
        policy_clearance_id: "clr-p2-bench".to_string(),
        verified_at_unix_ms: 1_766_868_000_000 + ep as u64,
    }
}

fn run_ablation_arm(
    initial_graph: CognitiveGraph,
    patterns: &[PatternEdges],
    plasticity: PlasticityConfig,
    tag: &str,
) -> Result<ArmMetrics, Box<dyn std::error::Error>> {
    let shared = SharedGraph::new(initial_graph);
    let budget = ResourceBudget {
        max_wall_time_ms: 500,
        max_wave_steps: 2,
        max_active_nodes: 32,
        max_tokens: 0,
        max_memory_mib: 64,
    };
    let runtime = CognitiveRuntime::new(
        shared.clone(),
        RuntimeConfig {
            thread_pool_size: 4,
            default_budget: budget.clone(),
            plasticity,
            ..RuntimeConfig::default()
        },
    )?;

    let mut post_correct = 0usize;
    let mut total_attempts = 0usize;
    let total_eps = ADAPT_EPISODES + EVAL_EPISODES;

    for ep in 0..total_eps {
        let pat = &patterns[ep % patterns.len()];
        let wave_in = WaveInput {
            session_id: SessionId::new([0x22; 16]),
            trace_id: format!("ep-{tag}-{ep}"),
            entry_node_id: Some(pat.entry_node),
            input_vector: vec![0.4_f32; DIM],
            budget: budget.clone(),
            advisory_priors: Vec::new(),
        };
        let _ = runtime.execute_wave(&wave_in)?;

        // Route selection based on current effective synaptic weight (wait-free read).
        let snap = shared.load();
        let w_good = snap
            .synapse_by_id(pat.good_entry_syn)
            .expect("good edge")
            .weight;
        let w_bad = snap
            .synapse_by_id(pat.bad_entry_syn)
            .expect("bad edge")
            .weight;
        let chose_good = w_good >= w_bad;
        let chosen_targets = if chose_good {
            [pat.good_entry_syn, pat.good_del_syn]
        } else {
            [pat.bad_entry_syn, pat.bad_del_syn]
        };
        drop(snap);

        // External deterministic verifier reward (+1.0 verified pass, -1.0 failed fix).
        // Inject 10% noisy feedback only during adaptation to test robustness.
        let mut reward = if chose_good { 1.0_f32 } else { -1.0_f32 };
        if ep < ADAPT_EPISODES && ep % 10 == 9 {
            reward = -reward;
        }

        if ep >= ADAPT_EPISODES {
            if chose_good {
                post_correct += 1;
                total_attempts += 1;
            } else {
                total_attempts += 2; // Failed route requires retry.
            }
        }

        let receipt = make_receipt(ep, reward, tag);
        let prepared = runtime.prepare_verified_commit(&receipt, Some(&chosen_targets))?;
        runtime.publish_committed_graph(prepared.post_graph);
    }

    let final_snap = shared.load();
    let margin_sum: f64 = patterns
        .iter()
        .map(|pat| {
            let wg = final_snap.synapse_by_id(pat.good_entry_syn).unwrap().weight as f64;
            let wb = final_snap.synapse_by_id(pat.bad_entry_syn).unwrap().weight as f64;
            wg - wb
        })
        .sum();

    Ok(ArmMetrics {
        post_warmup_correct: post_correct,
        post_warmup_total: EVAL_EPISODES,
        accuracy_pct: (post_correct as f64 / EVAL_EPISODES as f64) * 100.0,
        mean_retries: total_attempts as f64 / EVAL_EPISODES as f64,
        mean_weight_margin: margin_sum / patterns.len() as f64,
    })
}

fn verify_bit_exact_rollback(
    initial_graph: CognitiveGraph,
    patterns: &[PatternEdges],
) -> Result<(bool, String, String, String), Box<dyn std::error::Error>> {
    let dir = tempdir()?;
    let db_path = dir.path().join("p2_rollback.redb");
    let store = Arc::new(SnapshotStore::open(&db_path)?);
    let rollback = RollbackManager::new(Arc::clone(&store));

    let v1_canonical = initial_graph.compute_canonical_digest();
    let shared = SharedGraph::new(initial_graph);
    let budget = ResourceBudget {
        max_wall_time_ms: 500,
        max_wave_steps: 2,
        max_active_nodes: 32,
        max_tokens: 0,
        max_memory_mib: 64,
    };
    let runtime = CognitiveRuntime::new(
        shared.clone(),
        RuntimeConfig {
            thread_pool_size: 4,
            default_budget: budget.clone(),
            plasticity: PlasticityConfig::default(),
            ..RuntimeConfig::default()
        },
    )?;

    let probe_wave = WaveInput {
        session_id: SessionId::new([0x77; 16]),
        trace_id: "rollback-probe".to_string(),
        entry_node_id: Some(patterns[0].entry_node),
        input_vector: vec![0.3_f32; DIM],
        budget,
        advisory_priors: Vec::new(),
    };
    let v1_wave_digest = runtime.execute_wave(&probe_wave)?.state_digest_hex;
    // Reset traces to match clean v1 state before committing updates.
    runtime.reset_traces();

    for ep in 0..ROLLBACK_UPDATES {
        let _ = runtime.execute_wave(&probe_wave)?;
        let pat = &patterns[ep % patterns.len()];
        let receipt = make_receipt(ep, if ep % 3 == 0 { -0.8 } else { 0.9 }, "rb");
        let prepared = runtime
            .prepare_verified_commit(&receipt, Some(&[pat.good_entry_syn, pat.bad_entry_syn]))?;
        store.commit_plastic_transition(
            &prepared.pre_graph,
            &prepared.post_graph,
            &receipt,
            &prepared.applied_updates,
            "p2 rollback test",
        )?;
        runtime.publish_committed_graph(prepared.post_graph);
    }

    let post_canonical = shared.load().compute_canonical_digest();
    rollback.rollback_to_version(1, &shared, "verify bit-exact v1")?;
    runtime.restore_traces_from_graph();

    let restored_canonical = shared.load().compute_canonical_digest();
    let restored_wave_digest = runtime.execute_wave(&probe_wave)?.state_digest_hex;

    let ok = post_canonical != v1_canonical
        && restored_canonical == v1_canonical
        && restored_wave_digest == v1_wave_digest;

    Ok((
        ok,
        v1_canonical.to_hex(),
        restored_canonical.to_hex(),
        post_canonical.to_hex(),
    ))
}

fn verify_zero_permission_drift_fuzz(
    initial_graph: CognitiveGraph,
    patterns: &[PatternEdges],
) -> Result<(usize, usize), Box<dyn std::error::Error>> {
    let immutable_baseline: Vec<(SynapseId, f32, f32, u64)> = initial_graph
        .synapses()
        .iter()
        .filter(|s| PlasticityRule::for_synapse(s.kind, s.eligibility) == PlasticityRule::Immutable)
        .map(|s| (s.id, s.weight, s.confidence, s.version))
        .collect();

    let plastic_ids: Vec<SynapseId> = initial_graph
        .synapses()
        .iter()
        .filter(|s| PlasticityRule::for_synapse(s.kind, s.eligibility) != PlasticityRule::Immutable)
        .map(|s| s.id)
        .collect();

    let shared = SharedGraph::new(initial_graph);
    let budget = ResourceBudget {
        max_wall_time_ms: 500,
        max_wave_steps: 1,
        max_active_nodes: 32,
        max_tokens: 0,
        max_memory_mib: 64,
    };
    let runtime = CognitiveRuntime::new(
        shared.clone(),
        RuntimeConfig {
            thread_pool_size: 4,
            default_budget: budget.clone(),
            plasticity: PlasticityConfig::default(),
            ..RuntimeConfig::default()
        },
    )?;

    let mut rng = DeterministicRng::new(0xF022_2026);
    let mut violations = 0usize;

    for i in 0..FUZZ_UPDATES {
        let pat = &patterns[(rng.next_u64() as usize) % patterns.len()];
        let _ = runtime.execute_wave(&WaveInput {
            session_id: SessionId::new([0x99; 16]),
            trace_id: format!("fuzz-{i}"),
            entry_node_id: Some(pat.entry_node),
            input_vector: vec![rng.next_f32_signed() * 0.5; DIM],
            budget: budget.clone(),
            advisory_priors: Vec::new(),
        })?;

        let reward = rng.next_f32_signed();
        let target = plastic_ids[(rng.next_u64() as usize) % plastic_ids.len()];
        let receipt = make_receipt(i, reward, "fuzz");
        let prepared = runtime.prepare_verified_commit(&receipt, Some(&[target]))?;
        runtime.publish_committed_graph(prepared.post_graph);

        if i % 100 == 99 || i == FUZZ_UPDATES - 1 {
            let snap = shared.load();
            for syn in snap.synapses() {
                if assert_synapse_capability_free(syn).is_err() {
                    violations += 1;
                }
                if !syn.weight.is_finite()
                    || syn.weight < syn.w_min
                    || syn.weight > syn.w_max
                    || !syn.confidence.is_finite()
                    || !(0.0..=1.0).contains(&syn.confidence)
                {
                    violations += 1;
                }
            }
            for &(id, w, c, v) in &immutable_baseline {
                let s = snap.synapse_by_id(id).expect("immutable edge exists");
                if s.weight != w || s.confidence != c || s.version != v {
                    violations += 1;
                }
            }
        }
    }

    Ok((FUZZ_UPDATES, violations))
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let (base_graph, patterns) = build_ablation_graph(2026)?;

    let static_metrics = run_ablation_arm(
        base_graph.clone(),
        &patterns,
        PlasticityConfig::static_frozen(),
        "static",
    )?;
    let plastic_metrics = run_ablation_arm(
        base_graph.clone(),
        &patterns,
        PlasticityConfig {
            learning_rate: 0.25,
            oja_decay: 0.01,
            failure_decay: 0.12,
            trace_gamma: 0.85,
            alpha_0: 1.0,
            beta_0: 1.0,
            min_trace_magnitude: 1e-5,
        },
        "plastic",
    )?;

    let (bit_exact_rollback, v1_digest, restored_digest, post_digest) =
        verify_bit_exact_rollback(base_graph.clone(), &patterns)?;
    let (fuzz_updates, fuzz_violations) = verify_zero_permission_drift_fuzz(base_graph, &patterns)?;

    let accuracy_gain_pct = plastic_metrics.accuracy_pct - static_metrics.accuracy_pct;
    let rss_mib = read_rss_mib();

    let gates = json!({
        "path_accuracy_gain_ge_10pct": accuracy_gain_pct >= 10.0,
        "zero_permission_drift": fuzz_violations == 0,
        "bit_exact_rollback": bit_exact_rollback,
        "rust_rss_under_40mib": rss_mib < 40.0,
    });
    let all_passed = (accuracy_gain_pct >= 10.0)
        && (fuzz_violations == 0)
        && bit_exact_rollback
        && (rss_mib < 40.0);

    let report = json!({
        "patterns": NUM_PATTERNS,
        "dim": DIM,
        "adaptation_episodes": ADAPT_EPISODES,
        "eval_episodes": EVAL_EPISODES,
        "static": {
            "post_warmup_correct": static_metrics.post_warmup_correct,
            "post_warmup_total": static_metrics.post_warmup_total,
            "accuracy_pct": static_metrics.accuracy_pct,
            "mean_retries": static_metrics.mean_retries,
            "mean_weight_margin": static_metrics.mean_weight_margin,
        },
        "plastic": {
            "post_warmup_correct": plastic_metrics.post_warmup_correct,
            "post_warmup_total": plastic_metrics.post_warmup_total,
            "accuracy_pct": plastic_metrics.accuracy_pct,
            "mean_retries": plastic_metrics.mean_retries,
            "mean_weight_margin": plastic_metrics.mean_weight_margin,
        },
        "accuracy_gain_pct": accuracy_gain_pct,
        "rollback": {
            "updates_before_rollback": ROLLBACK_UPDATES,
            "bit_exact": bit_exact_rollback,
            "v1_digest": v1_digest,
            "post_updates_digest": post_digest,
            "restored_digest": restored_digest,
        },
        "fuzz": {
            "receipt_updates": fuzz_updates,
            "invariant_violations": fuzz_violations,
        },
        "rss_mib": rss_mib,
        "vram_mib": 0.0,
        "gates": gates,
        "all_gates_passed": all_passed,
    });

    println!("{report}");
    if !all_passed {
        std::process::exit(1);
    }
    Ok(())
}
