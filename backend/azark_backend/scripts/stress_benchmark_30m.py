"""
AZARK OS — 30-Minute Full-Stack Offline Stress Benchmark (RHEL Stability Grade).
Exercises all 6 operational waves continuously on an isolated git branch while
sampling GPU/VRAM/RAM/zram/RSS telemetry every 10 seconds in an independent thread.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import os
import re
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

_env_file = BACKEND_ROOT / ".env"
if _env_file.exists():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from core.llm.rahc_schemas import ActionRisk, CognitiveComplexity, OperationalPath, ResourceState, TaskImpact
from core.llm.router import ModelRouter
from core.memory.graph_sync import GraphMemorySync
from core.operator.models import KnowledgeUnderstanding, ObservationSnapshot
from core.operator.execution_lock import AutonomousExecutionLock, AutonomousLockError
from core.operator.nightly_sandbox import AutonomousNightlyController
from core.operator.pydantic_planner import PydanticOperatorPlanner
from core.resource_manager.governor import ResourceGovernor
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.tools.base import BaseTool
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel, ToolContract, ToolResult
from nexus.application.gateway import NexusGateway

OLLAMA_URL = "http://127.0.0.1:11434"
QDRANT_URL = "http://127.0.0.1:16333"
MODEL_EMBED = "qwen3-embedding:0.6b"
MODEL_FAST = "qwen3.5:2b"
MODEL_CODER = "qwen2.5-coder:3b"
MODEL_DEEP_9B = "pdurugyan/qwen3.5-9b-deepseek-v4-flash-Q4_K_M-v_2:latest"
THERMAL_LIMIT_C = 82.0


def _read_rss_mib() -> float:
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
    except Exception:
        pass
    return 0.0


def _sample_gpu() -> Dict[str, Any]:
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=pstate,temperature.gpu,power.draw,clocks.current.graphics,clocks.current.memory,clocks_event_reasons.active,memory.used,memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 8:
                return {
                    "pstate": parts[0],
                    "temp_c": float(parts[1]),
                    "power_w": float(parts[2]),
                    "gr_mhz": int(float(parts[3])),
                    "mem_mhz": int(float(parts[4])),
                    "throttle": parts[5],
                    "vram_used_mib": int(float(parts[6])),
                    "vram_free_mib": int(float(parts[7])),
                }
    except Exception:
        pass
    return {
        "pstate": "N/A",
        "temp_c": 0.0,
        "power_w": 0.0,
        "gr_mhz": 0,
        "mem_mhz": 0,
        "throttle": "N/A",
        "vram_used_mib": 0,
        "vram_free_mib": 0,
    }


def _unload_model(model_name: str) -> None:
    try:
        httpx.post(
            f"{OLLAMA_URL}/api/generate",
            json={"model": model_name, "prompt": "", "keep_alive": 0},
            timeout=20.0,
        )
    except Exception:
        pass


def _extract_python_code(text: str) -> str:
    m = re.search(r"```(?:python)?\s*\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip() + "\n"
    return text.strip() + "\n"


def _resolve_coder_model() -> str:
    try:
        r = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=5.0)
        names = [m.get("name", "") for m in r.json().get("models", [])]
        if MODEL_CODER in names:
            return MODEL_CODER
        for cand in ("qwen2.5:3b", "qwen3.5:2b"):
            if cand in names:
                return cand
    except Exception:
        pass
    return MODEL_CODER


class TelemetrySampler:
    """Independent 10-second hardware & memory telemetry sampler."""

    def __init__(self, csv_path: Path, interval_sec: float = 10.0):
        self.csv_path = csv_path
        self.interval_sec = interval_sec
        self._stop = threading.Event()
        self._wave_lock = threading.Lock()
        self._current_wave = "init"
        self.samples: List[Dict[str, Any]] = []
        self._gov = ResourceGovernor()
        self._t0 = time.perf_counter()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def set_wave(self, wave_name: str) -> None:
        with self._wave_lock:
            self._current_wave = wave_name

    def start(self) -> None:
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "ts_utc", "elapsed_s", "wave", "pstate", "temp_c", "power_w",
                "gr_mhz", "mem_mhz", "throttle", "vram_used_mib", "vram_free_mib",
                "ram_avail_mib", "zram_mib", "disk_swap_mib", "python_rss_mib",
            ])
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            gpu = _sample_gpu()
            snap = self._gov.get_hardware_snapshot()
            with self._wave_lock:
                wave = self._current_wave
            row = {
                "ts_utc": datetime.now(timezone.utc).isoformat(),
                "elapsed_s": round(time.perf_counter() - self._t0, 1),
                "wave": wave,
                **gpu,
                "ram_avail_mib": snap.ram_available_mib,
                "zram_mib": snap.zram_swap_used_mib,
                "disk_swap_mib": snap.disk_swap_used_mib or 0,
                "python_rss_mib": _read_rss_mib(),
            }
            self.samples.append(row)
            try:
                with open(self.csv_path, "a", newline="", encoding="utf-8") as f:
                    csv.writer(f).writerow([
                        row["ts_utc"], row["elapsed_s"], row["wave"], row["pstate"],
                        row["temp_c"], row["power_w"], row["gr_mhz"], row["mem_mhz"],
                        row["throttle"], row["vram_used_mib"], row["vram_free_mib"],
                        row["ram_avail_mib"], row["zram_mib"], row["disk_swap_mib"],
                        row["python_rss_mib"],
                    ])
            except Exception:
                pass
            self._stop.wait(self.interval_sec)


class _ReadOnlyListTool(BaseTool):
    @property
    def name(self) -> str:
        return "workspace_list_files"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name="workspace_list_files",
            description="List files inside a relative subpath of backend.",
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
            input_schema={"type": "object", "properties": {"subpath": {"type": "string"}}, "required": []},
            output_schema={"type": "object"},
        )

    def _run(self, subpath: str = "") -> ToolResult:
        target = (BACKEND_ROOT / subpath.lstrip("/")).resolve()
        if not target.exists() or not target.is_dir():
            return ToolResult(success=False, data=None, evidence="NOT_FOUND", error_message=f"Missing: {subpath}")
        entries = sorted(p.name for p in target.iterdir() if p.name != "__pycache__")
        return ToolResult(success=True, data={"subpath": subpath, "entries": entries}, evidence="LIST_OK")


class _ReadOnlyFileTool(BaseTool):
    @property
    def name(self) -> str:
        return "sandbox_read_file"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name="sandbox_read_file",
            description="Read bounded lines from a relative backend file.",
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
            input_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["file_path"],
            },
            output_schema={"type": "object"},
        )

    def _run(self, file_path: str, start_line: int = 1, end_line: int = 25) -> ToolResult:
        target = (BACKEND_ROOT / file_path.lstrip("/")).resolve()
        if not target.exists() or not target.is_file():
            return ToolResult(success=False, data=None, evidence="NOT_FOUND", error_message=f"Missing: {file_path}")
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        chunk = "\n".join(
            f"{i+1}: {l}"
            for i, l in enumerate(lines[max(0, start_line - 1):end_line], start=max(0, start_line - 1))
        )
        return ToolResult(success=True, data={"file_path": file_path, "content": chunk}, evidence="READ_OK")


async def thermal_guard_pause(sampler: TelemetrySampler) -> int:
    """Enforces 82C hardware cooldown circuit breaker; returns seconds slept."""
    slept = 0
    while True:
        gpu = _sample_gpu()
        if gpu["temp_c"] < THERMAL_LIMIT_C:
            return slept
        sampler.set_wave("thermal_cooldown")
        print(f"  [THERMAL GUARD] GPU={gpu['temp_c']:.1f}C >= {THERMAL_LIMIT_C}C -> cooling down 15s...", flush=True)
        await asyncio.sleep(15)
        slept += 15


async def wave_a_memory_and_rahc(cycle_idx: int) -> Dict[str, Any]:
    queries = [
        "مقاوم‌سازی امنیتی Ambient Trust و PolicyGate در AZARK OS",
        "RAHC ResourceGovernor VRAM eviction and zram awareness",
        "معماری حافظه سه‌گانه Qdrant Neo4j Postgres و بازیابی دوزبانه",
        "DeferredToolRequests fail-closed sandbox approval flow",
    ]
    q = queries[cycle_idx % len(queries)]
    t0 = time.perf_counter()

    def _qdrant_call() -> Tuple[int, float, float]:
        t_q = time.perf_counter()
        emb = httpx.post(
            f"{OLLAMA_URL}/api/embeddings",
            json={"model": MODEL_EMBED, "prompt": q},
            timeout=30.0,
        ).json()["embedding"]
        hits = httpx.post(
            f"{QDRANT_URL}/collections/azark_offline_knowledge/points/query",
            json={"query": emb, "limit": 3, "with_payload": True},
            timeout=10.0,
        ).json().get("result", {}).get("points", [])
        ms = round((time.perf_counter() - t_q) * 1000, 1)
        score = round(hits[0].get("score", 0.0), 4) if hits else 0.0
        _unload_model(MODEL_EMBED)
        return len(emb), ms, score

    dim, q_ms, top_score = await asyncio.to_thread(_qdrant_call)

    gs = GraphMemorySync()
    neo_ok = await gs._ensure_ready()
    sub_hits = 0
    if neo_ok:
        rows = await gs.graph.execute_read("MATCH (n) RETURN count(n) AS c")
        sub_hits = int(rows[0]["c"]) if rows else 0
    await gs.close()

    gov = ResourceGovernor()
    state = gov.evaluate_resource_state()
    router = ModelRouter(enable_local_deep_tier=True)
    r_d25 = router.evaluate_task(CognitiveComplexity.HIGH, TaskImpact.MEDIUM, ActionRisk.LOW, state)

    ok = dim == 1024 and top_score >= 0.45 and neo_ok and sub_hits > 0 and r_d25.selected_route == OperationalPath.D2_5_LOCAL_DEEP
    return {
        "ok": ok,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "dim": dim,
        "qdrant_ms": q_ms,
        "top_score": top_score,
        "neo4j_nodes": sub_hits,
        "rahc_state": state.value,
    }


async def wave_b_ast_and_ruff() -> Dict[str, Any]:
    t0 = time.perf_counter()
    venv_bin = Path(sys.executable).absolute().parent
    ruff_bin = str(venv_bin / "ruff")
    ast_bin = str(venv_bin / "ast-grep")

    def _run_tools() -> Tuple[bool, int, float, float]:
        t_r = time.perf_counter()
        rf = subprocess.run(
            [
                ruff_bin, "check", "--select", "E9,F63,F7,F82",
                "core/llm/rahc_schemas.py", "core/llm/router.py",
                "core/resource_manager/governor.py", "core/memory/graph_sync.py",
                "core/security/policy_gate.py", "core/operator/nightly_sandbox.py",
            ],
            cwd=str(BACKEND_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        ruff_ms = round((time.perf_counter() - t_r) * 1000, 1)

        t_a = time.perf_counter()
        ag = subprocess.run(
            [ast_bin, "run", "-p", "def $NAME($$$)", "-l", "python", "core/security/policy_gate.py"],
            cwd=str(BACKEND_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        ast_ms = round((time.perf_counter() - t_a) * 1000, 1)
        matches = len([ln for ln in ag.stdout.splitlines() if "def " in ln])
        return (rf.returncode == 0 and ag.returncode == 0 and matches >= 5), matches, ruff_ms, ast_ms

    ok, matches, ruff_ms, ast_ms = await asyncio.to_thread(_run_tools)
    return {
        "ok": ok,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "ruff_ms": ruff_ms,
        "ast_grep_ms": ast_ms,
        "ast_matches": matches,
    }


async def wave_c_fast_planner(cycle_idx: int) -> Dict[str, Any]:
    prompts = [
        "List files inside core/security and read lines 1 to 18 of core/security/policy_gate.py, then state its core role in 2 sentences.",
        "List files inside core/llm and read lines 1 to 20 of core/llm/router.py, then explain its 3 axes in 2 sentences.",
        "List files inside core/memory and read lines 1 to 20 of core/memory/graph_sync.py, then describe its responsibility in 2 sentences.",
    ]
    prompt = prompts[cycle_idx % len(prompts)]
    t0 = time.perf_counter()
    reg = ToolRegistry()
    reg.register(_ReadOnlyListTool())
    reg.register(_ReadOnlyFileTool())
    planner = PydanticOperatorPlanner(tool_registry=reg, model_name=MODEL_FAST, enable_dual_routing=False)
    obs = ObservationSnapshot(git_status={"branch": "azark/bench-stress-30m", "is_clean": True}, workspace_listing={"entries": []})
    und = KnowledgeUnderstanding(retrieval_status="none", model_used=MODEL_FAST, synthesis="", sources=[])

    try:
        res = await planner.plan(
            instruction=prompt,
            raw_instruction=prompt,
            observation=obs,
            understanding=und,
            force_tier="fast",
        )
        tools = [v["tool_name"] for v in res.executed_read_tools.values()]
        loops = list(res.loop_guard_events)
        ok = len(tools) >= 1 and len(loops) == 0 and bool((res.plan.summary or "").strip())
    except Exception as exc:
        tools, loops, ok = [], [f"ERR:{exc}"], False
    finally:
        await asyncio.to_thread(_unload_model, MODEL_FAST)

    return {
        "ok": ok,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "tools": tools,
        "loops": loops,
    }


async def wave_d_and_e_coder_and_self_healing(cycle_idx: int, coder_model: str) -> Dict[str, Any]:
    """
    Wave D: Live coding with local coder model inside an isolated git sandbox on branch azark/bench-stress-30m,
            gated by PolicyGate + py_compile + ruff + pytest -> atomic commit.
    Wave E: Deliberate bug injection -> proves bit-exact atomic rollback -> feeds exact pytest error back to
            local coder model to test real Self-Healing on attempt #2.
    """
    t0 = time.perf_counter()
    tasks = [
        (
            "clamp_budget",
            "Write a Python module with a single function `clamp_budget(value: int, low: int, high: int) -> int` that clamps value into [low, high] and raises ValueError if low > high. Return ONLY valid Python code inside ```python``` fences.",
            "import pytest\nfrom mod_task import clamp_budget\n\ndef test_clamp():\n    assert clamp_budget(5, 0, 10) == 5\n    assert clamp_budget(-3, 0, 10) == 0\n    assert clamp_budget(99, 0, 10) == 10\n    with pytest.raises(ValueError):\n        clamp_budget(1, 10, 5)\n",
            "def clamp_budget(value: int, low: int, high: int) -> int:\n    return -999\n",
        ),
        (
            "hub_weight",
            "Write a Python module with a single function `damped_weight(base: float, degree: int) -> float` that returns `round(base / (1.0 + max(0, degree - 1) * 0.5), 4)` and raises ValueError if base < 0. Return ONLY valid Python code inside ```python``` fences.",
            "import pytest\nfrom mod_task import damped_weight\n\ndef test_weight():\n    assert damped_weight(1.0, 1) == 1.0\n    assert damped_weight(1.0, 3) == 0.5\n    with pytest.raises(ValueError):\n        damped_weight(-0.1, 2)\n",
            "def damped_weight(base: float, degree: int) -> float:\n    return 999.0\n",
        ),
        (
            "dedup_preserve",
            "Write a Python module with a single function `dedup_preserve(items: list[str]) -> list[str]` that strips whitespace, drops empty strings, and removes duplicates while preserving first-seen order. Return ONLY valid Python code inside ```python``` fences.",
            "from mod_task import dedup_preserve\n\ndef test_dedup():\n    assert dedup_preserve([' a ', '', 'b', 'a', '  ', 'b', 'c']) == ['a', 'b', 'c']\n",
            "def dedup_preserve(items: list[str]) -> list[str]:\n    return []\n",
        ),
    ]
    task_name, spec_prompt, test_code, broken_code = tasks[cycle_idx % len(tasks)]

    def _call_coder(prompt: str) -> Tuple[str, float]:
        r = httpx.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": coder_model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "options": {"temperature": 0.1, "num_predict": 512},
            },
            timeout=120.0,
        ).json()
        ev_n, ev_s = r.get("eval_count", 0), max(r.get("eval_duration", 1) / 1e9, 1e-6)
        content = (r.get("message") or {}).get("content", "")
        return _extract_python_code(content), round(ev_n / ev_s, 1)

    with tempfile.TemporaryDirectory(prefix="azark_stress_sandbox_") as tmp:
        repo = Path(tmp)
        def _git(*args: str):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)

        _git("init", "-b", "main")
        _git("config", "user.email", "azark-stress@local")
        _git("config", "user.name", "AZARK Stress")
        mod_file = repo / "mod_task.py"
        tst_file = repo / "test_mod_task.py"
        mod_file.write_text("# placeholder\n", encoding="utf-8")
        tst_file.write_text(test_code, encoding="utf-8")
        _git("add", "mod_task.py", "test_mod_task.py")
        _git("commit", "-m", "chore: sandbox seed")
        _git("checkout", "-b", "azark/bench-stress-30m")

        gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())
        ctrl = AutonomousNightlyController(repo_root=repo)

        # Wave D: Authorize via PolicyGate & generate real code with local coder
        grant_ctx = gate.evaluate_autonomous_sandbox_trust(
            tool_name="sandbox_apply_patch",
            arguments={"file_path": "mod_task.py"},
            workspace_root=str(repo),
            task_id=f"stress-{cycle_idx}",
            action_id="wave-d",
        )
        gen_code, coder_tps = await asyncio.to_thread(_call_coder, spec_prompt)
        mod_file.write_text(gen_code, encoding="utf-8")
        rep_d = await asyncio.to_thread(
            ctrl.finalize_cycle,
            ["mod_task.py"],
            ["test_mod_task.py"],
            f"feat(stress): implement {task_name}",
        )
        wave_d_committed = (grant_ctx is not None and rep_d.status == "committed")

        # Wave E: Adversarial bug injection -> verify bit-exact rollback -> real LLM self-heal
        pre_bug_hash = hashlib.sha256(mod_file.read_bytes()).hexdigest()
        mod_file.write_text(broken_code, encoding="utf-8")
        rep_bug = await asyncio.to_thread(
            ctrl.finalize_cycle,
            ["mod_task.py"],
            ["test_mod_task.py"],
            "deliberate broken patch",
        )
        after_rb_hash = hashlib.sha256(mod_file.read_bytes()).hexdigest()
        bit_exact_rb = (rep_bug.status == "rolled_back" and pre_bug_hash == after_rb_hash)

        heal_prompt = (
            f"Task specification: {spec_prompt}\n\n"
            f"Current BROKEN implementation of `mod_task.py`:\n```python\n{broken_code}```\n\n"
            f"Pytest failure output:\n{rep_bug.verification_output[-500:]}\n\n"
            f"Write ONLY the fixed implementation for `mod_task.py` (do NOT include pytest or test functions). "
            f"Output strictly inside a single ```python``` code block."
        )
        healed_code, heal_tps = await asyncio.to_thread(_call_coder, heal_prompt)
        mod_file.write_text(healed_code, encoding="utf-8")
        rep_heal = await asyncio.to_thread(
            ctrl.finalize_cycle,
            ["mod_task.py"],
            ["test_mod_task.py"],
            f"fix(self-heal): repair {task_name}",
        )
        self_healed = (rep_heal.status == "committed" or rep_heal.verification_passed)

    await asyncio.to_thread(_unload_model, coder_model)
    return {
        "ok": bit_exact_rb and (wave_d_committed or self_healed),
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "task": task_name,
        "coder_model": coder_model,
        "coder_tps": coder_tps,
        "wave_d_committed": wave_d_committed,
        "bit_exact_rollback": bit_exact_rb,
        "self_healed": self_healed,
        "heal_tps": heal_tps,
    }


async def wave_f_deep_9b_swap(cycle_idx: int) -> Dict[str, Any]:
    topics = [
        "Explain in 3 concise engineering bullet points how to prevent Split-Brain between Postgres, Qdrant 1024-dim, and Neo4j during overnight autonomous runs.",
        "Explain in 3 concise engineering bullet points why separating TaskImpact from ActionRisk in RAHC prevents both unsafe tool execution and unnecessary 27B escalations.",
        "Explain in 3 concise engineering bullet points how zram compression + Ollama VRAM eviction maximizes throughput on a 16GB RAM / 4GB VRAM Linux host.",
    ]
    prompt = topics[cycle_idx % len(topics)]
    t0 = time.perf_counter()

    def _call_9b() -> Tuple[bool, float, int]:
        r = httpx.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": MODEL_DEEP_9B,
                "think": False,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "options": {"temperature": 0.2, "num_predict": 220},
            },
            timeout=240.0,
        ).json()
        ev_n = r.get("eval_count", 0)
        ev_s = max(r.get("eval_duration", 1) / 1e9, 1e-6)
        txt = ((r.get("message") or {}).get("content") or "").strip()
        _unload_model(MODEL_DEEP_9B)
        return (ev_n >= 20 and len(txt) >= 40), round(ev_n / ev_s, 1), ev_n

    ok, tps_9b, ev_n = await asyncio.to_thread(_call_9b)
    return {
        "ok": ok,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "gen_tps": tps_9b,
        "eval_tokens": ev_n,
    }


async def run_stress(duration_minutes: float) -> int:
    exec_lock = AutonomousExecutionLock(label='stress_benchmark_30m')
    try:
        exec_lock.acquire()
    except AutonomousLockError as exc:
        print(f'[LOCKED] {exc}', flush=True)
        return 2
    active_branch = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True, text=True,
    ).stdout.strip()

    out_dir = BACKEND_ROOT / "azark_data" / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = out_dir / f"stress_{int(duration_minutes)}m_telemetry_{ts_tag}.csv"
    atlas_csv_path = out_dir / f"stress_{int(duration_minutes)}m_atlas_cycles_{ts_tag}.csv"
    report_path = out_dir / f"stress_{int(duration_minutes)}m_report_{ts_tag}.json"

    coder_model = _resolve_coder_model()
    sampler = TelemetrySampler(csv_path=csv_path, interval_sec=10.0)
    sampler.start()

    t_start = time.perf_counter()
    deadline = t_start + duration_minutes * 60.0
    cycles: List[Dict[str, Any]] = []
    cooldown_total_s = 0
    cycle_idx = 0

    print("=" * 76, flush=True)
    print(f"  AZARK OS — {duration_minutes:.1f}-MINUTE FULL-STACK OFFLINE STRESS BENCHMARK", flush=True)
    print(f"  Branch: {active_branch} | Coder: {coder_model} | Deep: {MODEL_DEEP_9B}", flush=True)
    print(f"  Telemetry CSV: {csv_path}", flush=True)
    print("=" * 76, flush=True)

    try:
        while time.perf_counter() < deadline:
            cycle_idx += 1
            rem_min = max(0.0, (deadline - time.perf_counter()) / 60.0)
            print(f"\n--- [CYCLE {cycle_idx}] Elapsed={(time.perf_counter()-t_start)/60:.1f}m | Remaining={rem_min:.1f}m ---", flush=True)

            cooldown_total_s += await thermal_guard_pause(sampler)
            sampler.set_wave(f"c{cycle_idx}_A_memory")
            wa = await wave_a_memory_and_rahc(cycle_idx)
            print(f"  Wave A (Tri-Hybrid+RAHC): {'PASS' if wa['ok'] else 'FAIL'} | {wa['qdrant_ms']}ms score={wa['top_score']} neo4j={wa['neo4j_nodes']} state={wa['rahc_state']}", flush=True)

            sampler.set_wave(f"c{cycle_idx}_B_ast_ruff")
            wb = await wave_b_ast_and_ruff()
            print(f"  Wave B (Rust ruff+AST)  : {'PASS' if wb['ok'] else 'FAIL'} | ruff={wb['ruff_ms']}ms ast-grep={wb['ast_grep_ms']}ms ({wb['ast_matches']} defs)", flush=True)

            if time.perf_counter() >= deadline and cycle_idx > 1:
                cycles.append({"cycle": cycle_idx, "A": wa, "B": wb})
                break

            cooldown_total_s += await thermal_guard_pause(sampler)
            sampler.set_wave(f"c{cycle_idx}_C_planner_2b")
            wc = await wave_c_fast_planner(cycle_idx)
            print(f"  Wave C (Fast 2B Tools)  : {'PASS' if wc['ok'] else 'FAIL'} | {wc['elapsed_s']}s tools={wc['tools']} loops={wc['loops']}", flush=True)

            cooldown_total_s += await thermal_guard_pause(sampler)
            sampler.set_wave(f"c{cycle_idx}_DE_coder_heal")
            wde = await wave_d_and_e_coder_and_self_healing(cycle_idx, coder_model)
            print(
                f"  Wave D+E (Coder+Heal)   : {'PASS' if wde['ok'] else 'FAIL'} | task={wde['task']} "
                f"D_commit={wde['wave_d_committed']} RB_exact={wde['bit_exact_rollback']} "
                f"SelfHeal={wde['self_healed']} ({wde['coder_tps']} tok/s)",
                flush=True,
            )

            cooldown_total_s += await thermal_guard_pause(sampler)
            sampler.set_wave(f"c{cycle_idx}_F_deep_9b")
            wf = await wave_f_deep_9b_swap(cycle_idx)
            print(f"  Wave F (Deep 9B Swap)   : {'PASS' if wf['ok'] else 'FAIL'} | {wf['gen_tps']} tok/s ({wf['elapsed_s']}s, ev={wf['eval_tokens']})", flush=True)

            cycles.append({"cycle": cycle_idx, "A": wa, "B": wb, "C": wc, "DE": wde, "F": wf})
    finally:
        sampler.stop()
        exec_lock.release()

    # Aggregate statistics
    samples = sampler.samples
    temps = [s["temp_c"] for s in samples if s["temp_c"] > 0]
    rss_vals = [s["python_rss_mib"] for s in samples if s["python_rss_mib"] > 0]
    mem_clocks = [s["mem_mhz"] for s in samples if s["mem_mhz"] > 0]
    _HARMFUL_MASK = 0x00000000000000EC  # SW PowerCap(0x4) | HW Slowdown(0x8) | SW Thermal(0x20) | HW Thermal(0x40) | PowerBrake(0x80)
    def _is_harmful_throttle(code: str) -> bool:
        try:
            return (int(str(code).strip(), 16) & _HARMFUL_MASK) != 0
        except Exception:
            return False
    throttles = [s["throttle"] for s in samples if _is_harmful_throttle(s["throttle"])]
    vrel_boost_hits = sum(1 for s in samples if str(s["throttle"]).strip().lower() == "0x0000000000000400")

    full_cycles = [c for c in cycles if "F" in c]
    n_full = max(1, len(full_cycles))
    summary = {
        "branch": active_branch,
        "duration_min_actual": round((time.perf_counter() - t_start) / 60.0, 2),
        "completed_full_cycles": len(full_cycles),
        "thermal_cooldown_total_s": cooldown_total_s,
        "wave_pass_rates": {
            "A_memory_rahc": f"{sum(1 for c in cycles if c['A']['ok'])}/{len(cycles)}",
            "B_rust_ast_ruff": f"{sum(1 for c in cycles if c['B']['ok'])}/{len(cycles)}",
            "C_fast_2b_planner": f"{sum(1 for c in full_cycles if c['C']['ok'])}/{len(full_cycles)}",
            "D_coder_first_pass": f"{sum(1 for c in full_cycles if c['DE']['wave_d_committed'])}/{len(full_cycles)}",
            "E_bit_exact_rollback": f"{sum(1 for c in full_cycles if c['DE']['bit_exact_rollback'])}/{len(full_cycles)}",
            "E_self_healing_rate": f"{sum(1 for c in full_cycles if c['DE']['self_healed'])}/{len(full_cycles)}",
            "F_deep_9b_swap": f"{sum(1 for c in full_cycles if c['F']['ok'])}/{len(full_cycles)}",
        },
        "hardware_telemetry": {
            "samples_count": len(samples),
            "gpu_temp_min_c": min(temps) if temps else 0.0,
            "gpu_temp_avg_c": round(sum(temps) / len(temps), 1) if temps else 0.0,
            "gpu_temp_max_c": max(temps) if temps else 0.0,
            "mem_clock_max_mhz": max(mem_clocks) if mem_clocks else 0,
            "non_idle_throttle_events": len(throttles),
            "rss_start_mib": rss_vals[0] if rss_vals else 0.0,
            "rss_end_mib": rss_vals[-1] if rss_vals else 0.0,
            "rss_delta_mib": round((rss_vals[-1] - rss_vals[0]), 1) if len(rss_vals) >= 2 else 0.0,
            "max_disk_swap_mib": max((s["disk_swap_mib"] for s in samples), default=0),
            "max_zram_mib": max((s["zram_mib"] for s in samples), default=0),
        },
        "vrel_boost_ceiling_samples": vrel_boost_hits,
        "telemetry_csv": str(csv_path),
        "atlas_cycles_csv": str(atlas_csv_path),
        "cycles": cycles,
    }
    report_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # Export clean tabular dataset specifically formatted for AZARK Atlas (TabPFN)
    with open(atlas_csv_path, "w", newline="", encoding="utf-8") as af:
        aw = csv.writer(af)
        aw.writerow([
            "cycle", "task_name", "rahc_state", "qdrant_ms", "qdrant_score",
            "ruff_ms", "ast_grep_ms", "fast_2b_s", "fast_2b_ok", "fast_2b_loops",
            "coder_tps", "coder_first_pass_ok", "rollback_exact", "self_healed",
            "deep_9b_s", "deep_9b_tps", "deep_9b_ok",
            "gpu_temp_avg_c", "gpu_temp_max_c", "max_zram_mib",
        ])
        for c in full_cycles:
            aw.writerow([
                c["cycle"],
                c["DE"]["task"],
                c["A"]["rahc_state"],
                c["A"]["qdrant_ms"],
                c["A"]["top_score"],
                c["B"]["ruff_ms"],
                c["B"]["ast_grep_ms"],
                c["C"]["elapsed_s"],
                int(c["C"]["ok"]),
                len(c["C"]["loops"]),
                c["DE"]["coder_tps"],
                int(c["DE"]["wave_d_committed"]),
                int(c["DE"]["bit_exact_rollback"]),
                int(c["DE"]["self_healed"]),
                c["F"]["elapsed_s"],
                c["F"]["gen_tps"],
                int(c["F"]["ok"]),
                summary["hardware_telemetry"]["gpu_temp_avg_c"],
                summary["hardware_telemetry"]["gpu_temp_max_c"],
                summary["hardware_telemetry"]["max_zram_mib"],
            ])

    hw = summary["hardware_telemetry"]
    wr = summary["wave_pass_rates"]
    print("\n" + "=" * 76)
    print(f"  STRESS BENCHMARK COMPLETE | Actual: {summary['duration_min_actual']}m | Full Cycles: {len(full_cycles)}")
    print(f"  Wave Rates : A={wr['A_memory_rahc']} | B={wr['B_rust_ast_ruff']} | C={wr['C_fast_2b_planner']} | D={wr['D_coder_first_pass']} | RB={wr['E_bit_exact_rollback']} | Heal={wr['E_self_healing_rate']} | 9B={wr['F_deep_9b_swap']}")
    print(f"  GPU Thermal: avg={hw['gpu_temp_avg_c']}C | max={hw['gpu_temp_max_c']}C | max_mem={hw['mem_clock_max_mhz']}MHz | throttles={hw['non_idle_throttle_events']} | cooldown={cooldown_total_s}s")
    print(f"  RAM/Leak   : RSS {hw['rss_start_mib']} -> {hw['rss_end_mib']} MiB (delta {hw['rss_delta_mib']:+.1f} MiB) | max_zram={hw['max_zram_mib']} MiB | max_disk_swap={hw['max_disk_swap_mib']} MiB")
    print(f"  Atlas CSV  : {atlas_csv_path}")
    print(f"  Report JSON: {report_path}")
    print("=" * 76)

    rollback_ok = all(c["DE"]["bit_exact_rollback"] for c in full_cycles)
    return 0 if (len(full_cycles) >= 1 and rollback_ok and hw["gpu_temp_max_c"] < 90.0) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AZARK OS 30-Minute Offline Stress Benchmark")
    parser.add_argument("--duration-minutes", type=float, default=30.0, help="Target stress duration in minutes (default: 30)")
    args = parser.parse_args()
    sys.exit(asyncio.run(run_stress(args.duration_minutes)))
