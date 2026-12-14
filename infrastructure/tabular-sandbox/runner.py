#!/usr/bin/env python3
"""
Isolated ATLAS Tabular Sandbox Runner.
Reads /artifacts/spec.json and read-only dataset from /data/input/<file>,
runs AutoGluon TabularPredictor and/or offline TabPFN v2 (Apache-2.0) from
mounted /opt/tabpfn_cache under --network none, and writes manifest.json + leaderboard.json.
"""

from __future__ import annotations

import inspect
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
from autogluon.tabular import TabularPredictor
from sklearn.metrics import accuracy_score, r2_score
from sklearn.model_selection import train_test_split


def _instantiate_tabpfn_v2(cls: Any, *, device: str, random_seed: int, n_estimators: int = 4) -> Any:
    os.environ.setdefault("TABPFN_MODEL_CACHE_DIR", "/opt/tabpfn_cache")
    os.environ["TABPFN_DISABLE_TELEMETRY"] = "1"

    init_params = inspect.signature(cls.__init__).parameters
    kwargs: Dict[str, Any] = {}
    if "device" in init_params:
        kwargs["device"] = device
    if "n_estimators" in init_params:
        kwargs["n_estimators"] = n_estimators
    if "random_state" in init_params:
        kwargs["random_state"] = random_seed

    if hasattr(cls, "create_default_for_version"):
        from tabpfn.constants import ModelVersion

        create_params = inspect.signature(cls.create_default_for_version).parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in create_params.values())
        filtered = kwargs if accepts_var_kw else {k: v for k, v in kwargs.items() if k in create_params}
        return cls.create_default_for_version(ModelVersion.V2, **filtered)

    return cls(**kwargs)


def _run_optional_tabpfn(
    df: pd.DataFrame,
    target_column: str,
    problem_type: str,
    random_seed: int,
    allow_gpu: bool = False,
) -> Dict[str, Any] | None:
    """Runs offline TabPFN v2 adapter on raw features without train/val leakage."""
    try:
        import torch
        from tabpfn import TabPFNClassifier, TabPFNRegressor  # type: ignore
    except ImportError:
        return None

    device = "cuda" if (allow_gpu and torch.cuda.is_available()) else "cpu"

    X_raw = df.drop(columns=[target_column]).copy()
    for col in X_raw.columns:
        if X_raw[col].dtype == "object" or str(X_raw[col].dtype).startswith("category"):
            X_raw[col] = X_raw[col].fillna("missing").astype(str)
    y = df[target_column]

    can_stratify = (
        problem_type in ("binary", "multiclass")
        and len(y) >= 10
        and y.nunique(dropna=True) >= 2
        and int(y.value_counts().min()) >= 2
    )
    stratify = y if can_stratify else None
    X_train, X_val, y_train, y_val = train_test_split(
        X_raw, y, test_size=0.2, random_state=random_seed, stratify=stratify
    )

    t0 = time.perf_counter()
    if problem_type == "regression":
        model = _instantiate_tabpfn_v2(TabPFNRegressor, device=device, random_seed=random_seed)
        model.fit(X_train, y_train)
        fit_t = time.perf_counter() - t0
        t1 = time.perf_counter()
        preds = model.predict(X_val)
        pred_t = time.perf_counter() - t1
        score = float(r2_score(y_val, preds))
    else:
        model = _instantiate_tabpfn_v2(TabPFNClassifier, device=device, random_seed=random_seed)
        model.fit(X_train, y_train)
        fit_t = time.perf_counter() - t0
        t1 = time.perf_counter()
        preds = model.predict(X_val)
        pred_t = time.perf_counter() - t1
        score = float(accuracy_score(y_val, preds))

    return {
        "model_name": "TabPFN_v2_Adapter",
        "engine": "tabpfn",
        "score_val": round(score, 6),
        "pred_time_val": round(pred_t, 4),
        "fit_time": round(fit_t, 4),
        "stack_level": 1,
    }


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: runner.py <spec_json_path> <dataset_path>", file=sys.stderr)
        return 2

    spec_path = Path(sys.argv[1])
    dataset_path = Path(sys.argv[2])
    artifact_dir = spec_path.parent

    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    target_column = spec["target_column"]
    problem_type = spec.get("resolved_problem_type", "auto")
    if problem_type == "auto":
        problem_type = None
    eval_metric = spec.get("eval_metric") or None
    presets = spec.get("presets", "medium_quality")
    time_limit = int(spec.get("time_limit_seconds", 60))
    engine_mode = spec.get("engine_mode", "autogluon_cpu")
    random_seed = int(spec.get("random_seed", 42))
    allow_gpu = bool(spec.get("allow_gpu", False))

    sep = "\t" if dataset_path.suffix.lower() == ".tsv" else ","
    df = pd.read_csv(dataset_path, sep=sep)

    leaderboard_entries: List[Dict[str, Any]] = []
    used_metric = eval_metric

    if engine_mode in ("autogluon_cpu", "autogluon_tabpfn_hybrid"):
        model_save_dir = str(artifact_dir / "autogluon_models")
        predictor = TabularPredictor(
            label=target_column,
            problem_type=problem_type,
            eval_metric=eval_metric,
            path=model_save_dir,
        )
        fit_kwargs: Dict[str, Any] = {
            "train_data": df,
            "presets": presets,
            "time_limit": time_limit,
            "verbosity": 1,
        }
        if not allow_gpu:
            fit_kwargs["ag_args_fit"] = {"num_gpus": 0}
        predictor.fit(**fit_kwargs)
        used_metric = str(predictor.eval_metric)
        lb_df = predictor.leaderboard(silent=True)
        for _, row in lb_df.iterrows():
            leaderboard_entries.append(
                {
                    "model_name": str(row.get("model", "unknown")),
                    "engine": "autogluon",
                    "score_val": None if pd.isna(row.get("score_val")) else float(row.get("score_val")),
                    "pred_time_val": None if pd.isna(row.get("pred_time_val")) else float(row.get("pred_time_val")),
                    "fit_time": None if pd.isna(row.get("fit_time")) else float(row.get("fit_time")),
                    "stack_level": None if pd.isna(row.get("stack_level")) else int(row.get("stack_level")),
                }
            )

    if engine_mode in ("tabpfn_fast", "autogluon_tabpfn_hybrid"):
        tabpfn_entry = _run_optional_tabpfn(
            df=df,
            target_column=target_column,
            problem_type=problem_type or "binary",
            random_seed=random_seed,
            allow_gpu=allow_gpu,
        )
        if tabpfn_entry is not None:
            leaderboard_entries.append(tabpfn_entry)
            if used_metric is None:
                used_metric = "r2" if problem_type == "regression" else "accuracy"
        elif engine_mode == "tabpfn_fast":
            print("TabPFN package is not installed in this container image.", file=sys.stderr)
            return 3

    leaderboard_entries.sort(
        key=lambda e: float("-inf") if e.get("score_val") is None else float(e["score_val"]),
        reverse=True,
    )
    best = leaderboard_entries[0] if leaderboard_entries else {}

    (artifact_dir / "leaderboard.json").write_text(
        json.dumps(leaderboard_entries, indent=2), encoding="utf-8"
    )
    manifest = {
        "experiment_id": spec["experiment_id"],
        "engine_mode": engine_mode,
        "dataset_path": spec["dataset_path"],
        "dataset_sha256": spec.get("dataset_sha256"),
        "target_column": target_column,
        "problem_type": problem_type,
        "eval_metric": used_metric,
        "best_model": best.get("model_name"),
        "best_score": best.get("score_val"),
        "leaderboard": leaderboard_entries,
        "completed_at": datetime.now(timezone.utc).isoformat(),
    }
    (artifact_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
