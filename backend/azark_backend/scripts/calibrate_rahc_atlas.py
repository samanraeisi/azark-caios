"""CLI to calibrate AZARK RAHC ModelRouter from the latest 30m stress/mission CSVs via Atlas/TabPFN."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.llm.rahc_calibrator import DEFAULT_CALIBRATION_PATH, calibrate_from_benchmark_csvs


def main() -> int:
    parser = argparse.ArgumentParser(description="Calibrate AZARK RAHC router via Atlas (TabPFN)")
    parser.add_argument("--cycles-csv", default=None, help="Path to stress_*_atlas_cycles_*.csv")
    parser.add_argument("--telemetry-csv", default=None, help="Path to stress_*_telemetry_*.csv")
    parser.add_argument("--output", default=str(DEFAULT_CALIBRATION_PATH), help="Output rahc_calibration.json path")
    args = parser.parse_args()

    bench_dir = BACKEND_ROOT / "azark_data" / "benchmarks"
    cycles_csv = Path(args.cycles_csv) if args.cycles_csv else sorted(bench_dir.glob("stress_*_atlas_cycles_*.csv"), key=lambda p: p.stat().st_mtime)[-1]
    telem_files = sorted(bench_dir.glob("stress_*_telemetry_*.csv"), key=lambda p: p.stat().st_mtime)
    telem_csv = Path(args.telemetry_csv) if args.telemetry_csv else (telem_files[-1] if telem_files else None)

    profile = calibrate_from_benchmark_csvs(cycles_csv=cycles_csv, telemetry_csv=telem_csv, output_path=args.output)
    print("=" * 74)
    print(f"  AZARK ATLAS -> RAHC CALIBRATION COMPLETE | Engine: {profile.engine_used}")
    print(f"  Note       : {profile.engine_note}")
    print(f"  Samples    : {profile.sample_cycles} cycles | {profile.sample_telemetry_rows} telemetry rows")
    print(f"  P(fail)    : {profile.p_fail_map}")
    print(f"  delta_D2.5 : {profile.delta_time_d25_sec}s (CV MAE={profile.predicted_delta_time_mae_s}s)")
    print(f"  Constrained: prob={profile.predicted_constrained_prob} -> r_cost={profile.r_cost_constrained}")
    print(f"  Thermal P95: {profile.thermal_p95_c}C -> recommended_guard={profile.recommended_thermal_guard_c}C")
    print(f"  D3 27B Slot: tested={profile.d3_airllm_27b.tested} | max_6h={profile.d3_airllm_27b.max_invocations_per_6h}")
    print(f"  Saved to   : {args.output}")
    print("=" * 74)
    return 0


if __name__ == "__main__":
    sys.exit(main())
