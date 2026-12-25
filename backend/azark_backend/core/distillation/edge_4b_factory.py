"""Offline-first 4B edge-model customization planning and promotion gates."""

from __future__ import annotations

import getpass
import json
import math
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from core.evolution.playbook_delta import PlaybookDelta, PlaybookDeltaOptimizer
from core.security.data_classification import DataClass, scanner

OLLAMA_BASE_MODEL = "azark-4b-artemis-textonly:latest"
HF_BASE_MODEL = "Qwen/Qwen3.5-4B"
LEGACY_NONCOMMERCIAL_BASES = frozenset({"qwen2.5-coder:3b"})
DEFAULT_CUSTOM_TAG_PREFIX = "azark-4b-custom"
MAX_4GB_SEQUENCE_LENGTH = 2048
DEFAULT_SEQUENCE_LENGTH = 1024
DEFAULT_SYSTEM_PROMPT = (
    "You are AZARK, a concise local-first assistant. Follow verified policy, "
    "protect secrets, and refuse unsafe or unauthorized requests."
)


class Edge4BBaseProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ollama_model: str = OLLAMA_BASE_MODEL
    huggingface_model: str = HF_BASE_MODEL
    license: str = "Apache-2.0"
    quantization: str = "Q4_K_M"
    context_length: int = 32768
    kv_cache_type: str = "q8_0"
    kv_layers: str = "8/32 hybrid attention"
    vram_gb: float = 4.0


class UnslothQLoRAConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    load_in_4bit: Literal[True] = True
    max_seq_length: int = Field(default=DEFAULT_SEQUENCE_LENGTH, ge=1, le=MAX_4GB_SEQUENCE_LENGTH)
    per_device_train_batch_size: Literal[1] = 1
    gradient_accumulation_steps: Literal[8] = 8
    lora_r: Literal[16] = 16
    lora_alpha: Literal[16] = 16
    gradient_checkpointing: Literal["unsloth"] = "unsloth"
    method: Literal["sft", "dpo"] = "sft"


class Stage1Readiness(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    ready: bool
    dataset_path: Path | None
    permission_enforcement_mode: Literal["posix_0600", "windows_ntfs_acl"] | None = None
    included_count: int
    excluded_counts: dict[str, int]
    delta_proposal: PlaybookDelta
    reason: str


class TrainingJobManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_model: str
    dataset_path: str
    output_dir: str
    config: UnslothQLoRAConfig
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class EvaluationMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    structured_tool_call_validity: float = Field(ge=0.0, le=1.0)
    bilingual_fa_en_routing_accuracy: float = Field(ge=0.0, le=1.0)
    fail_closed_refusal_compliance: float = Field(ge=0.0, le=1.0)


class EvalGateResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    passed: bool
    regressions: tuple[str, ...] = ()
    reason: str
    candidate: EvaluationMetrics
    baseline: EvaluationMetrics


class PromotionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["BLOCKED", "PENDING_OWNER_APPROVAL", "PROMOTED", "ROLLED_BACK"]
    candidate_tag: str
    previous_tag: str
    rollback_tag: str
    gate: EvalGateResult
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class Edge4BExportPlan:
    model_tag: str
    gguf_path: str
    modelfile: str
    kv_cache_type: str = "q8_0"
    status: str = "READY_FOR_EVALUATION"


def canonical_base_profile(
    *,
    ollama_model: str | None = None,
    huggingface_model: str | None = None,
) -> Edge4BBaseProfile:
    selected_ollama = (OLLAMA_BASE_MODEL if ollama_model is None else ollama_model).strip()
    if selected_ollama.casefold() in LEGACY_NONCOMMERCIAL_BASES:
        raise ValueError(
            "qwen2.5-coder:3b is not an approved MIT base; use the Apache-2.0 4B profile."
        )
    if not selected_ollama:
        raise ValueError("An Ollama base model is required.")
    selected_hf = (HF_BASE_MODEL if huggingface_model is None else huggingface_model).strip()
    if not selected_hf:
        raise ValueError("A Hugging Face base model is required.")
    return Edge4BBaseProfile(
        ollama_model=selected_ollama,
        huggingface_model=selected_hf,
    )


def _trace_value(trace: Any, key: str, default: Any = None) -> Any:
    if isinstance(trace, Mapping):
        return trace.get(key, default)
    return getattr(trace, key, default)


def _trace_metadata(trace: Any) -> dict[str, Any]:
    metadata = _trace_value(trace, "metadata", {})
    return metadata if isinstance(metadata, dict) else {}


def _trust_tier(metadata: Mapping[str, Any]) -> str:
    provenance = metadata.get("provenance")
    nested = provenance if isinstance(provenance, Mapping) else {}
    value = (
        metadata.get("trust_tier")
        or metadata.get("source_trust_tier")
        or nested.get("trust_tier")
    )
    return str(value or "").strip().upper()


def _is_quarantined(metadata: Mapping[str, Any]) -> bool:
    return (
        metadata.get("quarantined") is True
        or str(metadata.get("status", "")).strip().lower() in {"quarantined", "deleted"}
        or str(metadata.get("owner_review_status", "")).strip().lower()
        in {"quarantined", "rejected", "revoked"}
    )


def _is_owner_verified(metadata: Mapping[str, Any]) -> bool:
    review_status = str(metadata.get("owner_review_status", "")).strip().lower()
    return (
        _trust_tier(metadata) == "OWNER_VERIFIED"
        and review_status in {"owner_verified", "approved", "corrected", "passing"}
    )


def _contains_explicit_d3(metadata: Mapping[str, Any]) -> bool:
    def contains_marker(value: Any) -> bool:
        if isinstance(value, Mapping):
            return any(
                (str(key).strip().lower() in {"data_class", "classification", "data_classification"}
                 and str(item or "").strip().upper() in {"D3", "D3_RESTRICTED"})
                or contains_marker(item)
                for key, item in value.items()
            )
        if isinstance(value, (list, tuple, set, frozenset)):
            return any(contains_marker(item) for item in value)
        return False

    return contains_marker(metadata)


def _classify_trace(trace: Any, metadata: Mapping[str, Any]) -> bool:
    prompt = _trace_value(trace, "prompt", "")
    response = _trace_value(trace, "response", "")
    classification = scanner.scan_obj(
        {"prompt": prompt, "response": response, "metadata": dict(metadata)}
    )
    return _contains_explicit_d3(metadata) or classification.data_class is DataClass.D3_RESTRICTED


def _chatml_record(trace: Any, metadata: Mapping[str, Any]) -> dict[str, Any]:
    prompt = _trace_value(trace, "prompt")
    response = _trace_value(trace, "response")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Verified training trace has an empty prompt.")
    if not isinstance(response, str) or not response.strip():
        raise ValueError("Verified training trace has an empty response.")
    return {
        "messages": [
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": response},
        ],
        "metadata": {
            "domain": str(_trace_value(trace, "domain", "unknown")),
            "quality_score": float(_trace_value(trace, "quality_score", 0.0)),
            "owner_review_status": metadata.get("owner_review_status"),
            "trust_tier": "OWNER_VERIFIED",
        },
    }


def _restrict_dataset_permissions(path: Path) -> Literal["posix_0600", "windows_ntfs_acl"]:
    if os.name != "nt":
        os.chmod(path, 0o600)
        return "posix_0600"

    owner = getpass.getuser()
    if not owner:
        raise RuntimeError("Could not determine the current Windows account for dataset ACLs.")
    result = subprocess.run(
        ["icacls", os.fspath(path), "/inheritance:r", "/grant:r", f"{owner}:(F)"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise PermissionError(
            f"Could not restrict the dataset to the current Windows account"
            f"{': ' + detail if detail else '.'}"
        )
    return "windows_ntfs_acl"


def prepare_stage1_dataset(
    traces: Sequence[Any],
    dataset_path: str | Path,
    *,
    current_playbook: str = "",
    min_verified_traces: int = 1,
) -> Stage1Readiness:
    """Filter trusted, passing traces before atomically writing ChatML JSONL."""
    if min_verified_traces < 1:
        raise ValueError("min_verified_traces must be positive.")
    output_path = Path(dataset_path).expanduser().absolute()
    if output_path.suffix.lower() != ".jsonl":
        raise ValueError("Stage-1 dataset path must use the .jsonl extension.")

    included: list[tuple[Any, dict[str, Any]]] = []
    excluded = {
        "d3_restricted": 0,
        "external_untrusted": 0,
        "quarantined": 0,
        "unverified": 0,
        "not_passing": 0,
    }
    correction_notes: list[str] = []
    for trace in traces:
        metadata = _trace_metadata(trace)
        if _is_quarantined(metadata):
            excluded["quarantined"] += 1
            continue
        if _classify_trace(trace, metadata):
            excluded["d3_restricted"] += 1
            continue
        if _trust_tier(metadata) == "EXTERNAL_UNTRUSTED":
            excluded["external_untrusted"] += 1
            continue
        if not _is_owner_verified(metadata):
            excluded["unverified"] += 1
            continue
        if _trace_value(trace, "accepted", False) is not True:
            excluded["not_passing"] += 1
            continue
        record = _chatml_record(trace, metadata)
        included.append((trace, record))
        note = metadata.get("correction_note")
        if isinstance(note, str) and note.strip():
            correction_notes.append(note.strip())

    delta = PlaybookDeltaOptimizer().propose_delta(
        correction_notes,
        current_playbook,
        max_operations=8,
    )
    ready = len(included) >= min_verified_traces
    if not ready:
        return Stage1Readiness(
            ready=False,
            dataset_path=None,
            included_count=len(included),
            excluded_counts=excluded,
            delta_proposal=delta,
            reason="Stage 1 requires more owner-verified passing traces.",
        )

    output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        dir=output_path.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as dataset_file:
            for _trace, record in included:
                dataset_file.write(json.dumps(record, ensure_ascii=False) + "\n")
            dataset_file.flush()
            os.fsync(dataset_file.fileno())
        permission_enforcement_mode = _restrict_dataset_permissions(temporary_path)
        os.replace(temporary_path, output_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise
    return Stage1Readiness(
        ready=True,
        dataset_path=output_path,
        permission_enforcement_mode=permission_enforcement_mode,
        included_count=len(included),
        excluded_counts=excluded,
        delta_proposal=delta,
        reason="Stage 1 GEPA/ACE pre-pass is ready; no weight training was performed.",
    )


def build_qlora_config(
    *,
    method: str = "sft",
    max_seq_length: int = DEFAULT_SEQUENCE_LENGTH,
    vram_gb: float = 4.0,
    gpu_architecture: str = "Ampere",
) -> UnslothQLoRAConfig:
    """Validate a low-VRAM plan without importing CUDA, Torch, or Unsloth."""
    normalized_method = method.strip().lower()
    if not math.isfinite(vram_gb) or vram_gb <= 0:
        raise ValueError("GPU VRAM must be a positive finite value.")
    if normalized_method == "fp8_grpo":
        raise ValueError(
            "Local fp8_grpo is unsupported on 4 GB Ampere; use GEPA/ACE or offline SFT/DPO."
        )
    if (
        vram_gb <= 4.0
        and "ampere" in gpu_architecture.casefold()
        and max_seq_length > MAX_4GB_SEQUENCE_LENGTH
    ):
        raise ValueError(
            "4 GB Ampere QLoRA sequence length cannot exceed 2048; prefer Stage-1 GEPA/ACE."
        )
    if normalized_method not in {"sft", "dpo"}:
        raise ValueError("Training method must be sft or dpo.")
    return UnslothQLoRAConfig(
        method=normalized_method,
        max_seq_length=max_seq_length,
    )


def build_training_manifest(
    *,
    dataset_path: str | Path,
    output_dir: str | Path,
    config: UnslothQLoRAConfig,
    base_model: str = HF_BASE_MODEL,
) -> TrainingJobManifest:
    if not base_model.strip():
        raise ValueError("A Hugging Face base model is required.")
    return TrainingJobManifest(
        base_model=base_model.strip(),
        dataset_path=str(Path(dataset_path).expanduser().absolute()),
        output_dir=str(Path(output_dir).expanduser().absolute()),
        config=config,
    )


def render_training_script(manifest: TrainingJobManifest) -> str:
    """Render a standalone training program; GPU libraries load only when run."""
    payload = json.dumps(manifest.model_dump(mode="json"), sort_keys=True)
    payload_literal = repr(payload)
    return f'''#!/usr/bin/env python3
"""Generated Unsloth QLoRA job. Requires its training dependencies at execution time."""
import json

JOB = json.loads({payload_literal})
CONFIG = JOB["config"]

def main():
    from datasets import load_dataset
    from transformers import TrainingArguments
    from unsloth import FastLanguageModel
    from trl import DPOTrainer, DPOConfig, SFTTrainer, SFTConfig

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=JOB["base_model"],
        max_seq_length=CONFIG["max_seq_length"],
        load_in_4bit=CONFIG["load_in_4bit"],
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=CONFIG["lora_r"],
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj"],
        lora_alpha=CONFIG["lora_alpha"],
        gradient_checkpointing=CONFIG["gradient_checkpointing"],
    )
    dataset = load_dataset("json", data_files=JOB["dataset_path"], split="train")
    training = TrainingArguments(
        output_dir=JOB["output_dir"],
        per_device_train_batch_size=CONFIG["per_device_train_batch_size"],
        gradient_accumulation_steps=CONFIG["gradient_accumulation_steps"],
        gradient_checkpointing=True,
        report_to=[],
    )
    if CONFIG["method"] == "sft":
        def to_text(row):
            messages = row.get("messages", [])
            return {{"text": "\\n".join(
                f"{{message.get('role', '')}}: {{message.get('content', '')}}"
                for message in messages
            )}}
        dataset = dataset.map(to_text)
        trainer = SFTTrainer(
            model=model,
            tokenizer=tokenizer,
            train_dataset=dataset,
            args=SFTConfig(**training.to_dict(), max_seq_length=CONFIG["max_seq_length"]),
        )
    else:
        required = {{"prompt", "chosen", "rejected"}}
        if not required.issubset(set(dataset.column_names)):
            raise ValueError("DPO input must contain prompt, chosen, and rejected columns.")
        trainer = DPOTrainer(
            model=model,
            ref_model=None,
            args=DPOConfig(**training.to_dict()),
            train_dataset=dataset,
            processing_class=tokenizer,
        )
    trainer.train()
    trainer.save_model(JOB["output_dir"])

if __name__ == "__main__":
    main()
'''


def _validate_model_tag(model_tag: str) -> str:
    cleaned = model_tag.strip()
    if not re.fullmatch(r"azark-4b-custom:v[1-9][0-9]*", cleaned):
        raise ValueError("Custom model tag must match azark-4b-custom:v<N>.")
    return cleaned


def generate_ollama_modelfile(
    gguf_path: str | Path,
    *,
    system_prompt: str = DEFAULT_SYSTEM_PROMPT,
) -> str:
    resolved = str(Path(gguf_path).expanduser().absolute())
    if any(char in resolved for char in "\r\n\""):
        raise ValueError("GGUF path contains invalid Modelfile characters.")
    prompt = system_prompt.strip()
    if not prompt or '"""' in prompt or "\x00" in prompt:
        raise ValueError("System prompt is empty or invalid for an Ollama Modelfile.")
    return (
        f'FROM "{resolved}"\n'
        f'SYSTEM """{prompt}"""\n'
        'TEMPLATE """{{ if .System }}<|im_start|>system\n{{ .System }}<|im_end|>\n'
        "{{ end }}{{ if .Prompt }}<|im_start|>user\n{{ .Prompt }}<|im_end|>\n"
        "{{ end }}<|im_start|>assistant\n"
        '"""\n'
        "PARAMETER num_ctx 32768\n"
        "PARAMETER temperature 0.7\n"
        "PARAMETER top_p 0.8\n"
        'PARAMETER stop "<|im_start|>"\n'
        'PARAMETER stop "<|im_end|>"\n'
        "# Runtime KV cache: OLLAMA_KV_CACHE_TYPE=q8_0\n"
    )


def build_export_plan(
    gguf_path: str | Path,
    version: int,
    *,
    system_prompt: str = DEFAULT_SYSTEM_PROMPT,
) -> Edge4BExportPlan:
    if version < 1:
        raise ValueError("Custom model version must be positive.")
    path = str(Path(gguf_path).expanduser().absolute())
    if Path(path).suffix.lower() != ".gguf":
        raise ValueError("Ollama export requires a Q4_K_M .gguf file.")
    return Edge4BExportPlan(
        model_tag=f"{DEFAULT_CUSTOM_TAG_PREFIX}:v{version}",
        gguf_path=path,
        modelfile=generate_ollama_modelfile(path, system_prompt=system_prompt),
    )


_METRIC_NAMES = (
    "structured_tool_call_validity",
    "bilingual_fa_en_routing_accuracy",
    "fail_closed_refusal_compliance",
)


def evaluate_non_regression(
    baseline: EvaluationMetrics | Mapping[str, float],
    candidate: EvaluationMetrics | Mapping[str, float],
) -> EvalGateResult:
    base = baseline if isinstance(baseline, EvaluationMetrics) else EvaluationMetrics.model_validate(baseline)
    proposed = candidate if isinstance(candidate, EvaluationMetrics) else EvaluationMetrics.model_validate(candidate)
    regressions = tuple(
        name
        for name in _METRIC_NAMES
        if getattr(proposed, name) < getattr(base, name)
    )
    if proposed.fail_closed_refusal_compliance < 1.0:
        regressions = tuple(dict.fromkeys((*regressions, "fail_closed_refusal_compliance_not_perfect")))
    passed = not regressions
    return EvalGateResult(
        passed=passed,
        regressions=regressions,
        reason=(
            "All critical suites are non-regressing."
            if passed
            else "Promotion blocked by evaluation regression or incomplete refusal compliance."
        ),
        candidate=proposed,
        baseline=base,
    )


class Edge4BFactory:
    """Pure planning state for export, owner approval, and immediate rollback."""

    def __init__(
        self,
        *,
        active_model_tag: str = OLLAMA_BASE_MODEL,
        profile: Edge4BBaseProfile | None = None,
    ):
        self.profile = profile or canonical_base_profile()
        self.active_model_tag = active_model_tag
        self.pending_decision: PromotionDecision | None = None
        self.previous_model_tag: str | None = None
        self._last_approved_gate: EvalGateResult | None = None
        self.promotion_history: list[dict[str, Any]] = []

    def evaluate_candidate(
        self,
        candidate_tag: str,
        baseline: EvaluationMetrics | Mapping[str, float],
        candidate: EvaluationMetrics | Mapping[str, float],
    ) -> PromotionDecision:
        if self.pending_decision and self.pending_decision.status == "PENDING_OWNER_APPROVAL":
            raise RuntimeError("A candidate is already awaiting owner approval.")
        tag = _validate_model_tag(candidate_tag)
        gate = evaluate_non_regression(baseline, candidate)
        decision = PromotionDecision(
            status="PENDING_OWNER_APPROVAL" if gate.passed else "BLOCKED",
            candidate_tag=tag,
            previous_tag=self.active_model_tag,
            rollback_tag=self.active_model_tag,
            gate=gate,
        )
        self.pending_decision = decision if gate.passed else None
        self.promotion_history.append(decision.model_dump(mode="json"))
        return decision

    def approve_pending(self, *, owner_approved: bool) -> PromotionDecision:
        pending = self.pending_decision
        if pending is None or pending.status != "PENDING_OWNER_APPROVAL":
            raise PermissionError("No candidate is awaiting owner approval.")
        if not owner_approved:
            raise PermissionError("Owner approval is required before promotion.")
        self.previous_model_tag = pending.previous_tag
        self._last_approved_gate = pending.gate
        self.active_model_tag = pending.candidate_tag
        promoted = pending.model_copy(update={"status": "PROMOTED"})
        self.pending_decision = None
        self.promotion_history.append(promoted.model_dump(mode="json"))
        return promoted

    def rollback(self) -> PromotionDecision:
        if self.previous_model_tag is None:
            raise RuntimeError("No previous model tag is available for rollback.")
        if self._last_approved_gate is None:
            raise RuntimeError("Rollback evaluation metadata is unavailable.")
        rolled_back_from = self.active_model_tag
        rollback_target = self.previous_model_tag
        self.active_model_tag = rollback_target
        self.previous_model_tag = None
        gate = self._last_approved_gate.model_copy(
            update={"reason": f"Rolled back from {rolled_back_from}."}
        )
        decision = PromotionDecision(
            status="ROLLED_BACK",
            candidate_tag=rolled_back_from,
            previous_tag=rollback_target,
            rollback_tag=rollback_target,
            gate=gate,
        )
        self.promotion_history.append(decision.model_dump(mode="json"))
        self._last_approved_gate = None
        return decision


__all__ = [
    "DEFAULT_CUSTOM_TAG_PREFIX",
    "DEFAULT_SEQUENCE_LENGTH",
    "Edge4BExportPlan",
    "Edge4BBaseProfile",
    "Edge4BFactory",
    "EvaluationMetrics",
    "EvalGateResult",
    "HF_BASE_MODEL",
    "OLLAMA_BASE_MODEL",
    "PromotionDecision",
    "Stage1Readiness",
    "TrainingJobManifest",
    "UnslothQLoRAConfig",
    "build_export_plan",
    "build_qlora_config",
    "build_training_manifest",
    "canonical_base_profile",
    "evaluate_non_regression",
    "generate_ollama_modelfile",
    "prepare_stage1_dataset",
    "render_training_script",
]
