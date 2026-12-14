"""
AZARK OS — Multi-Model Offline Suite (15m / 30m / 45m).
Benchmarks D1 (1.7B), D2-Fast (3B), D2-Core/Judge (Artemis-4B),
D2.5 Short-Output Analyst/Reviewer (9B via Ollama), and D3 (AirLLM 27B 4-bit),
recording 5-subsystem telemetry via Rust `azark-hwctl` when available.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.hardware.hwctl_bridge import get_hwctl_client  # noqa: E402
from core.llm.gpu_arbiter import (  # noqa: E402
    GPUResourceArbiter,
    evict_ollama_models_sync,
    terminate_stray_airllm_workers,
)

OLLAMA_URL = os.getenv("AZARK_OLLAMA_URL", "http://127.0.0.1:11434")
MODEL_D1 = "qwen3:1.7b"
MODEL_D2_FAST = "qwen2.5-coder:3b"
MODEL_D2_CORE = "hf.co/turintech/Qwen3.5-4B-Artemis-GGUF:Q4_K_M"
MODEL_D25_REVIEWER = "pdurugyan/qwen3.5-9b-deepseek-v4-flash-Q4_K_M-v_2:latest"

AIRLLM_PYTHON = REPO_ROOT / "runtime" / "airllm" / ".venv" / "bin" / "python"
AIRLLM_WORKER = BACKEND_ROOT / "core" / "llm" / "providers" / "airllm_worker.py"
AIRLLM_MODEL_27B = REPO_ROOT / "models" / "Qwen3.8-27B-layers"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hw_snap() -> Dict[str, Any]:
    snap = get_hwctl_client().snapshot() or {}
    nv = snap.get("nvidia") or {}
    amd = snap.get("amd_igpu") or {}
    ram = snap.get("ram") or {}
    zram = snap.get("zram") or {}
    return {
        "engine": snap.get("engine", "none"),
        "collect_us": snap.get("collect_us", 0),
        "gpu_temp_c": float(nv.get("temp_c", 0.0)),
        "gpu_power_w": float(nv.get("power_w", 0.0)),
        "vram_used_mib": int(nv.get("vram_used_mib", 0)),
        "pstate": str(nv.get("pstate", "unknown")),
        "amd_temp_c": float(amd.get("temp_c", 0.0)),
        "amd_busy_pct": int(amd.get("busy_pct", 0)),
        "ram_used_mib": int(ram.get("used_mib", 0)),
        "zram_used_mib": float(zram.get("mem_used_mib", 0.0)),
    }


def _ollama_chat(model: str, prompt: str, num_predict: int = 128, think: bool = False, timeout_s: float = 180.0) -> Dict[str, Any]:
    t0 = time.perf_counter()
    payload: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "keep_alive": "60s",
        "options": {"temperature": 0.15, "num_predict": num_predict},
    }
    if think:
        payload["think"] = True
    elif any(k in model.lower() for k in ("qwen3", "artemis", "deepseek")):
        payload["think"] = False

    with httpx.Client(trust_env=False, timeout=timeout_s) as client:
        resp = client.post(f"{OLLAMA_URL}/api/chat", json=payload)
        if resp.status_code == 400 and "think" in payload:
            payload.pop("think", None)
            resp = client.post(f"{OLLAMA_URL}/api/chat", json=payload)
        resp.raise_for_status()
        data = resp.json()

    wall_s = round(time.perf_counter() - t0, 2)
    ev_cnt = int(data.get("eval_count", 0) or 0)
    ev_dur_s = max(float(data.get("eval_duration", 0) or 0) / 1e9, 1e-6)
    tps = round(ev_cnt / ev_dur_s, 2) if ev_cnt > 0 else 0.0
    content = ((data.get("message") or {}).get("content") or "").strip()
    return {"ok": bool(content), "wall_s": wall_s, "tps": tps, "chars": len(content), "preview": content[:140], "hw": _hw_snap()}


def _run_airllm_27b(arbiter: GPUResourceArbiter, prompt: str, max_new_tokens: int = 16, timeout_s: int = 900) -> Dict[str, Any]:
    if not AIRLLM_PYTHON.exists() or not AIRLLM_WORKER.exists() or not AIRLLM_MODEL_27B.exists():
        return {"ok": False, "skipped": True, "reason": "airllm_assets_missing", "wall_s": 0.0}

    evict_ollama_models_sync()
    terminate_stray_airllm_workers()
    time.sleep(1.0)
    before = _hw_snap()

    req = {
        "prompt": prompt,
        "model_path": str(AIRLLM_MODEL_27B),
        "load_mode": "airllm_layered",
        "compression": "4bit",
        "max_input_tokens": 256,
        "max_new_tokens": max_new_tokens,
        "temperature": 0.2,
        "enable_thinking": False,
    }
    t0 = time.perf_counter()
    with arbiter.acquire(owner="multimodel_d3_27b", engine="airllm", timeout_s=120.0, evict_other=True):
        proc = subprocess.run(
            [str(AIRLLM_PYTHON), str(AIRLLM_WORKER)],
            input=json.dumps(req),
            text=True,
            capture_output=True,
            timeout=timeout_s,
        )
    wall_s = round(time.perf_counter() - t0, 2)
    after = _hw_snap()
    terminate_stray_airllm_workers()

    ok = proc.returncode == 0 and bool(proc.stdout.strip())
    return {
        "ok": ok,
        "wall_s": wall_s,
        "tps": round(max_new_tokens / max(wall_s, 1e-3), 4) if ok else 0.0,
        "vram_leak_mib": after["vram_used_mib"] - before["vram_used_mib"],
        "hw_after": after,
    }


def _preflight_gpu_boost_check() -> bool:
    """Runs a quick 3B probe to verify RTX 2050 reaches P0 boost (not latched at P5/780MHz)."""
    res = _ollama_chat(MODEL_D2_FAST, "Reply with OK in 10 words.", num_predict=24, think=False, timeout_s=45.0)
    hw = res["hw"]
    snap = get_hwctl_client().snapshot() or {}
    nv = snap.get("nvidia") or {}
    mem_clk = int(nv.get("mem_clock_mhz", 0) or 0)
    sw_cap = bool(nv.get("sw_power_cap", False))
    tps = float(res.get("tps", 0.0))
    print(
        f"[PREFLIGHT] coder:3b={tps} tok/s | pstate={nv.get('pstate')} | "
        f"power={nv.get('power_w')}W | mem_clk={mem_clk}MHz | sw_cap={sw_cap}"
    )
    if tps < 20.0 or (sw_cap and mem_clk < 1500):
        print("[PREFLIGHT FAIL] GPU is latched in SW Power Cap (P5 / 780 MHz). Unplug/replug AC or reset EC before benchmarking.")
        return False
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="AZARK OS Multi-Model Suite (15m / 30m / 45m)")
    parser.add_argument("--duration-minutes", type=float, default=15.0)
    parser.add_argument("--d3-max-runs", type=int, default=1)
    parser.add_argument("--d3-tokens", type=int, default=16)
    parser.add_argument("--allow-throttled", action="store_true", help="Run even if GPU SW Power Cap is active.")
    args = parser.parse_args()

    out_dir = BACKEND_ROOT / "azark_data" / "benchmarks" / f"multimodel_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "events.jsonl"

    deadline = datetime.now(timezone.utc) + timedelta(minutes=max(1.0, args.duration_minutes))
    arbiter = GPUResourceArbiter()
    cycle = 0
    d3_runs = 0

    if not args.allow_throttled and not _preflight_gpu_boost_check():
        sys.exit(2)
    print(f">>> MULTI-MODEL SUITE START | duration={args.duration_minutes}m | d3_runs={args.d3_max_runs} (tok={args.d3_tokens}) | dir={out_dir}")
    while datetime.now(timezone.utc) < deadline:
        cycle += 1
        rem_m = max(0.0, (deadline - datetime.now(timezone.utc)).total_seconds() / 60.0)
        print(f"\n=== CYCLE {cycle} | Remaining: {rem_m:.1f}m ===")

        stages: List[tuple[str, Dict[str, Any]]] = []
        with arbiter.acquire(owner=f"multimodel_c{cycle}", engine="ollama", timeout_s=90.0, evict_other=False):
            r_d1 = _ollama_chat(MODEL_D1, "Classify task in one line: tier=D2,domain=coding", num_predict=32, think=False)
            print(f"  [D1   1.7B   ] ok={r_d1['ok']} | {r_d1['wall_s']}s | {r_d1['tps']} tok/s | temp={r_d1['hw']['gpu_temp_c']}C")
            stages.append(("d1_1_7b", r_d1))

            r_3b = _ollama_chat(MODEL_D2_FAST, "Write a concise Python function clamp(v: float, lo: float, hi: float) -> float.", num_predict=160, think=False)
            print(f"  [D2F  3B     ] ok={r_3b['ok']} | {r_3b['wall_s']}s | {r_3b['tps']} tok/s | temp={r_3b['hw']['gpu_temp_c']}C")
            stages.append(("d2_fast_3b", r_3b))

            r_4b = _ollama_chat(MODEL_D2_CORE, "Review this diff for safety in 2 short sentences: - except Exception: + except Exception as exc:", num_predict=120, think=False)
            print(f"  [D2C  4B     ] ok={r_4b['ok']} | {r_4b['wall_s']}s | {r_4b['tps']} tok/s | temp={r_4b['hw']['gpu_temp_c']}C")
            stages.append(("d2_core_4b", r_4b))

            r_9b = _ollama_chat(
                MODEL_D25_REVIEWER,
                (
                    'Return strictly compact JSON: {"verdict":"PASS"|"FAIL","reason":"<=20 words"}. '
                    "Goal: add defensive guard for malformed nvidia-smi output in check_gpu_power_health(). "
                    "Diff only changed `except Exception:` to `except Exception as exc:` in kill_process_group()."
                ),
                num_predict=128,
                think=False,
            )
            print(f"  [D2.5 9B(rev)] ok={r_9b['ok']} | {r_9b['wall_s']}s | {r_9b['tps']} tok/s | zram={r_9b['hw']['zram_used_mib']}MiB")
            stages.append(("d25_9b_reviewer", r_9b))

        if d3_runs < args.d3_max_runs and datetime.now(timezone.utc) < deadline:
            d3_runs += 1
            print(f"  [D3   27B    ] Launching AirLLM 4-bit ({d3_runs}/{args.d3_max_runs}, max_tokens={args.d3_tokens})...")
            r_27b = _run_airllm_27b(arbiter, "State one architectural rule for GPU lock arbitration in 15 words.", max_new_tokens=args.d3_tokens)
            print(f"  [D3   27B    ] ok={r_27b['ok']} | {r_27b['wall_s']}s | leak={r_27b.get('vram_leak_mib')}MiB")
            stages.append(("d3_airllm_27b", r_27b))

        with log_path.open("a", encoding="utf-8") as fh:
            for name, payload in stages:
                fh.write(json.dumps({"ts": _now_iso(), "cycle": cycle, "stage": name, **payload}) + "\n")

    evict_ollama_models_sync()
    print(f"\n>>> MULTI-MODEL SUITE COMPLETE | cycles={cycle} | d3_runs={d3_runs} | log={log_path}")


if __name__ == "__main__":
    main()
