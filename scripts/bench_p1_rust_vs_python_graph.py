#!/usr/bin/env python3
"""Phase P1 Falsification Benchmark: Native Rust vs Pure-Python Cognitive Graph Wave Pass.

Builds an equivalent 256-node, 1,024-synapse SoA cognitive graph (d = 256),
runs both the native Rust `azark-cog-runtime` release example (`bench_wave`)
twice in separate processes (to verify bit-exact replay across restarts) and
a pure-Python baseline implementing the same wave pass math.

Usage:
    python scripts/bench_p1_rust_vs_python_graph.py
    python scripts/bench_p1_rust_vs_python_graph.py --json
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


MASK64 = (1 << 64) - 1


class SplitMix64:
    """Exact mirror of `azark_cog_compute::DeterministicRng`."""

    def __init__(self, seed: int) -> None:
        self.state = seed & MASK64

    def next_u64(self) -> int:
        self.state = (self.state + 0x9E3779B97F4A7C15) & MASK64
        z = self.state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
        return (z ^ (z >> 31)) & MASK64

    def next_f32_unit(self) -> float:
        bits = self.next_u64() >> 40
        return bits / float(1 << 24)

    def next_f32_signed(self) -> float:
        return self.next_f32_unit() * 2.0 - 1.0


def read_rss_mib() -> float:
    status_path = Path("/proc/self/status")
    if status_path.is_file():
        for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2:
                    return float(parts[1]) / 1024.0
    try:
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports KiB; macOS reports bytes.
        if sys.platform == "darwin":
            return rss / (1024.0 * 1024.0)
        return rss / 1024.0
    except Exception:
        return 0.0


def percentile(values_sorted: list[float], p: float) -> float:
    if not values_sorted:
        return 0.0
    idx = int(round((len(values_sorted) - 1) * p))
    idx = max(0, min(len(values_sorted) - 1, idx))
    return values_sorted[idx]


def run_python_baseline(
    *,
    nodes: int,
    synapses: int,
    dim: int,
    seed: int,
    steps: int,
    warmup: int,
    iterations: int,
) -> dict[str, Any]:
    """Pure-Python equivalent of the Rust SoA wave pass (no NumPy/C extensions)."""
    rng = SplitMix64(seed)
    init_states: list[list[float]] = []
    thresholds: list[float] = []
    for _ in range(nodes):
        init_states.append([rng.next_f32_signed() * 0.5 for _ in range(dim)])
        thresholds.append(0.15 + 0.35 * rng.next_f32_unit())

    incoming: list[list[tuple[int, float]]] = [[] for _ in range(nodes)]
    for e in range(synapses):
        if e < nodes:
            src, dst = e, (e + 1) % nodes
        else:
            src = rng.next_u64() % nodes
            dst = rng.next_u64() % nodes
            if nodes > 1 and dst == src:
                dst = (dst + 1) % nodes
        weight = 0.1 + 0.8 * rng.next_f32_unit()
        incoming[dst].append((src, weight))
    for bucket in incoming:
        bucket.sort(key=lambda pair: pair[0])

    kernel_rng = SplitMix64(0xA2A70001)
    gains = [0.5 + 0.5 * kernel_rng.next_f32_unit() for _ in range(dim)]
    biases = [kernel_rng.next_f32_signed() * 0.05 for _ in range(dim)]
    residual_alpha = 0.25
    denom = math.sqrt(float(dim))

    def execute_wave() -> int:
        curr = [row[:] for row in init_states]
        for j in range(dim):
            curr[0][j] += 0.25
        next_states = [[0.0] * dim for _ in range(nodes)]
        activated = 0
        for _ in range(steps):
            activated = 0
            for v in range(nodes):
                edges = incoming[v]
                agg = [0.0] * dim
                for src, w in edges:
                    src_vec = curr[src]
                    for j in range(dim):
                        agg[j] += w * src_vec[j]
                prior = curr[v]
                out = next_states[v]
                sq = 0.0
                for j in range(dim):
                    val = math.tanh(gains[j] * agg[j] + residual_alpha * prior[j] + biases[j])
                    out[j] = val
                    sq += val * val
                score = math.sqrt(sq) / denom
                if score >= thresholds[v]:
                    activated += 1
            curr, next_states = next_states, curr
        return activated

    for _ in range(warmup):
        execute_wave()

    latencies_us: list[float] = []
    last_activated = 0
    for _ in range(iterations):
        t0 = time.perf_counter_ns()
        last_activated = execute_wave()
        latencies_us.append((time.perf_counter_ns() - t0) / 1000.0)

    latencies_us.sort()
    mean_us = sum(latencies_us) / len(latencies_us)
    return {
        "engine": "python_pure",
        "nodes": nodes,
        "synapses": synapses,
        "dim": dim,
        "seed": seed,
        "steps": steps,
        "warmup": warmup,
        "iterations": iterations,
        "p50_us": percentile(latencies_us, 0.50),
        "p95_us": percentile(latencies_us, 0.95),
        "p99_us": percentile(latencies_us, 0.99),
        "mean_us": mean_us,
        "min_us": latencies_us[0],
        "max_us": latencies_us[-1],
        "rss_mib": read_rss_mib(),
        "vram_mib": 0.0,
        "activated_count": last_activated,
    }


def run_rust_bench(
    repo_root: Path,
    *,
    nodes: int,
    synapses: int,
    dim: int,
    seed: int,
    threads: int,
    steps: int,
    warmup: int,
    iterations: int,
) -> dict[str, Any]:
    cog_dir = repo_root / "azark-cognitive"
    cmd = [
        "cargo",
        "run",
        "--release",
        "--quiet",
        "-p",
        "azark-cog-runtime",
        "--example",
        "bench_wave",
        "--",
        "--nodes",
        str(nodes),
        "--synapses",
        str(synapses),
        "--dim",
        str(dim),
        "--seed",
        str(seed),
        "--threads",
        str(threads),
        "--steps",
        str(steps),
        "--warmup",
        str(warmup),
        "--iterations",
        str(iterations),
    ]
    proc = subprocess.run(cmd, cwd=cog_dir, check=True, capture_output=True, text=True)
    return json.loads(proc.stdout.strip().splitlines()[-1])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", type=int, default=256)
    parser.add_argument("--synapses", type=int, default=1024)
    parser.add_argument("--dim", type=int, default=256)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--steps", type=int, default=1)
    parser.add_argument("--rust-warmup", type=int, default=25)
    parser.add_argument("--rust-iterations", type=int, default=500)
    parser.add_argument("--py-warmup", type=int, default=3)
    parser.add_argument("--py-iterations", type=int, default=25)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent

    # Build once via first run, then run a second process to verify bit-exact replay across restarts.
    rust_run1 = run_rust_bench(
        repo_root,
        nodes=args.nodes,
        synapses=args.synapses,
        dim=args.dim,
        seed=args.seed,
        threads=args.threads,
        steps=args.steps,
        warmup=args.rust_warmup,
        iterations=args.rust_iterations,
    )
    rust_run2 = run_rust_bench(
        repo_root,
        nodes=args.nodes,
        synapses=args.synapses,
        dim=args.dim,
        seed=args.seed,
        threads=args.threads,
        steps=args.steps,
        warmup=5,
        iterations=25,
    )
    bit_exact_replay = rust_run1["state_digest_hex"] == rust_run2["state_digest_hex"]

    py_run = run_python_baseline(
        nodes=args.nodes,
        synapses=args.synapses,
        dim=args.dim,
        seed=args.seed,
        steps=args.steps,
        warmup=args.py_warmup,
        iterations=args.py_iterations,
    )

    p50_speedup = py_run["p50_us"] / max(rust_run1["p50_us"], 1e-6)
    p99_speedup = py_run["p99_us"] / max(rust_run1["p99_us"], 1e-6)
    rss_ratio = (
        py_run["rss_mib"] / max(rust_run1["rss_mib"], 1e-6)
        if rust_run1["rss_mib"] > 0
        else 0.0
    )

    gates = {
        "rust_p99_under_1ms": rust_run1["p99_us"] < 1000.0,
        "rust_rss_under_30mib": rust_run1["rss_mib"] < 30.0,
        "rust_vram_zero": rust_run1["vram_mib"] == 0.0,
        "bit_exact_replay_across_restart": bit_exact_replay,
        "speedup_p50_ge_10x": p50_speedup >= 10.0,
    }

    report = {
        "rust": rust_run1,
        "rust_replay_digest": rust_run2["state_digest_hex"],
        "python": py_run,
        "comparison": {
            "p50_speedup_x": round(p50_speedup, 2),
            "p99_speedup_x": round(p99_speedup, 2),
            "rss_ratio_py_over_rust": round(rss_ratio, 2),
            "bit_exact_replay": bit_exact_replay,
        },
        "gates": gates,
        "all_gates_passed": all(gates.values()),
    }

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"AZARK CAIOS P1 Benchmark ({args.nodes} nodes, {args.synapses} synapses, d={args.dim}, steps={args.steps})"
        )
        print("-" * 78)
        print(
            f"Rust (release, {args.threads}T) : "
            f"P50={rust_run1['p50_us']:.1f} us | P99={rust_run1['p99_us']:.1f} us | "
            f"RSS={rust_run1['rss_mib']:.2f} MiB | VRAM={rust_run1['vram_mib']:.1f} MiB | "
            f"activated={rust_run1['activated_count']}"
        )
        print(
            f"Python (pure)      : "
            f"P50={py_run['p50_us']:.1f} us | P99={py_run['p99_us']:.1f} us | "
            f"RSS={py_run['rss_mib']:.2f} MiB | VRAM={py_run['vram_mib']:.1f} MiB | "
            f"activated={py_run['activated_count']}"
        )
        print("-" * 78)
        print(f"Speedup P50        : {p50_speedup:.1f}x")
        print(f"Speedup P99        : {p99_speedup:.1f}x")
        print(f"RSS ratio (Py/Rs)  : {rss_ratio:.2f}x")
        print(f"Bit-exact replay   : {bit_exact_replay} ({rust_run1['state_digest_hex'][:16]}...)")
        print("Gates              :")
        for k, v in gates.items():
            print(f"  [{'PASS' if v else 'FAIL'}] {k}")

    return 0 if report["all_gates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
