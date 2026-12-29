#![forbid(unsafe_code)]

//! Reproducible Phase P1 wave latency, RSS, and deterministic replay benchmark.
//!
//! Outputs a single JSON object to stdout for consumption by
//! `scripts/bench_p1_rust_vs_python_graph.py`.

use std::time::Instant;

use azark_cog_graph::{build_synthetic_graph, SharedGraph};
use azark_cog_runtime::{CognitiveRuntime, RuntimeConfig, WaveInput};
use azark_cog_types::{NodeId, ResourceBudget, SessionId};
use serde_json::json;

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

fn percentile(sorted: &[f64], p: f64) -> f64 {
    if sorted.is_empty() {
        return 0.0;
    }
    let idx = ((sorted.len() as f64 - 1.0) * p).round() as usize;
    sorted[idx.min(sorted.len() - 1)]
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut nodes: usize = 256;
    let mut synapses: usize = 1024;
    let mut dim: usize = 256;
    let mut seed: u64 = 42;
    let mut threads: usize = 4;
    let mut steps: u32 = 1;
    let mut warmup: usize = 25;
    let mut iterations: usize = 500;

    let mut args = std::env::args().skip(1);
    while let Some(flag) = args.next() {
        let val = args
            .next()
            .ok_or_else(|| format!("missing value for {flag}"))?;
        match flag.as_str() {
            "--nodes" => nodes = val.parse()?,
            "--synapses" => synapses = val.parse()?,
            "--dim" => dim = val.parse()?,
            "--seed" => seed = val.parse()?,
            "--threads" => threads = val.parse()?,
            "--steps" => steps = val.parse()?,
            "--warmup" => warmup = val.parse()?,
            "--iterations" => iterations = val.parse()?,
            other => return Err(format!("unknown argument: {other}").into()),
        }
    }

    let graph = build_synthetic_graph(nodes, synapses, dim, seed)?;
    let shared = SharedGraph::new(graph);
    let budget = ResourceBudget {
        max_wall_time_ms: 5_000,
        max_wave_steps: steps,
        max_active_nodes: nodes as u32,
        max_tokens: 0,
        max_memory_mib: 64,
    };
    let runtime = CognitiveRuntime::new(
        shared,
        RuntimeConfig {
            thread_pool_size: threads,
            default_budget: budget.clone(),
            ..RuntimeConfig::default()
        },
    )?;

    let input = WaveInput {
        session_id: SessionId::new([0x42; 16]),
        trace_id: "bench-p1".to_string(),
        entry_node_id: Some(NodeId(0)),
        input_vector: vec![0.25_f32; dim],
        budget,
        advisory_priors: Vec::new(),
    };

    for _ in 0..warmup {
        let _ = runtime.execute_wave(&input)?;
    }

    let mut latencies_us = Vec::with_capacity(iterations);
    let mut last_digest = String::new();
    let mut last_activated = 0usize;
    let mut last_steps = 0u32;

    for _ in 0..iterations {
        let t0 = Instant::now();
        let res = runtime.execute_wave(&input)?;
        let elapsed_us = t0.elapsed().as_secs_f64() * 1_000_000.0;
        latencies_us.push(elapsed_us);
        last_digest = res.state_digest_hex;
        last_activated = res.activated_node_ids.len();
        last_steps = res.steps_executed;
    }

    latencies_us.sort_by(|a, b| a.total_cmp(b));
    let mean_us = latencies_us.iter().sum::<f64>() / latencies_us.len() as f64;
    let rss_mib = read_rss_mib();

    let payload = json!({
        "engine": "rust",
        "nodes": nodes,
        "synapses": synapses,
        "dim": dim,
        "seed": seed,
        "threads": threads,
        "steps": steps,
        "warmup": warmup,
        "iterations": iterations,
        "p50_us": percentile(&latencies_us, 0.50),
        "p95_us": percentile(&latencies_us, 0.95),
        "p99_us": percentile(&latencies_us, 0.99),
        "mean_us": mean_us,
        "min_us": latencies_us.first().copied().unwrap_or(0.0),
        "max_us": latencies_us.last().copied().unwrap_or(0.0),
        "rss_mib": rss_mib,
        "vram_mib": 0.0,
        "state_digest_hex": last_digest,
        "activated_count": last_activated,
        "steps_executed": last_steps,
    });

    println!("{payload}");
    Ok(())
}
