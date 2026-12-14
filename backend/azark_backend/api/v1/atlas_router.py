"""
AZARK OS — ATLAS Tabular Intelligence Control API (Phase 2).
Exposes local-first dataset profiling, PolicyGate-mediated experiment requests
routed through RoadMapOperator, Model Arena leaderboard inspection, and
controlled memory promotion without duplicating core orchestration or memory.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from core.memory.promoter import ControlledMemoryPromoter
from core.operator.models import (
    OperatorTaskRecord,
    OperatorTaskState,
    ValidatedActionStep,
    ValidatedTaskPlan,
)
from core.resource_manager.governor import ResourceGovernor
from core.security.api_auth import AuthPrincipal, Role, require_role
from core.tabular.schemas import (
    AtlasEngineMode,
    AtlasExperimentSpec,
    TABPFN_MAX_CLASSES,
    TABPFN_MAX_FEATURES,
    TABPFN_MAX_ROWS,
    TabularProblemType,
)
from core.tools.atlas_tools import (
    AtlasProfileDatasetTool,
    AtlasRunExperimentTool,
    AtlasSummarizeArtifactTool,
    DEFAULT_TABULAR_SANDBOX_IMAGE,
)

logger = logging.getLogger("AZARK.API.Atlas")
router = APIRouter(prefix="/api/v1/atlas", tags=["ATLAS Tabular Intelligence"])

_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.(csv|tsv)$", re.IGNORECASE)
_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB local text upload bound


def _workspace_root(request: Request) -> Path:
    nexus = getattr(request.app.state, "nexus", None)
    if nexus is not None and hasattr(nexus, "tool_registry") and hasattr(nexus.tool_registry, "get_tool"):
        prof_tool = nexus.tool_registry.get_tool("atlas_profile_dataset")
        if prof_tool is not None and hasattr(prof_tool, "workspace_root"):
            return Path(prof_tool.workspace_root).resolve()
    return (Path(__file__).resolve().parents[2] / "azark_workspace").resolve()


def _inspect_tabpfn_cache() -> Dict[str, Any]:
    cache_dir = (Path(__file__).resolve().parents[2] / "azark_data" / "tabpfn_cache").resolve()
    files = (
        [f.name for f in cache_dir.rglob("*") if f.is_file() and f.suffix in {".ckpt", ".safetensors", ".pt"}]
        if cache_dir.exists()
        else []
    )
    clf_cached = any("classifier" in name.lower() for name in files)
    reg_cached = any("regressor" in name.lower() for name in files)
    return {
        "cache_dir": str(cache_dir),
        "weights_cached": bool(files),
        "classifier_cached": clf_cached,
        "regressor_cached": reg_cached,
        "cached_files": sorted(files),
    }


def _inspect_tabular_image(image_name: str = DEFAULT_TABULAR_SANDBOX_IMAGE) -> Dict[str, Any]:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return {
            "ready": False,
            "image_name": image_name,
            "image_id": None,
            "tabpfn_in_image": False,
            "error": "Docker CLI unavailable",
        }
    try:
        proc = subprocess.run(
            [
                docker_bin,
                "image",
                "inspect",
                image_name,
                "--format",
                '{{.Id}}|{{index .Config.Labels "azark.tabpfn_installed"}}',
            ],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = proc.stdout.strip()
            img_id, _, lbl = raw.partition("|")
            tabpfn_in_img = lbl.strip() in {"1", "true", "True"}
            return {
                "ready": True,
                "image_name": image_name,
                "image_id": img_id.strip(),
                "tabpfn_in_image": tabpfn_in_img,
                "error": None,
            }
        return {
            "ready": False,
            "image_name": image_name,
            "image_id": None,
            "tabpfn_in_image": False,
            "error": f"Image '{image_name}' not built locally.",
        }
    except Exception as exc:
        return {
            "ready": False,
            "image_name": image_name,
            "image_id": None,
            "tabpfn_in_image": False,
            "error": str(exc),
        }


def _list_workspace_datasets(ws_root: Path) -> List[Dict[str, Any]]:
    datasets: List[Dict[str, Any]] = []
    if not ws_root.exists():
        return datasets
    seen: set[Path] = set()
    search_roots = [ws_root / "datasets", ws_root]
    for base in search_roots:
        if not base.exists():
            continue
        iterator = base.rglob("*") if base.name == "datasets" else base.glob("*")
        for p in iterator:
            if not p.is_file() or p.suffix.lower() not in {".csv", ".tsv"}:
                continue
            resolved = p.resolve()
            if resolved in seen or not resolved.is_relative_to(ws_root):
                continue
            rel = resolved.relative_to(ws_root)
            if rel.parts and rel.parts[0] == "artifacts":
                continue
            seen.add(resolved)
            st = resolved.stat()
            datasets.append(
                {
                    "dataset_path": rel.as_posix(),
                    "filename": resolved.name,
                    "format": resolved.suffix.lower().lstrip("."),
                    "file_size_bytes": st.st_size,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                }
            )
    datasets.sort(key=lambda item: item["modified_at"], reverse=True)
    return datasets


def _list_experiment_manifests(ws_root: Path) -> List[Dict[str, Any]]:
    base = (ws_root / "artifacts" / "atlas").resolve()
    if not base.exists():
        return []
    items: List[Dict[str, Any]] = []
    for exp_dir in base.iterdir():
        if not exp_dir.is_dir():
            continue
        manifest_file = exp_dir / "manifest.json"
        spec_file = exp_dir / "spec.json"
        if manifest_file.exists():
            try:
                m = json.loads(manifest_file.read_text(encoding="utf-8"))
                items.append(
                    {
                        "experiment_id": m.get("experiment_id", exp_dir.name),
                        "status": "COMPLETED",
                        "engine_mode": m.get("engine_mode", "autogluon_cpu"),
                        "dataset_path": m.get("dataset_path", ""),
                        "dataset_sha256": m.get("dataset_sha256"),
                        "target_column": m.get("target_column", ""),
                        "problem_type": m.get("problem_type"),
                        "eval_metric": m.get("eval_metric"),
                        "best_model": m.get("best_model"),
                        "best_score": m.get("best_score"),
                        "models_evaluated": len(m.get("leaderboard", [])),
                        "completed_at": m.get("completed_at"),
                        "manifest_path": f"artifacts/atlas/{exp_dir.name}/manifest.json",
                    }
                )
            except Exception as exc:
                logger.warning("Failed to parse ATLAS manifest %s: %s", manifest_file, exc)
        elif spec_file.exists():
            try:
                s = json.loads(spec_file.read_text(encoding="utf-8"))
                st = spec_file.stat()
                items.append(
                    {
                        "experiment_id": s.get("experiment_id", exp_dir.name),
                        "status": "INCOMPLETE_OR_FAILED",
                        "engine_mode": s.get("engine_mode", "autogluon_cpu"),
                        "dataset_path": s.get("dataset_path", ""),
                        "dataset_sha256": s.get("dataset_sha256"),
                        "target_column": s.get("target_column", ""),
                        "problem_type": s.get("resolved_problem_type", s.get("problem_type")),
                        "eval_metric": s.get("eval_metric"),
                        "best_model": None,
                        "best_score": None,
                        "models_evaluated": 0,
                        "completed_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                        "manifest_path": None,
                    }
                )
            except Exception:
                pass
    items.sort(key=lambda x: str(x.get("completed_at") or ""), reverse=True)
    return items


def collect_atlas_overview_snapshot(ws_root: Path) -> Dict[str, Any]:
    """Compact truthful snapshot embedded into /api/v1/overview."""
    img = _inspect_tabular_image()
    cache = _inspect_tabpfn_cache()
    gov = ResourceGovernor()
    budget = gov.evaluate_tabular_budget(required_ram_mib=3072, require_gpu=False)
    datasets = _list_workspace_datasets(ws_root)
    experiments = _list_experiment_manifests(ws_root)
    tabpfn_sandbox_ready = bool(img["ready"] and img.get("tabpfn_in_image") and cache["weights_cached"])

    reflex_snapshot: Optional[Dict[str, Any]] = None
    try:
        from core.tabular.reflex_ranker import AtlasReflexRanker

        ranker = AtlasReflexRanker(csv_path=ws_root / "datasets" / "proactive_feedback.csv")
        _, st = ranker.predict_acceptance_probs([])
        reflex_snapshot = st.model_dump(mode="json")
    except Exception as exc:
        logger.debug("ATLAS Reflex status probe skipped: %s", exc)

    return {
        "data_state": "real" if img["ready"] else "degraded",
        "sandbox_image": img["image_name"],
        "sandbox_ready": img["ready"],
        "sandbox_image_id": img["image_id"],
        "sandbox_error": img["error"],
        "tabpfn_in_image": bool(img.get("tabpfn_in_image")),
        "tabpfn_weights_cached": cache["weights_cached"],
        "tabpfn_classifier_cached": cache["classifier_cached"],
        "tabpfn_regressor_cached": cache["regressor_cached"],
        "tabpfn_sandbox_ready": tabpfn_sandbox_ready,
        "reflex_status": reflex_snapshot,
        "datasets_count": len(datasets),
        "experiments_count": len(experiments),
        "ram_available_mib": budget.snapshot.ram_available_mib,
        "vram_free_mib": budget.snapshot.vram_free_mib,
        "gpu_lease_locked": budget.snapshot.gpu_lease_locked,
        "cpu_budget_allowed": budget.allowed,
        "cpu_budget_reason": budget.reason,
        "recommended_cpu_threads": budget.recommended_cpu_threads,
    }


class DatasetUploadPayload(BaseModel):
    filename: str = Field(..., description="Safe CSV/TSV filename stored inside azark_workspace/datasets/.")
    content: str = Field(..., description="UTF-8 CSV or TSV text payload.")
    target_column: Optional[str] = None


class DatasetProfilePayload(BaseModel):
    dataset_path: str
    target_column: Optional[str] = None


class ExperimentRequestPayload(BaseModel):
    dataset_path: str
    target_column: str
    experiment_id: Optional[str] = None
    problem_type: TabularProblemType = TabularProblemType.AUTO
    eval_metric: Optional[str] = None
    presets: str = "medium_quality"
    time_limit_seconds: int = Field(default=60, ge=10, le=1800)
    engine_mode: AtlasEngineMode = AtlasEngineMode.AUTOGLUON_CPU
    max_ram_mib: int = Field(default=3072, ge=1024, le=12288)
    cpu_limit: float = Field(default=4.0, ge=1.0, le=16.0)
    allow_gpu: bool = False
    tabpfn_license_acknowledged: bool = False
    session_id: str = "atlas-studio-session"


class PromoteExperimentPayload(BaseModel):
    sensitivity: str = "internal"
    note: Optional[str] = None


@router.get("/status")
async def get_atlas_status(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    ws_root = _workspace_root(request)
    snap = collect_atlas_overview_snapshot(ws_root)
    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **snap,
        "models": [
            {
                "adapter_id": "autogluon_cpu",
                "name": "AutoGluon Tabular (CPU-First)",
                "families": ["LightGBM", "CatBoost", "XGBoost"],
                "license_id": "Apache-2.0",
                "commercial_status": "permitted",
                "hardware_mode": "CPU / Bounded RAM",
                "offline_ready": snap["sandbox_ready"],
                "default_enabled": True,
                "notes": "Isolated zero-network container execution; never competes with AirLLM GPU worker.",
            },
            {
                "adapter_id": "autogluon_tabpfn_hybrid",
                "name": "AutoGluon + TabPFN v2 Hybrid",
                "families": ["LightGBM", "CatBoost", "XGBoost", "TabPFN v2"],
                "license_id": "Prior Labs TabPFN v2 (Apache-2.0)",
                "commercial_status": "permitted_with_attribution",
                "hardware_mode": "CPU-First / Optional GPU (lease-gated)",
                "offline_ready": snap["tabpfn_sandbox_ready"],
                "default_enabled": snap["tabpfn_sandbox_ready"],
                "limits": {
                    "max_rows": TABPFN_MAX_ROWS,
                    "max_features": TABPFN_MAX_FEATURES,
                    "max_classes": TABPFN_MAX_CLASSES,
                },
                "notes": "Executes AutoGluon + cached TabPFN v2 weights inside zero-network Docker sandbox.",
            },
            {
                "adapter_id": "tabpfn_fast",
                "name": "TabPFN v2 Fast (Offline ICL)",
                "families": ["TabPFN v2"],
                "license_id": "Prior Labs TabPFN v2 (Apache-2.0)",
                "commercial_status": "permitted_with_attribution",
                "hardware_mode": "CPU-First / Optional GPU (lease-gated)",
                "offline_ready": snap["tabpfn_sandbox_ready"],
                "default_enabled": snap["tabpfn_sandbox_ready"],
                "limits": {
                    "max_rows": TABPFN_MAX_ROWS,
                    "max_features": TABPFN_MAX_FEATURES,
                    "max_classes": TABPFN_MAX_CLASSES,
                },
                "notes": "In-context tabular foundation model using cached offline v2 checkpoints under --network none.",
            },
        ],
    }


@router.get("/datasets")
async def list_atlas_datasets(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    ws_root = _workspace_root(request)
    datasets = _list_workspace_datasets(ws_root)
    return {"status": "ok", "count": len(datasets), "datasets": datasets}


@router.post("/datasets/upload")
async def upload_atlas_dataset(
    body: DatasetUploadPayload,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    filename = Path(body.filename.strip()).name
    if not _SAFE_FILENAME_RE.match(filename):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Filename must be a safe .csv or .tsv name (letters, digits, '.', '_', '-').",
        )
    raw_bytes = body.content.encode("utf-8")
    if len(raw_bytes) == 0:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Dataset content is empty.")
    if len(raw_bytes) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Dataset exceeds {_MAX_UPLOAD_BYTES // (1024 * 1024)} MiB local upload limit.",
        )

    ws_root = _workspace_root(request)
    ds_dir = (ws_root / "datasets").resolve()
    if not ds_dir.is_relative_to(ws_root):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid workspace datasets boundary.")
    ds_dir.mkdir(parents=True, exist_ok=True)

    target_file = (ds_dir / filename).resolve()
    if not target_file.is_relative_to(ds_dir):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Path escape blocked.")
    target_file.write_bytes(raw_bytes)

    rel_path = target_file.relative_to(ws_root).as_posix()
    profiler = AtlasProfileDatasetTool(workspace_root=ws_root)
    prof_res = profiler.execute(dataset_path=rel_path, target_column=body.target_column)
    if not prof_res.success:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=prof_res.error_message or "Failed to profile uploaded dataset.",
        )

    return {
        "status": "ok",
        "dataset_path": rel_path,
        "profile": prof_res.data,
    }


@router.post("/datasets/profile")
async def profile_atlas_dataset(
    body: DatasetProfilePayload,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    ws_root = _workspace_root(request)
    profiler = AtlasProfileDatasetTool(workspace_root=ws_root)
    kwargs: Dict[str, Any] = {"dataset_path": body.dataset_path}
    if body.target_column:
        kwargs["target_column"] = body.target_column
    res = profiler.execute(**kwargs)
    if not res.success:
        code = status.HTTP_404_NOT_FOUND if res.evidence == "DATASET_NOT_FOUND" else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=res.error_message or "Dataset profiling failed.")
    return {"status": "ok", "profile": res.data, "evidence": res.evidence}


@router.get("/experiments")
async def list_atlas_experiments(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    ws_root = _workspace_root(request)
    experiments = _list_experiment_manifests(ws_root)
    return {"status": "ok", "count": len(experiments), "experiments": experiments}


@router.get("/experiments/{experiment_id}")
async def get_atlas_experiment_detail(
    experiment_id: str,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    ws_root = _workspace_root(request)
    summarizer = AtlasSummarizeArtifactTool(workspace_root=ws_root)
    res = summarizer.execute(experiment_id=experiment_id)
    if not res.success:
        code = status.HTTP_404_NOT_FOUND if res.evidence == "ARTIFACT_NOT_FOUND" else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=res.error_message or "Experiment artifact not found.")

    manifest_file = (ws_root / "artifacts" / "atlas" / experiment_id / "manifest.json").resolve()
    spec_file = (ws_root / "artifacts" / "atlas" / experiment_id / "spec.json").resolve()
    manifest = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.exists() else {}
    spec = json.loads(spec_file.read_text(encoding="utf-8")) if spec_file.exists() else {}

    return {
        "status": "ok",
        "experiment_id": experiment_id,
        "summary": res.data,
        "manifest": manifest,
        "spec": spec,
    }


@router.post("/experiments")
async def request_atlas_experiment(
    body: ExperimentRequestPayload,
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """
    Validates experiment specification, runs preflight resource/dataset checks,
    and submits a PolicyGate-paused OperatorTaskRecord through RoadMapOperator.
    Never executes container workloads without explicit human PolicyGate approval.
    """
    ws_root = _workspace_root(request)
    exp_id = body.experiment_id or f"atlas-{uuid4().hex[:10]}"

    try:
        spec = AtlasExperimentSpec(
            experiment_id=exp_id,
            dataset_path=body.dataset_path,
            target_column=body.target_column,
            problem_type=body.problem_type,
            eval_metric=body.eval_metric,
            presets=body.presets,
            time_limit_seconds=body.time_limit_seconds,
            engine_mode=body.engine_mode,
            max_ram_mib=body.max_ram_mib,
            cpu_limit=body.cpu_limit,
            allow_gpu=body.allow_gpu,
            tabpfn_license_acknowledged=body.tabpfn_license_acknowledged,
        )
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    # Preflight dataset profile check (read-only)
    profiler = AtlasProfileDatasetTool(workspace_root=ws_root)
    prof_res = profiler.execute(dataset_path=spec.dataset_path, target_column=spec.target_column)
    if not prof_res.success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=prof_res.error_message or "Dataset preflight check failed.",
        )

    uses_tabpfn = spec.engine_mode in (AtlasEngineMode.TABPFN_FAST, AtlasEngineMode.AUTOGLUON_TABPFN_HYBRID)
    if uses_tabpfn and not spec.tabpfn_license_acknowledged:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="TabPFN requires explicit license acknowledgement (tabpfn_license_acknowledged=true).",
        )
    if uses_tabpfn and not prof_res.data.get("tabpfn_eligible", False):
        reasons = "; ".join(prof_res.data.get("tabpfn_ineligibility_reasons", []))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Dataset exceeds TabPFN bounds: {reasons}",
        )

    # Preflight ResourceGovernor check
    gov = ResourceGovernor()
    budget = gov.evaluate_tabular_budget(required_ram_mib=spec.max_ram_mib, require_gpu=spec.allow_gpu)
    if not budget.allowed:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=budget.reason)

    # Resolve canonical RoadMapOperator instance
    from api.v1.operator_router import _get_operator

    operator = _get_operator(request)
    if operator.tool_registry.get_tool("atlas_run_experiment") is None:
        operator.tool_registry.register(AtlasRunExperimentTool(workspace_root=ws_root))

    step_args = spec.model_dump(mode="json", exclude_none=True)
    # Remove fields not in atlas_run_experiment input_schema
    step_args.pop("cpu_limit", None)
    step_args.pop("random_seed", None)

    step = ValidatedActionStep(
        tool_name="atlas_run_experiment",
        arguments=step_args,
        rationale=(
            f"Run isolated ATLAS AutoML experiment '{spec.experiment_id}' ({spec.engine_mode.value}) "
            f"on '{spec.dataset_path}' predicting '{spec.target_column}' "
            f"(RAM cap {spec.max_ram_mib} MiB, network=none)."
        ),
        risk_level="HIGH",
        requires_human_approval=True,
    )
    validated_plan = ValidatedTaskPlan(
        summary=f"ATLAS experiment '{spec.experiment_id}' on {spec.dataset_path} -> {spec.target_column}",
        root_cause_hypotheses=[
            f"Dataset verified (SHA-256: {prof_res.data.get('sha256', '')[:16]}, rows={prof_res.data.get('row_count')})."
        ],
        approved_steps=[step],
        verification_notes="Verify manifest.json and leaderboard.json written to workspace artifacts.",
    )
    record = OperatorTaskRecord(
        session_id=body.session_id,
        instruction=f"ATLAS: Run {spec.engine_mode.value} on {spec.dataset_path} (target={spec.target_column})",
        engine="atlas_tabular_workflow",
        state=OperatorTaskState.DIAGNOSING,
        validated_plan=validated_plan,
        require_verification=False,
    )
    await operator.journal.save(record)
    dispatched = await operator._dispatch_validated_plan(record, validated_plan)

    return {
        "status": dispatched.state.value,
        "experiment_id": spec.experiment_id,
        "task": dispatched.to_summary_dict(),
        "pending_approval_id": dispatched.pending_approval_id,
        "dataset_profile": prof_res.data,
    }


@router.post("/experiments/{experiment_id}/promote")
async def promote_atlas_experiment_to_memory(
    experiment_id: str,
    body: PromoteExperimentPayload,
    request: Request,
    principal: AuthPrincipal = Depends(require_role(Role.OPERATOR)),
) -> Dict[str, Any]:
    """
    Promotes ONLY the compact, provenance-tagged experiment summary into AZARK Memory.
    Raw datasets are never written to long-term memory.
    """
    ws_root = _workspace_root(request)
    summarizer = AtlasSummarizeArtifactTool(workspace_root=ws_root)
    res = summarizer.execute(experiment_id=experiment_id)
    if not res.success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=res.error_message or f"Experiment '{experiment_id}' not found.",
        )

    nexus = getattr(request.app.state, "nexus", None)
    promoter = getattr(nexus, "memory_promoter", None) if nexus else None
    if promoter is None:
        kb = getattr(nexus, "local_kb", None) if nexus else None
        promoter = ControlledMemoryPromoter(
            kb=kb,
            ledger_path=ws_root / "artifacts" / "atlas" / "memory_promotions.json",
        )

    content = res.data["summary"]
    if body.note:
        content = f"{content} Note: {body.note.strip()}"

    rec = await promoter.promote(
        subject=f"ATLAS Experiment {experiment_id}",
        content=content,
        target_tier="EPISODIC_FACT",
        source_type=res.data["provenance"]["source_type"],
        source_ref=res.data["provenance"]["source_ref"],
        sensitivity=body.sensitivity,
        promoted_by=principal.actor,
        task_id=experiment_id,
        agent_id="tabular_ml_agent",
    )
    return {
        "status": "promoted",
        "promotion": rec.model_dump(mode="json") if hasattr(rec, "model_dump") else dict(rec.__dict__),
    }
