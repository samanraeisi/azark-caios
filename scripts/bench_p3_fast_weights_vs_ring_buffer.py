#!/usr/bin/env python3
"""Phase P3 Falsification Benchmark Runner: Delta-Rule Fast Weights vs Ring Buffer.

Runs the native Rust `bench_p3_memory` release example evaluating:
1. Associative variable binding & exact overwrite recall accuracy.
2. Cross-session isolation and post-reset bleed (0.0% target).
3. Update+query CPU step latency (P50 < 20 us/step target).
4. Exact session memory footprint (<= 64 KiB/session, 0.0 MiB VRAM).

Usage:
    python scripts/bench_p3_fast_weights_vs_ring_buffer.py
    python scripts/bench_p3_fast_weights_vs_ring_buffer.py --json
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    cog_dir = repo_root / "azark-cognitive"

    cmd = [
        "cargo",
        "run",
        "--release",
        "--quiet",
        "-p",
        "azark-cog-memory",
        "--example",
        "bench_p3_memory",
    ]
    proc = subprocess.run(cmd, cwd=cog_dir, capture_output=True, text=True)
    if not proc.stdout.strip():
        print(proc.stderr, flush=True)
        return proc.returncode or 1

    report = json.loads(proc.stdout.strip().splitlines()[-1])

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        cfg = report["config"]
        fw = report["fast_weights"]
        rb = report["ring_buffer"]
        iso = report["isolation"]
        lat = report["latency"]
        mem = report["memory"]
        print(
            f"AZARK CAIOS P3 Working Memory Benchmark "
            f"(H={cfg['num_heads']}, d_h={cfg['head_dim']}, "
            f"{cfg['num_keys']} bindings + {cfg['num_overwrites']} overwrites x {cfg['trials']} trials)"
        )
        print("-" * 78)
        print(
            f"Fast Weights (Delta) : "
            f"overall={fw['overall_recall_pct']:5.1f}% ({fw['correct']}/{fw['total']}) | "
            f"overwrite={fw['overwrite_recall_pct']:5.1f}%"
        )
        print(
            f"Ring Buffer (W={cfg['ring_capacity']:2d})  : "
            f"overall={rb['overall_recall_pct']:5.1f}% ({rb['correct']}/{rb['total']}) | "
            f"overwrite={rb['overwrite_recall_pct']:5.1f}%"
        )
        print("-" * 78)
        print(f"Recall gain          : {report['recall_overwrite_gain_pct']:+.1f} percentage points")
        print(
            f"Cross-session bleed  : {iso['bleed_pct']:.2f}% "
            f"({iso['bleed_events']}/{iso['checks']} checks)"
        )
        print(
            f"Step latency (u+q)   : P50={lat['p50_us']:.2f} us | "
            f"P99={lat['p99_us']:.2f} us | mean={lat['mean_us']:.2f} us"
        )
        print(
            f"Memory footprint     : {mem['session_kib']:.1f} KiB/session ({mem['session_bytes']} B) | "
            f"RSS={mem['rss_mib']:.2f} MiB | VRAM={mem['vram_mib']:.1f} MiB"
        )
        print("Gates                :")
        for key, passed in report["gates"].items():
            print(f"  [{'PASS' if passed else 'FAIL'}] {key}")

    return 0 if report["all_gates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
