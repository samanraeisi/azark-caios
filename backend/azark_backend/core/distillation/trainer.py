from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

from pydantic import BaseModel, Field

from core.distillation.store import DistillationStore
from core.llm.gpu_arbiter import GPUResourceArbiter, terminate_stray_airllm_workers
from core.memory.database_config import docker_dbs_enabled, postgres_dsn_from_env

logger = logging.getLogger("AZARK.Distillation.Trainer")

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_BASE_MODEL = str(REPOSITORY_ROOT / "models" / "Qwen3-1.7B")
DEFAULT_AIRLLM_PYTHON = str(REPOSITORY_ROOT / "runtime" / "airllm" / ".venv" / "bin" / "python")
DEFAULT_CONVERTER = str(REPOSITORY_ROOT / "runtime" / "llama.cpp" / "convert_hf_to_gguf.py")
DEFAULT_DATA_DIR = Path.home() / ".local/share/azark-core/distillation"
EMPLOYEE_ROLES = {
    "scribe": {"default_tag": "azark-scribe:v7", "domains": ["persian_chat"]},
    "operator": {"default_tag": "azark-operator:v8", "domains": ["tool_json"]},
    "engineer": {"default_tag": "azark-engineer:v7", "domains": ["code_debug", "security_guard"]},
    "core": {"default_tag": "azark-core:v1", "domains": ["all"]},
}
SUPPORTED_BASE_MODELS = (
    ("Qwen3-1.7B", DEFAULT_BASE_MODEL),
    ("Qwen3-0.6B", str(REPOSITORY_ROOT / "models" / "Qwen3-0.6B")),
)


class TrainingRunRequest(BaseModel):
    dataset_path: Optional[str] = None
    employee_role: Optional[str] = None
    domain: str = "all"
    base_model_path: str = DEFAULT_BASE_MODEL
    ollama_base_model: str = "qwen3:1.7b"
    student_tag: Optional[str] = None
    epochs: int = Field(default=3, ge=1)
    lora_r: int = Field(default=16, ge=1, le=64)
    max_seq_len: int = Field(default=512, ge=1, le=1024)
    dry_run: bool = False


class TrainingRunRecord(BaseModel):
    run_id: str
    status: str
    dataset_path: str
    base_model_path: str
    ollama_base_model: str
    student_tag: Optional[str] = None
    output_dir: str
    created_at: str
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    process_id: Optional[int] = None
    error: Optional[str] = None
    metrics: Optional[dict[str, Any]] = None


def _default_runtime_python() -> str:
    configured = os.getenv("AZARK_AIRLLM_PYTHON", "").strip()
    executable = configured or DEFAULT_AIRLLM_PYTHON
    absolute_path = os.path.abspath(os.path.expanduser(executable))
    if not os.path.isfile(absolute_path) or not os.access(absolute_path, os.X_OK):
        raise FileNotFoundError(
            f"AirLLM Python executable is unavailable or not executable: {absolute_path}"
        )
    return absolute_path


def _default_converter() -> str:
    configured_dir = os.getenv("AZARK_LLAMA_CPP_DIR", "").strip()
    converter = Path(configured_dir).expanduser() / "convert_hf_to_gguf.py" if configured_dir else Path(
        DEFAULT_CONVERTER
    )
    if not converter.is_file():
        raise FileNotFoundError(f"HF-to-GGUF converter does not exist: {converter}")
    return str(converter)


def _has_jsonl_records(path: Path) -> bool:
    if not path.is_file():
        return False
    with path.open(encoding="utf-8") as dataset_file:
        return any(line.strip() for line in dataset_file)


def _training_worker_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
    return environment


class StudentTrainerManager:
    def __init__(
        self,
        *,
        data_dir: Optional[Path] = None,
        store: Optional[DistillationStore] = None,
        arbiter: Optional[GPUResourceArbiter] = None,
    ) -> None:
        self.data_dir = Path(data_dir or DEFAULT_DATA_DIR).expanduser().absolute()
        self.runs_path = self.data_dir / "training_runs.json"
        self.models_dir = self.data_dir / "models"
        self.store = store
        self.arbiter = arbiter or GPUResourceArbiter()
        self._lock = threading.RLock()
        self._runs = self._load_runs()

    def _load_runs(self) -> dict[str, dict[str, Any]]:
        if not self.runs_path.exists():
            return {}
        decoded = json.loads(self.runs_path.read_text(encoding="utf-8"))
        if not isinstance(decoded, dict):
            raise ValueError(f"Training run registry must contain a JSON object: {self.runs_path}")
        return decoded

    def _persist_runs(self) -> None:
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix="training_runs.",
            suffix=".tmp",
            dir=self.data_dir,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as temporary_file:
                json.dump(self._runs, temporary_file, indent=2, sort_keys=True)
                temporary_file.write("\n")
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, self.runs_path)
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _training_domains(req: TrainingRunRequest) -> str | list[str]:
        role = EMPLOYEE_ROLES.get(req.employee_role) if req.employee_role else None
        if req.employee_role and role is None:
            raise ValueError(f"Unsupported employee role: {req.employee_role}")

        requested = [part.strip() for part in req.domain.split(",") if part.strip()]
        if not requested:
            raise ValueError("At least one training domain must be specified.")
        if "all" in requested:
            requested = ["all"]
        allowed = role["domains"] if role else ["all"]
        if requested == ["all"]:
            selected = allowed
        elif allowed != ["all"]:
            invalid = sorted(set(requested) - set(allowed))
            if invalid:
                raise ValueError(
                    f"Employee role {req.employee_role} cannot train on domains: {', '.join(invalid)}"
                )
            selected = requested
        else:
            selected = requested
        valid_domains = {"persian_chat", "tool_json", "code_debug", "security_guard", "all"}
        invalid_domains = sorted(set(selected) - valid_domains)
        if invalid_domains:
            raise ValueError(f"Unsupported training domains: {', '.join(invalid_domains)}")
        return "all" if selected == ["all"] else selected

    async def _resolve_dataset_async(self, req: TrainingRunRequest) -> Path:
        domains = self._training_domains(req)
        if req.dataset_path:
            path = Path(req.dataset_path).expanduser().absolute()
            if not path.is_file():
                raise FileNotFoundError(f"ChatML dataset does not exist: {path}")
            return path

        store = self.store
        if store is None:
            dsn = postgres_dsn_from_env() if docker_dbs_enabled() else None
            store = DistillationStore(dsn=dsn)
        current_loop = asyncio.get_running_loop()
        owner_loop = store.owning_loop
        owns_store = owner_loop is None
        if owns_store:
            await store.connect()
        elif owner_loop is not current_loop:
            raise RuntimeError("The distillation store is connected to a different event loop.")
        try:
            latest = store.latest_export_path
            if domains == "all" and latest:
                latest_path = Path(latest).expanduser()
                if _has_jsonl_records(latest_path):
                    return latest_path.absolute()
            exported, count = await store.export_chatml_jsonl(domain=domains)
            if count < 1:
                raise ValueError(
                    f"No accepted distillation traces are available to export for {domains}."
                )
            return exported.expanduser().absolute()
        finally:
            if owns_store:
                await store.disconnect()

    def _resolve_dataset(self, req: TrainingRunRequest) -> Path:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._resolve_dataset_async(req))
        raise RuntimeError("Use start_training_async() when resolving datasets from an active event loop.")

    def start_training(self, req: TrainingRunRequest) -> TrainingRunRecord:
        dataset_path = self._resolve_dataset(req)
        return self._start_training_with_dataset(req, dataset_path)

    async def start_training_async(self, req: TrainingRunRequest) -> TrainingRunRecord:
        dataset_path = await self._resolve_dataset_async(req)
        return await asyncio.to_thread(self._start_training_with_dataset, req, dataset_path)

    def _start_training_with_dataset(
        self,
        req: TrainingRunRequest,
        dataset_path: Path,
    ) -> TrainingRunRecord:
        python_path = _default_runtime_python()
        converter = _default_converter()
        run_id = uuid4().hex
        output_dir = self.models_dir / run_id
        role = EMPLOYEE_ROLES.get(req.employee_role) if req.employee_role else None
        if req.employee_role and role is None:
            raise ValueError(f"Unsupported employee role: {req.employee_role}")
        student_tag = (
            req.student_tag
            or (role["default_tag"] if role else None)
            or f"azark-qwen3-student:{run_id}"
        )
        record = TrainingRunRecord(
            run_id=run_id,
            status="starting",
            dataset_path=str(dataset_path),
            base_model_path=req.base_model_path,
            ollama_base_model=req.ollama_base_model,
            student_tag=(
                student_tag
                if req.employee_role or (req.student_tag and not req.dry_run)
                else req.student_tag
            ),
            output_dir=str(output_dir),
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        lease = None
        try:
            if not req.dry_run:
                lease = self.arbiter.acquire(
                    owner=f"distillation-trainer:{run_id}",
                    engine="airllm",
                    timeout_s=120.0,
                    evict_other=True,
                )
                terminate_stray_airllm_workers()
            command = [
                python_path,
                str(Path(__file__).with_name("trainer_worker.py")),
                "--dataset",
                str(dataset_path),
                "--output-dir",
                str(output_dir),
                "--base-model",
                req.base_model_path,
                "--ollama-base-model",
                req.ollama_base_model,
                "--epochs",
                str(req.epochs),
                "--lora-r",
                str(req.lora_r),
                "--lora-alpha",
                str(req.lora_r * 2),
                "--max-seq-len",
                str(req.max_seq_len),
                "--converter",
                converter,
            ]
            if req.student_tag or req.employee_role:
                command.extend(["--student-tag", student_tag])
            if req.dry_run:
                command.append("--dry-run")
            process = subprocess.Popen(
                command,
                cwd=Path(__file__).parents[3],
                env=_training_worker_environment(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
            record.status = "running"
            record.started_at = datetime.now(timezone.utc).isoformat()
            record.process_id = process.pid
            with self._lock:
                self._runs[run_id] = record.model_dump(mode="json")
                self._persist_runs()
            monitor = threading.Thread(
                target=self._monitor_run,
                args=(run_id, process, lease),
                name=f"distillation-trainer-{run_id[:8]}",
                daemon=True,
            )
            monitor.start()
            return record
        except Exception:
            if lease is not None:
                lease.release()
            raise

    def _monitor_run(self, run_id: str, process: subprocess.Popen[str], lease: Any) -> None:
        try:
            stderr = process.communicate()[1]
            with self._lock:
                run = self._runs.get(run_id)
                if run is None:
                    return
                run["completed_at"] = datetime.now(timezone.utc).isoformat()
                if process.returncode == 0:
                    run["status"] = "completed"
                    metrics_path = Path(run["output_dir"]) / "metrics.json"
                    if metrics_path.is_file():
                        run["metrics"] = json.loads(metrics_path.read_text(encoding="utf-8"))
                else:
                    run["status"] = "failed"
                    run["error"] = (stderr or f"Worker exited with status {process.returncode}").strip()[-4000:]
                self._persist_runs()
        except Exception:
            logger.exception("Could not persist completion for distillation run %s.", run_id)
        finally:
            if lease is not None:
                lease.release()

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(int(limit), 500))
        with self._lock:
            runs = sorted(
                self._runs.values(),
                key=lambda run: run.get("created_at", ""),
                reverse=True,
            )
            return [dict(run) for run in runs[:bounded_limit]]

    def get_run(self, run_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            run = self._runs.get(run_id)
            return dict(run) if run is not None else None

    def list_available_base_models(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "path": path, "available": Path(path).is_dir()}
            for name, path in SUPPORTED_BASE_MODELS
        ]


_student_trainer: Optional[StudentTrainerManager] = None
_student_trainer_lock = threading.Lock()


def get_student_trainer() -> StudentTrainerManager:
    global _student_trainer
    with _student_trainer_lock:
        if _student_trainer is None:
            _student_trainer = StudentTrainerManager()
        return _student_trainer
