#!/usr/bin/env python3
"""Phase P2 Falsification Ablation Benchmark Runner: Plastic vs Static Cognitive Graph.

Runs the native Rust `bench_p2_plasticity` release example executing:
1. Controlled A/B ablation (identical shuffled initial weights):
   - Baseline: Static (`lr = 0`, frozen weights)
   - Treatment: Plastic (verified three-factor eligibility trace + Oja + failure decay
     + Beta-Bernoulli delegation confidence)
2. Bit-exact rollback verification across 50 committed plastic updates in `redb`.
3. Zero permission-drift fuzz check across 1,000 random verified receipt updates.

Usage:
    python scripts/bench_p2_plastic_vs_static.py
    python scripts/bench_p2_plastic_vs_static.py --json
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
        "azark-cog-runtime",
        "--example",
        "bench_p2_plasticity",
    ]
    proc = subprocess.run(cmd, cwd=cog_dir, capture_output=True, text=True)
    if not proc.stdout.strip():
        print(proc.stderr, flush=True)
        return proc.returncode or 1

    report = json.loads(proc.stdout.strip().splitlines()[-1])

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        st = report["static"]
        pl = report["plastic"]
        rb = report["rollback"]
        fz = report["fuzz"]
        print(
            f"AZARK CAIOS P2 Plasticity Ablation "
            f"({report['patterns']} patterns, d={report['dim']}, "
            f"{report['adaptation_episodes']} adapt + {report['eval_episodes']} eval episodes)"
        )
        print("-" * 78)
        print(
            f"Static  (lr=0.00) : "
            f"acc={st['accuracy_pct']:5.1f}% ({st['post_warmup_correct']}/{st['post_warmup_total']}) | "
            f"retries={st['mean_retries']:.2f} | margin={st['mean_weight_margin']:+.3f}"
        )
        print(
            f"Plastic (3F+Oja)  : "
            f"acc={pl['accuracy_pct']:5.1f}% ({pl['post_warmup_correct']}/{pl['post_warmup_total']}) | "
            f"retries={pl['mean_retries']:.2f} | margin={pl['mean_weight_margin']:+.3f}"
        )
        print("-" * 78)
        print(f"Accuracy gain     : {report['accuracy_gain_pct']:+.1f} percentage points")
        print(
            f"Bit-exact rollback: {rb['bit_exact']} "
            f"({rb['updates_before_rollback']} updates, v1={rb['v1_digest'][:16]}... "
            f"== restored={rb['restored_digest'][:16]}...)"
        )
        print(
            f"Permission fuzz   : {fz['invariant_violations']} violations "
            f"across {fz['receipt_updates']} random receipt updates"
        )
        print(f"RSS / VRAM        : {report['rss_mib']:.2f} MiB RAM / {report['vram_mib']:.1f} MiB VRAM")
        print("Gates             :")
        for key, passed in report["gates"].items():
            print(f"  [{'PASS' if passed else 'FAIL'}] {key}")

    return 0 if report["all_gates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
