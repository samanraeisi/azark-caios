#!/usr/bin/env python3
"""Phase P4 Falsification Benchmark Runner: Experimental TTT-MLP vs P3 Fast Weights.

Runs the native Rust `bench_p4_ttt_mlp` release example head-to-head on CPU
(0.0 MiB VRAM) across:
  1. Suite 1: Linear Associative Binding & Exact Overwrite
  2. Suite 2: Nonlinear Contextual XOR Routing

Usage:
    python scripts/bench_p4_ttt_mlp_vs_fast_weights.py
    python scripts/bench_p4_ttt_mlp_vs_fast_weights.py --json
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
        "bench_p4_ttt_mlp",
    ]
    proc = subprocess.run(cmd, cwd=cog_dir, capture_output=True, text=True)
    if proc.returncode != 0 or not proc.stdout.strip():
        print(proc.stderr or proc.stdout, flush=True)
        return proc.returncode or 1

    report = json.loads(proc.stdout.strip().splitlines()[-1])

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    cfg = report["config"]
    s1 = report["suite1_linear"]
    s2 = report["suite2_nonlinear_xor"]
    lat = report["latency_us"]
    mem = report["memory"]
    iso = report["isolation"]

    print(
        f"AZARK CAIOS P4 Adaptive Memory Falsification Benchmark "
        f"(d={cfg['dim']}, h={cfg['ttt_hidden_dim']}, K={cfg['ttt_inner_steps']}, "
        f"{cfg['trials']} trials)"
    )
    print("-" * 80)
    print(
        f"Suite 1 (Linear+OW)  : "
        f"FW={s1['fast_weights_pct']:5.1f}% (ow={s1['fast_weights_overwrite_pct']:5.1f}%) | "
        f"TTT-MLP={s1['ttt_mlp_pct']:5.1f}% (ow={s1['ttt_mlp_overwrite_pct']:5.1f}%) | "
        f"regression={s1['linear_regression_pp']:+.1f} pp"
    )
    print(
        f"Suite 2 (XOR Nonlin) : "
        f"FW={s2['fast_weights_pct']:5.1f}% ({s2['correct_fw']}/{s2['total']}) | "
        f"TTT-MLP={s2['ttt_mlp_pct']:5.1f}% ({s2['correct_ttt']}/{s2['total']}) | "
        f"gain={s2['nonlinear_gain_pp']:+.1f} pp"
    )
    print("-" * 80)
    print(
        f"Step latency (u+q)   : "
        f"FW P50={lat['fast_weights_p50']:.2f} us / P99={lat['fast_weights_p99']:.2f} us | "
        f"TTT-MLP P50={lat['ttt_mlp_p50']:.2f} us / P99={lat['ttt_mlp_p99']:.2f} us"
    )
    print(
        f"Memory footprint     : "
        f"FW={mem['fast_weights_session_kib']:.2f} KiB/session | "
        f"TTT-MLP={mem['ttt_mlp_session_kib']:.2f} KiB/session | "
        f"RSS={mem['rss_mib']:.2f} MiB | VRAM={mem['vram_mib']:.1f} MiB"
    )
    print(
        f"Cross-session bleed  : {iso['bleed_pct']:.2f}% "
        f"({iso['bleed_events']}/{iso['checks']} checks)"
    )
    print("Gates                :")
    for key, passed in report["gates"].items():
        print(f"  [{'PASS' if passed else 'FAIL'}] {key}")
    print(f"Verdict              : {report['verdict']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
