import gc
import inspect
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional, Tuple

# Ensure UTF-8 stdio on Windows so Persian JSON never triggers charmap UnicodeEncodeError
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# Remove current script directory from sys.path to prevent module shadowing
_SCRIPT_DIR = os.path.normcase(str(Path(__file__).resolve().parent))
sys.path = [p for p in sys.path if os.path.normcase(str(Path(p).resolve())) != _SCRIPT_DIR]

_REPO_ROOT = Path(__file__).resolve().parents[5]

# Enforce strict offline and isolated execution
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("HF_HOME", str(_REPO_ROOT / "models" / "hf-cache"))
os.environ["HF_HUB_DISABLE_XET"] = "1"
os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "0"
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

DEFAULT_MODEL_DIR = str(_REPO_ROOT / "models" / "Qwen3.8-27B-layers")
DEFAULT_IDLE_TTL = float(os.getenv("AZARK_AIRLLM_IDLE_TTL_SECONDS", "300"))


class _LiveTokenStreamer:
    """Lightweight duck-typed streamer recording first-token latency and optionally emitting live JSON deltas."""

    def __init__(self, start_time: float, tokenizer: Any = None, emit_deltas: bool = False) -> None:
        self._start_time = start_time
        self._tokenizer = tokenizer
        self._emit_deltas = bool(emit_deltas and tokenizer is not None)
        self._seen_prompt = False
        self._generated_ids: list[int] = []
        self._emitted_text = ""
        self.first_token_ms: Optional[float] = None

    def put(self, value: Any) -> None:
        if not self._seen_prompt:
            # First put() receives the prompt token batch
            self._seen_prompt = True
            return
        if self.first_token_ms is None:
            self.first_token_ms = round((time.perf_counter() - self._start_time) * 1000.0, 1)
        if not self._emit_deltas:
            return
        try:
            raw = value.tolist() if hasattr(value, "tolist") else value
            if isinstance(raw, list) and raw and isinstance(raw[0], list):
                new_ids = [int(x) for x in raw[0]]
            elif isinstance(raw, list):
                new_ids = [int(x) for x in raw]
            else:
                new_ids = [int(raw)]
            self._generated_ids.extend(new_ids)
            decoded = self._tokenizer.decode(self._generated_ids, skip_special_tokens=True)
            # Defer incomplete trailing UTF-8 replacement character until next token completes it
            if decoded.endswith("\ufffd"):
                return
            if len(decoded) > len(self._emitted_text) and decoded.startswith(self._emitted_text):
                delta = decoded[len(self._emitted_text):]
                self._emitted_text = decoded
                if delta:
                    print(
                        json.dumps({"status": "delta", "text": delta}, ensure_ascii=False),
                        flush=True,
                    )
        except Exception:
            pass

    def end(self) -> None:
        if not self._emit_deltas or not self._generated_ids:
            return
        try:
            decoded = self._tokenizer.decode(self._generated_ids, skip_special_tokens=True)
            if len(decoded) > len(self._emitted_text) and decoded.startswith(self._emitted_text):
                delta = decoded[len(self._emitted_text):]
                self._emitted_text = decoded
                if delta:
                    print(
                        json.dumps({"status": "delta", "text": delta}, ensure_ascii=False),
                        flush=True,
                    )
        except Exception:
            pass


_FirstTokenTimerStreamer = _LiveTokenStreamer


def _resolve_airllm_compression(model_dir: str, requested: Optional[str] = None) -> Optional[str]:
    """Selects '4bit' automatically when pre-quantized AirLLM shards exist, unless overridden."""
    pref = (requested or os.getenv("AZARK_AIRLLM_COMPRESSION", "auto")).strip().lower()
    if pref in {"none", "off", "false", "0", "bf16", "fp16"}:
        return None
    if pref in {"4bit", "8bit"}:
        return pref
    # Auto mode: prefer local pre-built splitted_model.4bit if present and populated
    shards_4bit = Path(model_dir) / "splitted_model.4bit"
    if shards_4bit.is_dir() and any(shards_4bit.glob("*.safetensors")):
        return "4bit"
    return None


def _infer_load_mode(model_dir: str, requested_mode: Optional[str]) -> str:
    """Selects 'vram_4bit' for compact local models or 'airllm_layered' for heavy models."""
    if requested_mode in {"vram_4bit", "airllm_layered"}:
        return requested_mode
    lower_path = model_dir.lower()
    if "27b" in lower_path or "layers" in lower_path or "70b" in lower_path or "32b" in lower_path:
        return "airllm_layered"
    return "vram_4bit"


_THINKING_SUPPORT_CACHE: dict[int, bool] = {}


def _supports_enable_thinking(tokenizer: Any) -> bool:
    tid = id(tokenizer)
    cached = _THINKING_SUPPORT_CACHE.get(tid)
    if cached is not None:
        return cached
    try:
        sig = inspect.signature(tokenizer.apply_chat_template)
        supported = "enable_thinking" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except Exception:
        supported = False
    _THINKING_SUPPORT_CACHE[tid] = supported
    return supported


def _render_prompt(
    tokenizer: Any,
    prompt_text: str,
    system_prompt: str,
    enable_thinking: bool = False,
) -> str:
    """Renders chat prompts safely while disabling Qwen3 thinking blocks unless explicitly requested."""
    if hasattr(tokenizer, "apply_chat_template") and getattr(tokenizer, "chat_template", None):
        messages = []
        if system_prompt.strip():
            messages.append({"role": "system", "content": system_prompt.strip()})
        messages.append({"role": "user", "content": prompt_text})

        kwargs: dict[str, Any] = {
            "tokenize": False,
            "add_generation_prompt": True,
        }
        if _supports_enable_thinking(tokenizer):
            kwargs["enable_thinking"] = bool(enable_thinking)
        try:
            return tokenizer.apply_chat_template(messages, **kwargs)
        except TypeError:
            _THINKING_SUPPORT_CACHE[id(tokenizer)] = False
            kwargs.pop("enable_thinking", None)
            return tokenizer.apply_chat_template(messages, **kwargs)

    if system_prompt.strip():
        return f"{system_prompt.strip()}\n\n{prompt_text}"
    return prompt_text


def _release_active_model(model: Any, tokenizer: Any, torch_mod: Any) -> Tuple[None, None]:
    """Deterministically unloads the active model and clears CUDA allocator caches."""
    _THINKING_SUPPORT_CACHE.clear()
    if model is not None:
        del model
    if tokenizer is not None:
        del tokenizer
    gc.collect()
    if torch_mod is not None and torch_mod.cuda.is_available():
        torch_mod.cuda.empty_cache()
        if hasattr(torch_mod.cuda, "ipc_collect"):
            torch_mod.cuda.ipc_collect()
    return None, None


def _stdin_reader(line_queue: "queue.Queue[str | None]") -> None:
    try:
        for line in sys.stdin:
            line_queue.put(line)
    except Exception:
        pass
    finally:
        line_queue.put(None)


def main() -> None:
    model = None
    tokenizer = None
    active_key: Optional[Tuple[str, str]] = None
    torch = None

    line_queue: "queue.Queue[str | None]" = queue.Queue()
    reader_thread = threading.Thread(target=_stdin_reader, args=(line_queue,), daemon=True)
    reader_thread.start()

    try:
        while True:
            idle_ttl = float(os.getenv("AZARK_AIRLLM_IDLE_TTL_SECONDS", str(DEFAULT_IDLE_TTL)))
            try:
                raw = line_queue.get(timeout=idle_ttl if active_key is not None else 60.0)
            except queue.Empty:
                # Idle window expired: exit cleanly to release VRAM and system RAM
                break

            if raw is None:
                break

            raw_clean = raw.strip()
            if not raw_clean:
                continue

            try:
                req = json.loads(raw_clean)
            except json.JSONDecodeError as je:
                print(json.dumps({"status": "error", "error": f"Invalid JSON request: {je}"}), flush=True)
                continue

            cmd = str(req.get("command", "")).lower()
            if cmd == "shutdown":
                print(json.dumps({"status": "shutdown", "pid": os.getpid()}), flush=True)
                break
            if cmd == "ping":
                print(
                    json.dumps(
                        {
                            "status": "pong",
                            "model_loaded": model is not None,
                            "active_model_dir": active_key[0] if active_key else None,
                            "active_load_mode": active_key[1] if active_key else None,
                            "pid": os.getpid(),
                        }
                    ),
                    flush=True,
                )
                continue

            load_mode = None
            request_failed = False
            try:
                if torch is None:
                    import torch as _torch
                    torch = _torch

                if torch.cuda.is_available():
                    torch.cuda.reset_peak_memory_stats()

                t_prep = time.perf_counter()
                model_dir = req.get("model_path") or os.getenv("AZARK_AIRLLM_MODEL_PATH") or DEFAULT_MODEL_DIR
                if not (Path(model_dir) / "config.json").exists() and (Path(model_dir).parent / "config.json").exists():
                    model_dir = str(Path(model_dir).parent)

                load_mode = _infer_load_mode(model_dir, req.get("load_mode"))
                compression = (
                    _resolve_airllm_compression(model_dir, req.get("compression"))
                    if load_mode == "airllm_layered"
                    else None
                )
                target_key = (model_dir, load_mode, compression)

                if model is None or active_key != target_key:
                    model, tokenizer = _release_active_model(model, tokenizer, torch)

                    if load_mode == "vram_4bit":
                        from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

                        tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
                        bnb_config = BitsAndBytesConfig(
                            load_in_4bit=True,
                            bnb_4bit_quant_type="nf4",
                            bnb_4bit_use_double_quant=True,
                            bnb_4bit_compute_dtype=torch.float16,
                        )
                        model = AutoModelForCausalLM.from_pretrained(
                            model_dir,
                            local_files_only=True,
                            quantization_config=bnb_config,
                            device_map="auto",
                        )
                        model.eval()
                    else:
                        from airllm import AutoModel

                        # Text-only shell/gateway inference never sends pixel_values; skip loading
                        # multimodal resident towers (e.g. Qwen3.5 model.visual ~879 MiB) onto 4 GiB GPU.
                        load_kwargs: dict[str, Any] = {
                            "layer_shards_saving_path": model_dir,
                            "load_resident": False,
                        }
                        if compression:
                            load_kwargs["compression"] = compression
                        try:
                            model = AutoModel.from_pretrained(model_dir, **load_kwargs)
                        except TypeError:
                            fallback_kwargs: dict[str, Any] = {"layer_shards_saving_path": model_dir}
                            if compression:
                                fallback_kwargs["compression"] = compression
                            model = AutoModel.from_pretrained(model_dir, **fallback_kwargs)
                        tokenizer = model.tokenizer

                    active_key = target_key
                    warm_reused = False
                else:
                    warm_reused = True

                prep_ms = round((time.perf_counter() - t_prep) * 1000.0, 1)

                enable_thinking = bool(req.get("enable_thinking", False))
                rendered_prompt = _render_prompt(
                    tokenizer,
                    req["prompt"],
                    req.get("system_prompt") or "",
                    enable_thinking=enable_thinking,
                )
                max_input_tokens = int(req.get("max_input_tokens", 2048))
                max_new_tokens = int(req.get("max_new_tokens", 256))
                temperature = float(req.get("temperature", 0.4))

                stream_deltas = bool(req.get("stream", False))
                first_token_ms: Optional[float] = None

                if load_mode == "vram_4bit":
                    inputs = tokenizer(
                        [rendered_prompt],
                        return_tensors="pt",
                        truncation=True,
                        max_length=max_input_tokens,
                    ).to(model.device)
                    input_len = int(inputs["input_ids"].shape[-1])

                    t_gen = time.perf_counter()
                    ft_streamer = _LiveTokenStreamer(t_gen, tokenizer=tokenizer, emit_deltas=stream_deltas)
                    gen_kwargs: dict[str, Any] = {
                        "max_new_tokens": max_new_tokens,
                        "use_cache": True,
                        "streamer": ft_streamer,
                    }
                    if temperature <= 0.05:
                        gen_kwargs["do_sample"] = False
                    else:
                        gen_kwargs["do_sample"] = True
                        gen_kwargs["temperature"] = temperature

                    with torch.inference_mode():
                        output_ids = model.generate(**inputs, **gen_kwargs)
                    gen_ms = round((time.perf_counter() - t_gen) * 1000.0, 1)
                    first_token_ms = ft_streamer.first_token_ms
                    gen_ids = output_ids[0][input_len:]
                else:
                    inputs = tokenizer(
                        [rendered_prompt],
                        return_tensors="pt",
                        return_attention_mask=False,
                        truncation=True,
                        max_length=max_input_tokens,
                        padding=False,
                    )
                    input_len = int(inputs["input_ids"].shape[-1])

                    t_gen = time.perf_counter()
                    ft_streamer = _LiveTokenStreamer(t_gen, tokenizer=tokenizer, emit_deltas=stream_deltas)
                    layer_input_ids = (
                        inputs["input_ids"].cuda()
                        if torch.cuda.is_available()
                        else inputs["input_ids"]
                    )
                    layered_kwargs: dict[str, Any] = {
                        "max_new_tokens": max_new_tokens,
                        "use_cache": True,
                        "return_dict_in_generate": True,
                        "streamer": ft_streamer,
                    }
                    if temperature <= 0.05:
                        layered_kwargs["do_sample"] = False
                    else:
                        layered_kwargs["do_sample"] = True
                        layered_kwargs["temperature"] = temperature
                    with torch.inference_mode():
                        output = model.generate(layer_input_ids, **layered_kwargs)
                    gen_ms = round((time.perf_counter() - t_gen) * 1000.0, 1)
                    first_token_ms = ft_streamer.first_token_ms
                    gen_ids = output.sequences[0][input_len:]

                output_tok_count = int(gen_ids.shape[-1])
                res_text = tokenizer.decode(gen_ids, skip_special_tokens=True).strip()
                peak_vram_mb = (
                    round(torch.cuda.max_memory_allocated() / (1024 ** 2), 1)
                    if torch.cuda.is_available()
                    else 0.0
                )
                # Drop transient tensor references immediately so PyTorch caching allocator reuses VRAM blocks
                inputs = None
                gen_ids = None
                output_ids = None
                output = None

                print(
                    json.dumps(
                        {
                            "status": "success",
                            "response": res_text,
                            "warm_reused": warm_reused,
                            "metrics": {
                                "load_mode": load_mode,
                                "compression": compression,
                                "model_dir": model_dir,
                                "prepare_ms": prep_ms,
                                "first_token_ms": first_token_ms,
                                "generate_ms": gen_ms,
                                "input_tokens": input_len,
                                "output_tokens": output_tok_count,
                                "peak_vram_mb": peak_vram_mb,
                            },
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            except Exception as exc:
                request_failed = True
                print(json.dumps({"status": "error", "error": str(exc)}), flush=True)
            finally:
                # On failure (especially CUDA OOM), release active model completely so zero VRAM leaks
                if request_failed:
                    model, tokenizer = _release_active_model(model, tokenizer, torch)
                    active_key = None
                elif load_mode == "airllm_layered":
                    gc.collect()
                    if torch is not None and torch.cuda.is_available():
                        torch.cuda.empty_cache()

            persistent = req.get("persistent")
            if persistent is None:
                persistent = os.getenv("AZARK_AIRLLM_PERSISTENT_WORKER", "true").strip().lower() != "false"
            if not persistent:
                break
    finally:
        _release_active_model(model, tokenizer, torch)


def _arm_linux_parent_death_signal() -> None:
    """Kernel-level safety: if parent process dies/crashes, Linux immediately sends SIGKILL to this worker."""
    if not sys.platform.startswith("linux"):
        return
    if os.getenv("AZARK_AIRLLM_DIE_WITH_PARENT", "1").strip() == "0":
        return
    try:
        import ctypes
        import signal as _sig
        libc = ctypes.CDLL("libc.so.6")
        PR_SET_PDEATHSIG = 1
        libc.prctl(PR_SET_PDEATHSIG, int(_sig.SIGKILL))
    except Exception:
        pass


if __name__ == "__main__":
    _arm_linux_parent_death_signal()
    main()

