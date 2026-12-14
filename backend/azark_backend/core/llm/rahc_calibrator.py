"""
AZARK OS — Atlas (TabPFN) Data-Driven RAHC Calibrator.
Consumes stress/mission cycle CSVs + hardware telemetry CSVs to calibrate:
  - Empirical Bayesian-shrunk P(fail) per CognitiveComplexity
  - TabPFN-predicted incremental latency delta_time_d25_sec (Deep 9B vs Fast 2B)
  - TabPFN-predicted CONSTRAINED probability and thermal headroom
  - D3 (AirLLM 27B) budget & latency profile slot
"""

from __future__ import annotations

import csv
import json
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from pydantic import BaseModel, Field

DEFAULT_CALIBRATION_PATH = (
    Path(__file__).resolve().parents[2] / "azark_data" / "calibration" / "rahc_calibration.json"
)
DEFAULT_TABPFN_CACHE_DIR = (
    Path(__file__).resolve().parents[2] / "azark_data" / "tabpfn_cache"
)

PRIOR_P_FAIL: Dict[str, float] = {
    "low": 0.05,
    "medium": 0.25,
    "high": 0.60,
}


class AirLLM27BProfile(BaseModel):
    tested: bool = False
    delta_time_d3_sec: float = 180.0
    measured_tps: float = 0.0
    peak_zram_mib: float = 0.0
    max_invocations_per_6h: int = 3
    min_free_vram_mib: int = 3200
    max_start_temp_c: float = 75.0
    timeout_sec: int = 900


class RAHCCalibrationProfile(BaseModel):
    schema_version: str = "1.0"
    generated_at_utc: str
    engine_used: str  # tabpfn_cpu | sklearn_fallback | empirical_only
    engine_note: str = ""
    source_cycles_csv: str
    source_telemetry_csv: str = ""
    sample_cycles: int
    sample_telemetry_rows: int = 0
    p_fail_map: Dict[str, float] = Field(default_factory=lambda: dict(PRIOR_P_FAIL))
    delta_time_d25_sec: float = 15.0
    r_cost_constrained: float = 0.8
    predicted_constrained_prob: float = 0.5
    predicted_delta_time_mae_s: float = 0.0
    thermal_p95_c: float = 70.0
    recommended_thermal_guard_c: float = 80.0
    d3_airllm_27b: AirLLM27BProfile = Field(default_factory=AirLLM27BProfile)

    def p_fail_for(self, complexity_key: str, default: float) -> float:
        key = str(complexity_key).strip().lower()
        val = self.p_fail_map.get(key, default)
        return float(min(max(val, 0.03), 0.85))


def _configure_offline_tabpfn_env() -> Path:
    os.environ.setdefault("TABPFN_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    if DEFAULT_TABPFN_CACHE_DIR.exists():
        os.environ.setdefault("TABPFN_MODEL_CACHE_DIR", str(DEFAULT_TABPFN_CACHE_DIR))
    return DEFAULT_TABPFN_CACHE_DIR


def _fit_predict_delta_and_constrained(
    X: np.ndarray,
    y_delta: np.ndarray,
    y_constrained: np.ndarray,
) -> Tuple[str, str, float, float, float]:
    """
    Fits TabPFN (CPU, offline cache) on cycle features to estimate:
      (engine_used, note, predicted_delta_time_s, delta_mae_s, constrained_prob).
    Falls back transparently to scikit-learn if offline TabPFN checkpoints are absent.
    """
    _configure_offline_tabpfn_env()
    n = len(X)
    if n < 6:
        return (
            "empirical_only",
            f"Too few cycles ({n}) for tabular CV; used empirical medians.",
            float(np.median(y_delta)),
            0.0,
            float(np.mean(y_constrained)),
        )

    split = max(4, int(n * 0.75))
    X_tr, X_te = X[:split], X[split:]
    y_d_tr, y_d_te = y_delta[:split], y_delta[split:]
    y_c_tr, y_c_te = y_constrained[:split], y_constrained[split:]

    # 1) Try TabPFN on CPU strictly offline using local v2 .ckpt weights (NEVER open browser/network)
    try:
        import webbrowser
        webbrowser.open = lambda *a, **kw: False  # Fail-closed: prevent any online login popup

        from tabpfn import TabPFNClassifier, TabPFNRegressor

        reg_ckpts = sorted(DEFAULT_TABPFN_CACHE_DIR.glob("*regressor*.ckpt"))
        clf_ckpts = sorted(DEFAULT_TABPFN_CACHE_DIR.glob("*classifier*.ckpt"))
        if not reg_ckpts:
            raise FileNotFoundError(f"Offline regressor checkpoint missing in {DEFAULT_TABPFN_CACHE_DIR}")

        reg = TabPFNRegressor(device="cpu", model_path=str(reg_ckpts[-1]), ignore_pretraining_limits=True)
        reg.fit(X_tr, y_d_tr)
        preds_d = np.asarray(reg.predict(X_te), dtype=float)
        mae_d = float(np.mean(np.abs(preds_d - y_d_te)))
        pred_delta = float(np.median(preds_d))

        if len(set(y_c_tr.tolist())) >= 2 and clf_ckpts:
            clf = TabPFNClassifier(device="cpu", model_path=str(clf_ckpts[-1]), ignore_pretraining_limits=True)
            clf.fit(X_tr, y_c_tr)
            probs = clf.predict_proba(X_te)
            c_idx = list(clf.classes_).index(1) if 1 in clf.classes_ else -1
            c_prob = float(np.mean(probs[:, c_idx])) if c_idx >= 0 else float(np.mean(y_constrained))
        else:
            c_prob = float(np.mean(y_constrained))

        return "tabpfn_cpu", "Calibrated offline with TabPFNRegressor & TabPFNClassifier on CPU.", pred_delta, mae_d, c_prob
    except Exception as exc:
        tabpfn_err = f"{type(exc).__name__}: {str(exc)[:180]}"

    # 2) Transparent scikit-learn fallback
    from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor

    reg = RandomForestRegressor(n_estimators=80, random_state=42)
    reg.fit(X_tr, y_d_tr)
    preds_d = np.asarray(reg.predict(X_te), dtype=float)
    mae_d = float(np.mean(np.abs(preds_d - y_d_te)))
    pred_delta = float(np.median(preds_d))

    if len(set(y_c_tr.tolist())) >= 2:
        clf = RandomForestClassifier(n_estimators=80, random_state=42)
        clf.fit(X_tr, y_c_tr)
        probs = clf.predict_proba(X_te)
        c_idx = list(clf.classes_).index(1) if 1 in clf.classes_ else -1
        c_prob = float(np.mean(probs[:, c_idx])) if c_idx >= 0 else float(np.mean(y_constrained))
    else:
        c_prob = float(np.mean(y_constrained))

    return (
        "sklearn_fallback",
        f"TabPFN unavailable offline ({tabpfn_err}); used RandomForest fallback.",
        pred_delta,
        mae_d,
        c_prob,
    )


def calibrate_from_benchmark_csvs(
    cycles_csv: str | Path,
    telemetry_csv: Optional[str | Path] = None,
    output_path: str | Path = DEFAULT_CALIBRATION_PATH,
) -> RAHCCalibrationProfile:
    cycles_path = Path(cycles_csv).resolve()
    if not cycles_path.exists():
        raise FileNotFoundError(f"Cycles CSV not found: {cycles_path}")

    with cycles_path.open(encoding="utf-8") as f:
        cycle_rows = list(csv.DictReader(f))
    if not cycle_rows:
        raise ValueError(f"Cycles CSV is empty: {cycles_path}")

    X_list: List[List[float]] = []
    y_delta_list: List[float] = []
    y_constrained_list: List[int] = []
    fast_fails = 0
    coder_fails = 0

    for r in cycle_rows:
        fast_s = float(r.get("fast_2b_s", 15.0))
        deep_s = float(r.get("deep_9b_s", 35.0))
        delta_s = max(5.0, deep_s - fast_s)
        is_constrained = 1 if str(r.get("rahc_state", "")).upper() == "CONSTRAINED" else 0
        if int(float(r.get("fast_2b_ok", 1))) == 0 or int(float(r.get("fast_2b_loops", 0))) > 0:
            fast_fails += 1
        if int(float(r.get("coder_first_pass_ok", 1))) == 0:
            coder_fails += 1

        X_list.append([
            float(r.get("qdrant_ms", 0.0)),
            float(r.get("qdrant_score", 0.0)),
            float(r.get("ruff_ms", 0.0)),
            float(r.get("ast_grep_ms", 0.0)),
            fast_s,
            float(r.get("coder_tps", 50.0)),
            float(r.get("gpu_temp_avg_c", 65.0)),
            float(r.get("max_zram_mib", 4000.0)),
        ])
        y_delta_list.append(delta_s)
        y_constrained_list.append(is_constrained)

    engine_used, note, pred_delta_s, mae_d, pred_c_prob = _fit_predict_delta_and_constrained(
        np.asarray(X_list, dtype=float),
        np.asarray(y_delta_list, dtype=float),
        np.asarray(y_constrained_list, dtype=int),
    )

    # Empirical Bayesian shrinkage toward safe priors (prevents collapse to 0.0 on 100% pass runs)
    n = len(cycle_rows)
    prior_strength = 20.0
    p_fail_low = round((PRIOR_P_FAIL["low"] * prior_strength + fast_fails) / (prior_strength + n), 4)
    p_fail_med = round((PRIOR_P_FAIL["medium"] * prior_strength + coder_fails) / (prior_strength + n), 4)
    # High complexity remains conservative until real D2.5/D3 mission failures are observed
    p_fail_high = round(max(0.45, (PRIOR_P_FAIL["high"] * prior_strength + coder_fails) / (prior_strength + n)), 4)

    # Telemetry thermal analysis
    telem_rows_count = 0
    thermal_p95 = float(cycle_rows[0].get("gpu_temp_max_c", 70.0))
    telem_str = ""
    if telemetry_csv and Path(telemetry_csv).exists():
        telem_path = Path(telemetry_csv).resolve()
        telem_str = str(telem_path)
        with telem_path.open(encoding="utf-8") as tf:
            t_rows = list(csv.DictReader(tf))
        telem_rows_count = len(t_rows)
        temps = []
        for tr in t_rows:
            try:
                temps.append(float(tr["temp_c"]))
            except Exception:
                pass
        if temps:
            temps.sort()
            thermal_p95 = round(temps[min(len(temps) - 1, int(len(temps) * 0.95))], 2)

    # Keep thermal guard <= 82C hard cap, scaled slightly above observed p95
    recommended_guard = round(min(82.0, max(76.0, thermal_p95 + 10.0)), 1)
    # Constrained resource cost stays in [0.55, 0.90] based on observed constrained probability
    r_cost_constrained = round(min(0.90, max(0.55, 0.50 + 0.40 * pred_c_prob)), 3)

    profile = RAHCCalibrationProfile(
        generated_at_utc=datetime.now(timezone.utc).isoformat(),
        engine_used=engine_used,
        engine_note=note,
        source_cycles_csv=str(cycles_path),
        source_telemetry_csv=telem_str,
        sample_cycles=n,
        sample_telemetry_rows=telem_rows_count,
        p_fail_map={"low": p_fail_low, "medium": p_fail_med, "high": p_fail_high},
        delta_time_d25_sec=round(min(45.0, max(8.0, pred_delta_s)), 2),
        r_cost_constrained=r_cost_constrained,
        predicted_constrained_prob=round(pred_c_prob, 3),
        predicted_delta_time_mae_s=round(mae_d, 2),
        thermal_p95_c=thermal_p95,
        recommended_thermal_guard_c=recommended_guard,
    )

    out_p = Path(output_path).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_p.with_suffix(".json.tmp")
    tmp_p.write_text(profile.model_dump_json(indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_p, out_p)
    return profile


def load_active_rahc_calibration(
    calibration_path: Optional[str | Path] = None,
) -> Optional[RAHCCalibrationProfile]:
    raw_env = os.getenv("AZARK_RAHC_CALIBRATION_PATH", "").strip()
    target = Path(calibration_path) if calibration_path else (Path(raw_env) if raw_env else DEFAULT_CALIBRATION_PATH)
    if not target.exists():
        return None
    try:
        return RAHCCalibrationProfile.model_validate_json(target.read_text(encoding="utf-8"))
    except Exception:
        return None
