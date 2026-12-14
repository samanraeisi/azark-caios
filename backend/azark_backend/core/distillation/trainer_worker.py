from __future__ import annotations

import argparse
import gc
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Sequence


REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_BASE_MODEL = str(REPOSITORY_ROOT / "models" / "Qwen3-1.7B")
DEFAULT_CONVERTER = str(REPOSITORY_ROOT / "runtime" / "llama.cpp" / "convert_hf_to_gguf.py")
MAX_SEQUENCE_LENGTH = 1024


class ThermalAbortError(RuntimeError):
    pass


def validate_chatml_dataset(dataset_path: Path) -> int:
    if not dataset_path.is_file():
        raise FileNotFoundError(f"ChatML dataset does not exist: {dataset_path}")

    record_count = 0
    with dataset_path.open(encoding="utf-8") as dataset_file:
        for line_number, raw_line in enumerate(dataset_file, start=1):
            if not raw_line.strip():
                continue
            try:
                record = json.loads(raw_line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON on dataset line {line_number}: {exc.msg}") from exc
            messages = record.get("messages") if isinstance(record, dict) else None
            if not isinstance(messages, list) or not messages:
                raise ValueError(f"Dataset line {line_number} must contain a non-empty messages list.")
            roles: list[str] = []
            for message in messages:
                if not isinstance(message, dict):
                    raise ValueError(f"Dataset line {line_number} contains a non-object message.")
                role = message.get("role")
                content = message.get("content")
                if role not in {"system", "user", "assistant"} or not isinstance(content, str) or not content:
                    raise ValueError(
                        f"Dataset line {line_number} messages require a supported role and non-empty content."
                    )
                roles.append(role)
            if "user" not in roles or "assistant" not in roles:
                raise ValueError(
                    f"Dataset line {line_number} must contain at least one user and one assistant message."
                )
            record_count += 1

    if record_count == 0:
        raise ValueError("ChatML dataset contains no training records.")
    return record_count


def generate_modelfile(gguf_path: Path) -> str:
    S = chr(60) + "|im_start|" + chr(62)
    E = chr(60) + "|im_end|" + chr(62)
    template = (
        "{{ if .System }}" + S + "system\n{{ .System }}" + E + "\n{{ end }}"
        "{{ if .Messages }}"
        "{{ range .Messages }}"
        '{{ if ne .Role "system" }}' + S + "{{ .Role }}\n{{ .Content }}" + E + "\n{{ end }}"
        "{{ end }}"
        "{{ else }}"
        + S + "user\n{{ .Prompt }}" + E + "\n"
        "{{ end }}"
        + S + "assistant\n<think>\n\n</think>\n\n"
    )
    return (
        f"FROM {gguf_path}\n"
        f'TEMPLATE """{template}"""\n'
        "PARAMETER temperature 0.7\n"
        "PARAMETER top_p 0.8\n"
        "PARAMETER top_k 20\n"
        "PARAMETER repeat_penalty 1.05\n"
        "PARAMETER num_ctx 4096\n"
        "PARAMETER stop " + S + "\n"
        "PARAMETER stop " + E + "\n"
    )


def _converter_path(converter: str | Path) -> Path:
    path = Path(converter).expanduser()
    if path.is_dir() or path.name != "convert_hf_to_gguf.py":
        path = path.parent / "convert_hf_to_gguf.py"
    return path


def dynamically_pad_batch(
    features: Sequence[dict[str, Any]],
    *,
    pad_token_id: int,
    padding_side: str = "right",
) -> dict[str, list[list[int]]]:
    if not features:
        raise ValueError("A training batch must contain at least one feature.")
    if padding_side not in {"left", "right"}:
        raise ValueError(f"Unsupported tokenizer padding side: {padding_side}")
    batch_length = max(len(feature["input_ids"]) for feature in features)
    batch: dict[str, list[list[int]]] = {
        "input_ids": [],
        "attention_mask": [],
        "labels": [],
    }
    for feature in features:
        input_ids = list(feature["input_ids"])
        attention_mask = list(feature.get("attention_mask", [1] * len(input_ids)))
        labels = list(feature.get("labels", input_ids))
        padding_length = batch_length - len(input_ids)
        input_padding = [pad_token_id] * padding_length
        mask_padding = [0] * padding_length
        label_padding = [-100] * padding_length
        if padding_side == "left":
            input_ids = input_padding + input_ids
            attention_mask = mask_padding + attention_mask
            labels = label_padding + labels
        else:
            input_ids.extend(input_padding)
            attention_mask.extend(mask_padding)
            labels.extend(label_padding)
        batch["input_ids"].append(input_ids)
        batch["attention_mask"].append(attention_mask)
        batch["labels"].append(labels)
    return batch


def _transformers_uses_dtype_argument(version: str) -> bool:
    try:
        major_version = int(version.split(".", 1)[0])
    except ValueError:
        return False
    return major_version >= 5


def prepare_low_vram_model_for_kbit_training(model: Any, torch_module: Any) -> Any:
    for parameter in model.parameters():
        parameter.requires_grad = False

    for module_name, module in model.named_modules():
        lowered_name = module_name.lower()
        if (
            "norm" in lowered_name
            and "lm_head" not in lowered_name
            and "embed_tokens" not in lowered_name
        ):
            module.to(dtype=torch_module.float32)

    if not callable(getattr(model, "enable_input_require_grads", None)):
        raise RuntimeError("The base model does not support input gradients for QLoRA training.")
    model.enable_input_require_grads()
    model.gradient_checkpointing_enable(
        gradient_checkpointing_kwargs={"use_reentrant": False}
    )
    return model


def _temperature_celsius() -> float:
    result = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=temperature.gpu",
            "--format=csv,noheader,nounits",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    temperatures = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not temperatures:
        raise RuntimeError("nvidia-smi did not report a GPU temperature.")
    return max(float(value) for value in temperatures)


def _validate_args(args: argparse.Namespace) -> int:
    if not 1 <= args.max_seq_len <= MAX_SEQUENCE_LENGTH:
        raise ValueError(f"--max-seq-len must be between 1 and {MAX_SEQUENCE_LENGTH}.")
    if args.epochs < 1:
        raise ValueError("--epochs must be at least 1.")
    if args.lora_r < 1 or args.lora_alpha < 1:
        raise ValueError("LoRA rank and alpha must be positive.")
    base_model = Path(args.base_model).expanduser()
    if not base_model.is_dir():
        raise FileNotFoundError(f"Base model directory does not exist: {base_model}")
    converter = _converter_path(args.converter)
    if not converter.is_file():
        raise FileNotFoundError(f"HF-to-GGUF converter does not exist: {converter}")
    output_dir = Path(args.output_dir).expanduser().resolve()
    if output_dir.is_relative_to(REPOSITORY_ROOT):
        raise ValueError(f"Training output must remain outside the repository: {output_dir}")
    return validate_chatml_dataset(Path(args.dataset).expanduser())


def _write_metrics(output_dir: Path, metrics: dict[str, Any]) -> None:
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    metrics_path = output_dir / "metrics.json"
    temporary_path = metrics_path.with_suffix(".json.tmp")
    temporary_path.write_text(json.dumps(metrics, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary_path, metrics_path)


def _dry_run(args: argparse.Namespace, record_count: int) -> None:
    output_dir = Path(args.output_dir).expanduser()
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    gguf_path = output_dir / "student-f16.gguf"
    modelfile = generate_modelfile(gguf_path)
    (output_dir / "Modelfile").write_text(modelfile, encoding="utf-8")
    _write_metrics(
        output_dir,
        {
            "status": "dry_run",
            "train_loss": None,
            "steps": 0,
            "peak_vram_mb": 0,
            "elapsed_sec": 0,
            "dataset_records": record_count,
        },
    )


def _train(args: argparse.Namespace, record_count: int) -> None:
    import torch
    from peft import LoraConfig, get_peft_model
    from torch.utils.data import Dataset
    from transformers import (
        __version__ as transformers_version,
        BitsAndBytesConfig,
        Trainer,
        TrainerCallback,
        TrainingArguments,
        AutoModelForCausalLM,
        AutoTokenizer,
    )

    class ThermalGuardCallback(TrainerCallback):
        def on_step_begin(self, _args: Any, _state: Any, _control: Any, **_kwargs: Any) -> Any:
            if _temperature_celsius() < 82:
                return _control
            time.sleep(30)
            temperature = _temperature_celsius()
            if temperature >= 82:
                raise ThermalAbortError(
                    f"GPU remained at {temperature:.0f}C after a 30-second cooling pause."
                )
            return _control

    class ChatMLDataset(Dataset):
        def __init__(self, tokenizer: Any) -> None:
            self.examples: list[dict[str, list[int]]] = []
            with Path(args.dataset).expanduser().open(encoding="utf-8") as dataset_file:
                for raw_line in dataset_file:
                    if not raw_line.strip():
                        continue
                    record = json.loads(raw_line)
                    messages = record["messages"]
                    if hasattr(tokenizer, "apply_chat_template"):
                        text = tokenizer.apply_chat_template(
                            messages,
                            tokenize=False,
                            add_generation_prompt=False,
                        )
                    else:
                        text = "".join(
                            f"<|im_start|>{message['role']}\n{message['content']}<|im_end|>\n"
                            for message in messages
                        )
                    encoded = tokenizer(
                        text,
                        truncation=True,
                        max_length=args.max_seq_len,
                        padding=False,
                    )
                    input_ids = list(encoded["input_ids"])
                    attention_mask = list(encoded.get("attention_mask", [1] * len(input_ids)))
                    labels = list(input_ids)
                    self.examples.append(
                        {
                            "input_ids": input_ids,
                            "attention_mask": attention_mask,
                            "labels": labels,
                        }
                    )

        def __len__(self) -> int:
            return len(self.examples)

        def __getitem__(self, index: int) -> dict[str, list[int]]:
            return self.examples[index]

    started_at = time.monotonic()
    torch.cuda.reset_peak_memory_stats()
    use_bf16 = bool(torch.cuda.is_bf16_supported())
    compute_dtype = torch.bfloat16 if use_bf16 else torch.float16
    quantization = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
        bnb_4bit_compute_dtype=compute_dtype,
    )
    tokenizer = AutoTokenizer.from_pretrained(args.base_model, use_fast=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    model_dtype_argument = (
        "dtype" if _transformers_uses_dtype_argument(transformers_version) else "torch_dtype"
    )
    model_load_options = {
        model_dtype_argument: compute_dtype,
        "quantization_config": quantization,
        "device_map": "auto",
        "low_cpu_mem_usage": True,
    }
    model = AutoModelForCausalLM.from_pretrained(args.base_model, **model_load_options)
    model.config.use_cache = False
    model = prepare_low_vram_model_for_kbit_training(model, torch)
    model = get_peft_model(
        model,
        LoraConfig(
            r=args.lora_r,
            lora_alpha=args.lora_alpha,
            lora_dropout=0.05,
            bias="none",
            task_type="CAUSAL_LM",
            target_modules=["q_proj", "v_proj", "k_proj", "o_proj"],
        ),
    )
    dataset = ChatMLDataset(tokenizer)
    if tokenizer.pad_token_id is None:
        raise ValueError("The tokenizer must define a pad token before training.")

    collator_pad_token_id = tokenizer.pad_token_id
    collator_padding_side = tokenizer.padding_side

    def collate_batch(
        features: Sequence[dict[str, Any]],
        pad_token_id: int = collator_pad_token_id,
        padding_side: str = collator_padding_side,
    ) -> dict[str, Any]:
        padded = dynamically_pad_batch(
            features,
            pad_token_id=pad_token_id,
            padding_side=padding_side,
        )
        return {
            key: torch.tensor(value, dtype=torch.long)
            for key, value in padded.items()
        }

    training_args = TrainingArguments(
        output_dir=str(Path(args.output_dir).expanduser() / "checkpoints"),
        num_train_epochs=args.epochs,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=4,
        gradient_checkpointing=True,
        optim="paged_adamw_8bit",
        learning_rate=2e-4,
        fp16=not use_bf16,
        bf16=use_bf16,
        logging_steps=1,
        save_strategy="no",
        report_to=[],
        remove_unused_columns=False,
        dataloader_pin_memory=False,
    )
    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=dataset,
        data_collator=collate_batch,
        callbacks=[ThermalGuardCallback()],
    )
    gc.collect()
    torch.cuda.empty_cache()
    result = trainer.train()
    output_dir = Path(args.output_dir).expanduser()
    adapter_dir = output_dir / "adapter"
    train_loss = result.metrics.get("train_loss")
    steps = int(result.metrics.get("train_steps", trainer.state.global_step))
    peak_vram_mb = round(torch.cuda.max_memory_allocated() / (1024 * 1024), 2)
    gc.collect()
    torch.cuda.empty_cache()
    model.save_pretrained(adapter_dir)
    tokenizer.save_pretrained(adapter_dir)

    del trainer, model, dataset, result
    gc.collect()
    torch.cuda.empty_cache()
    cpu_model = AutoModelForCausalLM.from_pretrained(
        args.base_model,
        device_map="cpu",
        dtype=torch.float16,
        low_cpu_mem_usage=True,
    )
    from peft import PeftModel

    peft_model = PeftModel.from_pretrained(cpu_model, adapter_dir)
    merged_model = peft_model.merge_and_unload()
    merged_dir = output_dir / "merged_hf"
    merged_dir.mkdir(parents=True, exist_ok=True)
    merged_model.save_pretrained(merged_dir, safe_serialization=True)
    tokenizer.save_pretrained(merged_dir)
    del cpu_model, peft_model, merged_model
    gc.collect()

    gguf_path = output_dir / "student-f16.gguf"
    subprocess.run(
        [
            sys.executable,
            str(_converter_path(args.converter)),
            str(merged_dir),
            "--outfile",
            str(gguf_path),
            "--outtype",
            "f16",
        ],
        check=True,
        timeout=3600,
    )
    modelfile_path = output_dir / "Modelfile"
    modelfile_path.write_text(
        generate_modelfile(gguf_path),
        encoding="utf-8",
    )
    if args.student_tag:
        quantized_path = output_dir / "student-q4_k_m.gguf"
        converter_dir = _converter_path(args.converter).parent
        quantizer_candidates = [
            converter_dir / "llama-quantize",
            converter_dir / "build" / "bin" / "llama-quantize",
            Path("/usr/local/lib/ollama/llama-quantize"),
        ]
        quantizer = next((cand for cand in quantizer_candidates if cand.is_file()), None)
        if quantizer is None:
            which_bin = shutil.which("llama-quantize")
            quantizer = Path(which_bin) if which_bin else None

        if quantizer is not None:
            # Ensure bundled shared libraries (e.g. /usr/local/lib/ollama) are visible to llama-quantize
            q_env = os.environ.copy()
            prev_ld = q_env.get("LD_LIBRARY_PATH", "")
            q_env["LD_LIBRARY_PATH"] = f"{quantizer.parent}:{prev_ld}" if prev_ld else str(quantizer.parent)
            subprocess.run(
                [
                    str(quantizer),
                    str(gguf_path),
                    str(quantized_path),
                    "Q4_K_M",
                ],
                check=True,
                env=q_env,
                timeout=3600,
            )
            modelfile_path.write_text(generate_modelfile(quantized_path), encoding="utf-8")
            subprocess.run(
                ["ollama", "create", args.student_tag, "-f", str(modelfile_path)],
                check=True,
                timeout=1800,
            )
        else:
            # Fallback to Ollama create-time quantization directly from the safetensors directory
            modelfile_path.write_text(generate_modelfile(merged_dir), encoding="utf-8")
            subprocess.run(
                [
                    "ollama",
                    "create",
                    args.student_tag,
                    "-q",
                    "q4_K_M",
                    "-f",
                    str(modelfile_path),
                ],
                check=True,
                timeout=1800,
            )
        shutil.rmtree(merged_dir, ignore_errors=True)
        gguf_path.unlink(missing_ok=True)
        quantized_path.unlink(missing_ok=True)
    elapsed = time.monotonic() - started_at
    _write_metrics(
        output_dir,
        {
            "status": "completed",
            "train_loss": train_loss,
            "steps": steps,
            "peak_vram_mb": peak_vram_mb,
            "elapsed_sec": round(elapsed, 2),
            "dataset_records": record_count,
        },
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Train and package a QLoRA ChatML student model.")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--base-model", default=DEFAULT_BASE_MODEL)
    parser.add_argument("--converter", default=os.getenv("AZARK_LLAMA_CPP_DIR", "").strip())
    parser.add_argument("--ollama-base-model", default="qwen3:1.7b")
    parser.add_argument("--student-tag")
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--max-seq-len", type=int, default=512)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.converter:
        args.converter = DEFAULT_CONVERTER
    args.converter = str(_converter_path(args.converter))
    try:
        record_count = _validate_args(args)
        if args.dry_run:
            _dry_run(args, record_count)
            return 0
        _train(args, record_count)
    except ThermalAbortError as exc:
        output_dir = Path(args.output_dir).expanduser()
        _write_metrics(
            output_dir,
            {"status": "aborted_thermal", "train_loss": None, "steps": 0, "peak_vram_mb": 0, "elapsed_sec": 0},
        )
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Training worker failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
