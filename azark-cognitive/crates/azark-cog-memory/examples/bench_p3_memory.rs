#![forbid(unsafe_code)]

//! Reproducible Phase P3 Falsification Benchmark:
//! Multi-head Delta-Rule Fast Weights (`H=4, d_h=64`, exact 64 KiB/session) vs
//! conventional Sliding-Window / Ring-Buffer working memory.
//!
//! Measures:
//! 1. Associative variable binding & exact overwrite recall accuracy.
//! 2. Cross-session isolation and post-reset bleed (`0.0%` target).
//! 3. Update+query step latency P50/P99 in `--release` (`P50 < 20 us/step` target).
//! 4. Exact fast-weight state footprint per session (`<= 64 KiB`, `0.0 MiB` VRAM).

use std::collections::VecDeque;
use std::time::Instant;

use azark_cog_compute::DeterministicRng;
use azark_cog_memory::{FastWeightBank, FastWeightConfig};
use azark_cog_types::SessionId;
use serde_json::json;

const TRIALS: usize = 20;
const NUM_KEYS: usize = 16;
const NUM_OVERWRITES: usize = 8;
const RING_CAPACITY: usize = 8;
const LATENCY_WARMUP: usize = 100;
const LATENCY_ITERS: usize = 1_000;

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

fn normalize_per_head(vec: &mut [f32], num_heads: usize, head_dim: usize) {
    for h in 0..num_heads {
        let slice = &mut vec[h * head_dim..(h + 1) * head_dim];
        let norm = slice.iter().map(|v| v * v).sum::<f32>().sqrt();
        if norm > 1e-8 {
            let inv = 1.0 / norm;
            for v in slice {
                *v *= inv;
            }
        }
    }
}

fn random_unit_head_vec(rng: &mut DeterministicRng, num_heads: usize, head_dim: usize) -> Vec<f32> {
    let mut v: Vec<f32> = (0..num_heads * head_dim)
        .map(|_| rng.next_f32_approx_normal())
        .collect();
    normalize_per_head(&mut v, num_heads, head_dim);
    v
}

/// Conventional FIFO sliding-window / ring-buffer working memory baseline (no keyed overwrite).
struct RingBufferMemory {
    capacity: usize,
    entries: VecDeque<(Vec<f32>, Vec<f32>)>,
}

impl RingBufferMemory {
    fn new(capacity: usize) -> Self {
        Self {
            capacity,
            entries: VecDeque::with_capacity(capacity),
        }
    }

    fn write(&mut self, key: Vec<f32>, value: Vec<f32>) {
        if self.entries.len() >= self.capacity {
            self.entries.pop_front();
        }
        self.entries.push_back((key, value));
    }

    fn query(&self, query: &[f32]) -> Vec<f32> {
        let mut best_sim = f32::NEG_INFINITY;
        let mut best_val: Option<&[f32]> = None;
        // FIFO naive similarity lookup returns the FIRST matching entry above threshold
        // (simulating stale ring-buffer context collisions without Delta-Rule overwrite).
        for (k, v) in &self.entries {
            let sim = cosine_sim(query, k);
            if sim > best_sim + 1e-5 {
                best_sim = sim;
                best_val = Some(v.as_slice());
            }
        }
        match best_val {
            Some(v) if best_sim > 0.5 => v.to_vec(),
            _ => vec![0.0_f32; query.len()],
        }
    }
}

fn argmax_codebook(query_out: &[f32], codebook: &[Vec<f32>]) -> Option<usize> {
    let mut best_idx: Option<usize> = None;
    let mut best_sim = 0.25_f32;
    for (idx, cand) in codebook.iter().enumerate() {
        let sim = cosine_sim(query_out, cand);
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
    let idx = ((sorted.len() as f64 - 1.0) * p).round() as usize;
    sorted[idx.min(sorted.len() - 1)]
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

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let cfg = FastWeightConfig {
        num_heads: 4,
        head_dim: 64,
        decay_lambda: 1.0,
        learning_rate_beta: 1.0,
        max_sessions: 16,
        layer_norm_eps: 1e-5,
    };
    let dim = cfg.model_dim();
    let session_bytes = cfg.matrix_bytes_per_session();

    // 1. Associative Variable Binding & Exact Overwrite Benchmark
    let mut rng = DeterministicRng::new(2026_0301);
    let mut fw_correct = 0usize;
    let mut fw_overwrite_correct = 0usize;
    let mut rb_correct = 0usize;
    let mut rb_overwrite_correct = 0usize;
    let total_queries = TRIALS * NUM_KEYS;
    let total_overwrites = TRIALS * NUM_OVERWRITES;

    for t in 0..TRIALS {
        let keys: Vec<Vec<f32>> = (0..NUM_KEYS)
            .map(|_| random_unit_head_vec(&mut rng, cfg.num_heads, cfg.head_dim))
            .collect();
        let orig_vals: Vec<Vec<f32>> = (0..NUM_KEYS)
            .map(|_| random_unit_head_vec(&mut rng, cfg.num_heads, cfg.head_dim))
            .collect();
        let new_vals: Vec<Vec<f32>> = (0..NUM_OVERWRITES)
            .map(|_| random_unit_head_vec(&mut rng, cfg.num_heads, cfg.head_dim))
            .collect();

        let mut codebook = Vec::with_capacity(NUM_KEYS + NUM_OVERWRITES);
        codebook.extend(orig_vals.iter().cloned());
        codebook.extend(new_vals.iter().cloned());

        let mut bank = FastWeightBank::new(cfg.clone())?;
        let mut ring = RingBufferMemory::new(RING_CAPACITY);
        let sid = SessionId::new([t as u8; 16]);

        for i in 0..NUM_KEYS {
            bank.write(sid, &keys[i], &orig_vals[i])?;
            ring.write(keys[i].clone(), orig_vals[i].clone());
        }
        // Overwrite the first NUM_OVERWRITES keys with brand-new values.
        for i in 0..NUM_OVERWRITES {
            bank.write(sid, &keys[i], &new_vals[i])?;
            ring.write(keys[i].clone(), new_vals[i].clone());
        }

        let mut out = vec![0.0_f32; dim];
        for (i, key) in keys.iter().enumerate().take(NUM_KEYS) {
            let expected_idx = if i < NUM_OVERWRITES { NUM_KEYS + i } else { i };
            bank.query_into(sid, key, &mut out)?;
            if argmax_codebook(&out, &codebook) == Some(expected_idx) {
                fw_correct += 1;
                if i < NUM_OVERWRITES {
                    fw_overwrite_correct += 1;
                }
            }
            let rb_out = ring.query(key);
            if argmax_codebook(&rb_out, &codebook) == Some(expected_idx) {
                rb_correct += 1;
                if i < NUM_OVERWRITES {
                    rb_overwrite_correct += 1;
                }
            }
        }
    }

    let fw_acc_pct = (fw_correct as f64 / total_queries as f64) * 100.0;
    let rb_acc_pct = (rb_correct as f64 / total_queries as f64) * 100.0;
    let fw_ow_pct = (fw_overwrite_correct as f64 / total_overwrites as f64) * 100.0;
    let rb_ow_pct = (rb_overwrite_correct as f64 / total_overwrites as f64) * 100.0;
    let recall_gain_pct = fw_acc_pct - rb_acc_pct;

    // 2. Cross-Session Isolation & Post-Reset Bleed Check
    let mut iso_bank = FastWeightBank::new(cfg.clone())?;
    let s_a = SessionId::new([0xA1; 16]);
    let s_b = SessionId::new([0xB2; 16]);
    let mut iso_bleed_events = 0usize;
    let mut iso_checks = 0usize;

    for i in 0..8 {
        let k = random_unit_head_vec(&mut rng, cfg.num_heads, cfg.head_dim);
        let v_a = random_unit_head_vec(&mut rng, cfg.num_heads, cfg.head_dim);
        let v_b = random_unit_head_vec(&mut rng, cfg.num_heads, cfg.head_dim);
        iso_bank.write(s_a, &k, &v_a)?;
        iso_bank.write(s_b, &k, &v_b)?;
        let r_a = iso_bank.query(s_a, &k)?.expect("session A exists");
        let r_b = iso_bank.query(s_b, &k)?.expect("session B exists");
        iso_checks += 2;
        if cosine_sim(&r_a, &v_b) > cosine_sim(&r_a, &v_a) {
            iso_bleed_events += 1;
        }
        if cosine_sim(&r_b, &v_a) > cosine_sim(&r_b, &v_b) {
            iso_bleed_events += 1;
        }
        if i == 3 {
            assert!(iso_bank.reset_session(s_a));
            iso_checks += 1;
            if iso_bank.query(s_a, &k)?.is_some() {
                iso_bleed_events += 1;
            }
        }
    }
    let bleed_pct = (iso_bleed_events as f64 / iso_checks.max(1) as f64) * 100.0;

    // 3. Step Latency (Update + Query) Benchmark in --release
    let mut lat_bank = FastWeightBank::new(cfg)?;
    let lat_sid = SessionId::new([0xFE; 16]);
    let lat_k = random_unit_head_vec(&mut rng, 4, 64);
    let lat_v = random_unit_head_vec(&mut rng, 4, 64);
    let mut lat_out = vec![0.0_f32; dim];

    for _ in 0..LATENCY_WARMUP {
        lat_bank.write(lat_sid, &lat_k, &lat_v)?;
        lat_bank.query_into(lat_sid, &lat_k, &mut lat_out)?;
    }

    let mut latencies_us = Vec::with_capacity(LATENCY_ITERS);
    for _ in 0..LATENCY_ITERS {
        let t0 = Instant::now();
        lat_bank.write(lat_sid, &lat_k, &lat_v)?;
        lat_bank.query_into(lat_sid, &lat_k, &mut lat_out)?;
        latencies_us.push(t0.elapsed().as_secs_f64() * 1_000_000.0);
    }
    latencies_us.sort_by(|a, b| a.total_cmp(b));
    let p50_us = percentile(&latencies_us, 0.50);
    let p99_us = percentile(&latencies_us, 0.99);
    let mean_us = latencies_us.iter().sum::<f64>() / latencies_us.len() as f64;
    let rss_mib = read_rss_mib();

    let gates = json!({
        "recall_overwrite_gain_ge_15pct": recall_gain_pct >= 15.0,
        "zero_cross_session_bleed": bleed_pct == 0.0,
        "step_latency_under_20us": p50_us < 20.0,
        "session_ram_le_64kb": session_bytes <= 65_536,
    });
    let all_passed = (recall_gain_pct >= 15.0)
        && (bleed_pct == 0.0)
        && (p50_us < 20.0)
        && (session_bytes <= 65_536);

    let report = json!({
        "config": {
            "num_heads": 4,
            "head_dim": 64,
            "model_dim": dim,
            "trials": TRIALS,
            "num_keys": NUM_KEYS,
            "num_overwrites": NUM_OVERWRITES,
            "ring_capacity": RING_CAPACITY,
        },
        "fast_weights": {
            "overall_recall_pct": fw_acc_pct,
            "overwrite_recall_pct": fw_ow_pct,
            "correct": fw_correct,
            "total": total_queries,
        },
        "ring_buffer": {
            "overall_recall_pct": rb_acc_pct,
            "overwrite_recall_pct": rb_ow_pct,
            "correct": rb_correct,
            "total": total_queries,
        },
        "recall_overwrite_gain_pct": recall_gain_pct,
        "isolation": {
            "checks": iso_checks,
            "bleed_events": iso_bleed_events,
            "bleed_pct": bleed_pct,
        },
        "latency": {
            "iterations": LATENCY_ITERS,
            "p50_us": p50_us,
            "p99_us": p99_us,
            "mean_us": mean_us,
        },
        "memory": {
            "session_bytes": session_bytes,
            "session_kib": session_bytes as f64 / 1024.0,
            "rss_mib": rss_mib,
            "vram_mib": 0.0,
        },
        "gates": gates,
        "all_gates_passed": all_passed,
    });

    println!("{report}");
    if !all_passed {
        std::process::exit(1);
    }
    Ok(())
}
