"""
ATLAS Tabular Intelligence Tools for AZARK OS.
Exposes three strictly bounded, path-contained, policy-gated tools:
1. atlas_profile_dataset    (LOW, read-only, pure-stdlib CSV profiling)
2. atlas_run_experiment     (HIGH, PolicyGate + ResourceGovernor + isolated Docker sandbox)
3. atlas_summarize_artifact (LOW, read-only artifact inspection + provenance summary)
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime, timezone
from uuid import uuid4

from core.resource_manager.governor import ResourceGovernor
from core.tabular.schemas import (
    ATLAS_EVENT_COMPLETED,
    ATLAS_EVENT_FAILED,
    ATLAS_EVENT_PROFILED,
    ATLAS_EVENT_STARTED,
    AtlasEngineMode,
    AtlasExperimentResult,
    AtlasExperimentSpec,
    AtlasExperimentStatus,
    ModelLeaderboardEntry,
    TABPFN_MAX_CLASSES,
    TABPFN_MAX_FEATURES,
    TABPFN_MAX_ROWS,
    TabularDatasetProfile,
    TabularProblemType,
)
from core.tools.base import BaseTool
from core.tools.schemas import RiskLevel, ToolContract, ToolResult

DEFAULT_TABULAR_SANDBOX_IMAGE = os.getenv(
    "AZARK_TABULAR_SANDBOX_IMAGE", "azark-tabular-sandbox:v1"
)
_SUPPORTED_EXTENSIONS = {".csv", ".tsv"}


def _emit_atlas_event(event_type: str, payload: Dict[str, Any]) -> None:
    """Publishes normalized atlas.* telemetry frames onto the shared WebSocket stream."""
    try:
        from core.communication.ws_manager import ws_manager

        ws_manager.broadcast_sync(
            {
                "eventId": str(uuid4()),
                "eventType": event_type,
                "schemaVersion": "1.0",
                "occurredAt": datetime.now(timezone.utc).isoformat(),
                "source": "atlas.tabular_engine",
                "payload": payload,
            }
        )
    except Exception:
        pass


def _default_workspace_root() -> Path:
    return (Path(__file__).resolve().parents[2] / "azark_workspace").resolve()


def _resolve_bounded_path(workspace_root: Path, relative_path: str) -> Tuple[Optional[Path], Optional[str]]:
    """Resolves a relative path strictly inside workspace_root, rejecting escapes."""
    if not relative_path or not isinstance(relative_path, str):
        return None, "Path must be a non-empty relative string."
    raw = Path(relative_path)
    if raw.is_absolute():
        return None, f"Absolute paths are prohibited: '{relative_path}'."
    resolved = (workspace_root / raw).resolve()
    if not resolved.is_relative_to(workspace_root):
        return None, f"Security Violation: path '{relative_path}' escapes workspace root."
    return resolved, None


def _is_float_token(value: str) -> bool:
    try:
        float(value)
        return True
    except ValueError:
        return False


def profile_csv_dataset(
    file_path: Path,
    relative_label: str,
    target_column: Optional[str] = None,
    max_scan_rows: int = 50_000,
) -> TabularDatasetProfile:
    """Profiles a CSV/TSV file deterministically using only Python stdlib."""
    sha = hashlib.sha256()
    with open(file_path, "rb") as fb:
        for chunk in iter(lambda: fb.read(65536), b""):
            sha.update(chunk)
    digest = sha.hexdigest()
    file_size = file_path.stat().st_size

    delimiter = "\t" if file_path.suffix.lower() == ".tsv" else ","
    with open(file_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f, delimiter=delimiter)
        columns = [c.strip() for c in (reader.fieldnames or []) if c is not None]
        if not columns:
            raise ValueError("Dataset file has no header columns.")

        row_count = 0
        total_cells = 0
        missing_cells = 0
        col_numeric_hits: Dict[str, int] = {c: 0 for c in columns}
        col_non_empty: Dict[str, int] = {c: 0 for c in columns}
        target_values: set[str] = set()
        target_all_numeric = True

        for row in reader:
            row_count += 1
            if row_count <= max_scan_rows:
                for col in columns:
                    raw_val = row.get(col)
                    val = "" if raw_val is None else str(raw_val).strip()
                    total_cells += 1
                    if val == "" or val.lower() in {"na", "nan", "null", "none"}:
                        missing_cells += 1
                        continue
                    col_non_empty[col] += 1
                    is_num = _is_float_token(val)
                    if is_num:
                        col_numeric_hits[col] += 1
                    if target_column and col == target_column:
                        if len(target_values) <= 1000:
                            target_values.add(val)
                        if not is_num:
                            target_all_numeric = False

    numeric_cols: List[str] = []
    categorical_cols: List[str] = []
    for col in columns:
        non_empty = col_non_empty[col]
        if non_empty > 0 and (col_numeric_hits[col] / non_empty) >= 0.95:
            numeric_cols.append(col)
        else:
            categorical_cols.append(col)

    inferred_problem = TabularProblemType.AUTO
    target_unique: Optional[int] = None
    if target_column:
        if target_column not in columns:
            raise ValueError(
                f"Target column '{target_column}' not found in dataset columns: {columns[:20]}"
            )
        target_unique = len(target_values)
        if target_unique == 2:
            inferred_problem = TabularProblemType.BINARY
        elif not target_all_numeric or (target_unique <= 20 and all(v.lstrip("-").isdigit() for v in target_values)):
            inferred_problem = TabularProblemType.MULTICLASS
        else:
            inferred_problem = TabularProblemType.REGRESSION

    feature_count = max(0, len(columns) - (1 if target_column else 0))
    ineligibility: List[str] = []
    if row_count == 0:
        ineligibility.append("Dataset contains zero rows.")
    if row_count > TABPFN_MAX_ROWS:
        ineligibility.append(f"Row count {row_count} exceeds TabPFN bound ({TABPFN_MAX_ROWS}).")
    if feature_count > TABPFN_MAX_FEATURES:
        ineligibility.append(f"Feature count {feature_count} exceeds TabPFN bound ({TABPFN_MAX_FEATURES}).")
    if (
        inferred_problem == TabularProblemType.MULTICLASS
        and target_unique is not None
        and target_unique > TABPFN_MAX_CLASSES
    ):
        ineligibility.append(
            f"Target class count {target_unique} exceeds TabPFN bound ({TABPFN_MAX_CLASSES})."
        )

    missing_ratio = round(missing_cells / total_cells, 4) if total_cells > 0 else 0.0
    return TabularDatasetProfile(
        dataset_path=relative_label,
        sha256=digest,
        file_size_bytes=file_size,
        row_count=row_count,
        column_count=len(columns),
        columns=columns,
        numeric_columns=numeric_cols,
        categorical_columns=categorical_cols,
        missing_cell_ratio=missing_ratio,
        target_column=target_column,
        target_unique_count=target_unique,
        inferred_problem_type=inferred_problem,
        tabpfn_eligible=len(ineligibility) == 0,
        tabpfn_ineligibility_reasons=ineligibility,
    )


class AtlasProfileDatasetTool(BaseTool):
    """Read-only workspace dataset profiler for ATLAS workflows."""

    def __init__(self, workspace_root: Optional[Path] = None):
        self.workspace_root = (workspace_root or _default_workspace_root()).resolve()
        super().__init__()

    @property
    def name(self) -> str:
        return "atlas_profile_dataset"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Profiles a tabular CSV/TSV dataset inside azark_workspace in strictly read-only mode. "
                "Extracts schema, SHA-256, row/column counts, missing ratio, inferred problem type, "
                "and TabPFN eligibility."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "dataset_path": {
                        "type": "string",
                        "description": "Relative path to CSV/TSV file inside azark_workspace.",
                    },
                    "target_column": {
                        "type": "string",
                        "description": "Optional target column name to infer task type.",
                    },
                },
                "required": ["dataset_path"],
                "additionalProperties": False,
            },
            output_schema={"type": "object"},
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
            permissions=["workspace:read"],
            timeout_seconds=30.0,
            resource_limits={"max_memory_mb": 256, "max_output_bytes": 65536},
            locality="local_offline",
            offline_capable=True,
            audit_behavior="ledger_all",
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        dataset_path = kwargs.get("dataset_path", "")
        target_column = kwargs.get("target_column")

        resolved, err = _resolve_bounded_path(self.workspace_root, dataset_path)
        if err or resolved is None:
            return ToolResult(success=False, data=None, evidence="PATH_BOUNDARY_VIOLATION", error_message=err)

        if not resolved.exists() or not resolved.is_file():
            return ToolResult(
                success=False,
                data=None,
                evidence="DATASET_NOT_FOUND",
                error_message=f"Dataset file not found: '{dataset_path}'.",
            )

        if resolved.suffix.lower() not in _SUPPORTED_EXTENSIONS:
            return ToolResult(
                success=False,
                data=None,
                evidence="UNSUPPORTED_FORMAT",
                error_message=f"Unsupported dataset format '{resolved.suffix}'. Supported: {sorted(_SUPPORTED_EXTENSIONS)}.",
            )

        try:
            profile = profile_csv_dataset(resolved, relative_label=dataset_path, target_column=target_column)
            _emit_atlas_event(
                ATLAS_EVENT_PROFILED,
                {
                    "dataset_path": profile.dataset_path,
                    "sha256": profile.sha256[:16],
                    "rows": profile.row_count,
                    "columns": profile.column_count,
                    "problem_type": profile.inferred_problem_type.value,
                    "tabpfn_eligible": profile.tabpfn_eligible,
                },
            )
            return ToolResult(
                success=True,
                data=profile.model_dump(mode="json"),
                evidence={"dataset_sha256": profile.sha256, "rows": profile.row_count, "cols": profile.column_count},
            )
        except Exception as exc:
            return ToolResult(success=False, data=None, evidence="PROFILE_ERROR", error_message=str(exc))


class AtlasRunExperimentTool(BaseTool):
    """
    Policy-gated, resource-governed tabular AutoML execution tool.
    Runs AutoGluon (and optional TabPFN adapter) inside an isolated, network-disabled
    Docker container (`azark-tabular-sandbox:v1`) with read-only dataset mount.
    """

    def __init__(
        self,
        workspace_root: Optional[Path] = None,
        governor: Optional[ResourceGovernor] = None,
        sandbox_image: str = DEFAULT_TABULAR_SANDBOX_IMAGE,
        docker_bin: Optional[str] = None,
    ):
        self.workspace_root = (workspace_root or _default_workspace_root()).resolve()
        self.governor = governor or ResourceGovernor()
        self.sandbox_image = sandbox_image
        self.docker_bin = docker_bin or shutil.which("docker") or "docker"
        super().__init__()

    @property
    def name(self) -> str:
        return "atlas_run_experiment"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Executes an isolated ATLAS AutoML experiment (AutoGluon CPU-first, optional TabPFN adapter) "
                "inside a hardened, network-disabled Docker sandbox. Requires PolicyGate human approval."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "dataset_path": {"type": "string"},
                    "target_column": {"type": "string"},
                    "experiment_id": {"type": "string"},
                    "problem_type": {"type": "string", "enum": ["auto", "binary", "multiclass", "regression"]},
                    "eval_metric": {"type": "string"},
                    "presets": {"type": "string"},
                    "time_limit_seconds": {"type": "integer"},
                    "engine_mode": {
                        "type": "string",
                        "enum": ["autogluon_cpu", "autogluon_tabpfn_hybrid", "tabpfn_fast"],
                    },
                    "max_ram_mib": {"type": "integer"},
                    "allow_gpu": {"type": "boolean"},
                    "tabpfn_license_acknowledged": {"type": "boolean"},
                },
                "required": ["dataset_path", "target_column"],
                "additionalProperties": False,
            },
            output_schema={"type": "object"},
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True,
            permissions=["workspace:read", "artifacts:write", "sandbox:tabular_exec"],
            timeout_seconds=1860.0,
            resource_limits={"max_memory_mb": 6144, "max_output_bytes": 131072},
            locality="local_offline",
            offline_capable=True,
            audit_behavior="ledger_all",
        )

    def build_docker_command(
        self,
        *,
        dataset_host_path: Path,
        artifact_host_dir: Path,
        spec: AtlasExperimentSpec,
        cpu_threads: int,
    ) -> List[str]:
        """Constructs a hardened, zero-trust Docker run invocation for the tabular runner."""
        container_name = f"azark-atlas-{spec.experiment_id[:24]}-{uuid4().hex[:6]}"
        mem_arg = f"{spec.max_ram_mib}m"
        shm_mib = max(256, min(1024, spec.max_ram_mib // 4))

        cmd = [
            self.docker_bin,
            "run",
            "--rm",
            "--name",
            container_name,
            "--user",
            "1000:1000",
            "--network",
            "none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--pids-limit",
            "256",
            "--memory",
            mem_arg,
            "--cpus",
            str(spec.cpu_limit),
            "--shm-size",
            f"{shm_mib}m",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=1024m,uid=1000,gid=1000,mode=1777",
            "--tmpfs",
            "/home/agent:rw,noexec,nosuid,size=256m,uid=1000,gid=1000,mode=1777",
            "-v",
            f"{dataset_host_path}:/data/input/{dataset_host_path.name}:ro{',Z' if Path('/sys/fs/selinux/enforce').exists() else ''}",
            "-v",
            f"{artifact_host_dir}:/artifacts:rw{',Z' if Path('/sys/fs/selinux/enforce').exists() else ''}",
            "-e",
            "HOME=/home/agent",
            "-e",
            "TMPDIR=/tmp",
            "-e",
            f"OMP_NUM_THREADS={cpu_threads}",
            "-e",
            "AZARK_LLM_GATEWAY_POLICY=airllm_only",
            "-e",
            "AZARK_DIRECT_DB_ACCESS=denied",
            "-e",
            "TABPFN_MODEL_CACHE_DIR=/opt/tabpfn_cache",
            "-e",
            "TABPFN_DISABLE_TELEMETRY=1",
            "--label",
            "azark.managed=true",
            "--label",
            "azark.subsystem=atlas_tabular_sandbox",
            "--label",
            f"azark.experiment_id={spec.experiment_id}",
        ]
        tabpfn_cache_dir = (Path(__file__).resolve().parents[2] / "azark_data" / "tabpfn_cache").resolve()
        if tabpfn_cache_dir.exists():
            sel_shared = ",z" if Path("/sys/fs/selinux/enforce").exists() else ""
            cmd.extend(["-v", f"{tabpfn_cache_dir}:/opt/tabpfn_cache:ro{sel_shared}"])
        if spec.allow_gpu:
            cmd.extend(["--gpus", "all"])
        cmd.extend([self.sandbox_image, "/artifacts/spec.json", f"/data/input/{dataset_host_path.name}"])
        return cmd

    def _inspect_sandbox_image(self) -> Tuple[Optional[str], Optional[str]]:
        if not shutil.which(self.docker_bin) and not Path(self.docker_bin).exists():
            return None, "Docker CLI is not installed or not in PATH."
        try:
            proc = subprocess.run(
                [self.docker_bin, "image", "inspect", self.sandbox_image, "--format", "{{.Id}}"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None, f"Tabular sandbox image '{self.sandbox_image}' is not built locally."
            return proc.stdout.strip(), None
        except Exception as exc:
            return None, f"Docker image inspection failed: {exc}"

    def _run(self, **kwargs: Any) -> ToolResult:
        t0 = time.perf_counter()
        try:
            spec = AtlasExperimentSpec(**kwargs)
        except Exception as exc:
            return ToolResult(success=False, data=None, evidence="INVALID_EXPERIMENT_SPEC", error_message=str(exc))

        resolved_ds, path_err = _resolve_bounded_path(self.workspace_root, spec.dataset_path)
        if path_err or resolved_ds is None:
            return ToolResult(success=False, data=None, evidence="PATH_BOUNDARY_VIOLATION", error_message=path_err)
        if not resolved_ds.exists() or not resolved_ds.is_file():
            return ToolResult(
                success=False,
                data=None,
                evidence="DATASET_NOT_FOUND",
                error_message=f"Dataset not found: '{spec.dataset_path}'.",
            )

        try:
            profile = profile_csv_dataset(
                resolved_ds,
                relative_label=spec.dataset_path,
                target_column=spec.target_column,
            )
        except Exception as exc:
            return ToolResult(success=False, data=None, evidence="PROFILE_ERROR", error_message=str(exc))

        uses_tabpfn = spec.engine_mode in (
            AtlasEngineMode.TABPFN_FAST,
            AtlasEngineMode.AUTOGLUON_TABPFN_HYBRID,
        )
        if uses_tabpfn:
            if not spec.tabpfn_license_acknowledged:
                return ToolResult(
                    success=False,
                    data=None,
                    evidence="TABPFN_LICENSE_REQUIRED",
                    error_message=(
                        "TabPFN adapter requires explicit tabpfn_license_acknowledged=True before execution."
                    ),
                )
            if not profile.tabpfn_eligible:
                return ToolResult(
                    success=False,
                    data=profile.model_dump(mode="json"),
                    evidence="TABPFN_INELIGIBLE_DATASET",
                    error_message=(
                        "Dataset is outside TabPFN bounds: " + "; ".join(profile.tabpfn_ineligibility_reasons)
                    ),
                )

        # Enforce live ResourceGovernor budget before container launch
        budget = self.governor.evaluate_tabular_budget(
            required_ram_mib=spec.max_ram_mib,
            require_gpu=spec.allow_gpu,
        )
        if not budget.allowed:
            rejected = AtlasExperimentResult(
                experiment_id=spec.experiment_id,
                status=AtlasExperimentStatus.REJECTED_RESOURCE,
                engine_mode=spec.engine_mode,
                dataset_profile=profile,
                hardware_snapshot=budget.snapshot.model_dump(mode="json"),
                error_message=budget.reason,
            )
            return ToolResult(
                success=False,
                data=rejected.model_dump(mode="json"),
                evidence="RESOURCE_BUDGET_EXCEEDED",
                error_message=budget.reason,
            )

        # Verify sandbox image exists locally (fail closed — zero mock fallback)
        image_id, img_err = self._inspect_sandbox_image()
        if img_err or not image_id:
            return ToolResult(
                success=False,
                data=None,
                evidence="SANDBOX_IMAGE_MISSING",
                error_message=img_err,
            )

        artifact_dir = (self.workspace_root / "artifacts" / "atlas" / spec.experiment_id).resolve()
        if not artifact_dir.is_relative_to(self.workspace_root):
            return ToolResult(
                success=False,
                data=None,
                evidence="PATH_BOUNDARY_VIOLATION",
                error_message="Artifact directory escaped workspace root.",
            )
        artifact_dir.mkdir(parents=True, exist_ok=True)
        # Ensure container uid 1000 can write output artifacts cleanly
        try:
            os.chmod(artifact_dir, 0o777)
        except OSError:
            pass

        spec_payload = spec.model_dump(mode="json")
        if spec.problem_type == TabularProblemType.AUTO and profile.inferred_problem_type != TabularProblemType.AUTO:
            spec_payload["resolved_problem_type"] = profile.inferred_problem_type.value
        else:
            spec_payload["resolved_problem_type"] = spec.problem_type.value
        spec_payload["dataset_sha256"] = profile.sha256

        spec_file = artifact_dir / "spec.json"
        spec_file.write_text(json.dumps(spec_payload, indent=2), encoding="utf-8")

        cmd = self.build_docker_command(
            dataset_host_path=resolved_ds,
            artifact_host_dir=artifact_dir,
            spec=spec,
            cpu_threads=budget.recommended_cpu_threads,
        )

        _emit_atlas_event(
            ATLAS_EVENT_STARTED,
            {
                "experiment_id": spec.experiment_id,
                "dataset_path": spec.dataset_path,
                "target_column": spec.target_column,
                "engine_mode": spec.engine_mode.value,
                "max_ram_mib": spec.max_ram_mib,
                "time_limit_seconds": spec.time_limit_seconds,
            },
        )
        try:
            proc = subprocess.run(
                cmd,
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=spec.time_limit_seconds + 180,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(
                success=False,
                data=None,
                evidence="SANDBOX_TIMEOUT",
                error_message=f"ATLAS sandbox container exceeded timeout ({spec.time_limit_seconds + 180}s).",
            )

        elapsed = round(time.perf_counter() - t0, 3)
        manifest_path = artifact_dir / "manifest.json"
        if proc.returncode != 0 or not manifest_path.exists():
            err_tail = (proc.stderr or proc.stdout or "Container exited without manifest.json").strip()[-1000:]
            failed = AtlasExperimentResult(
                experiment_id=spec.experiment_id,
                status=AtlasExperimentStatus.FAILED,
                engine_mode=spec.engine_mode,
                dataset_profile=profile,
                artifact_dir=str(artifact_dir.relative_to(self.workspace_root)),
                execution_seconds=elapsed,
                hardware_snapshot=budget.snapshot.model_dump(mode="json"),
                error_message=err_tail,
            )
            _emit_atlas_event(
                ATLAS_EVENT_FAILED,
                {
                    "experiment_id": spec.experiment_id,
                    "engine_mode": spec.engine_mode.value,
                    "error": err_tail[:300],
                    "execution_seconds": elapsed,
                },
            )
            return ToolResult(
                success=False,
                data=failed.model_dump(mode="json"),
                evidence={"exit_code": proc.returncode, "image_id": image_id},
                error_message=err_tail,
            )

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        leaderboard = [
            ModelLeaderboardEntry(**entry) for entry in manifest.get("leaderboard", [])
        ]
        result = AtlasExperimentResult(
            experiment_id=spec.experiment_id,
            status=AtlasExperimentStatus.COMPLETED,
            engine_mode=spec.engine_mode,
            dataset_profile=profile,
            best_model=manifest.get("best_model"),
            best_score=manifest.get("best_score"),
            eval_metric=manifest.get("eval_metric"),
            leaderboard=leaderboard,
            artifact_dir=str(artifact_dir.relative_to(self.workspace_root)),
            manifest_path=str(manifest_path.relative_to(self.workspace_root)),
            execution_seconds=elapsed,
            hardware_snapshot=budget.snapshot.model_dump(mode="json"),
        )
        _emit_atlas_event(
            ATLAS_EVENT_COMPLETED,
            {
                "experiment_id": spec.experiment_id,
                "engine_mode": spec.engine_mode.value,
                "best_model": result.best_model,
                "best_score": result.best_score,
                "eval_metric": result.eval_metric,
                "models_evaluated": len(result.leaderboard),
                "execution_seconds": elapsed,
                "manifest_path": result.manifest_path,
            },
        )
        return ToolResult(
            success=True,
            data=result.model_dump(mode="json"),
            evidence={
                "image_id": image_id,
                "experiment_id": spec.experiment_id,
                "best_model": result.best_model,
                "best_score": result.best_score,
                "manifest_path": result.manifest_path,
            },
        )


class AtlasSummarizeArtifactTool(BaseTool):
    """
    Read-only artifact reader that extracts provenance-tagged experiment summaries
    for Model Gateway explanations or explicit ControlledMemoryPromoter submission.
    """

    def __init__(self, workspace_root: Optional[Path] = None):
        self.workspace_root = (workspace_root or _default_workspace_root()).resolve()
        super().__init__()

    @property
    def name(self) -> str:
        return "atlas_summarize_artifact"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Reads an ATLAS experiment manifest and leaderboard from azark_workspace/artifacts/atlas/<experiment_id> "
                "and returns a compact provenance summary suitable for explanation or controlled memory promotion."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "experiment_id": {"type": "string"},
                },
                "required": ["experiment_id"],
                "additionalProperties": False,
            },
            output_schema={"type": "object"},
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
            permissions=["workspace:read"],
            timeout_seconds=15.0,
            resource_limits={"max_memory_mb": 128, "max_output_bytes": 65536},
            locality="local_offline",
            offline_capable=True,
            audit_behavior="ledger_all",
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        exp_id = str(kwargs.get("experiment_id", "")).strip()
        if not exp_id:
            return ToolResult(success=False, data=None, evidence="INVALID_ID", error_message="experiment_id is required.")

        rel = f"artifacts/atlas/{exp_id}/manifest.json"
        manifest_path, err = _resolve_bounded_path(self.workspace_root, rel)
        if err or manifest_path is None:
            return ToolResult(success=False, data=None, evidence="PATH_BOUNDARY_VIOLATION", error_message=err)

        if not manifest_path.exists():
            return ToolResult(
                success=False,
                data=None,
                evidence="ARTIFACT_NOT_FOUND",
                error_message=f"No ATLAS manifest found for experiment '{exp_id}'.",
            )

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        top_models = manifest.get("leaderboard", [])[:5]
        summary_text = (
            f"ATLAS experiment '{exp_id}' ({manifest.get('engine_mode', 'unknown')}) on "
            f"target '{manifest.get('target_column')}' achieved best model '{manifest.get('best_model')}' "
            f"with {manifest.get('eval_metric')}={manifest.get('best_score')}."
        )
        payload = {
            "experiment_id": exp_id,
            "summary": summary_text,
            "best_model": manifest.get("best_model"),
            "best_score": manifest.get("best_score"),
            "eval_metric": manifest.get("eval_metric"),
            "top_models": top_models,
            "provenance": {
                "source_type": "atlas_experiment_artifact",
                "source_ref": rel,
                "dataset_sha256": manifest.get("dataset_sha256"),
                "completed_at": manifest.get("completed_at"),
            },
        }
        return ToolResult(
            success=True,
            data=payload,
            evidence={"manifest_path": rel, "models_evaluated": len(manifest.get("leaderboard", []))},
        )
