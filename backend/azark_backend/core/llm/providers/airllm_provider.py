import asyncio
import json
import logging
import os
import time
from collections import deque
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

from core.llm.base import LLMProvider
from core.llm.providers.contracts import InferenceRequest, InferenceResponse
from core.llm.gpu_arbiter import GPULockTimeoutError, GPUResourceArbiter, kill_process_group

logger = logging.getLogger("AZARK.LLM.AirLLMProvider")

_REPO_ROOT = Path(__file__).resolve().parents[5]


def _default_runtime_python(repo_root: Optional[Path] = None) -> str:
    root = Path(repo_root or _REPO_ROOT).expanduser().resolve()
    executable_relpath = (
        Path("runtime") / "airllm" / ".venv" / "Scripts" / "python.exe"
        if os.name == "nt"
        else Path("runtime") / "airllm" / ".venv" / "bin" / "python"
    )
    configured = os.getenv("AZARK_AIRLLM_PYTHON", "").strip()
    candidates = []
    if configured:
        candidates.append(Path(configured).expanduser())
    candidates.extend(
        (
            root / executable_relpath,
            root.parent / "AZARK" / executable_relpath,
        )
    )

    checked: List[str] = []
    for candidate in candidates:
        executable_path = os.path.abspath(os.path.expanduser(os.fspath(candidate)))
        if executable_path not in checked:
            checked.append(executable_path)
        if os.path.isfile(executable_path) and os.access(executable_path, os.X_OK):
            return executable_path

    paths = ", ".join(checked)
    raise FileNotFoundError(
        "No executable AirLLM Python environment was found. Set "
        "AZARK_AIRLLM_PYTHON to an executable Python path. Checked: "
        f"{paths}"
    )


def _default_model_path() -> str:
    return str(_REPO_ROOT / "models" / "Qwen3.8-27B-layers")


def _default_fast_model_path() -> str:
    return os.getenv("AZARK_AIRLLM_FAST_MODEL_PATH") or str(_REPO_ROOT / "models" / "Qwen3-1.7B")


def _default_tiny_model_path() -> str:
    return os.getenv("AZARK_AIRLLM_TINY_MODEL_PATH") or str(_REPO_ROOT / "models" / "Qwen3-0.6B")


class AirLLMProfileProvider(LLMProvider):
    """
    Lightweight model profile facade bound to a single shared AirLLMProvider worker.
    Ensures all fast, tiny, and deep tiers share one serialized GPU process and bounded queue.
    """

    def __init__(
        self,
        parent: "AirLLMProvider",
        *,
        profile: str,
        model_name: str,
        model_path: str,
        load_mode: str,
        enable_thinking: bool = False,
        default_timeout: Optional[int] = None,
    ) -> None:
        self.parent = parent
        self.profile = profile
        self.model_name = model_name
        self.model_path = model_path
        self.load_mode = load_mode
        self.enable_thinking = enable_thinking
        self.default_timeout = default_timeout or parent.timeout

    def _apply_profile(self, request: InferenceRequest) -> InferenceRequest:
        merged_opts = dict(request.options or {})
        merged_opts.setdefault("model_path", self.model_path)
        merged_opts.setdefault("load_mode", self.load_mode)
        merged_opts.setdefault("enable_thinking", self.enable_thinking)
        merged_opts.setdefault("profile", self.profile)
        return InferenceRequest(
            prompt=request.prompt,
            model=request.model if request.model and request.model != "airllm" else self.model_name,
            system_prompt=request.system_prompt,
            options=merged_opts,
            timeout=request.timeout or self.default_timeout,
        )

    async def health(self) -> Dict[str, Any]:
        base = await self.parent.health()
        profile_exists = Path(self.model_path).exists()
        base["profile"] = self.profile
        base["profile_model_path"] = self.model_path
        base["profile_model_exists"] = profile_exists
        base["profile_load_mode"] = self.load_mode
        if not profile_exists:
            base["status"] = "unhealthy"
        return base

    async def shutdown(self) -> None:
        await self.parent.shutdown()

    async def generate_unified(self, request: InferenceRequest) -> InferenceResponse:
        return await self.parent.generate_unified(self._apply_profile(request))

    async def stream_unified(self, request: InferenceRequest) -> AsyncGenerator[str, None]:
        async for chunk in self.parent.stream_unified(self._apply_profile(request)):
            yield chunk

    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        json_mode: bool = False,
        options: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> str:
        opts = options.copy() if options else {}
        opts.setdefault("temperature", temperature)
        opts.setdefault("model_path", self.model_path)
        opts.setdefault("load_mode", self.load_mode)
        opts.setdefault("enable_thinking", self.enable_thinking)
        opts.setdefault("profile", self.profile)
        timeout = kwargs.get("timeout", self.default_timeout)
        req = InferenceRequest(
            prompt=prompt,
            model=opts.get("model", self.model_name),
            system_prompt=system_prompt,
            options=opts,
            timeout=timeout,
        )
        res = await self.parent.generate_unified(req)
        if res.status == "error":
            raise RuntimeError(res.error)
        return res.text

    async def stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
    ) -> AsyncGenerator[str, None]:
        req = InferenceRequest(
            prompt=prompt,
            model=self.model_name,
            system_prompt=system_prompt,
            options={
                "temperature": temperature,
                "model_path": self.model_path,
                "load_mode": self.load_mode,
                "enable_thinking": self.enable_thinking,
                "profile": self.profile,
            },
            timeout=self.default_timeout,
        )
        async for chunk in self.parent.stream_unified(req):
            yield chunk


class AirLLMProvider(LLMProvider):
    """
    Single Serialized AirLLM Worker Provider for AZARK OS.
    Enforces one active GPU worker process, a bounded waiting queue (default max 5),
    strict offline local artifacts, and deterministic VRAM release on model switches.
    """

    def __init__(
        self,
        runtime_python: Optional[str] = None,
        model_path: Optional[str] = None,
        timeout: int = 1200,
        idle_ttl_seconds: Optional[float] = None,
        max_queue_size: Optional[int] = None,
    ):
        self.runtime_python = (
            os.path.abspath(os.path.expanduser(runtime_python))
            if runtime_python
            else _default_runtime_python()
        )
        self.model_path = model_path or os.getenv("AZARK_AIRLLM_MODEL_PATH") or _default_model_path()
        self.timeout = timeout
        self.idle_ttl_seconds = (
            idle_ttl_seconds
            if idle_ttl_seconds is not None
            else float(os.getenv("AZARK_AIRLLM_IDLE_TTL_SECONDS", "300"))
        )
        self.max_queue_size = (
            max_queue_size
            if max_queue_size is not None
            else int(os.getenv("AZARK_AIRLLM_MAX_QUEUE_SIZE", "5"))
        )
        self.worker_script = Path(__file__).parent / "airllm_worker.py"
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._proc_lock = asyncio.Lock()
        self._gpu_arbiter = GPUResourceArbiter()
        self._idle_timer: Optional[asyncio.Task[None]] = None
        self._active_jobs = 0
        self._waiting_jobs = 0
        self._stderr_tail: deque[str] = deque(maxlen=40)
        self._stderr_task: Optional[asyncio.Task[None]] = None

    def for_profile(self, profile: str = "fast") -> AirLLMProfileProvider:
        """Returns a profile facade bound to this exact serialized AirLLM worker."""
        key = profile.strip().lower()
        if key in {"fast", "dispatcher", "qwen3-1.7b", "qwen3:1.7b"}:
            return AirLLMProfileProvider(
                self,
                profile="fast",
                model_name="qwen3-1.7b",
                model_path=_default_fast_model_path(),
                load_mode="vram_4bit",
                enable_thinking=False,
                default_timeout=180,
            )
        if key in {"tiny", "qwen3-0.6b", "qwen3:0.6b"}:
            return AirLLMProfileProvider(
                self,
                profile="tiny",
                model_name="qwen3-0.6b",
                model_path=_default_tiny_model_path(),
                load_mode="vram_4bit",
                enable_thinking=False,
                default_timeout=120,
            )
        return AirLLMProfileProvider(
            self,
            profile="deep",
            model_name="qwen3.8-27b",
            model_path=self.model_path,
            load_mode="airllm_layered",
            enable_thinking=False,
            default_timeout=self.timeout,
        )

    def _resolve_target_model(self, request: InferenceRequest) -> Tuple[str, Optional[str], str]:
        """Resolves explicit path or model alias into (model_path, load_mode, model_label)."""
        opts = request.options or {}
        explicit_path = opts.get("model_path")
        explicit_mode = opts.get("load_mode")
        model_label = (request.model or "airllm").strip()
        alias = model_label.lower()

        if explicit_path:
            return str(explicit_path), explicit_mode, model_label

        if alias in {"coder", "qwen2.5-coder-3b", "qwen/qwen2.5-coder-3b-instruct"}:
            coder_dir = _REPO_ROOT / "models" / "Qwen2.5-Coder-3B-Instruct"
            if coder_dir.exists():
                return str(coder_dir), explicit_mode or "vram_4bit", "qwen2.5-coder-3b"
            return _default_fast_model_path(), explicit_mode or "vram_4bit", "qwen3-1.7b"
        if alias in {"fast", "qwen3-1.7b", "qwen3:1.7b", "qwen/qwen3-1.7b"}:
            return _default_fast_model_path(), explicit_mode or "vram_4bit", "qwen3-1.7b"
        if alias in {"tiny", "qwen3-0.6b", "qwen3:0.6b", "qwen/qwen3-0.6b"}:
            return _default_tiny_model_path(), explicit_mode or "vram_4bit", "qwen3-0.6b"
        if alias in {"deep", "qwen3.8-27b", "qwen/qwen3.8-27b"}:
            return self.model_path, explicit_mode or "airllm_layered", "qwen3.8-27b"

        return self.model_path, explicit_mode, model_label or "airllm"

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None and not self._idle_timer.done():
            self._idle_timer.cancel()
        self._idle_timer = None

    def _schedule_idle_shutdown(self) -> None:
        self._cancel_idle_timer()
        if self.idle_ttl_seconds <= 0:
            return
        try:
            loop = asyncio.get_running_loop()
            self._idle_timer = loop.create_task(self._idle_shutdown_watchdog())
        except RuntimeError:
            pass

    def _start_stderr_drain(self, stderr: asyncio.StreamReader) -> None:
        if self._stderr_task is not None and not self._stderr_task.done():
            self._stderr_task.cancel()
        self._stderr_tail.clear()
        self._stderr_task = asyncio.create_task(self._drain_stderr(stderr))

    async def _drain_stderr(self, stderr: asyncio.StreamReader) -> None:
        try:
            while True:
                line = await stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="ignore").strip()
                if text:
                    self._stderr_tail.append(text)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _idle_shutdown_watchdog(self) -> None:
        try:
            await asyncio.sleep(self.idle_ttl_seconds)
            async with self._proc_lock:
                if self._active_jobs == 0 and self._waiting_jobs == 0:
                    await self._terminate_worker(graceful=True)
        except asyncio.CancelledError:
            pass

    async def _evict_ollama_vram_best_effort(self) -> None:
        """Unloads any resident Ollama models before 27B layered execution on 4 GiB GPUs."""
        ollama_base = (os.getenv("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
        if not ollama_base.startswith("http"):
            ollama_base = f"http://{ollama_base}"
        try:
            import urllib.request

            def _evict_sync() -> None:
                req = urllib.request.Request(f"{ollama_base}/api/ps", method="GET")
                with urllib.request.urlopen(req, timeout=0.8) as resp:
                    ps_data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
                for item in ps_data.get("models") or []:
                    name = item.get("name") or item.get("model")
                    if not name:
                        continue
                    body = json.dumps({"model": name, "keep_alive": 0}).encode("utf-8")
                    ev_req = urllib.request.Request(
                        f"{ollama_base}/api/generate",
                        data=body,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(ev_req, timeout=1.5):
                            pass
                    except Exception:
                        pass

            await asyncio.to_thread(_evict_sync)
        except Exception:
            pass

    async def _terminate_worker(self, graceful: bool = True) -> None:
        stderr_task = self._stderr_task
        self._stderr_task = None
        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if graceful and proc.stdin is not None and proc.returncode is None:
                proc.stdin.write(b'{"command": "shutdown"}\n')
                await proc.stdin.drain()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
                return
        except Exception:
            pass
        try:
            if proc.returncode is None:
                if isinstance(proc, asyncio.subprocess.Process) and proc.pid:
                    await asyncio.to_thread(kill_process_group, proc.pid, 1.5)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except Exception:
                        pass
                else:
                    proc.terminate()
                    await asyncio.sleep(0.1)
                    if proc.returncode is None:
                        proc.kill()
        except ProcessLookupError:
            pass

    async def shutdown(self) -> None:
        """Explicitly shuts down any warm AirLLM worker process and frees VRAM."""
        self._cancel_idle_timer()
        async with self._proc_lock:
            await self._terminate_worker(graceful=True)

    async def health(self) -> Dict[str, Any]:
        has_python = Path(self.runtime_python).exists()
        has_model = Path(self.model_path).exists()
        has_fast_model = Path(_default_fast_model_path()).exists()
        warm_alive = self._proc is not None and getattr(self._proc, "returncode", None) is None
        status = "healthy" if has_python and has_model else "unhealthy"
        return {
            "provider": "airllm",
            "status": status,
            "runtime_python_exists": has_python,
            "model_path_exists": has_model,
            "fast_model_path_exists": has_fast_model,
            "warm_worker_active": warm_alive,
            "idle_ttl_seconds": self.idle_ttl_seconds,
            "active_jobs": self._active_jobs,
            "waiting_jobs": self._waiting_jobs,
            "max_queue_size": self.max_queue_size,
        }

    @staticmethod
    def _parse_worker_lines(raw_text: str) -> Optional[Dict[str, Any]]:
        for line in reversed(raw_text.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    data = json.loads(line)
                    if data.get("status") in {"success", "error", "pong", "shutdown"}:
                        return data
                except json.JSONDecodeError:
                    continue
        return None

    async def _read_single_response(self, stdout: asyncio.StreamReader) -> Dict[str, Any]:
        while True:
            raw_line = await stdout.readline()
            if not raw_line:
                raise EOFError("AirLLM worker closed stdout unexpectedly.")
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    data = json.loads(line)
                    if data.get("status") in {"success", "error", "pong", "shutdown"}:
                        return data
                except json.JSONDecodeError:
                    continue

    async def _read_stream_event(self, stdout: asyncio.StreamReader) -> Dict[str, Any]:
        while True:
            raw_line = await stdout.readline()
            if not raw_line:
                raise EOFError("AirLLM worker closed stdout unexpectedly.")
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    data = json.loads(line)
                    if data.get("status") in {"delta", "success", "error"}:
                        return data
                except json.JSONDecodeError:
                    continue

    async def generate_unified(self, request: InferenceRequest) -> InferenceResponse:
        target_path, load_mode, model_label = self._resolve_target_model(request)
        opts = request.options or {}

        # Enforce bounded waiting queue before awaiting the single GPU worker lock
        if self._proc_lock.locked():
            if self._waiting_jobs >= self.max_queue_size:
                return InferenceResponse(
                    text="",
                    model=model_label,
                    provider="airllm",
                    status="error",
                    error=f"AirLLM inference queue full (max waiting jobs: {self.max_queue_size})",
                    metadata={
                        "queue_rejected": True,
                        "waiting_jobs": self._waiting_jobs,
                        "max_queue_size": self.max_queue_size,
                    },
                )

        payload: Dict[str, Any] = {
            "prompt": request.prompt,
            "model_path": target_path,
            "max_input_tokens": opts.get("max_input_tokens", 2048),
            "max_new_tokens": opts.get("max_new_tokens", 256),
            "temperature": opts.get("temperature", 0.4),
            "system_prompt": request.system_prompt or "",
            "enable_thinking": bool(opts.get("enable_thinking", False)),
            "persistent": False if load_mode == "airllm_layered" else True,
        }
        if load_mode:
            payload["load_mode"] = load_mode

        payload_str = json.dumps(payload) + "\n"

        t_enqueue = time.perf_counter()
        counted_as_waiting = self._proc_lock.locked()
        if counted_as_waiting:
            self._waiting_jobs += 1

        try:
            async with self._proc_lock:
                if counted_as_waiting:
                    self._waiting_jobs = max(0, self._waiting_jobs - 1)
                    counted_as_waiting = False

                try:
                    gpu_lease = await self._gpu_arbiter.async_acquire(
                        owner="airllm_generate",
                        engine="airllm",
                        timeout_s=min(float(request.timeout), 60.0),
                    )
                except GPULockTimeoutError as exc:
                    return InferenceResponse(
                        text="",
                        model=model_label,
                        provider="airllm",
                        status="error",
                        error=str(exc),
                    )

                queue_wait_ms = round((time.perf_counter() - t_enqueue) * 1000.0, 1)
                self._active_jobs += 1
                try:
                    self._cancel_idle_timer()
                    if load_mode == "airllm_layered":
                        await self._evict_ollama_vram_best_effort()
                    proc = self._proc
                    if proc is None or getattr(proc, "returncode", None) is not None:
                        try:
                            worker_env = dict(os.environ)
                            worker_env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
                            proc = await asyncio.create_subprocess_exec(
                                self.runtime_python,
                                str(self.worker_script),
                                stdin=asyncio.subprocess.PIPE,
                                stdout=asyncio.subprocess.PIPE,
                                stderr=asyncio.subprocess.PIPE,
                                env=worker_env,
                                start_new_session=(os.name != "nt"),
                            )
                            if isinstance(proc, asyncio.subprocess.Process) and proc.stderr is not None:
                                self._start_stderr_drain(proc.stderr)
                        except Exception as exc:
                            return InferenceResponse(
                                text="",
                                model=model_label,
                                provider="airllm",
                                status="error",
                                error=str(exc),
                            )

                    # Preserve single-shot communicate() path when subprocess is mocked in unit tests
                    if not isinstance(proc, asyncio.subprocess.Process):
                        try:
                            stdout, stderr = await asyncio.wait_for(
                                proc.communicate(input=payload_str.encode("utf-8")),
                                timeout=request.timeout,
                            )
                            stdout_text = stdout.decode("utf-8", errors="ignore").strip()
                            stderr_text = stderr.decode("utf-8", errors="ignore").strip() if stderr else ""
                            data = self._parse_worker_lines(stdout_text)
                            if data is not None:
                                if data["status"] == "success":
                                    metrics = dict(data.get("metrics", {}))
                                    metrics["queue_wait_ms"] = queue_wait_ms
                                    return InferenceResponse(
                                        text=data.get("response", ""),
                                        model=model_label,
                                        provider="airllm",
                                        metadata={"metrics": metrics},
                                    )
                                return InferenceResponse(
                                    text="",
                                    model=model_label,
                                    provider="airllm",
                                    status="error",
                                    error=data.get("error"),
                                )
                            err_detail = (
                                f"Invalid worker output (stderr: {stderr_text[-300:]})"
                                if stderr_text
                                else "Invalid worker output"
                            )
                            return InferenceResponse(
                                text="",
                                model=model_label,
                                provider="airllm",
                                status="error",
                                error=err_detail,
                            )
                        except asyncio.TimeoutError:
                            try:
                                proc.terminate()
                                await asyncio.sleep(0.1)
                                if proc.returncode is None:
                                    proc.kill()
                            except ProcessLookupError:
                                pass
                            return InferenceResponse(
                                text="",
                                model=model_label,
                                provider="airllm",
                                status="error",
                                error="Worker timeout",
                            )
                        except Exception as exc:
                            try:
                                proc.kill()
                            except ProcessLookupError:
                                pass
                            return InferenceResponse(
                                text="",
                                model=model_label,
                                provider="airllm",
                                status="error",
                                error=str(exc),
                            )

                    # Persistent warm worker IPC path for live runtime
                    self._proc = proc
                    try:
                        assert proc.stdin is not None and proc.stdout is not None
                        proc.stdin.write(payload_str.encode("utf-8"))
                        await proc.stdin.drain()

                        data = await asyncio.wait_for(
                            self._read_single_response(proc.stdout),
                            timeout=request.timeout,
                        )
                        self._schedule_idle_shutdown()
                        if data["status"] == "success":
                            metrics = dict(data.get("metrics", {}))
                            metrics["queue_wait_ms"] = queue_wait_ms
                            return InferenceResponse(
                                text=data.get("response", ""),
                                model=model_label,
                                provider="airllm",
                                metadata={
                                    "warm_reused": data.get("warm_reused", False),
                                    "metrics": metrics,
                                },
                            )
                        return InferenceResponse(
                            text="",
                            model=model_label,
                            provider="airllm",
                            status="error",
                            error=data.get("error", "AirLLM worker returned error"),
                        )
                    except asyncio.TimeoutError:
                        await self._terminate_worker(graceful=False)
                        return InferenceResponse(
                            text="",
                            model=model_label,
                            provider="airllm",
                            status="error",
                            error="Worker timeout",
                        )
                    except Exception as exc:
                        stderr_hint = " | ".join(list(self._stderr_tail)[-5:])
                        await self._terminate_worker(graceful=False)
                        err_msg = f"{exc} (stderr: {stderr_hint})" if stderr_hint else str(exc)
                        return InferenceResponse(
                            text="",
                            model=model_label,
                            provider="airllm",
                            status="error",
                            error=err_msg,
                        )
                finally:
                    if load_mode == "airllm_layered":
                        await self._terminate_worker(graceful=False)
                    gpu_lease.release()
                    self._active_jobs = max(0, self._active_jobs - 1)
        finally:
            if counted_as_waiting:
                self._waiting_jobs = max(0, self._waiting_jobs - 1)

    async def stream_unified(self, request: InferenceRequest) -> AsyncGenerator[str, None]:
        """Streams token deltas live from the persistent AirLLM worker (falls back cleanly for mocks)."""
        target_path, load_mode, model_label = self._resolve_target_model(request)
        opts = request.options or {}

        if self._proc_lock.locked() and self._waiting_jobs >= self.max_queue_size:
            raise RuntimeError(
                f"AirLLM inference queue full (max waiting jobs: {self.max_queue_size})"
            )

        payload: Dict[str, Any] = {
            "prompt": request.prompt,
            "model_path": target_path,
            "max_input_tokens": opts.get("max_input_tokens", 2048),
            "max_new_tokens": opts.get("max_new_tokens", 256),
            "temperature": opts.get("temperature", 0.4),
            "system_prompt": request.system_prompt or "",
            "enable_thinking": bool(opts.get("enable_thinking", False)),
            "persistent": False if load_mode == "airllm_layered" else True,
            "stream": True,
        }
        if load_mode:
            payload["load_mode"] = load_mode
        payload_str = json.dumps(payload) + "\n"

        counted_as_waiting = self._proc_lock.locked()
        if counted_as_waiting:
            self._waiting_jobs += 1

        try:
            async with self._proc_lock:
                if counted_as_waiting:
                    self._waiting_jobs = max(0, self._waiting_jobs - 1)
                    counted_as_waiting = False

                gpu_lease_stream = await self._gpu_arbiter.async_acquire(
                    owner="airllm_stream",
                    engine="airllm",
                    timeout_s=min(float(request.timeout), 60.0),
                )
                self._active_jobs += 1
                try:
                    self._cancel_idle_timer()
                    if load_mode == "airllm_layered":
                        await self._evict_ollama_vram_best_effort()
                    proc = self._proc
                    if proc is None or getattr(proc, "returncode", None) is not None:
                        worker_env = dict(os.environ)
                        worker_env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
                        proc = await asyncio.create_subprocess_exec(
                            self.runtime_python,
                            str(self.worker_script),
                            stdin=asyncio.subprocess.PIPE,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                            env=worker_env,
                            start_new_session=(os.name != "nt"),
                        )
                        if isinstance(proc, asyncio.subprocess.Process) and proc.stderr is not None:
                            self._start_stderr_drain(proc.stderr)

                    # Preserve compatibility with mocked subprocesses in unit tests
                    if not isinstance(proc, asyncio.subprocess.Process):
                        stdout, stderr = await asyncio.wait_for(
                            proc.communicate(input=payload_str.encode("utf-8")),
                            timeout=request.timeout,
                        )
                        data = self._parse_worker_lines(stdout.decode("utf-8", errors="ignore").strip())
                        if data is None:
                            raise RuntimeError("Invalid worker output")
                        if data["status"] == "error":
                            raise RuntimeError(data.get("error") or "AirLLM worker error")
                        yield data.get("response", "")
                        return

                    self._proc = proc
                    assert proc.stdin is not None and proc.stdout is not None
                    proc.stdin.write(payload_str.encode("utf-8"))
                    await proc.stdin.drain()

                    deadline = time.monotonic() + float(request.timeout)
                    emitted_any = False
                    try:
                        while True:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise asyncio.TimeoutError()
                            event = await asyncio.wait_for(
                                self._read_stream_event(proc.stdout),
                                timeout=remaining,
                            )
                            st = event.get("status")
                            if st == "delta":
                                delta_txt = event.get("text") or ""
                                if delta_txt:
                                    emitted_any = True
                                    yield delta_txt
                            elif st == "success":
                                self._schedule_idle_shutdown()
                                if not emitted_any:
                                    final_txt = event.get("response") or ""
                                    if final_txt:
                                        yield final_txt
                                return
                            elif st == "error":
                                self._schedule_idle_shutdown()
                                raise RuntimeError(event.get("error") or f"AirLLM worker error ({model_label})")
                    except asyncio.TimeoutError:
                        await self._terminate_worker(graceful=False)
                        raise RuntimeError("Worker timeout")
                    except (GeneratorExit, asyncio.CancelledError):
                        # Client disconnected or task cancelled; kill worker process group immediately
                        await self._terminate_worker(graceful=False)
                        raise
                    except Exception:
                        if self._proc is proc and proc.returncode is None:
                            await self._terminate_worker(graceful=False)
                        raise
                finally:
                    if load_mode == "airllm_layered":
                        await self._terminate_worker(graceful=False)
                    gpu_lease_stream.release()
                    self._active_jobs = max(0, self._active_jobs - 1)
        finally:
            if counted_as_waiting:
                self._waiting_jobs = max(0, self._waiting_jobs - 1)

    # Backward compatibility
    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        json_mode: bool = False,
        options: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> str:
        opts = options.copy() if options else {}
        if "temperature" not in opts:
            opts["temperature"] = temperature
        timeout = kwargs.get("timeout", self.timeout)
        req = InferenceRequest(
            prompt=prompt,
            model=opts.get("model", "airllm"),
            system_prompt=system_prompt,
            options=opts,
            timeout=timeout,
        )
        res = await self.generate_unified(req)
        if res.status == "error":
            raise RuntimeError(res.error)
        return res.text

    async def stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
    ) -> AsyncGenerator[str, None]:
        req = InferenceRequest(
            prompt=prompt,
            model="airllm",
            system_prompt=system_prompt,
            options={"temperature": temperature},
            timeout=self.timeout,
        )
        async for chunk in self.stream_unified(req):
            yield chunk
