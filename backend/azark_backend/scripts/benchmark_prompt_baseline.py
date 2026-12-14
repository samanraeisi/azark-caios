"""
AZARK OS — Prompt A/B Baseline Benchmark (Before vs. After English-Only Prompts).
Measures latency, tool-call accuracy, loop count, and output density on PydanticOperatorPlanner.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.operator.models import KnowledgeUnderstanding, ObservationSnapshot
from core.operator.pydantic_planner import PydanticOperatorPlanner
from core.tools.base import BaseTool
from core.tools.registry import ToolRegistry
from core.tools.schemas import RiskLevel, ToolContract, ToolResult

OLLAMA_URL = "http://127.0.0.1:11434"
MODEL_FAST = "qwen3.5:2b"
PERSIAN_CHAR_RE = re.compile(r"[\u0600-\u06FF]")


class _ListTool(BaseTool):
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


class _ReadTool(BaseTool):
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
            f"{i + 1}: {ln}"
            for i, ln in enumerate(lines[max(0, start_line - 1):end_line], start=max(0, start_line - 1))
        )
        return ToolResult(success=True, data={"file_path": file_path, "content": chunk}, evidence="READ_OK")


def _unload_model(model_name: str) -> None:
    try:
        httpx.post(
            f"{OLLAMA_URL}/api/generate",
            json={"model": model_name, "prompt": "", "keep_alive": 0},
            timeout=20.0,
        )
    except Exception:
        pass


async def run_baseline(label: str) -> None:
    cases = [
        {
            "id": "en_security_audit",
            "instruction": "List files inside core/security and read lines 1 to 20 of core/security/policy_gate.py, then summarize its responsibility in 2 concise sentences.",
            "raw_instruction": "List files inside core/security and read lines 1 to 20 of core/security/policy_gate.py, then summarize its responsibility in 2 concise sentences.",
            "expected_tools": {"workspace_list_files", "sandbox_read_file"},
        },
        {
            "id": "en_router_check",
            "instruction": "List files inside core/llm and read lines 1 to 20 of core/llm/router.py, then explain its routing logic in 2 concise sentences.",
            "raw_instruction": "List files inside core/llm and read lines 1 to 20 of core/llm/router.py, then explain its routing logic in 2 concise sentences.",
            "expected_tools": {"workspace_list_files", "sandbox_read_file"},
        },
        {
            "id": "fa_trigger_check",
            "instruction": "List files inside core/memory and read lines 1 to 20 of core/memory/graph_sync.py, then summarize its role in 2 concise sentences.",
            "raw_instruction": "فایل‌های پوشه حافظه را ببین و نقش فایل همگام‌سازی گراف را در دو جمله کوتاه توضیح بده.",
            "expected_tools": {"workspace_list_files", "sandbox_read_file"},
        },
    ]

    reg = ToolRegistry()
    reg.register(_ListTool())
    reg.register(_ReadTool())
    planner = PydanticOperatorPlanner(tool_registry=reg, model_name=MODEL_FAST, enable_dual_routing=False)
    obs = ObservationSnapshot(git_status={"branch": "main", "is_clean": True}, workspace_listing={"entries": []})
    und = KnowledgeUnderstanding(retrieval_status="none", model_used=MODEL_FAST, synthesis="", sources=[])

    results: List[Dict[str, Any]] = []
    print("=" * 72)
    print(f"  AZARK OS — PROMPT BASELINE BENCHMARK ({label.upper()}) | Model: {MODEL_FAST}")
    print("=" * 72)

    try:
        for case in cases:
            t0 = time.perf_counter()
            error_msg = ""
            try:
                res = await planner.plan(
                    instruction=case["instruction"],
                    raw_instruction=case["raw_instruction"],
                    observation=obs,
                    understanding=und,
                    force_tier="fast",
                )
                tools = [v["tool_name"] for v in res.executed_read_tools.values()]
                loops = list(res.loop_guard_events)
                summary = (getattr(res.plan, "summary", "") or "").strip()
            except Exception as exc:
                tools, loops, summary = [], [], ""
                error_msg = str(exc)

            wall_s = round(time.perf_counter() - t0, 2)
            fa_chars = len(PERSIAN_CHAR_RE.findall(summary))
            fa_ratio = round(fa_chars / max(1, len(summary)), 3)
            tool_match = case["expected_tools"].issubset(set(tools))
            passed = tool_match and len(loops) == 0 and bool(summary) and not error_msg

            row = {
                "id": case["id"],
                "passed": passed,
                "wall_s": wall_s,
                "tools_called": tools,
                "tool_match": tool_match,
                "loop_count": len(loops),
                "summary_chars": len(summary),
                "persian_char_ratio": fa_ratio,
                "error": error_msg,
                "summary_preview": summary[:160],
            }
            results.append(row)
            print(
                f"  [{case['id']:18s}] {'PASS' if passed else 'FAIL'} | "
                f"wall={wall_s:5.2f}s | tools={tools} | loops={len(loops)} | "
                f"chars={len(summary):3d} | fa_ratio={fa_ratio:.2f}"
            )
    finally:
        await asyncio.to_thread(_unload_model, MODEL_FAST)

    avg_wall = round(sum(r["wall_s"] for r in results) / max(1, len(results)), 2)
    pass_count = sum(1 for r in results if r["passed"])
    report = {
        "label": label,
        "model": MODEL_FAST,
        "passed": f"{pass_count}/{len(results)}",
        "avg_wall_s": avg_wall,
        "cases": results,
    }

    out_dir = BACKEND_ROOT / "azark_data" / "benchmarks"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"prompt_baseline_{label}.json"
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("-" * 72)
    print(f"  SUMMARY ({label.upper()}): {pass_count}/{len(results)} passed | avg_wall={avg_wall}s")
    print(f"  Saved to: {out_file}")
    print("=" * 72)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="before", help="Label for this benchmark run (e.g., before, after)")
    args = parser.parse_args()
    asyncio.run(run_baseline(args.label))
