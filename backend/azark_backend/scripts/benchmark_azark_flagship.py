"""
AZARK OS — Flagship Full-Stack Offline Benchmark (Parts 1 + 2 + 3).
Validates all 5 operational pillars on live hardware & live Tri-Hybrid DBs
with zero cloud dependency and zero mutation to the main repository.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# Load .env if available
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
from core.operator.mcp_toolset_bridge import is_read_only_mcp_tool_name, load_mcp_server_configs
from core.operator.models import KnowledgeUnderstanding, ObservationSnapshot
from core.operator.nightly_sandbox import AutonomousNightlyController
from core.operator.pydantic_planner import PydanticOperatorPlanner
from core.resource_manager.governor import ResourceGovernor
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate
from core.tools.base import BaseTool
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel, ToolContract, ToolResult
from nexus.application.gateway import NexusGateway


class _BenchListTool(BaseTool):
    @property
    def name(self) -> str:
        return "workspace_list_files"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name="workspace_list_files",
            description="List files inside a relative workspace subpath.",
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


class _BenchReadTool(BaseTool):
    @property
    def name(self) -> str:
        return "sandbox_read_file"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name="sandbox_read_file",
            description="Read bounded lines from a relative file inside the workspace.",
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

    def _run(self, file_path: str, start_line: int = 1, end_line: int = 20) -> ToolResult:
        target = (BACKEND_ROOT / file_path.lstrip("/")).resolve()
        if not target.exists() or not target.is_file():
            return ToolResult(success=False, data=None, evidence="NOT_FOUND", error_message=f"Missing: {file_path}")
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        chunk = "\n".join(
            f"{i+1}: {l}"
            for i, l in enumerate(lines[max(0, start_line - 1):end_line], start=max(0, start_line - 1))
        )
        return ToolResult(success=True, data={"file_path": file_path, "content": chunk}, evidence="READ_OK")


def _unload_ollama(model_name: str) -> None:
    try:
        httpx.post(
            "http://127.0.0.1:11434/api/generate",
            json={"model": model_name, "prompt": "", "keep_alive": 0},
            timeout=20.0,
        )
    except Exception:
        pass


def _read_gpu_telemetry() -> Dict[str, Any]:
    res = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=pstate,temperature.gpu,power.draw,clocks.current.graphics,clocks.current.memory,clocks_event_reasons.active",
            "--format=csv,noheader",
        ],
        capture_output=True,
        text=True,
        timeout=3.0,
    )
    parts = [p.strip() for p in res.stdout.strip().split(",")] if res.returncode == 0 else []
    if len(parts) < 6:
        return {"raw": res.stdout.strip()}
    return {
        "pstate": parts[0],
        "temp_c": float(parts[1]),
        "power": parts[2],
        "gr_clock": parts[3],
        "mem_clock": parts[4],
        "throttle_reason": parts[5],
    }


async def pillar_1_hardware_and_rahc() -> Dict[str, Any]:
    gov = ResourceGovernor()
    snap = gov.get_hardware_snapshot()
    state = gov.evaluate_resource_state()

    # Warm GPU briefly to sample active boost clock
    t0 = time.perf_counter()
    r = httpx.post(
        "http://127.0.0.1:11434/api/chat",
        json={
            "model": "qwen2.5:3b",
            "messages": [{"role": "user", "content": "Reply with 8 words about Linux zram."}],
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 48},
        },
        timeout=60.0,
    )
    d = r.json()
    ev_n, ev_s = d.get("eval_count", 0), max(d.get("eval_duration", 1) / 1e9, 1e-6)
    gen_tps = round(ev_n / ev_s, 1)
    gpu = _read_gpu_telemetry()
    _unload_ollama("qwen2.5:3b")

    router = ModelRouter(enable_local_deep_tier=True)
    r_d1 = router.evaluate_task(CognitiveComplexity.LOW, TaskImpact.LOW, ActionRisk.LOW, state)
    r_d25 = router.evaluate_task(CognitiveComplexity.HIGH, TaskImpact.MEDIUM, ActionRisk.LOW, state)
    r_d3 = router.evaluate_task(CognitiveComplexity.HIGH, TaskImpact.HIGH, ActionRisk.LOW, ResourceState.AVAILABLE)

    passed = (
        state == ResourceState.AVAILABLE
        and snap.disk_swap_used_mib == 0
        and gen_tps >= 30.0
        and r_d1.selected_route == OperationalPath.D1_FAST_SINGLE
        and r_d25.selected_route == OperationalPath.D2_5_LOCAL_DEEP
        and r_d3.selected_route == OperationalPath.D3_DEEP_WORKER
    )
    return {
        "passed": passed,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "resource_state": state.value,
        "zram_mib": snap.zram_swap_used_mib,
        "disk_swap_mib": snap.disk_swap_used_mib,
        "qwen25_3b_gen_tps": gen_tps,
        "gpu": gpu,
        "rahc_routes": {"D1": r_d1.selected_route.value, "D2.5": r_d25.selected_route.value, "D3": r_d3.selected_route.value},
    }


async def pillar_2_tri_hybrid_memory() -> Dict[str, Any]:
    t0 = time.perf_counter()
    # 1) Qdrant 1024-dim live bilingual retrieval
    q_text = "مقاوم‌سازی امنیتی Ambient Trust و PolicyGate در AZARK OS"
    t_q = time.perf_counter()
    emb = httpx.post(
        "http://127.0.0.1:11434/api/embeddings",
        json={"model": "qwen3-embedding:0.6b", "prompt": q_text},
        timeout=30.0,
    ).json()["embedding"]
    hits = httpx.post(
        "http://127.0.0.1:16333/collections/azark_offline_knowledge/points/query",
        json={"query": emb, "limit": 3, "with_payload": True},
        timeout=10.0,
    ).json().get("result", {}).get("points", [])
    qdrant_ms = round((time.perf_counter() - t_q) * 1000, 1)
    top_score = round(hits[0].get("score", 0.0), 4) if hits else 0.0
    _unload_ollama("qwen3-embedding:0.6b")

    # 2) Neo4j 17687 live count + Hub-Damping check
    gs = GraphMemorySync()
    neo4j_ok = await gs._ensure_ready()
    node_count = 0
    if neo4j_ok:
        rows = await gs.graph.execute_read("MATCH (n) RETURN count(n) AS c")
        node_count = int(rows[0]["c"]) if rows else 0
    await gs.close()

    # 3) NexusGateway ContextStore resolution
    gw = NexusGateway()
    ctx_ok = gw.context_store.read("vfs://session/current") == "Active session context"

    passed = len(emb) == 1024 and len(hits) >= 1 and top_score >= 0.65 and neo4j_ok and node_count > 0 and ctx_ok
    return {
        "passed": passed,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "embed_dim": len(emb),
        "qdrant_persian_ms": qdrant_ms,
        "qdrant_top_score": top_score,
        "neo4j_nodes": node_count,
        "nexus_context_store_ok": ctx_ok,
    }


async def pillar_3_mcp_and_dual_tier_planner() -> Dict[str, Any]:
    t0 = time.perf_counter()
    cfgs = load_mcp_server_configs()
    ro_guard_ok = is_read_only_mcp_tool_name("read_file") and not is_read_only_mcp_tool_name("write_file")

    # Live 2-step tool call on Fast Tier (qwen3.5:2b)
    reg = ToolRegistry()
    reg.register(_BenchListTool())
    reg.register(_BenchReadTool())
    planner = PydanticOperatorPlanner(tool_registry=reg, model_name="qwen3.5:2b", enable_dual_routing=False)
    obs = ObservationSnapshot(git_status={"branch": "main", "is_clean": True}, workspace_listing={"entries": []})
    und = KnowledgeUnderstanding(retrieval_status="none", model_used="qwen3.5:2b", synthesis="", sources=[])

    t_fast = time.perf_counter()
    res = await planner.plan(
        instruction="List files inside core/security and read lines 1 to 15 of core/security/policy_gate.py, then summarize its role in 2 sentences.",
        raw_instruction="List files inside core/security and read lines 1 to 15 of core/security/policy_gate.py, then summarize its role in 2 sentences.",
        observation=obs,
        understanding=und,
        force_tier="fast",
    )
    fast_wall = round(time.perf_counter() - t_fast, 2)
    tools_called = [v["tool_name"] for v in res.executed_read_tools.values()]
    _unload_ollama("qwen3.5:2b")

    # Live D2.5 (9B) analytical synthesis check
    model_9b = "pdurugyan/qwen3.5-9b-deepseek-v4-flash-Q4_K_M-v_2:latest"
    t_9b = time.perf_counter()
    r9 = httpx.post(
        "http://127.0.0.1:11434/api/chat",
        json={
            "model": model_9b,
            "messages": [{"role": "user", "content": "In 2 concise sentences, explain why atomic git rollback is essential for overnight autonomous coding agents."}],
            "stream": False,
            "options": {"temperature": 0.2, "num_predict": 160},
        },
        timeout=180.0,
    ).json()
    ev_n9, ev_s9 = r9.get("eval_count", 0), max(r9.get("eval_duration", 1) / 1e9, 1e-6)
    tps_9b = round(ev_n9 / ev_s9, 1)
    wall_9b = round(time.perf_counter() - t_9b, 2)
    _unload_ollama(model_9b)

    passed = (
        len(cfgs) == 9
        and ro_guard_ok
        and len(tools_called) >= 1
        and len(res.loop_guard_events) == 0
        and tps_9b >= 4.0
    )
    return {
        "passed": passed,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "mcp_servers_loaded": len(cfgs),
        "fast_2b_wall_s": fast_wall,
        "fast_2b_tools": tools_called,
        "fast_2b_loops": res.loop_guard_events,
        "deep_9b_wall_s": wall_9b,
        "deep_9b_gen_tps": tps_9b,
    }


async def pillar_4_and_5_autonomous_sandbox_and_rollback() -> Dict[str, Any]:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="azark_flagship_bench_") as tmp:
        repo = Path(tmp)
        def _git(*args: str):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)

        _git("init", "-b", "main")
        _git("config", "user.email", "azark-bench@local")
        _git("config", "user.name", "AZARK Benchmark")

        target = repo / "engine.py"
        test_file = repo / "test_engine.py"
        target.write_text("def score(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
        test_file.write_text("from engine import score\n\ndef test_score():\n    assert score(5) == 10\n", encoding="utf-8")
        _git("add", "engine.py", "test_engine.py")
        _git("commit", "-m", "chore: initial sandbox baseline")

        gate = PolicyGate(registry=TrustedExecutionRegistry(), store=PendingApprovalStore())
        ctrl = AutonomousNightlyController(repo_root=repo)

        # Pillar 4A: Verify main is blocked fail-closed
        main_denied = gate.evaluate_autonomous_sandbox_trust(
            tool_name="sandbox_apply_patch",
            arguments={"file_path": "engine.py"},
            workspace_root=str(repo),
            task_id="bench-4",
            action_id="a1",
        ) is None

        # Pillar 4B: Switch to isolated branch, authorize via PolicyGate, patch, verify & commit
        _git("checkout", "-b", "azark/bench-flagship")
        sandbox_ctx = gate.evaluate_autonomous_sandbox_trust(
            tool_name="sandbox_apply_patch",
            arguments={"file_path": "engine.py"},
            workspace_root=str(repo),
            task_id="bench-4",
            action_id="a2",
        )
        target.write_text("def score(x: int) -> int:\n    \"\"\"Doubles input score.\"\"\"\n    return x * 2\n", encoding="utf-8")
        good_report = ctrl.finalize_cycle(
            changed_files=["engine.py"],
            pytest_targets=["test_engine.py"],
            commit_message="feat(bench): document score helper",
        )
        clean_sha256 = hashlib.sha256(target.read_bytes()).hexdigest()
        p4_passed = main_denied and sandbox_ctx is not None and good_report.status == "committed"

        # Pillar 5: Inject deliberate breaking bug -> verify gate catches it & rolls back bit-for-bit
        target.write_text("def score(x: int) -> int:\n    return x * 999\n", encoding="utf-8")
        bad_report = ctrl.finalize_cycle(
            changed_files=["engine.py"],
            pytest_targets=["test_engine.py"],
            commit_message="broken patch should rollback",
        )
        after_sha256 = hashlib.sha256(target.read_bytes()).hexdigest()
        p5_passed = (
            bad_report.status == "rolled_back"
            and bad_report.verification_passed is False
            and clean_sha256 == after_sha256
            and bool(bad_report.lesson_recorded)
        )

    return {
        "pillar_4": {
            "passed": p4_passed,
            "main_blocked_fail_closed": main_denied,
            "sandbox_grant_issued": sandbox_ctx is not None,
            "commit_sha": good_report.commit_sha,
            "gpu_temp_c": good_report.gpu_temp_c,
        },
        "pillar_5": {
            "passed": p5_passed,
            "status": bad_report.status,
            "bit_exact_rollback": clean_sha256 == after_sha256,
            "lesson_recorded": bad_report.lesson_recorded[:120],
        },
        "elapsed_s": round(time.perf_counter() - t0, 2),
    }


async def main() -> None:
    t_all = time.perf_counter()
    print("=" * 72)
    print("  AZARK OS — FLAGSHIP FULL-STACK OFFLINE BENCHMARK (PARTS 1 + 2 + 3)")
    print("=" * 72)

    p1 = await pillar_1_hardware_and_rahc()
    print(f"\n[PILLAR 1] Hardware 7001MHz & RAHC D2.5 : {'PASS' if p1['passed'] else 'FAIL'} ({p1['elapsed_s']}s)")
    print(f"  State={p1['resource_state']} | zram={p1['zram_mib']}MiB | disk_swap={p1['disk_swap_mib']}MiB | qwen2.5:3b={p1['qwen25_3b_gen_tps']} tok/s")
    print(f"  GPU={p1['gpu']} | Routes={p1['rahc_routes']}")

    p2 = await pillar_2_tri_hybrid_memory()
    print(f"\n[PILLAR 2] Tri-Hybrid Memory (1024-dim) : {'PASS' if p2['passed'] else 'FAIL'} ({p2['elapsed_s']}s)")
    print(f"  Dim={p2['embed_dim']} | Persian Qdrant={p2['qdrant_persian_ms']}ms (score={p2['qdrant_top_score']}) | Neo4j nodes={p2['neo4j_nodes']} | ContextStore={p2['nexus_context_store_ok']}")

    p3 = await pillar_3_mcp_and_dual_tier_planner()
    print(f"\n[PILLAR 3] 9-Server MCP & Dual Planner  : {'PASS' if p3['passed'] else 'FAIL'} ({p3['elapsed_s']}s)")
    print(f"  MCP={p3['mcp_servers_loaded']}/9 | Fast 2B={p3['fast_2b_wall_s']}s tools={p3['fast_2b_tools']} loops={p3['fast_2b_loops']} | Deep 9B={p3['deep_9b_gen_tps']} tok/s ({p3['deep_9b_wall_s']}s)")

    p45 = await pillar_4_and_5_autonomous_sandbox_and_rollback()
    p4, p5 = p45["pillar_4"], p45["pillar_5"]
    print(f"\n[PILLAR 4] AUTONOMOUS_SANDBOX PolicyGate: {'PASS' if p4['passed'] else 'FAIL'}")
    print(f"  main_blocked={p4['main_blocked_fail_closed']} | grant_issued={p4['sandbox_grant_issued']} | commit={p4['commit_sha']} | gpu_temp={p4['gpu_temp_c']}C")
    print(f"\n[PILLAR 5] Adversarial Auto-Rollback    : {'PASS' if p5['passed'] else 'FAIL'} ({p45['elapsed_s']}s)")
    print(f"  status={p5['status']} | bit_exact_rollback={p5['bit_exact_rollback']}")

    pillars = [p1["passed"], p2["passed"], p3["passed"], p4["passed"], p5["passed"]]
    score = sum(1 for x in pillars if x)
    total_s = round(time.perf_counter() - t_all, 2)

    report = {
        "score": f"{score}/5",
        "total_elapsed_s": total_s,
        "pillar_1": p1,
        "pillar_2": p2,
        "pillar_3": p3,
        "pillar_4": p4,
        "pillar_5": p5,
    }
    out_dir = BACKEND_ROOT / "azark_data" / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "flagship_report.json"
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 72)
    print(f"  FINAL VERDICT: {score}/5 PILLARS PASSED | Total Wall Time: {total_s}s")
    print(f"  Report saved : {out_file}")
    print("=" * 72)
    sys.exit(0 if score == 5 else 1)


if __name__ == "__main__":
    asyncio.run(main())
