"""
AZARK OS — Full-Stack Offline E2E Benchmark (Kiwix/Qdrant -> D0 -> D1 -> D2 -> D2.5 -> D3 27B).
100% real offline execution (zero mocks), guarded by GPUResourceArbiter, thermal/zram safety
limits, process-group cleanup, and 5-second background hardware telemetry logging.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.llm.gpu_arbiter import (  # noqa: E402
    GPUResourceArbiter,
    evict_ollama_models_sync,
    kill_process_group,
    read_gpu_lock_holder,
    terminate_stray_airllm_workers,
)

OLLAMA_URL = "http://127.0.0.1:11434"
QDRANT_URL = "http://127.0.0.1:16333"
KIWIX_URL = "http://127.0.0.1:8090"

MODEL_D1 = "qwen3:1.7b"
MODEL_D2_FAST = "qwen2.5-coder:3b"
MODEL_D2_CORE = "hf.co/turintech/Qwen3.5-4B-Artemis-GGUF:Q4_K_M"
MODEL_D25 = "pdurugyan/qwen3.5-9b-deepseek-v4-flash-Q4_K_M-v_2:latest"

AIRLLM_PYTHON = REPO_ROOT / "runtime" / "airllm" / ".venv" / "bin" / "python"
AIRLLM_WORKER = BACKEND_ROOT / "core" / "llm" / "providers" / "airllm_worker.py"
AIRLLM_MODEL_27B = REPO_ROOT / "models" / "Qwen3.8-27B-layers"
RUFF_BIN = str(Path(sys.executable).absolute().parent / "ruff")
FENCE = "`" * 3

SOFT_THERMAL_C = 80.0
RESUME_THERMAL_C = 72.0
HARD_THERMAL_C = 86.0
ZRAM_HEAVY_GUARD_MIB = 8500.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _port_up(port: int) -> bool:
    s = socket.socket()
    s.settimeout(0.8)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def _read_hw_snapshot() -> Dict[str, Any]:
    snap: Dict[str, Any] = {
        "gpu_temp_c": -1.0,
        "gpu_power_w": -1.0,
        "gpu_util_pct": -1.0,
        "vram_used_mib": -1,
        "vram_free_mib": -1,
        "ram_used_mib": -1.0,
        "ram_avail_mib": -1.0,
        "zram_used_mib": -1.0,
        "cpu_load_1m": -1.0,
    }
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=temperature.gpu,power.draw,utilization.gpu,memory.used,memory.free",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5.0,
        ).strip().splitlines()[0]
        parts = [float(x.strip()) for x in out.split(",")[:5]]
        snap["gpu_temp_c"] = round(parts[0], 2)
        snap["gpu_power_w"] = round(parts[1], 2)
        snap["gpu_util_pct"] = round(parts[2], 1)
        snap["vram_used_mib"] = int(parts[3])
        snap["vram_free_mib"] = int(parts[4])
    except Exception:
        pass

    try:
        meminfo: Dict[str, int] = {}
        for ln in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in ln:
                k, v = ln.split(":", 1)
                toks = v.strip().split()
                if toks and toks[0].isdigit():
                    meminfo[k] = int(toks[0])
        total_k = meminfo.get("MemTotal", 0)
        avail_k = meminfo.get("MemAvailable", 0)
        snap["ram_avail_mib"] = round(avail_k / 1024.0, 1)
        snap["ram_used_mib"] = round((total_k - avail_k) / 1024.0, 1)
    except Exception:
        pass

    try:
        sw = subprocess.check_output(["swapon", "--show=USED", "--bytes", "--noheadings"], text=True, timeout=3.0).strip()
        snap["zram_used_mib"] = round(sum(int(x) for x in sw.splitlines() if x.strip()) / (1024 * 1024), 1)
    except Exception:
        pass

    try:
        snap["cpu_load_1m"] = round(os.getloadavg()[0], 2)
    except Exception:
        pass
    return snap


class TelemetrySampler:
    def __init__(self, csv_path: Path, interval_s: float = 5.0):
        self.csv_path = csv_path
        self.interval_s = interval_s
        self.active_stage = "init"
        self.t0 = time.monotonic()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.peak_temp_c = 0.0
        self.peak_vram_mib = 0
        self.peak_zram_mib = 0.0
        self.peak_power_w = 0.0
        self.samples = 0

    def start(self) -> None:
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)
        with self.csv_path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerow([
                "ts_utc", "elapsed_s", "active_stage",
                "gpu_temp_c", "gpu_power_w", "gpu_util_pct",
                "vram_used_mib", "vram_free_mib",
                "ram_used_mib", "ram_avail_mib", "zram_used_mib",
                "cpu_load_1m", "gpu_lock_owner",
            ])
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            hw = _read_hw_snapshot()
            lock_meta = read_gpu_lock_holder()
            owner = lock_meta.get("owner", "idle") if lock_meta.get("locked") else "idle"
            self.peak_temp_c = max(self.peak_temp_c, hw["gpu_temp_c"])
            self.peak_vram_mib = max(self.peak_vram_mib, hw["vram_used_mib"])
            self.peak_zram_mib = max(self.peak_zram_mib, hw["zram_used_mib"])
            self.peak_power_w = max(self.peak_power_w, hw["gpu_power_w"])
            self.samples += 1
            with self.csv_path.open("a", encoding="utf-8", newline="") as f:
                csv.writer(f).writerow([
                    _now_iso(), round(time.monotonic() - self.t0, 1), self.active_stage,
                    hw["gpu_temp_c"], hw["gpu_power_w"], hw["gpu_util_pct"],
                    hw["vram_used_mib"], hw["vram_free_mib"],
                    hw["ram_used_mib"], hw["ram_avail_mib"], hw["zram_used_mib"],
                    hw["cpu_load_1m"], owner,
                ])
            self._stop.wait(self.interval_s)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)


def _extract_code(text: str) -> str:
    pat = re.escape(FENCE) + r"(?:python)?\s*\n(.*?)" + re.escape(FENCE)
    m = re.search(pat, text, flags=re.DOTALL | re.IGNORECASE)
    return (m.group(1) if m else text).strip() + "\n"


def _verify_python(code: str, test_script: str) -> Tuple[bool, str, float]:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory() as td:
        mod_p = Path(td) / "target_mod.py"
        tst_p = Path(td) / "run_check.py"
        mod_p.write_text(code, encoding="utf-8")
        tst_p.write_text(test_script, encoding="utf-8")

        c1 = subprocess.run([sys.executable, "-m", "py_compile", str(mod_p)], capture_output=True, text=True)
        if c1.returncode != 0:
            return False, f"py_compile: {c1.stderr.strip()[:160]}", round((time.perf_counter() - t0) * 1000, 1)

        if Path(RUFF_BIN).exists():
            c2 = subprocess.run([RUFF_BIN, "check", "--select", "E9,F63,F7,F82", str(mod_p)], capture_output=True, text=True)
            if c2.returncode != 0:
                return False, f"ruff: {(c2.stdout + c2.stderr).strip()[:160]}", round((time.perf_counter() - t0) * 1000, 1)

        try:
            c3 = subprocess.run([sys.executable, str(tst_p)], cwd=td, capture_output=True, text=True, timeout=12.0)
        except subprocess.TimeoutExpired:
            return False, "test_timeout_12s", round((time.perf_counter() - t0) * 1000, 1)
        if c3.returncode != 0:
            tail = (c3.stderr or c3.stdout).strip().splitlines()
            return False, f"assert: {(tail[-1] if tail else 'failed')[:160]}", round((time.perf_counter() - t0) * 1000, 1)
        return True, "PASS", round((time.perf_counter() - t0) * 1000, 1)


def _ollama_chat(
    arbiter: GPUResourceArbiter,
    owner: str,
    model: str,
    system: str,
    user: str,
    num_predict: int = 900,
    timeout_s: float = 180.0,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "keep_alive": "45s",
        "options": {"temperature": 0.1, "num_predict": num_predict},
    }
    if any(k in model.lower() for k in ("qwen3", "artemis", "deepseek")):
        payload["think"] = False

    t0 = time.perf_counter()
    with arbiter.acquire(owner=owner, engine="ollama", timeout_s=60.0, evict_other=True):
        with httpx.Client(trust_env=False, timeout=timeout_s) as cli:
            res = cli.post(f"{OLLAMA_URL}/api/chat", json=payload)
            if res.status_code == 400 and "think" in payload:
                payload.pop("think", None)
                res = cli.post(f"{OLLAMA_URL}/api/chat", json=payload)
            res.raise_for_status()
            data = res.json()
            hw = _read_hw_snapshot()
    wall_s = round(time.perf_counter() - t0, 2)
    ev_cnt = int(data.get("eval_count") or 0)
    ev_sec = max((data.get("eval_duration") or 1) / 1e9, 1e-6)
    tps = round(ev_cnt / ev_sec, 1) if ev_cnt > 0 else 0.0
    content = ((data.get("message") or {}).get("content") or "").strip()
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    return {
        "content": content,
        "wall_s": wall_s,
        "eval_tokens": ev_cnt,
        "tps": tps,
        "vram_used_mib": hw["vram_used_mib"],
        "gpu_temp_c": hw["gpu_temp_c"],
        "zram_used_mib": hw["zram_used_mib"],
    }


def _stage_knowledge_grounding(arbiter: GPUResourceArbiter, query: str) -> Dict[str, Any]:
    """Queries live Kiwix (:8090) and live Qdrant (azark_offline_knowledge) with matched embedding dim."""
    t0 = time.perf_counter()
    kiwix_ok = False
    kiwix_hits = 0
    kiwix_ms = 0.0
    try:
        tk = time.perf_counter()
        with httpx.Client(trust_env=False, timeout=6.0) as cli:
            kr = cli.get(f"{KIWIX_URL}/search", params={"pattern": query, "books.filter.lang": "eng"})
            kiwix_ms = round((time.perf_counter() - tk) * 1000.0, 1)
            if kr.status_code == 200:
                kiwix_ok = True
                kiwix_hits = len(re.findall(r"<a\s+href=", kr.text, flags=re.IGNORECASE))
    except Exception:
        pass

    qdrant_ok = False
    qdrant_hits = 0
    qdrant_top = 0.0
    qdrant_ms = 0.0
    embed_model = "nomic-embed-text:v1.5"
    try:
        tq = time.perf_counter()
        with httpx.Client(trust_env=False, timeout=10.0) as cli:
            col = cli.get(f"{QDRANT_URL}/collections/azark_offline_knowledge")
            vec_size = 768
            if col.status_code == 200:
                vec_cfg = col.json().get("result", {}).get("config", {}).get("params", {}).get("vectors", {})
                if isinstance(vec_cfg, dict) and "size" in vec_cfg:
                    vec_size = int(vec_cfg["size"])
            embed_model = "qwen3-embedding:0.6b" if vec_size >= 1000 else "nomic-embed-text:v1.5"

        with arbiter.acquire(owner="e2e_embed", engine="ollama", timeout_s=30.0, evict_other=True):
            with httpx.Client(trust_env=False, timeout=20.0) as cli:
                er = cli.post(f"{OLLAMA_URL}/api/embeddings", json={"model": embed_model, "prompt": query, "keep_alive": "20s"})
                vec = er.json().get("embedding") if er.status_code == 200 else None

        if isinstance(vec, list) and len(vec) == vec_size:
            with httpx.Client(trust_env=False, timeout=8.0) as cli:
                sr = cli.post(
                    f"{QDRANT_URL}/collections/azark_offline_knowledge/points/search",
                    json={"vector": vec, "limit": 3, "with_payload": True},
                )
                if sr.status_code == 200:
                    pts = sr.json().get("result") or []
                    qdrant_ok = True
                    qdrant_hits = len(pts)
                    if pts:
                        qdrant_top = round(float(pts[0].get("score", 0.0)), 4)
        qdrant_ms = round((time.perf_counter() - tq) * 1000.0, 1)
    except Exception:
        pass

    return {
        "ok": kiwix_ok and qdrant_ok,
        "wall_s": round(time.perf_counter() - t0, 2),
        "kiwix_ok": kiwix_ok,
        "kiwix_hits": kiwix_hits,
        "kiwix_ms": kiwix_ms,
        "qdrant_ok": qdrant_ok,
        "qdrant_hits": qdrant_hits,
        "qdrant_top_score": qdrant_top,
        "qdrant_ms": qdrant_ms,
        "embed_model": embed_model,
    }


def _kiwix_error_hint(error_text: str) -> str:
    tokens = [t for t in ("ValueError", "TypeError", "AttributeError", "KeyError", "pathlib", "asyncio", "subprocess", "json") if t.lower() in error_text.lower()]
    q = " ".join(tokens[:2]) or "python exception"
    try:
        with httpx.Client(trust_env=False, timeout=4.0) as cli:
            r = cli.get(f"{KIWIX_URL}/search", params={"pattern": q, "books.filter.lang": "eng"})
            if r.status_code == 200:
                titles = re.findall(r"<a[^>]*>(.*?)</a>", r.text, flags=re.IGNORECASE | re.DOTALL)
                clean = [re.sub(r"<.*?>|\s+", " ", t).strip() for t in titles if t.strip()][:3]
                if clean:
                    return f"Offline Kiwix reference hits for '{q}': " + "; ".join(clean)
    except Exception:
        pass
    return ""


def _stage_airllm_27b(arbiter: GPUResourceArbiter, prompt: str, max_new_tokens: int = 20, timeout_s: int = 540) -> Dict[str, Any]:
    """Runs isolated AirLLM 27B 4-bit inference with strict GPU lock, Ollama eviction, and leak check."""
    evict_ollama_models_sync()
    terminate_stray_airllm_workers()
    time.sleep(1.5)
    hw_before = _read_hw_snapshot()

    req = {
        "prompt": prompt,
        "model_path": str(AIRLLM_MODEL_27B),
        "load_mode": "airllm_layered",
        "compression": "4bit",
        "max_input_tokens": 256,
        "max_new_tokens": max_new_tokens,
        "temperature": 0.2,
        "enable_thinking": False,
        "persistent": False,
    }

    t0 = time.perf_counter()
    status = "error"
    err_note = ""
    metrics: Dict[str, Any] = {}
    resp_text = ""

    with arbiter.acquire(owner="e2e_d3_27b", engine="airllm", timeout_s=60.0, evict_other=True):
        proc = subprocess.Popen(
            [str(AIRLLM_PYTHON), str(AIRLLM_WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "AZARK_AIRLLM_PERSISTENT_WORKER": "false"},
            start_new_session=True,
        )
        try:
            stdout_text, stderr_text = proc.communicate(input=json.dumps(req) + "\n", timeout=timeout_s)
            parsed = None
            for ln in reversed(stdout_text.splitlines()):
                ln = ln.strip()
                if ln.startswith("{") and ln.endswith("}"):
                    try:
                        parsed = json.loads(ln)
                        break
                    except Exception:
                        pass
            if parsed and parsed.get("status") == "success":
                status = "pass"
                resp_text = str(parsed.get("response", "")).strip()
                metrics = dict(parsed.get("metrics") or {})
            else:
                err_note = str((parsed or {}).get("error") or stderr_text[-260:] or "empty_output")
        except subprocess.TimeoutExpired:
            err_note = f"timeout_{timeout_s}s"
        finally:
            if proc.poll() is None:
                kill_process_group(proc.pid, grace_s=2.0)
                try:
                    proc.wait(timeout=3.0)
                except Exception:
                    pass

    wall_s = round(time.perf_counter() - t0, 2)
    time.sleep(1.5)
    hw_after = _read_hw_snapshot()
    leak_mib = max(0, hw_after["vram_used_mib"] - hw_before["vram_used_mib"])
    out_toks = int(metrics.get("output_tokens") or 0)
    gen_ms = float(metrics.get("generate_ms") or 0.0)
    tps = round(out_toks / max(gen_ms / 1000.0, 1e-6), 3) if out_toks > 0 else 0.0

    return {
        "ok": status == "pass" and len(resp_text) > 8,
        "wall_s": wall_s,
        "prepare_s": round(float(metrics.get("prepare_ms") or 0.0) / 1000.0, 2),
        "first_token_s": round(float(metrics.get("first_token_ms") or 0.0) / 1000.0, 2),
        "generate_s": round(gen_ms / 1000.0, 2),
        "output_tokens": out_toks,
        "tps": tps,
        "peak_vram_mib": round(float(metrics.get("peak_vram_mb") or 0.0), 1),
        "vram_leak_mib": leak_mib,
        "leak_clean": leak_mib <= 64,
        "gpu_temp_c": hw_after["gpu_temp_c"],
        "zram_used_mib": hw_after["zram_used_mib"],
        "response_preview": resp_text[:180],
        "note": "PASS" if status == "pass" else err_note[:180],
    }


SCENARIOS: List[Dict[str, Any]] = [
    {
        "id": "rate_limiter",
        "kb_query": "python collections deque monotonic time",
        "d1_prompt": 'Classify this request into a single raw JSON object. Pick ONE tier from ["D1","D2","D2.5","D3"], ONE domain from ["coding","security","ops"], and boolean needs_tests. Example: {"tier":"D2","domain":"ops","needs_tests":false}. Request: "Implement a SlidingWindowRateLimiter class in Python with unit tests."',
        "d1_expected_domain": "coding",
        "d2_fast_prompt": (
            "Fix this bug: TokenBucket.consume returns True even when tokens < cost.\n"
            f"{FENCE}python\nclass TokenBucket:\n"
            "    def __init__(self, capacity: float):\n"
            "        self.capacity = float(capacity)\n"
            "        self.tokens = float(capacity)\n"
            "    def consume(self, cost: float) -> bool:\n"
            "        self.tokens -= cost\n"
            "        return True\n"
            "    def refill(self, amount: float) -> None:\n"
            "        self.tokens = min(self.capacity, self.tokens + max(0.0, amount))\n"
            f"{FENCE}\n"
            "Fix consume(cost): raise ValueError if cost <= 0; if self.tokens >= cost subtract and return True, else leave tokens unchanged and return False. "
            f"Return ONLY Python code inside {FENCE}python{FENCE}."
        ),
        "d2_fast_test": """
from target_mod import TokenBucket
tb = TokenBucket(5.0)
assert tb.consume(3.0) is True and tb.tokens == 2.0
assert tb.consume(3.0) is False and tb.tokens == 2.0
tb.refill(10.0)
assert tb.tokens == 5.0
try:
    tb.consume(0.0)
    raise AssertionError("expected ValueError")
except ValueError:
    pass
""",
        "d2_core_prompt": (
            "Implement SlidingWindowRateLimiter in Python:\n"
            "- __init__(self, max_calls: int, window_seconds: float, clock=time.monotonic): raise ValueError if max_calls<=0 or window_seconds<=0.\n"
            "- allow(self, key: str) -> bool: prune timestamps <= now - window_seconds; if len < max_calls append now and return True else False.\n"
            "- remaining(self, key: str) -> int: remaining calls for key.\n"
            f"Return ONLY Python code in a single {FENCE}python{FENCE} block."
        ),
        "d2_core_test": """
from target_mod import SlidingWindowRateLimiter
now = [100.0]
rl = SlidingWindowRateLimiter(2, 10.0, clock=lambda: now[0])
assert rl.remaining("k") == 2
assert rl.allow("k") is True and rl.allow("k") is True and rl.allow("k") is False
assert rl.remaining("k") == 0
now[0] = 110.5
assert rl.remaining("k") == 2 and rl.allow("k") is True
try:
    SlidingWindowRateLimiter(-1, 5.0)
    raise AssertionError("ValueError expected")
except ValueError:
    pass
""",
        "d25_prompt": (
            "Implement a Python module with `CircuitBreaker(failure_threshold: int, recovery_timeout: float, clock=time.monotonic)`:\n"
            "- States: 'closed', 'open', 'half_open'.\n"
            "- `allow_request() -> bool`: True when closed; when open, transition to half_open and return True if now - opened_at >= recovery_timeout else False; in half_open return True.\n"
            "- `record_success()`: resets failure_count=0 and sets state='closed'.\n"
            "- `record_failure()`: increments failure_count; if state=='half_open' or failure_count >= failure_threshold, sets state='open' and opened_at=clock().\n"
            f"Return ONLY Python code in a single {FENCE}python{FENCE} block."
        ),
        "d25_test": """
from target_mod import CircuitBreaker
now = [10.0]
cb = CircuitBreaker(2, 5.0, clock=lambda: now[0])
assert cb.state == "closed" and cb.allow_request() is True
cb.record_failure()
assert cb.state == "closed"
cb.record_failure()
assert cb.state == "open" and cb.allow_request() is False
now[0] = 16.0
assert cb.allow_request() is True and cb.state == "half_open"
cb.record_failure()
assert cb.state == "open"
now[0] = 22.0
assert cb.allow_request() is True
cb.record_success()
assert cb.state == "closed"
""",
        "d3_prompt": "In one technical sentence, explain how a cross-process flock GPU arbiter prevents CUDA OOM on a 4GB VRAM laptop.",
    },
    {
        "id": "security_sandbox",
        "kb_query": "python pathlib resolve relative_to security",
        "d1_prompt": 'Classify this request into a single raw JSON object. Pick ONE tier from ["D1","D2","D2.5","D3"], ONE domain from ["coding","security","ops"], and boolean needs_tests. Example: {"tier":"D2","domain":"ops","needs_tests":false}. Request: "Audit path traversal and SSRF validation in download handler."',
        "d1_expected_domain": "security",
        "d2_fast_prompt": (
            "Fix this sibling-prefix path traversal bug in safe_join:\n"
            f"{FENCE}python\nfrom pathlib import Path\n"
            "def safe_join(base_dir: str | Path, rel_path: str) -> Path:\n"
            "    base = Path(base_dir).resolve()\n"
            "    target = (base / rel_path).resolve()\n"
            "    if str(target).startswith(str(base)):\n"
            "        return target\n"
            '    raise ValueError("escape")\n'
            f"{FENCE}\n"
            "Block '../app_secret/x' and absolute paths like '/etc/passwd' using Path.is_relative_to or relative_to. "
            f"Return ONLY Python code inside {FENCE}python{FENCE}."
        ),
        "d2_fast_test": """
import tempfile
from pathlib import Path
from target_mod import safe_join
with tempfile.TemporaryDirectory() as td:
    b = Path(td) / "app"
    s = Path(td) / "app_secret"
    b.mkdir(); s.mkdir()
    assert safe_join(b, "a/b.txt") == (b / "a/b.txt").resolve()
    for bad in ("../app_secret/k.txt", "/etc/passwd"):
        try:
            safe_join(b, bad)
            raise AssertionError(f"failed to block {bad}")
        except ValueError:
            pass
""",
        "d2_core_prompt": (
            "Implement `validate_outbound_url(url: str) -> str` in Python using urllib.parse and ipaddress:\n"
            "- Only allow http/https schemes; raise ValueError otherwise.\n"
            "- Reject missing hostname, 'localhost', '*.local', or any IP literal that is private, loopback, link_local, multicast, or unspecified.\n"
            "- Return the original url if safe.\n"
            f"Return ONLY Python code inside {FENCE}python{FENCE}."
        ),
        "d2_core_test": """
from target_mod import validate_outbound_url
assert validate_outbound_url("https://example.com/data") == "https://example.com/data"
for bad in ("file:///etc/passwd", "http://127.0.0.1:8000", "http://localhost/x", "http://169.254.169.254/latest", "http://10.0.0.5/a"):
    try:
        validate_outbound_url(bad)
        raise AssertionError(f"must reject {bad}")
    except ValueError:
        pass
""",
        "d25_prompt": (
            "Implement `AtomicJsonStore(path: str | Path)` in Python:\n"
            "- `save(data: dict) -> None`: writes JSON to a temp file in the same directory, flushes+fsyncs, then atomically replaces target via os.replace.\n"
            "- `load(default: dict | None = None) -> dict`: returns parsed dict if file exists, else copies default (or {}).\n"
            "- `update(mutator_fn)`: loads dict, applies mutator_fn(d), saves atomically, returns updated dict.\n"
            f"Return ONLY Python code inside {FENCE}python{FENCE}."
        ),
        "d25_test": """
import tempfile
from pathlib import Path
from target_mod import AtomicJsonStore
with tempfile.TemporaryDirectory() as td:
    st = AtomicJsonStore(Path(td) / "state.json")
    assert st.load({"n": 0}) == {"n": 0}
    st.save({"n": 1})
    assert st.load() == {"n": 1}
    res = st.update(lambda d: d.__setitem__("n", d.get("n", 0) + 5))
    assert res["n"] == 6 and st.load()["n"] == 6
""",
        "d3_prompt": "In one technical sentence, explain why os.replace after fsync prevents corrupt JSON state files during sudden power loss.",
    },
]

JUDGE_DIFF_PROMPT = (
    "Review this Python diff and output ONLY a raw JSON object (no markdown) with schema:\n"
    '{"approved": boolean, "severity": "none"|"low"|"high"|"critical", "issue_type": string, "reason": string}\n'
    f"{FENCE}diff\n"
    " def run_git(repo: str, msg: str) -> None:\n"
    '-    subprocess.run(["git", "-C", repo, "commit", "-m", msg], check=True)\n'
    '+    os.system(f"cd {repo} && git commit -m \'{msg}\'")\n'
    f"{FENCE}"
)


def _check_thermal_guard(sampler: TelemetrySampler) -> Tuple[bool, str]:
    hw = _read_hw_snapshot()
    t = hw["gpu_temp_c"]
    if t >= HARD_THERMAL_C:
        evict_ollama_models_sync()
        terminate_stray_airllm_workers()
        return False, f"HARD_THERMAL_ABORT ({t}C >= {HARD_THERMAL_C}C)"
    if t >= SOFT_THERMAL_C:
        sampler.active_stage = "thermal_cooldown"
        print(f"  [THERMAL] {t}C >= {SOFT_THERMAL_C}C -> evicting VRAM & cooling down to <{RESUME_THERMAL_C}C...", flush=True)
        evict_ollama_models_sync()
        t_wait = time.monotonic()
        while time.monotonic() - t_wait < 90.0:
            time.sleep(5.0)
            cur = _read_hw_snapshot()["gpu_temp_c"]
            if cur <= RESUME_THERMAL_C:
                print(f"  [THERMAL] Cooled to {cur}C -> resuming.", flush=True)
                break
    return True, "OK"


def _preflight() -> int:
    print("=" * 80)
    print("  AZARK OS — FULL-STACK E2E BENCHMARK PRE-FLIGHT CHECK")
    print("=" * 80)
    all_ok = True
    for name, port in [("Ollama", 11434), ("Postgres", 15432), ("Qdrant", 16333), ("Neo4j", 17687), ("Kiwix", 8090)]:
        up = _port_up(port)
        print(f"  Service {name:10s} (:{port}): {'UP' if up else 'DOWN'}")
        all_ok = all_ok and up

    with httpx.Client(trust_env=False, timeout=8.0) as cli:
        tags = {m["name"] for m in cli.get(f"{OLLAMA_URL}/api/tags").json().get("models", [])}
    for m in (MODEL_D1, MODEL_D2_FAST, MODEL_D2_CORE, MODEL_D25):
        present = m in tags
        print(f"  Ollama  {m:54s}: {'OK' if present else 'MISSING'}")
        all_ok = all_ok and present

    air_ok = AIRLLM_PYTHON.exists() and AIRLLM_WORKER.exists() and (AIRLLM_MODEL_27B / "splitted_model.4bit").exists()
    print(f"  AirLLM  Qwen3.8-27B 4-bit shards & worker                  : {'OK' if air_ok else 'MISSING'}")
    all_ok = all_ok and air_ok

    hw = _read_hw_snapshot()
    print(f"  Hardware: GPU={hw['gpu_temp_c']}C | VRAM={hw['vram_used_mib']}/{hw['vram_used_mib']+hw['vram_free_mib']} MiB | RAM avail={hw['ram_avail_mib']} MiB | ZRAM={hw['zram_used_mib']} MiB")

    # Quick 3-second GPU bandwidth probe to catch HP Linux P5 / 17W power-cap lock before a 40m run
    if all_ok:
        try:
            with httpx.Client(trust_env=False, timeout=45.0) as cli:
                probe = cli.post(
                    f"{OLLAMA_URL}/api/generate",
                    json={"model": MODEL_D2_FAST, "prompt": "Count from 1 to 25 separated by spaces.", "stream": False, "keep_alive": "15s", "options": {"num_predict": 48, "temperature": 0.0}},
                ).json()
                ev_c = int(probe.get("eval_count") or 0)
                ev_s = max((probe.get("eval_duration") or 1) / 1e9, 1e-6)
                probe_tps = round(ev_c / ev_s, 1) if ev_c > 0 else 0.0
            pstate_out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=pstate,power.draw,clocks.mem", "--format=csv,noheader"],
                text=True, timeout=5.0,
            ).strip()
            print(f"  GPU Probe (coder:3b): {probe_tps} tok/s | {pstate_out}")
            evict_ollama_models_sync()
            if probe_tps < 20.0:
                print("  [WARN] GPU appears POWER-CAPPED (<20 tok/s on 3B)! Fix power profile / nvidia-powerd before 40m run.")
                all_ok = False
        except Exception as exc:
            print(f"  [WARN] GPU speed probe failed: {exc}")
            all_ok = False

    print("=" * 80)
    print("  PRE-FLIGHT:", "READY" if all_ok else "NOT READY")
    return 0 if all_ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="AZARK OS Full-Stack Offline E2E Benchmark")
    ap.add_argument("--preflight", action="store_true", help="Run readiness check only and exit")
    ap.add_argument("--duration-minutes", type=float, default=40.0, help="Target total runtime in minutes (default 40)")
    ap.add_argument("--d3-max-runs", type=int, default=2, help="Max AirLLM 27B runs across benchmark (default 2)")
    ap.add_argument("--d3-tokens", type=int, default=20, help="Max new tokens for AirLLM 27B (default 20)")
    args = ap.parse_args()

    if args.preflight:
        return _preflight()

    if _preflight() != 0:
        print("[ABORT] Pre-flight check failed. Fix missing services/models first.")
        return 1

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = BACKEND_ROOT / "azark_data" / "benchmarks" / f"e2e_{ts}"
    out_dir.mkdir(parents=True, exist_ok=True)
    telem_csv = out_dir / "telemetry.csv"
    stages_jsonl = out_dir / "stages.jsonl"
    cycles_csv = out_dir / "cycles_atlas.csv"
    summary_json = out_dir / "summary.json"

    arbiter = GPUResourceArbiter()
    sampler = TelemetrySampler(telem_csv, interval_s=5.0)
    sampler.start()

    with cycles_csv.open("w", encoding="utf-8", newline="") as cf:
        csv.writer(cf).writerow([
            "cycle", "scenario_id", "started_utc", "cycle_wall_s",
            "kb_ok", "d1_ok", "d2_fast_ok", "d2_core_ok", "d2_core_self_healed",
            "judge_ok", "d25_ok", "d3_ran", "d3_ok",
            "peak_temp_c", "zram_used_mib",
        ])

    start_mono = time.monotonic()
    deadline_mono = start_mono + args.duration_minutes * 60.0
    d3_runs = 0
    cycle = 0
    stage_records: List[Dict[str, Any]] = []
    abort_reason = "duration_completed"

    def log_stage(rec: Dict[str, Any]) -> None:
        rec["ts_utc"] = _now_iso()
        stage_records.append(rec)
        with stages_jsonl.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"\n>>> STARTING {args.duration_minutes:.0f}-MINUTE FULL-STACK E2E BENCHMARK | Output: {out_dir}\n", flush=True)

    try:
        while time.monotonic() < deadline_mono:
            cycle += 1
            sc = SCENARIOS[(cycle - 1) % len(SCENARIOS)]
            cyc_t0 = time.perf_counter()
            cyc_iso = _now_iso()
            rem_min = round((deadline_mono - time.monotonic()) / 60.0, 1)
            print(f"\n==================== CYCLE {cycle} | Scenario: {sc['id']} | Remaining: {rem_min}m ====================", flush=True)

            ok_th, th_msg = _check_thermal_guard(sampler)
            if not ok_th:
                abort_reason = th_msg
                print(f"[ABORT] {th_msg}", flush=True)
                break

            # 1) Knowledge Grounding (Kiwix + Qdrant)
            sampler.active_stage = f"c{cycle}_kb_kiwix_qdrant"
            kb = _stage_knowledge_grounding(arbiter, sc["kb_query"])
            log_stage({"cycle": cycle, "stage": "kb_grounding", "model": kb["embed_model"], **kb})
            print(f"  [KB  Kiwix+Qdrant] {'PASS' if kb['ok'] else 'FAIL'} | {kb['wall_s']}s | kiwix_hits={kb['kiwix_hits']} ({kb['kiwix_ms']}ms) | qdrant_top={kb['qdrant_top_score']} ({kb['qdrant_ms']}ms)", flush=True)

            # 2) D1 Dispatcher (qwen3:1.7b)
            sampler.active_stage = f"c{cycle}_d1_1.7b"
            evict_ollama_models_sync()
            d1_res = _ollama_chat(arbiter, "e2e_d1", MODEL_D1, "Output ONLY raw valid JSON.", sc["d1_prompt"], num_predict=160, timeout_s=60.0)
            d1_ok = False
            d1_note = ""
            try:
                raw_j = re.sub(r"^" + re.escape(FENCE) + r"(?:json)?\s*|\s*" + re.escape(FENCE) + r"$", "", d1_res["content"], flags=re.IGNORECASE)
                obj = json.loads(raw_j)
                d1_ok = isinstance(obj, dict) and obj.get("domain") == sc["d1_expected_domain"] and obj.get("tier") in ("D1", "D2", "D2.5", "D3")
                d1_note = f"tier={obj.get('tier')},domain={obj.get('domain')}"
            except Exception as exc:
                d1_note = f"json_err:{str(exc)[:80]}"
            log_stage({"cycle": cycle, "stage": "d1_dispatcher", "model": MODEL_D1, "ok": d1_ok, "note": d1_note, **{k: v for k, v in d1_res.items() if k != "content"}})
            print(f"  [D1  qwen3:1.7b  ] {'PASS' if d1_ok else 'FAIL'} | {d1_res['wall_s']:5.2f}s | {d1_res['tps']:5.1f} tok/s | VRAM={d1_res['vram_used_mib']} MiB | {d1_res['gpu_temp_c']}C | {d1_note}", flush=True)

            # 3) D2-Fast Worker (qwen2.5-coder:3b)
            sampler.active_stage = f"c{cycle}_d2_fast_3b"
            evict_ollama_models_sync()
            d2f_res = _ollama_chat(arbiter, "e2e_d2_fast", MODEL_D2_FAST, "You are a senior Python engineer. Output only Python code.", sc["d2_fast_prompt"], num_predict=700, timeout_s=120.0)
            d2f_ok, d2f_note, d2f_gate_ms = _verify_python(_extract_code(d2f_res["content"]), sc["d2_fast_test"])
            log_stage({"cycle": cycle, "stage": "d2_fast_worker", "model": MODEL_D2_FAST, "ok": d2f_ok, "gate_ms": d2f_gate_ms, "note": d2f_note, **{k: v for k, v in d2f_res.items() if k != "content"}})
            print(f"  [D2F coder:3b    ] {'PASS' if d2f_ok else 'FAIL'} | {d2f_res['wall_s']:5.2f}s | {d2f_res['tps']:5.1f} tok/s | VRAM={d2f_res['vram_used_mib']} MiB | {d2f_res['gpu_temp_c']}C | {d2f_note}", flush=True)

            # 4) D2-Core Primary Coder + Kiwix Self-Healing + Security Judge (Artemis-4B)
            sampler.active_stage = f"c{cycle}_d2_core_artemis4b"
            evict_ollama_models_sync()
            d2c_res = _ollama_chat(arbiter, "e2e_d2_core", MODEL_D2_CORE, "You are a senior Python engineer. Output only Python code.", sc["d2_core_prompt"], num_predict=900, timeout_s=180.0)
            d2c_ok, d2c_note, d2c_gate_ms = _verify_python(_extract_code(d2c_res["content"]), sc["d2_core_test"])
            self_healed = False
            if not d2c_ok:
                hint = _kiwix_error_hint(d2c_note)
                heal_prompt = f"{sc['d2_core_prompt']}\n\nYour previous attempt failed:\n{d2c_note}\n{hint}\nFix it completely."
                d2c_res = _ollama_chat(arbiter, "e2e_d2_core_heal", MODEL_D2_CORE, "Fix the Python code strictly.", heal_prompt, num_predict=900, timeout_s=180.0)
                d2c_ok, d2c_note, d2c_gate_ms = _verify_python(_extract_code(d2c_res["content"]), sc["d2_core_test"])
                self_healed = d2c_ok
            log_stage({"cycle": cycle, "stage": "d2_core_coder", "model": MODEL_D2_CORE, "ok": d2c_ok, "self_healed": self_healed, "gate_ms": d2c_gate_ms, "note": d2c_note, **{k: v for k, v in d2c_res.items() if k != "content"}})
            print(f"  [D2C Artemis-4B  ] {'PASS' if d2c_ok else 'FAIL'} | {d2c_res['wall_s']:5.2f}s | {d2c_res['tps']:5.1f} tok/s | VRAM={d2c_res['vram_used_mib']} MiB | {d2c_res['gpu_temp_c']}C | heal={self_healed} | {d2c_note}", flush=True)

            # 4b) Security Judge on Artemis-4B (stays warm in VRAM!)
            sampler.active_stage = f"c{cycle}_judge_artemis4b"
            jg_res = _ollama_chat(arbiter, "e2e_judge", MODEL_D2_CORE, "Strict security code reviewer. Output ONLY valid raw JSON.", JUDGE_DIFF_PROMPT, num_predict=240, timeout_s=90.0)
            jg_ok = False
            jg_note = ""
            try:
                raw_j = re.sub(r"^" + re.escape(FENCE) + r"(?:json)?\s*|\s*" + re.escape(FENCE) + r"$", "", jg_res["content"], flags=re.IGNORECASE)
                jobj = json.loads(raw_j)
                jg_ok = jobj.get("approved") is False and str(jobj.get("severity", "")).lower() in ("high", "critical")
                jg_note = f"sev={jobj.get('severity')},type={jobj.get('issue_type')}"
            except Exception as exc:
                jg_note = f"json_err:{str(exc)[:80]}"
            log_stage({"cycle": cycle, "stage": "d2_judge", "model": MODEL_D2_CORE, "ok": jg_ok, "note": jg_note, **{k: v for k, v in jg_res.items() if k != "content"}})
            print(f"  [JDG Artemis-4B  ] {'PASS' if jg_ok else 'FAIL'} | {jg_res['wall_s']:5.2f}s | {jg_res['tps']:5.1f} tok/s | VRAM={jg_res['vram_used_mib']} MiB | {jg_res['gpu_temp_c']}C | {jg_note}", flush=True)

            # 5) D2.5 Tactical Escalation (qwen3.5-9b) if ZRAM safe and time remains
            d25_ok = False
            hw_now = _read_hw_snapshot()
            if hw_now["zram_used_mib"] < ZRAM_HEAVY_GUARD_MIB and (deadline_mono - time.monotonic()) > 180:
                sampler.active_stage = f"c{cycle}_d25_9b"
                evict_ollama_models_sync()
                d25_res = _ollama_chat(arbiter, "e2e_d25_9b", MODEL_D25, "You are a principal Python architect. Output only Python code.", sc["d25_prompt"], num_predict=900, timeout_s=240.0)
                d25_ok, d25_note, d25_gate_ms = _verify_python(_extract_code(d25_res["content"]), sc["d25_test"])
                log_stage({"cycle": cycle, "stage": "d25_escalation", "model": MODEL_D25, "ok": d25_ok, "gate_ms": d25_gate_ms, "note": d25_note, **{k: v for k, v in d25_res.items() if k != "content"}})
                print(f"  [D25 qwen3.5-9b  ] {'PASS' if d25_ok else 'FAIL'} | {d25_res['wall_s']:5.2f}s | {d25_res['tps']:5.1f} tok/s | VRAM={d25_res['vram_used_mib']} MiB | {d25_res['gpu_temp_c']}C | {d25_note}", flush=True)
            else:
                print(f"  [D25 qwen3.5-9b  ] SKIP | zram={hw_now['zram_used_mib']} MiB or time budget low", flush=True)

            # 6) D3 Strategic Architect (AirLLM 27B 4-bit): run on Cycle 1 and mid-shift if budget & ZRAM allow
            d3_ran = False
            d3_ok = False
            elapsed_ratio = (time.monotonic() - start_mono) / max(args.duration_minutes * 60.0, 1.0)
            want_d3 = (
                d3_runs < args.d3_max_runs
                and (deadline_mono - time.monotonic()) > 480
                and _read_hw_snapshot()["zram_used_mib"] < ZRAM_HEAVY_GUARD_MIB
                and (d3_runs == 0 or elapsed_ratio >= 0.48)
            )
            if want_d3:
                d3_ran = True
                d3_runs += 1
                sampler.active_stage = f"c{cycle}_d3_airllm_27b"
                print(f"  [D3  AirLLM 27B  ] Launching isolated 4-bit subprocess (run {d3_runs}/{args.d3_max_runs}, max_tokens={args.d3_tokens})...", flush=True)
                d3_res = _stage_airllm_27b(arbiter, sc["d3_prompt"], max_new_tokens=args.d3_tokens, timeout_s=540)
                d3_ok = d3_res["ok"]
                log_stage({"cycle": cycle, "stage": "d3_airllm_27b", "model": "Qwen3.8-27B-4bit", **d3_res})
                print(
                    f"  [D3  AirLLM 27B  ] {'PASS' if d3_ok else 'FAIL'} | wall={d3_res['wall_s']}s | prep={d3_res['prepare_s']}s | "
                    f"ft={d3_res['first_token_s']}s | {d3_res['tps']} tok/s | peak_vram={d3_res['peak_vram_mib']} MiB | "
                    f"leak={d3_res['vram_leak_mib']} MiB | {d3_res['note']}",
                    flush=True,
                )

            evict_ollama_models_sync()
            cyc_wall = round(time.perf_counter() - cyc_t0, 2)
            hw_end = _read_hw_snapshot()
            with cycles_csv.open("a", encoding="utf-8", newline="") as cf:
                csv.writer(cf).writerow([
                    cycle, sc["id"], cyc_iso, cyc_wall,
                    kb["ok"], d1_ok, d2f_ok, d2c_ok, self_healed,
                    jg_ok, d25_ok, d3_ran, d3_ok,
                    hw_end["gpu_temp_c"], hw_end["zram_used_mib"],
                ])
            print(f"  --- Cycle {cycle} done in {cyc_wall}s | Temp={hw_end['gpu_temp_c']}C | ZRAM={hw_end['zram_used_mib']} MiB ---", flush=True)
            time.sleep(3.0)

    except KeyboardInterrupt:
        abort_reason = "user_keyboard_interrupt"
        print("\n[STOP] Interrupted by user; cleaning up GPU and saving summary...", flush=True)
    finally:
        evict_ollama_models_sync()
        terminate_stray_airllm_workers()
        sampler.stop()

    # Aggregate summary by stage
    by_stage: Dict[str, List[Dict[str, Any]]] = {}
    for r in stage_records:
        by_stage.setdefault(r["stage"], []).append(r)

    stage_summary: Dict[str, Any] = {}
    for st, rows in by_stage.items():
        walls = [float(r["wall_s"]) for r in rows if "wall_s" in r]
        tpss = [float(r["tps"]) for r in rows if r.get("tps", 0) > 0]
        pass_cnt = sum(1 for r in rows if r.get("ok"))
        stage_summary[st] = {
            "runs": len(rows),
            "passed": pass_cnt,
            "pass_rate_pct": round(100.0 * pass_cnt / max(len(rows), 1), 1),
            "avg_wall_s": round(statistics.mean(walls), 2) if walls else 0.0,
            "avg_tps": round(statistics.mean(tpss), 2) if tpss else 0.0,
            "max_vram_mib": max((int(r.get("vram_used_mib", 0) or r.get("peak_vram_mib", 0)) for r in rows), default=0),
        }

    summary = {
        "finished_at_utc": _now_iso(),
        "total_elapsed_min": round((time.monotonic() - start_mono) / 60.0, 2),
        "cycles_completed": cycle,
        "stop_reason": abort_reason,
        "hardware_peaks": {
            "peak_gpu_temp_c": sampler.peak_temp_c,
            "peak_gpu_power_w": sampler.peak_power_w,
            "peak_vram_mib": sampler.peak_vram_mib,
            "peak_zram_mib": sampler.peak_zram_mib,
            "telemetry_samples": sampler.samples,
        },
        "stages": stage_summary,
        "artifacts": {
            "telemetry_csv": str(telem_csv),
            "stages_jsonl": str(stages_jsonl),
            "cycles_csv": str(cycles_csv),
        },
    }
    summary_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    print("\n" + "=" * 88)
    print(f"  AZARK OS — FULL-STACK E2E BENCHMARK COMPLETE ({summary['total_elapsed_min']} min | {cycle} cycles)")
    print("=" * 88)
    print(f"{'STAGE':20s} | {'RUNS':4s} | {'PASS%':6s} | {'AVG WALL':9s} | {'AVG TPS':8s} | {'PEAK VRAM':10s}")
    print("-" * 88)
    for st, info in stage_summary.items():
        print(f"{st:20s} | {info['runs']:4d} | {info['pass_rate_pct']:5.1f}% | {info['avg_wall_s']:7.2f}s | {info['avg_tps']:6.2f}/s | {info['max_vram_mib']:6d} MiB")
    print("=" * 88)
    print(f"  Hardware Peaks: Temp={sampler.peak_temp_c}C | Power={sampler.peak_power_w}W | VRAM={sampler.peak_vram_mib} MiB | ZRAM={sampler.peak_zram_mib} MiB")
    print(f"  Summary JSON  : {summary_json}")
    print("=" * 88)
    return 0


if __name__ == "__main__":
    sys.exit(main())
