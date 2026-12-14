"""
AZARK OS — ATLAS Reflex Online Tabular Ranker.
Bridges NVIDIA Coco's implicit feedback loop with AZARK's ATLAS tabular ML stack:
- Persists every real scenario interaction (accepted=1 / dismissed=0) into a clean
  ATLAS-compatible CSV dataset (`azark_data/atlas_datasets/proactive_feedback.csv`).
- Cold-Start (< 15 labeled rows or single class): honestly reports `cold_start_system1`
  and applies zero fabricated ML probabilities, computing Coco-PE acceptance priors.
- Warm Regime (>= 15 labeled rows with both classes):
  * Uses in-process `TabPFNClassifier` (ModelVersion.V2, Apache-2.0, cached locally under
    `azark_data/tabpfn_cache`, raw DataFrame without manual one-hot/scaling) when installed.
  * Automatically degrades to calibrated `scikit-learn` LogisticRegression only if TabPFN
    weights or runtime are unavailable.
"""

from __future__ import annotations

import csv
import importlib.util
import inspect
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd
from pydantic import BaseModel, Field

logger = logging.getLogger("AZARK.Tabular.AtlasReflex")

CSV_COLUMNS = [
    "timestamp",
    "scenario_id",
    "card_source",
    "card_type",
    "route_tier",
    "platform",
    "active_app_group",
    "hour_of_day",
    "day_of_week",
    "cpu_pct",
    "ram_pct",
    "git_dirty_count",
    "pending_approvals",
    "recent_task_failures",
    "system1_prob",
    "novelty_hours",
    "dismiss_streak",
    "accepted",
]

CATEGORICAL_FEATURES = [
    "card_source",
    "card_type",
    "route_tier",
    "platform",
    "active_app_group",
]

NUMERIC_FEATURES = [
    "hour_of_day",
    "day_of_week",
    "cpu_pct",
    "ram_pct",
    "git_dirty_count",
    "pending_approvals",
    "recent_task_failures",
    "system1_prob",
    "novelty_hours",
    "dismiss_streak",
]


class ReflexCandidateFeatures(BaseModel):
    scenario_id: str
    card_source: str
    card_type: str
    route_tier: str
    platform: str
    active_app_group: str = "other"
    hour_of_day: int = 12
    day_of_week: int = 0
    cpu_pct: float = 0.0
    ram_pct: float = 0.0
    git_dirty_count: int = 0
    pending_approvals: int = 0
    recent_task_failures: int = 0
    system1_prob: float = 0.5
    novelty_hours: float = 24.0
    dismiss_streak: int = 0


class ReflexRankerStatus(BaseModel):
    engine_mode: str  # cold_start_system1 | atlas_reflex_sklearn | atlas_reflex_tabpfn
    tabpfn_installed: bool
    tabpfn_weights_cached: bool = False
    dataset_path: str
    labeled_rows: int
    accepted_count: int
    dismissed_count: int
    min_rows_for_ml: int = 15
    preference_rules: List[str] = Field(default_factory=list)


class AtlasReflexRanker:
    """In-process fast tabular personalizer reading & appending an ATLAS-ready CSV."""

    def __init__(
        self,
        csv_path: Optional[Path] = None,
        min_rows_for_ml: int = 15,
        cache_dir: Optional[Path] = None,
        tabpfn_n_estimators: int = 4,
    ) -> None:
        backend_root = Path(__file__).resolve().parents[2]
        base_data_dir = backend_root / "azark_data"
        if csv_path is not None:
            self.csv_path = Path(csv_path).resolve()
        else:
            repo_ws = Path(
                os.getenv("AZARK_WORKSPACE_ROOT", str(Path(__file__).resolve().parents[4]))
            ).resolve()
            self.csv_path = (repo_ws / "datasets" / "proactive_feedback.csv").resolve()
        self.cache_dir = (cache_dir or (base_data_dir / "tabpfn_cache")).resolve()
        self.min_rows_for_ml = max(4, int(min_rows_for_ml))
        self.tabpfn_n_estimators = max(1, int(tabpfn_n_estimators))
        self.tabpfn_installed = importlib.util.find_spec("tabpfn") is not None
        self._cached_row_count: int = -1
        self._cached_model: Any = None
        self._cached_engine_mode: str = "cold_start_system1"

        # Pin offline cache & disable anonymous telemetry for self-hosted AZARK OS
        os.environ.setdefault("TABPFN_MODEL_CACHE_DIR", str(self.cache_dir))
        os.environ.setdefault("TABPFN_DISABLE_TELEMETRY", "1")

    def has_cached_tabpfn_weights(self) -> bool:
        if not self.cache_dir.exists():
            return False
        return any(
            p.is_file() and p.suffix in {".ckpt", ".safetensors", ".pt"}
            for p in self.cache_dir.rglob("*")
        )

    def _build_tabpfn_classifier(self) -> Any:
        """Instantiates ungated Apache-2.0 TabPFN v2 on CPU (or latest if TABPFN_TOKEN is explicitly set)."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        os.environ["TABPFN_MODEL_CACHE_DIR"] = str(self.cache_dir)
        os.environ["TABPFN_DISABLE_TELEMETRY"] = "1"

        from tabpfn import TabPFNClassifier

        init_params = inspect.signature(TabPFNClassifier.__init__).parameters
        kwargs: Dict[str, Any] = {}
        if "device" in init_params:
            kwargs["device"] = "cpu"
        if "n_estimators" in init_params:
            kwargs["n_estimators"] = self.tabpfn_n_estimators
        if "random_state" in init_params:
            kwargs["random_state"] = 42

        prefer_latest = bool(os.getenv("TABPFN_TOKEN")) and os.getenv("AZARK_TABPFN_VERSION", "v2").lower() == "latest"
        if not prefer_latest and hasattr(TabPFNClassifier, "create_default_for_version"):
            try:
                from tabpfn.constants import ModelVersion

                create_params = inspect.signature(TabPFNClassifier.create_default_for_version).parameters
                accepts_var_kw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in create_params.values()
                )
                filtered_kw = (
                    kwargs
                    if accepts_var_kw
                    else {k: v for k, v in kwargs.items() if k in create_params}
                )
                return TabPFNClassifier.create_default_for_version(ModelVersion.V2, **filtered_kw)
            except Exception as exc:
                logger.warning("TabPFN V2 factory fallback to default constructor: %s", exc)

        return TabPFNClassifier(**kwargs)

    def _ensure_csv(self) -> None:
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.csv_path.exists():
            with self.csv_path.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
                writer.writeheader()

    def record_feedback(self, features: ReflexCandidateFeatures, *, accepted: bool) -> int:
        """Appends one real labeled interaction row to the ATLAS CSV and returns total row count."""
        self._ensure_csv()
        row = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "scenario_id": features.scenario_id,
            "card_source": features.card_source,
            "card_type": features.card_type,
            "route_tier": features.route_tier,
            "platform": features.platform,
            "active_app_group": features.active_app_group,
            "hour_of_day": int(features.hour_of_day),
            "day_of_week": int(features.day_of_week),
            "cpu_pct": round(float(features.cpu_pct), 2),
            "ram_pct": round(float(features.ram_pct), 2),
            "git_dirty_count": int(features.git_dirty_count),
            "pending_approvals": int(features.pending_approvals),
            "recent_task_failures": int(features.recent_task_failures),
            "system1_prob": round(float(features.system1_prob), 4),
            "novelty_hours": round(float(features.novelty_hours), 2),
            "dismiss_streak": int(features.dismiss_streak),
            "accepted": 1 if accepted else 0,
        }
        with self.csv_path.open("a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
            writer.writerow(row)
        self._cached_row_count = -1  # invalidate cached estimator
        df = self._load_dataframe()
        return len(df)

    def _load_dataframe(self) -> pd.DataFrame:
        if not self.csv_path.exists():
            return pd.DataFrame(columns=CSV_COLUMNS)
        try:
            df = pd.read_csv(self.csv_path)
            if df.empty or "accepted" not in df.columns:
                return pd.DataFrame(columns=CSV_COLUMNS)
            return df.tail(1000).reset_index(drop=True)
        except Exception as exc:
            logger.warning("Failed reading ATLAS Reflex CSV %s: %s", self.csv_path, exc)
            return pd.DataFrame(columns=CSV_COLUMNS)

    def _prepare_features_df(self, df: pd.DataFrame) -> pd.DataFrame:
        X = df[CATEGORICAL_FEATURES + NUMERIC_FEATURES].copy()
        for col in CATEGORICAL_FEATURES:
            X[col] = X[col].fillna("other").astype(str)
        for col in NUMERIC_FEATURES:
            X[col] = pd.to_numeric(X[col], errors="coerce").fillna(0.0)
        return X

    def _fit_or_get_model(self, df: pd.DataFrame) -> tuple[Any, str]:
        n = len(df)
        if n < self.min_rows_for_ml or df["accepted"].nunique() < 2:
            self._cached_model = None
            self._cached_row_count = n
            self._cached_engine_mode = "cold_start_system1"
            return None, "cold_start_system1"

        if self._cached_model is not None and self._cached_row_count == n:
            return self._cached_model, self._cached_engine_mode

        X = self._prepare_features_df(df)
        y = df["accepted"].astype(int).values

        # Preferred path: raw DataFrame directly into TabPFN (no manual OneHot/StandardScaler)
        if self.tabpfn_installed:
            try:
                clf = self._build_tabpfn_classifier()
                clf.fit(X, y)
                self._cached_model = clf
                self._cached_row_count = n
                self._cached_engine_mode = "atlas_reflex_tabpfn"
                return clf, "atlas_reflex_tabpfn"
            except Exception as exc:
                logger.warning("TabPFN in-process fit degraded to sklearn: %s", exc)

        from sklearn.compose import ColumnTransformer
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import Pipeline
        from sklearn.preprocessing import OneHotEncoder, StandardScaler

        preprocessor = ColumnTransformer(
            transformers=[
                (
                    "cat",
                    OneHotEncoder(handle_unknown="ignore", sparse_output=False),
                    CATEGORICAL_FEATURES,
                ),
                ("num", StandardScaler(), NUMERIC_FEATURES),
            ],
            remainder="drop",
        )
        pipe = Pipeline(
            [
                ("prep", preprocessor),
                ("clf", LogisticRegression(max_iter=300, C=1.0, class_weight="balanced")),
            ]
        )
        pipe.fit(X, y)
        self._cached_model = pipe
        self._cached_row_count = n
        self._cached_engine_mode = "atlas_reflex_sklearn"
        return pipe, "atlas_reflex_sklearn"

    def extract_coco_pe_rules(self, df: Optional[pd.DataFrame] = None) -> List[str]:
        """Derives compact, human-auditable Coco-PE preference rules strictly from real feedback."""
        frame = df if df is not None else self._load_dataframe()
        if len(frame) < 4:
            return []
        rules: List[str] = []
        grouped = frame.groupby("card_source")["accepted"].agg(["count", "mean"])
        for src, row in grouped.iterrows():
            cnt = int(row["count"])
            rate = float(row["mean"])
            if cnt >= 2 and rate >= 0.70:
                rules.append(f"Prefers '{src}' scenarios ({int(rate * 100)}% accepted across {cnt} interactions)")
            elif cnt >= 2 and rate <= 0.25:
                rules.append(f"Frequently dismisses '{src}' scenarios ({int(rate * 100)}% accepted across {cnt} interactions)")
        return rules[:5]

    def recent_dismiss_streak(self, card_source: Optional[str] = None) -> int:
        df = self._load_dataframe()
        if df.empty:
            return 0
        if card_source:
            df = df[df["card_source"] == card_source]
        streak = 0
        for val in reversed(df["accepted"].tolist()):
            if int(val) == 0:
                streak += 1
            else:
                break
        return streak

    def source_acceptance_prior(self, card_source: str) -> float:
        """Laplace-smoothed empirical acceptance rate for lightweight Coco-PE cold-start adjustment."""
        df = self._load_dataframe()
        if df.empty:
            return 0.5
        sub = df[df["card_source"] == card_source]
        if sub.empty:
            return 0.5
        return float((sub["accepted"].sum() + 1.0) / (len(sub) + 2.0))

    def predict_acceptance_probs(
        self,
        candidates: Sequence[ReflexCandidateFeatures],
    ) -> tuple[Dict[str, Optional[float]], ReflexRankerStatus]:
        """Returns per-scenario P(accept | x) when warm, or None per candidate in cold-start."""
        df = self._load_dataframe()
        model, mode = self._fit_or_get_model(df)

        acc_count = int((df["accepted"] == 1).sum()) if not df.empty else 0
        dis_count = int((df["accepted"] == 0).sum()) if not df.empty else 0
        status = ReflexRankerStatus(
            engine_mode=mode,
            tabpfn_installed=self.tabpfn_installed,
            tabpfn_weights_cached=self.has_cached_tabpfn_weights(),
            dataset_path=str(self.csv_path),
            labeled_rows=len(df),
            accepted_count=acc_count,
            dismissed_count=dis_count,
            min_rows_for_ml=self.min_rows_for_ml,
            preference_rules=self.extract_coco_pe_rules(df),
        )

        if model is None or not candidates:
            return {c.scenario_id: None for c in candidates}, status

        X_pred = self._prepare_features_df(
            pd.DataFrame(
                [
                    {
                        **{col: str(getattr(c, col)) for col in CATEGORICAL_FEATURES},
                        **{col: float(getattr(c, col)) for col in NUMERIC_FEATURES},
                    }
                    for c in candidates
                ]
            )
        )
        probs = model.predict_proba(X_pred)[:, 1]
        return {
            c.scenario_id: round(float(p), 4)
            for c, p in zip(candidates, probs)
        }, status
