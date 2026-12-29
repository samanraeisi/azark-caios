#![forbid(unsafe_code)]

//! Reproducible Phase P4 Falsification Benchmark:
//! P3 Delta-Rule Fast Weights (`H=1, d_h=64`, `16,384 B/session`) vs
//! Experimental P4 2-Layer `TTT-MLP` (`64 -> 32 -> 64`, `16,768 B/session`, pure-Rust CPU).
//!
//! Suites:
//! 1. Suite 1 — Linear Associative Binding & Exact Overwrite (P3 distribution).
//! 2. Suite 2 — Nonlinear Contextual / Compositional XOR Routing (4 contexts x 4 XOR modes).
//!
//! Falsification Go/No-Go rule (`ADOPT_OPT_IN` ONLY if ALL pass):
//! - `nonlinear_gain_pp >= +5.0`
//! - `linear_regression_pp <= 10.0`
//! - `ttt_p50_us < 250.0`
//! - `ttt_session_kib <= 128.0`
//! - `cross_session_bleed == 0.0%`
//!
//! Otherwise: `REJECT_KEEP_P3_FAST_WEIGHTS`.

use std::time::Instant;

use azark_cog_compute::DeterministicRng;
use azark_cog_memory::{FastWeightBank, FastWeightConfig, TttMlpBank, TttMlpConfig};
use azark_cog_types::SessionId;
use serde_json::json;

const DIM: usize = 64;
const TRIALS: usize = 20;
const NUM_KEYS: usize = 16;
const NUM_OVERWRITES: usize = 8;
const XOR_CONTEXTS: usize = 4;
const XOR_EPOCHS: usize = 6;
const LATENCY_WARMUP: usize = 50;
const LATENCY_ITERS: usize = 500;

struct XorCase {
    key: Vec<f32>,
    target: Vec<f32>,
    want_pos: bool,
    v_pos: Vec<f32>,
}

fn cosine_sim(a: &[f32], b: &[f32]) -> f32 {
    let mut num = 0.0_f32;
    let mut na = 0.0_f32;
    let mut nb = 0.0_f32;
    for (&x, &y) in a.iter().zip(b.iter()) {
        num += x * y;
        na += x * x;
        nb += y * y;
    }
    let den = (na * nb).sqrt();
    if den < 1e-12 {
        0.0
    } else {
        num / den
    }
}

fn normalize(vec: &mut [f32]) {
    let norm = vec.iter().map(|v| v * v).sum::<f32>().sqrt();
    if norm > 1e-8 {
        let inv = 1.0 / norm;
        for v in vec.iter_mut() {
            *v *= inv;
        }
    }
}

fn random_unit_vec(rng: &mut DeterministicRng, dim: usize) -> Vec<f32> {
    let mut v: Vec<f32> = (0..dim).map(|_| rng.next_f32_approx_normal()).collect();
    normalize(&mut v);
    v
}

fn argmax_codebook(out: &[f32], codebook: &[Vec<f32>]) -> Option<usize> {
    let mut best_idx: Option<usize> = None;
    let mut best_sim = 0.25_f32;
    for (idx, cand) in codebook.iter().enumerate() {
        let sim = cosine_sim(out, cand);
        if sim > best_sim {
            best_sim = sim;
            best_idx = Some(idx);
        }
    }
    best_idx
}

fn percentile(sorted: &[f64], p: f64) -> f64 {
    if sorted.is_empty() {
        return 0.0;
    }
    let idx = ((sorted.len() - 1) as f64 * p).round() as usize;
    sorted[idx.min(sorted.len() - 1)]
}

fn read_rss_mib() -> f64 {
    #[cfg(target_os = "linux")]
    {
        if let Ok(content) = std::fs::read_to_string("/proc/self/status") {
            for line in content.lines() {
                if line.starts_with("VmRSS:") {
                    let parts: Vec<&str> = line.split_whitespace().collect();
                    if parts.len() >= 2 {
                        if let Ok(kib) = parts[1].parse::<f64>() {
                            return kib / 1024.0;
                        }
                    }
                }
            }
        }
    }
    0.0
}

fn main() {
    let fw_cfg = FastWeightConfig {
        num_heads: 1,
        head_dim: DIM,
        decay_lambda: 0.99,
        learning_rate_beta: 0.95,
        max_sessions: 32,
        layer_norm_eps: 1e-5,
    };
    let ttt_cfg = TttMlpConfig {
        input_dim: DIM,
        hidden_dim: 32,
        output_dim: DIM,
        learning_rate: 0.05,
        weight_decay: 1e-4,
        max_grad_norm: 5.0,
        inner_steps: 2,
        max_sessions: 32,
        init_seed: 0x5454_545F_4D4C_5004,
    };

    // Suite 1: Linear Associative Binding & Exact Overwrite (same distribution as P3)
    let mut s1_fw_correct = 0usize;
    let mut s1_fw_over_correct = 0usize;
    let mut s1_ttt_correct = 0usize;
    let mut s1_ttt_over_correct = 0usize;
    let s1_total = TRIALS * NUM_KEYS;
    let s1_over_total = TRIALS * NUM_OVERWRITES;

    for trial in 0..TRIALS {
        let mut rng = DeterministicRng::new(0x1000_0000 + trial as u64);
        let keys: Vec<Vec<f32>> = (0..NUM_KEYS)
            .map(|_| random_unit_vec(&mut rng, DIM))
            .collect();
        let codebook: Vec<Vec<f32>> = (0..(NUM_KEYS + NUM_OVERWRITES))
            .map(|_| random_unit_vec(&mut rng, DIM))
            .collect();
        let mut expected_idx: Vec<usize> = (0..NUM_KEYS).collect();

        let mut fw_bank = FastWeightBank::new(fw_cfg.clone()).expect("fw bank");
        let mut ttt_bank = TttMlpBank::new(ttt_cfg.clone()).expect("ttt bank");
        let sid = SessionId::new([(trial as u8).wrapping_add(1); 16]);

        for i in 0..NUM_KEYS {
            fw_bank.write(sid, &keys[i], &codebook[i]).expect("fw bind");
            ttt_bank
                .write(sid, &keys[i], &codebook[i])
                .expect("ttt bind");
        }
        for ow in 0..NUM_OVERWRITES {
            let k_idx = ow % NUM_KEYS;
            let new_v_idx = NUM_KEYS + ow;
            expected_idx[k_idx] = new_v_idx;
            fw_bank
                .write(sid, &keys[k_idx], &codebook[new_v_idx])
                .expect("fw overwrite");
            ttt_bank
                .write(sid, &keys[k_idx], &codebook[new_v_idx])
                .expect("ttt overwrite");
        }

        for i in 0..NUM_KEYS {
            let fw_out = fw_bank
                .query(sid, &keys[i])
                .expect("fw q")
                .expect("present");
            let ttt_out = ttt_bank
                .query(sid, &keys[i])
                .expect("ttt q")
                .expect("present");
            if argmax_codebook(&fw_out, &codebook) == Some(expected_idx[i]) {
                s1_fw_correct += 1;
                if i < NUM_OVERWRITES {
                    s1_fw_over_correct += 1;
                }
            }
            if argmax_codebook(&ttt_out, &codebook) == Some(expected_idx[i]) {
                s1_ttt_correct += 1;
                if i < NUM_OVERWRITES {
                    s1_ttt_over_correct += 1;
                }
            }
        }
    }

    let s1_fw_pct = 100.0 * (s1_fw_correct as f64) / (s1_total as f64);
    let s1_ttt_pct = 100.0 * (s1_ttt_correct as f64) / (s1_total as f64);
    let s1_fw_over_pct = 100.0 * (s1_fw_over_correct as f64) / (s1_over_total as f64);
    let s1_ttt_over_pct = 100.0 * (s1_ttt_over_correct as f64) / (s1_over_total as f64);
    let linear_regression_pp = s1_fw_pct - s1_ttt_pct;

    // Suite 2: Nonlinear Contextual XOR Routing (4 orthogonal contexts x 4 sign pairs)
    let mut s2_fw_correct = 0usize;
    let mut s2_ttt_correct = 0usize;
    let xor_signs = [(-1.0_f32, -1.0_f32), (-1.0, 1.0), (1.0, -1.0), (1.0, 1.0)];
    let s2_total = TRIALS * XOR_CONTEXTS * xor_signs.len();

    for trial in 0..TRIALS {
        let mut rng = DeterministicRng::new(0x2000_0000 + trial as u64);
        let mut fw_bank = FastWeightBank::new(fw_cfg.clone()).expect("fw bank");
        let mut ttt_bank = TttMlpBank::new(ttt_cfg.clone()).expect("ttt bank");
        let sid = SessionId::new([(trial as u8).wrapping_add(0x41); 16]);

        let mut cases: Vec<XorCase> = Vec::new();
        for ctx in 0..XOR_CONTEXTS {
            let mut u1 = vec![0.0_f32; DIM];
            let mut u2 = vec![0.0_f32; DIM];
            let base = (ctx * 2) % DIM;
            u1[base] = 1.0;
            u2[(base + 1) % DIM] = 1.0;
            let v_pos = random_unit_vec(&mut rng, DIM);
            for &(b1, b2) in &xor_signs {
                let mut key = vec![0.0_f32; DIM];
                for j in 0..DIM {
                    key[j] = b1 * u1[j] + b2 * u2[j];
                }
                normalize(&mut key);
                let want_pos = b1 * b2 > 0.0;
                let target = if want_pos {
                    v_pos.clone()
                } else {
                    v_pos.iter().map(|&v| -v).collect()
                };
                cases.push(XorCase {
                    key,
                    target,
                    want_pos,
                    v_pos: v_pos.clone(),
                });
            }
        }

        for _epoch in 0..XOR_EPOCHS {
            for case in &cases {
                fw_bank
                    .write(sid, &case.key, &case.target)
                    .expect("fw xor write");
                ttt_bank
                    .write(sid, &case.key, &case.target)
                    .expect("ttt xor write");
            }
        }

        for case in &cases {
            let v_neg: Vec<f32> = case.v_pos.iter().map(|&v| -v).collect();
            let fw_out = fw_bank
                .query(sid, &case.key)
                .expect("fw q")
                .expect("present");
            let ttt_out = ttt_bank
                .query(sid, &case.key)
                .expect("ttt q")
                .expect("present");

            let fw_pos = cosine_sim(&fw_out, &case.v_pos) > cosine_sim(&fw_out, &v_neg);
            let ttt_pos = cosine_sim(&ttt_out, &case.v_pos) > cosine_sim(&ttt_out, &v_neg);
            if fw_pos == case.want_pos {
                s2_fw_correct += 1;
            }
            if ttt_pos == case.want_pos {
                s2_ttt_correct += 1;
            }
        }
    }

    let s2_fw_pct = 100.0 * (s2_fw_correct as f64) / (s2_total as f64);
    let s2_ttt_pct = 100.0 * (s2_ttt_correct as f64) / (s2_total as f64);
    let nonlinear_gain_pp = s2_ttt_pct - s2_fw_pct;

    // Cross-session isolation & post-reset bleed check
    let mut iso_checks = 0usize;
    let mut iso_bleed = 0usize;
    let mut ttt_iso = TttMlpBank::new(ttt_cfg.clone()).expect("ttt iso");
    let mut rng_iso = DeterministicRng::new(0x9999);
    let k_iso = random_unit_vec(&mut rng_iso, DIM);
    let v_iso = random_unit_vec(&mut rng_iso, DIM);
    for i in 0..16usize {
        let sa = SessionId::new([i as u8; 16]);
        let sb = SessionId::new([(i as u8).wrapping_add(128); 16]);
        ttt_iso.write(sa, &k_iso, &v_iso).expect("write A");
        iso_checks += 1;
        if ttt_iso.query(sb, &k_iso).expect("qB").is_some() {
            iso_bleed += 1;
        }
        ttt_iso.reset_session(sa);
        iso_checks += 1;
        if ttt_iso.query(sa, &k_iso).expect("qA post-reset").is_some() {
            iso_bleed += 1;
        }
    }
    let bleed_pct = 100.0 * (iso_bleed as f64) / (iso_checks.max(1) as f64);

    // Latency benchmark (update + query per step)
    let mut rng_lat = DeterministicRng::new(0xABCD);
    let lk = random_unit_vec(&mut rng_lat, DIM);
    let lv = random_unit_vec(&mut rng_lat, DIM);
    let lsid = SessionId::new([0x55; 16]);

    let mut fw_lat_bank = FastWeightBank::new(fw_cfg.clone()).expect("fw lat");
    let mut ttt_lat_bank = TttMlpBank::new(ttt_cfg.clone()).expect("ttt lat");
    let mut fw_out_buf = vec![0.0_f32; DIM];
    let mut ttt_out_buf = vec![0.0_f32; DIM];

    for _ in 0..LATENCY_WARMUP {
        fw_lat_bank.write(lsid, &lk, &lv).expect("fw wu");
        let _ = fw_lat_bank.query_into(lsid, &lk, &mut fw_out_buf);
        ttt_lat_bank.write(lsid, &lk, &lv).expect("ttt wu");
        let _ = ttt_lat_bank.query_into(lsid, &lk, &mut ttt_out_buf);
    }

    let mut fw_samples = Vec::with_capacity(LATENCY_ITERS);
    let mut ttt_samples = Vec::with_capacity(LATENCY_ITERS);
    for _ in 0..LATENCY_ITERS {
        let t0 = Instant::now();
        fw_lat_bank.write(lsid, &lk, &lv).expect("fw w");
        let _ = fw_lat_bank.query_into(lsid, &lk, &mut fw_out_buf);
        fw_samples.push(t0.elapsed().as_secs_f64() * 1_000_000.0);

        let t1 = Instant::now();
        ttt_lat_bank.write(lsid, &lk, &lv).expect("ttt w");
        let _ = ttt_lat_bank.query_into(lsid, &lk, &mut ttt_out_buf);
        ttt_samples.push(t1.elapsed().as_secs_f64() * 1_000_000.0);
    }
    fw_samples.sort_by(|a, b| a.total_cmp(b));
    ttt_samples.sort_by(|a, b| a.total_cmp(b));

    let fw_p50 = percentile(&fw_samples, 0.50);
    let fw_p99 = percentile(&fw_samples, 0.99);
    let ttt_p50 = percentile(&ttt_samples, 0.50);
    let ttt_p99 = percentile(&ttt_samples, 0.99);

    let fw_bytes = fw_cfg.matrix_bytes_per_session();
    let ttt_bytes = ttt_cfg.param_bytes_per_session();
    let ttt_kib = ttt_bytes as f64 / 1024.0;
    let rss_mib = read_rss_mib();

    let gates = json!({
        "nonlinear_gain_ge_5pp": nonlinear_gain_pp >= 5.0,
        "linear_regression_le_10pp": linear_regression_pp <= 10.0,
        "ttt_p50_lt_250us": ttt_p50 < 250.0,
        "session_ram_le_128kib": ttt_kib <= 128.0,
        "zero_cross_session_bleed": iso_bleed == 0,
    });
    let adopt = nonlinear_gain_pp >= 5.0
        && linear_regression_pp <= 10.0
        && ttt_p50 < 250.0
        && ttt_kib <= 128.0
        && iso_bleed == 0;
    let verdict = if adopt {
        "ADOPT_OPT_IN"
    } else {
        "REJECT_KEEP_P3_FAST_WEIGHTS"
    };

    let report = json!({
        "config": {
            "dim": DIM,
            "ttt_hidden_dim": ttt_cfg.hidden_dim,
            "ttt_inner_steps": ttt_cfg.inner_steps,
            "ttt_learning_rate": ttt_cfg.learning_rate,
            "trials": TRIALS,
            "num_keys": NUM_KEYS,
            "num_overwrites": NUM_OVERWRITES,
            "xor_contexts": XOR_CONTEXTS,
            "xor_epochs": XOR_EPOCHS,
        },
        "suite1_linear": {
            "fast_weights_pct": s1_fw_pct,
            "fast_weights_overwrite_pct": s1_fw_over_pct,
            "ttt_mlp_pct": s1_ttt_pct,
            "ttt_mlp_overwrite_pct": s1_ttt_over_pct,
            "linear_regression_pp": linear_regression_pp,
            "correct_fw": s1_fw_correct,
            "correct_ttt": s1_ttt_correct,
            "total": s1_total,
        },
        "suite2_nonlinear_xor": {
            "fast_weights_pct": s2_fw_pct,
            "ttt_mlp_pct": s2_ttt_pct,
            "nonlinear_gain_pp": nonlinear_gain_pp,
            "correct_fw": s2_fw_correct,
            "correct_ttt": s2_ttt_correct,
            "total": s2_total,
        },
        "latency_us": {
            "fast_weights_p50": fw_p50,
            "fast_weights_p99": fw_p99,
            "ttt_mlp_p50": ttt_p50,
            "ttt_mlp_p99": ttt_p99,
        },
        "memory": {
            "fast_weights_session_bytes": fw_bytes,
            "fast_weights_session_kib": fw_bytes as f64 / 1024.0,
            "ttt_mlp_session_bytes": ttt_bytes,
            "ttt_mlp_session_kib": ttt_kib,
            "rss_mib": rss_mib,
            "vram_mib": 0.0,
        },
        "isolation": {
            "checks": iso_checks,
            "bleed_events": iso_bleed,
            "bleed_pct": bleed_pct,
        },
        "gates": gates,
        "verdict": verdict,
    });

    println!("{report}");
}
