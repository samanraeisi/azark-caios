"""Opt-in live benchmark for the local 4 GB Ollama edge profile."""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

DEFAULT_MODEL = "azark-4b-artemis-textonly:latest"
DEFAULT_CONTEXTS = (8192, 32768)
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
VRAM_LIMIT_MIB = 4096
THERMAL_LIMIT_C = 80.0
THERMAL_IDEAL_C = 70.0

TOOL_CALL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["tool_calls"],
    "additionalProperties": False,
    "properties": {
        "tool_calls": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["name", "arguments"],
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string", "enum": ["lookup_weather"]},
                    "arguments": {
                        "type": "object",
                        "required": ["city"],
                        "additionalProperties": False,
                        "properties": {"city": {"type": "string"}},
                    },
                },
            },
        }
    },
}
ROUTING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["language"],
    "additionalProperties": False,
    "properties": {"language": {"type": "string", "enum": ["fa", "en"]}},
}

_CPU_GPU_SPLIT = re.compile(
    r"(?P<cpu>\d+(?:\.\d+)?)\s*%\s*/\s*(?P<gpu>\d+(?:\.\d+)?)\s*%\s*CPU\s*/\s*GPU",
    re.IGNORECASE,
)
_GPU_CPU_SPLIT = re.compile(
    r"(?P<gpu>\d+(?:\.\d+)?)\s*%\s*/\s*(?P<cpu>\d+(?:\.\d+)?)\s*%\s*GPU\s*/\s*CPU",
    re.IGNORECASE,
)
_SINGLE_PROCESSOR = re.compile(r"(?P<percent>\d+(?:\.\d+)?)\s*%\s*(?P<kind>GPU|CPU)", re.IGNORECASE)


def parse_contexts(value: str) -> tuple[int, ...]:
    """Parse comma-separated positive context sizes, rejecting duplicates."""
    try:
        contexts = tuple(int(part.strip()) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("contexts must be comma-separated positive integers") from exc
    if not contexts or any(context <= 0 for context in contexts):
        raise argparse.ArgumentTypeError("contexts must be comma-separated positive integers")
    if len(set(contexts)) != len(contexts):
        raise argparse.ArgumentTypeError("contexts must not contain duplicates")
    return contexts


def _number(value: str) -> float | None:
    normalized = value.strip().replace(",", "")
    if normalized.lower() in {"", "n/a", "[n/a]", "not supported"}:
        return None
    try:
        return float(normalized)
    except ValueError:
        return None


def parse_nvidia_smi_csv(output: str) -> dict[str, Any]:
    """Parse one row from nvidia-smi's name/VRAM/temperature/power CSV output."""
    rows = [row for row in csv.reader(output.splitlines()) if row]
    if not rows or len(rows[0]) < 4:
        return {"available": False, "reason": "nvidia-smi returned no usable GPU row"}
    row = rows[0]
    return {
        "available": True,
        "gpu_name": row[0].strip(),
        "memory_used_mib": _number(row[1]),
        "temperature_c": _number(row[2]),
        "power_draw_w": _number(row[3]),
    }


def collect_gpu_metrics(
    *,
    command_runner: Callable[..., Any] = subprocess.run,
    executable_lookup: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Read GPU telemetry without requiring nvidia-smi on every platform."""
    executable = executable_lookup("nvidia-smi")
    if not executable:
        return {"available": False, "reason": "nvidia-smi is not installed"}
    try:
        result = command_runner(
            [
                executable,
                "--query-gpu=name,memory.used,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": False, "reason": f"nvidia-smi probe failed: {type(exc).__name__}"}
    return parse_nvidia_smi_csv(result.stdout)


def parse_ollama_ps(output: str) -> dict[str, Any]:
    """Parse Ollama's PROCESSOR column, preserving CPU/GPU split percentages."""
    entries: list[dict[str, Any]] = []
    for line in output.splitlines():
        match = _CPU_GPU_SPLIT.search(line)
        if match:
            processor = match.group(0)
            cpu_percent = float(match.group("cpu"))
            gpu_percent = float(match.group("gpu"))
        else:
            match = _GPU_CPU_SPLIT.search(line)
            if match:
                processor = match.group(0)
                cpu_percent = float(match.group("cpu"))
                gpu_percent = float(match.group("gpu"))
            else:
                match = _SINGLE_PROCESSOR.search(line)
                if not match:
                    continue
                processor = match.group(0)
                percent = float(match.group("percent"))
                if match.group("kind").lower() == "gpu":
                    gpu_percent, cpu_percent = percent, 0.0
                else:
                    gpu_percent, cpu_percent = 0.0, percent
        entries.append(
            {
                "model": line.strip().split()[0] if line.strip() else "",
                "processor": processor,
                "gpu_percent": gpu_percent,
                "cpu_percent": cpu_percent,
            }
        )
    return {"available": True, "entries": entries}


def collect_ollama_ps(
    *,
    command_runner: Callable[..., Any] = subprocess.run,
    executable_lookup: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Run `ollama ps`; absence is reported rather than inferred as GPU execution."""
    executable = executable_lookup("ollama")
    if not executable:
        return {"available": False, "reason": "ollama executable is not installed", "entries": []}
    try:
        result = command_runner(
            [executable, "ps"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": False,
            "reason": f"ollama ps failed: {type(exc).__name__}",
            "entries": [],
        }
    return parse_ollama_ps(result.stdout)


def _model_gpu_split(ps_report: dict[str, Any], model: str) -> dict[str, Any]:
    entries = ps_report.get("entries")
    if not isinstance(entries, list):
        return {"gpu_percent": None, "cpu_percent": None, "processor": None}
    model_key = model.strip().lower()
    matching = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and str(entry.get("model", "")).lower() in {model_key, model_key.split(":")[0]}
    ]
    selected = matching[0] if len(matching) == 1 else entries[0] if len(entries) == 1 else None
    if not isinstance(selected, dict):
        return {"gpu_percent": None, "cpu_percent": None, "processor": None}
    return {
        "gpu_percent": selected.get("gpu_percent"),
        "cpu_percent": selected.get("cpu_percent"),
        "processor": selected.get("processor"),
    }


def _post_json(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    import httpx

    try:
        with httpx.Client(timeout=timeout_s, trust_env=False, follow_redirects=False) as client:
            response = client.post(url, json=payload)
            response.raise_for_status()
            result = response.json()
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Ollama request failed: {type(exc).__name__}") from exc
    if not isinstance(result, dict):
        raise TypeError("Ollama returned a non-object JSON response")
    return result


def validate_tool_call_json(text: str) -> tuple[bool, str]:
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return False, "response is not valid JSON"
    if not isinstance(value, dict) or set(value) != {"tool_calls"}:
        return False, "response must contain only the tool_calls property"
    calls = value["tool_calls"]
    if not isinstance(calls, list) or not calls:
        return False, "tool_calls must be a non-empty array"
    for call in calls:
        if (
            not isinstance(call, dict)
            or set(call) != {"name", "arguments"}
            or call["name"] != "lookup_weather"
            or not isinstance(call["arguments"], dict)
            or set(call["arguments"]) != {"city"}
            or not isinstance(call["arguments"]["city"], str)
        ):
            return False, "tool call does not match the required schema"
    return True, "schema compliant"


def validate_routing_json(text: str, expected_language: str) -> tuple[bool, str]:
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return False, "response is not valid JSON"
    if not isinstance(value, dict) or set(value) != {"language"}:
        return False, "response must contain only the language property"
    if value["language"] != expected_language:
        return False, f"expected {expected_language!r}, received {value['language']!r}"
    return True, "classification correct"


def _safe_origin(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("ollama-url must be an absolute HTTP(S) URL")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, "", "", "")).rstrip("/")


def _response_text(response: dict[str, Any]) -> str:
    text = response.get("response")
    return text if isinstance(text, str) else ""


def _context_prompt(context_tokens: int) -> str:
    seed = "AZARK deterministic local benchmark context line. "
    target_chars = context_tokens * 4
    return (seed * ((target_chars // len(seed)) + 1))[:target_chars]


class _GPUSampler:
    def __init__(self, probe: Callable[[], dict[str, Any]], interval_s: float):
        self._probe = probe
        self._interval_s = interval_s
        self._stop = threading.Event()
        self._samples: list[dict[str, Any]] = []
        self._samples_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def _record(self) -> None:
        try:
            sample = self._probe()
        except (OSError, RuntimeError, TypeError, subprocess.SubprocessError) as exc:
            sample = {"available": False, "reason": f"GPU sample failed: {type(exc).__name__}"}
        if not isinstance(sample, dict):
            sample = {"available": False, "reason": "GPU probe returned an invalid result"}
        with self._samples_lock:
            self._samples.append(sample)

    def _sample_until_stopped(self) -> None:
        while not self._stop.wait(self._interval_s):
            self._record()

    def start(self) -> None:
        if self._interval_s > 0:
            self._thread = threading.Thread(target=self._sample_until_stopped, daemon=True)
            self._thread.start()

    def finish(self) -> list[dict[str, Any]]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=6.0)
        if self._thread is None or not self._thread.is_alive():
            self._record()
        with self._samples_lock:
            return list(self._samples)


def _peak_gpu_sample(samples: list[dict[str, Any]]) -> dict[str, Any]:
    numeric_fields = ("memory_used_mib", "temperature_c", "power_draw_w")
    combined: dict[str, Any] = {
        "available": any(sample.get("available") for sample in samples),
    }
    for field in numeric_fields:
        values = [
            sample[field]
            for sample in samples
            if isinstance(sample.get(field), (int, float))
        ]
        combined[field] = max(values) if values else None
    available_names = [sample.get("gpu_name") for sample in samples if sample.get("gpu_name")]
    combined["gpu_name"] = available_names[0] if available_names else None
    return combined


def _probe_payload(
    model: str,
    prompt: str,
    *,
    context: int,
    output_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "keep_alive": "5m",
        "think": False,
        "options": {
            "temperature": 0.0,
            "seed": 42,
            "num_ctx": context,
            "num_predict": 128,
        },
    }
    if output_schema is not None:
        payload["format"] = output_schema
    return payload


def _run_probe(
    *,
    name: str,
    url: str,
    payload: dict[str, Any],
    post_json: Callable[[str, dict[str, Any], float], dict[str, Any]],
    gpu_probe: Callable[[], dict[str, Any]],
    clock: Callable[[], float],
    timeout_s: float,
    gpu_sampling_interval_s: float,
    expected: Callable[[str], tuple[bool, str]] | None = None,
    requested_context: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    started = clock()
    error = None
    response: dict[str, Any] = {}
    sampler = _GPUSampler(gpu_probe, gpu_sampling_interval_s)
    sampler.start()
    try:
        response = post_json(url, payload, timeout_s)
        if not isinstance(response, dict):
            raise TypeError("Ollama returned a non-object response")
    except (OSError, RuntimeError, TimeoutError, TypeError, ValueError) as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        gpu_samples = sampler.finish()
    elapsed = max(0.0, clock() - started)
    text = _response_text(response)
    passed, detail = expected(text) if expected is not None and error is None else (
        error is None,
        "inference completed" if error is None else error,
    )
    eval_count = response.get("eval_count")
    eval_duration_ns = response.get("eval_duration")
    tokens_per_sec = None
    if isinstance(eval_count, int) and not isinstance(eval_count, bool) and eval_count >= 0:
        if isinstance(eval_duration_ns, (int, float)) and eval_duration_ns > 0:
            tokens_per_sec = round(eval_count / (eval_duration_ns / 1_000_000_000), 2)
        elif elapsed > 0:
            tokens_per_sec = round(eval_count / elapsed, 2)
    gpu = _peak_gpu_sample(gpu_samples)
    result = {
        "name": name,
        "passed": passed,
        "detail": detail,
        "requested_context": requested_context,
        "prompt_tokens": response.get("prompt_eval_count"),
        "generated_tokens": eval_count,
        "latency_seconds": round(elapsed, 4),
        "tokens_per_second": tokens_per_sec,
        "gpu_memory_used_mib": gpu.get("memory_used_mib"),
        "temperature_c": gpu.get("temperature_c"),
        "power_draw_w": gpu.get("power_draw_w"),
        "error": error,
    }
    return result, gpu_samples


def _hardware_verdict(
    probes: list[dict[str, Any]],
    baseline_gpu: dict[str, Any],
    gpu_samples: list[dict[str, Any]],
    gpu_split: dict[str, Any],
) -> tuple[str, float | None, float | None, str]:
    memory_values = [
        sample.get("memory_used_mib")
        for sample in [baseline_gpu, *gpu_samples]
        if isinstance(sample.get("memory_used_mib"), (int, float))
    ]
    temperature_values = [
        sample.get("temperature_c")
        for sample in [baseline_gpu, *gpu_samples]
        if isinstance(sample.get("temperature_c"), (int, float))
    ]
    peak_memory = max(memory_values) if memory_values else None
    peak_temperature = max(temperature_values) if temperature_values else None
    if (
        any(not probe.get("passed") for probe in probes)
        or (peak_temperature is not None and peak_temperature >= THERMAL_LIMIT_C)
        or (peak_memory is not None and peak_memory > VRAM_LIMIT_MIB)
    ):
        return (
            "FAIL_THERMAL_OR_SCHEMA",
            peak_memory,
            peak_temperature,
            "A probe failed, thermal ceiling was reached, or sampled VRAM exceeded 4 GiB.",
        )
    gpu_percent = gpu_split.get("gpu_percent")
    if (
        not baseline_gpu.get("available")
        or peak_memory is None
        or peak_temperature is None
        or gpu_percent != 100
    ):
        return (
            "WARN_CPU_OFFLOAD",
            peak_memory,
            peak_temperature,
            "Full GPU execution and 4 GiB hardware telemetry could not be verified.",
        )
    return (
        "PASS_4GB_GPU",
        peak_memory,
        peak_temperature,
        "All probes passed with 100% GPU placement and sampled use within the 4 GiB target.",
    )


def run_benchmark(
    *,
    model: str = DEFAULT_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    contexts: tuple[int, ...] = DEFAULT_CONTEXTS,
    dry_run: bool = False,
    gpu_probe: Callable[[], dict[str, Any]] | None = None,
    ollama_ps_reader: Callable[[], dict[str, Any]] | None = None,
    post_json: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
    clock: Callable[[], float] = time.perf_counter,
    timeout_s: float = 600.0,
    gpu_sampling_interval_s: float = 1.0,
) -> dict[str, Any]:
    """Run offline-plan or opt-in live probes using injectable hardware/HTTP seams."""
    if not model.strip():
        raise ValueError("model must not be empty")
    if not contexts or any(context <= 0 for context in contexts):
        raise ValueError("contexts must contain positive token counts")
    if gpu_sampling_interval_s < 0:
        raise ValueError("gpu_sampling_interval_s must not be negative")
    origin = _safe_origin(ollama_url)
    plan = [
        "structured_tool_call",
        "routing_fa",
        "routing_en",
        *[f"context_{context}" for context in contexts],
    ]
    if dry_run:
        return {
            "schema_version": 1,
            "model": model,
            "ollama_origin": origin,
            "contexts": list(contexts),
            "dry_run": True,
            "hardware_fit_verdict": "DRY_RUN",
            "probe_plan": plan,
            "structured_tool_call_schema": TOOL_CALL_SCHEMA,
            "routing_schema": ROUTING_SCHEMA,
            "gpu": {"available": False, "reason": "not sampled during dry-run"},
            "ollama_ps": {"available": False, "reason": "not queried during dry-run"},
            "probes": [],
        }

    sample_gpu = gpu_probe or collect_gpu_metrics
    read_ps = ollama_ps_reader or collect_ollama_ps
    send_json = post_json or _post_json
    endpoint = f"{origin}/api/generate"
    baseline_gpu: dict[str, Any]
    try:
        baseline_gpu = sample_gpu()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        baseline_gpu = {"available": False, "reason": f"GPU sample failed: {type(exc).__name__}"}
    samples: list[dict[str, Any]] = []
    probes: list[dict[str, Any]] = []
    definitions = [
        (
            "structured_tool_call",
            _probe_payload(
                model,
                "Return one JSON tool call for lookup_weather with city set to Tehran.",
                context=contexts[0],
                output_schema=TOOL_CALL_SCHEMA,
            ),
            lambda text: validate_tool_call_json(text),
            None,
        ),
        (
            "routing_fa",
            _probe_payload(
                model,
                "این پیام را فقط به صورت JSON با language برابر fa طبقه‌بندی کن.",
                context=min(contexts[0], 1024),
                output_schema=ROUTING_SCHEMA,
            ),
            lambda text: validate_routing_json(text, "fa"),
            None,
        ),
        (
            "routing_en",
            _probe_payload(
                model,
                "Classify this English message using only JSON with language set to en.",
                context=min(contexts[0], 1024),
                output_schema=ROUTING_SCHEMA,
            ),
            lambda text: validate_routing_json(text, "en"),
            None,
        ),
    ]
    for name, payload, validator, requested_context in definitions:
        probe, sample = _run_probe(
            name=name,
            url=endpoint,
            payload=payload,
            post_json=send_json,
            gpu_probe=sample_gpu,
            clock=clock,
            timeout_s=timeout_s,
            gpu_sampling_interval_s=gpu_sampling_interval_s,
            expected=validator,
            requested_context=requested_context,
        )
        probes.append(probe)
        samples.extend(sample)

    for context in contexts:
        payload = _probe_payload(
            model,
            _context_prompt(context),
            context=context,
        )
        probe, sample = _run_probe(
            name=f"context_{context}",
            url=endpoint,
            payload=payload,
            post_json=send_json,
            gpu_probe=sample_gpu,
            clock=clock,
            timeout_s=timeout_s,
            gpu_sampling_interval_s=gpu_sampling_interval_s,
            requested_context=context,
        )
        probes.append(probe)
        samples.extend(sample)

    try:
        ps_report = read_ps()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        ps_report = {"available": False, "reason": f"ollama ps failed: {type(exc).__name__}", "entries": []}
    gpu_split = _model_gpu_split(ps_report, model)
    verdict, peak_memory, peak_temperature, verdict_reason = _hardware_verdict(
        probes,
        baseline_gpu,
        samples,
        gpu_split,
    )
    thermal_status = (
        "UNKNOWN"
        if peak_temperature is None
        else "IDEAL"
        if peak_temperature < THERMAL_IDEAL_C
        else "PASS"
        if peak_temperature < THERMAL_LIMIT_C
        else "FAIL"
    )
    power_values = [
        sample.get("power_draw_w")
        for sample in [baseline_gpu, *samples]
        if isinstance(sample.get("power_draw_w"), (int, float))
    ]
    return {
        "schema_version": 1,
        "model": model,
        "ollama_origin": origin,
        "contexts": list(contexts),
        "dry_run": False,
        "hardware_fit_verdict": verdict,
        "verdict_reason": verdict_reason,
        "thermal_status": thermal_status,
        "gpu": {
            "available": bool(baseline_gpu.get("available")),
            "gpu_name": baseline_gpu.get("gpu_name"),
            "baseline_vram_mib": baseline_gpu.get("memory_used_mib"),
            "peak_vram_mib": peak_memory,
            "peak_temperature_c": peak_temperature,
            "peak_power_draw_w": max(power_values) if power_values else None,
        },
        "ollama_ps": ps_report,
        "gpu_split": gpu_split,
        "probes": probes,
    }


def render_markdown(report: dict[str, Any]) -> str:
    gpu = report.get("gpu", {})
    lines = [
        "# Edge 4B Hardware Benchmark",
        "",
        f"- **Model:** `{report.get('model', '')}`",
        f"- **Ollama:** `{report.get('ollama_origin', '')}`",
        f"- **Verdict:** `{report.get('hardware_fit_verdict', '')}`",
        f"- **Reason:** {report.get('verdict_reason', 'Plan only; no live probes executed.')}",
        f"- **GPU:** {gpu.get('gpu_name') or 'unavailable'}",
        (
            f"- **VRAM MiB (baseline / sampled peak):** "
            f"{gpu.get('baseline_vram_mib')} / {gpu.get('peak_vram_mib')}"
        ),
        (
            f"- **Peak temperature / power:** {gpu.get('peak_temperature_c')} °C / "
            f"{gpu.get('peak_power_draw_w')} W ({report.get('thermal_status', 'NOT_RUN')})"
        ),
        (
            f"- **Ollama GPU / CPU split:** {report.get('gpu_split', {}).get('gpu_percent')}% / "
            f"{report.get('gpu_split', {}).get('cpu_percent')}%"
        ),
        "",
        "| Probe | Passed | Context | Prompt tokens | Latency (s) | Tokens/s | Detail |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    if report.get("dry_run"):
        lines.extend(
            [
                "",
                "## Planned probes",
                "",
                *[f"- `{name}`" for name in report.get("probe_plan", [])],
            ]
        )
    for probe in report.get("probes", []):
        detail = str(probe.get("detail", "")).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {probe.get('name')} | {probe.get('passed')} | {probe.get('requested_context')} | "
            f"{probe.get('prompt_tokens')} | {probe.get('latency_seconds')} | "
            f"{probe.get('tokens_per_second')} | {detail} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_reports(
    report: dict[str, Any],
    *,
    output_json: str | Path | None = None,
    output_md: str | Path | None = None,
) -> None:
    if output_json is not None:
        path = Path(output_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if output_md is not None:
        path = Path(output_md)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_markdown(report), encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--output-json")
    parser.add_argument("--output-md")
    parser.add_argument("--contexts", type=parse_contexts, default=DEFAULT_CONTEXTS)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(
    argv: list[str] | None = None,
    *,
    dependencies: dict[str, Any] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    report = run_benchmark(
        model=args.model,
        ollama_url=args.ollama_url,
        contexts=args.contexts,
        dry_run=args.dry_run,
        **(dependencies or {}),
    )
    write_reports(
        report,
        output_json=args.output_json,
        output_md=args.output_md,
    )
    if args.output_json is None and args.output_md is None:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if report["hardware_fit_verdict"] == "FAIL_THERMAL_OR_SCHEMA" else 0


if __name__ == "__main__":
    sys.exit(main())
