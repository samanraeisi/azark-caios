"""Unit tests for Atlas/TabPFN RAHC calibration and ModelRouter integration."""

from pathlib import Path
from core.llm.rahc_calibrator import calibrate_from_benchmark_csvs, load_active_rahc_calibration


def test_calibrate_from_latest_30m_csv_and_reload(tmp_path: Path):
    bench_dir = Path(__file__).resolve().parents[2] / "azark_data" / "benchmarks"
    cycles = sorted(bench_dir.glob("stress_30m_atlas_cycles_*.csv"))
    if not cycles:
        return
    telem = sorted(bench_dir.glob("stress_30m_telemetry_*.csv"))
    out_file = tmp_path / "rahc_cal.json"

    profile = calibrate_from_benchmark_csvs(
        cycles_csv=cycles[-1],
        telemetry_csv=telem[-1] if telem else None,
        output_path=out_file,
    )
    assert out_file.exists()
    assert profile.sample_cycles >= 10
    assert 8.0 <= profile.delta_time_d25_sec <= 45.0
    assert 0.03 <= profile.p_fail_for("low", 0.05) <= 0.85
    assert 0.55 <= profile.r_cost_constrained <= 0.90

    reloaded = load_active_rahc_calibration(out_file)
    assert reloaded is not None
    assert reloaded.delta_time_d25_sec == profile.delta_time_d25_sec
