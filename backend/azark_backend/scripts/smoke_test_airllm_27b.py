"""
AZARK OS — Isolated Subprocess Smoke Test for AirLLM Qwen3.8-27B (4-bit).
Measures cold prepare_ms, generate_ms, tok/s, peak VRAM/zram, verifies zero VRAM leak
after subprocess exit, and updates d3_airllm_27b in azark_data/calibration/rahc_calibration.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Tuple

import httpx
from core.llm.gpu_arbiter import GPUResourceArbiter, kill_process_group

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parents[1]
WORKER_SCRIPT = BACKEND_ROOT / "core" / "llm" / "providers" / "airllm_worker.py"
AIRLLM_PYTHON = REPO_ROOT / "runtime" / "airllm" / ".venv" / "bin" / "python"
MODEL_DIR = REPO_ROOT / "models" / "Qwen3.8-27B-layers"
CAL_PATH = BACKEND_ROOT / "azark_data" / "calibration" / "rahc_calibration.json"


def _gpu_stats() -> Tuple[int, int, float]:
    out = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=memory.used,memory.free,temperature.gpu", "--format=csv,noheader,nounits"],
        text=True,
        timeout=5.0,
    ).strip().splitlines()[0]
    u, f, t = [float(x.strip()) for x in out.split(",")[:3]]
    return int(u), int(f), round(t, 2)


def _zram_mib() -> float:
    out = subprocess.check_output(["swapon", "--show=USED", "--bytes", "--noheadings"], text=True).strip()
    return round(sum(int(x) for x in out.splitlines() if x.strip()) / (1024 * 1024), 1)


def _unload_all_ollama() -> None:
    try:
        cli = httpx.Client(trust_env=False, timeout=15.0)
        ps = cli.get("http://127.0.0.1:11434/api/ps").json()
        for m in ps.get("models", []):
            name = m.get("name")
            if name:
                cli.post("http://127.0.0.1:11434/api/generate", json={"model": name, "prompt": "", "keep_alive": 0})
    except Exception:
        pass


def main() -> int:
    _unload_all_ollama()
    v_before, f_before, t_before = _gpu_stats()
    z_before = _zram_mib()

    print("=" * 76, flush=True)
    print("  AZARK OS — AIRLLM 27B (4-BIT) ISOLATED SMOKE TEST", flush=True)
    print(f"  BEFORE: VRAM={v_before} MiB used / {f_before} MiB free | Temp={t_before}C | zram={z_before} MiB", flush=True)
    print("=" * 76, flush=True)

    req: Dict[str, Any] = {
        "prompt": "In one concise technical sentence, explain why an OS-level flock prevents race conditions across processes.",
        "model_dir": str(MODEL_DIR),
        "load_mode": "airllm_layered",
        "compression": "4bit",
        "max_new_tokens": 32,
        "persistent": False,
    }

    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [str(AIRLLM_PYTHON), str(WORKER_SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "AZARK_AIRLLM_PERSISTENT_WORKER": "false"},
        start_new_session=True,
    )

    stdout_text, stderr_text = proc.communicate(input=json.dumps(req) + "\n", timeout=600)
    wall_s = round(time.perf_counter() - t0, 2)

    time.sleep(1.0)
    v_after, f_after, t_after = _gpu_stats()
    z_after = _zram_mib()

    # Parse last JSON line from stdout
    result_obj: Dict[str, Any] = {}
    for ln in reversed(stdout_text.splitlines()):
        ln = ln.strip()
        if ln.startswith("{") and ln.endswith("}"):
            try:
                result_obj = json.loads(ln)
                break
            except Exception:
                pass

    print(f"  EXIT  : rc={proc.returncode} | wall={wall_s}s", flush=True)
    print(f"  AFTER : VRAM={v_after} MiB used / {f_after} MiB free | Temp={t_after}C | zram={z_after} MiB", flush=True)

    if result_obj.get("status") != "success":
        print(f"  [FAIL] Worker response: {result_obj or stdout_text[-400:]}", flush=True)
        if stderr_text.strip():
            print(f"  [STDERR tail]:\n{stderr_text[-800:]}", flush=True)
        return 1

    metrics = result_obj.get("metrics") or {}
    gen_ms = float(metrics.get("generate_ms") or 0.0)
    prep_ms = float(metrics.get("prepare_ms") or 0.0)
    out_toks = int(metrics.get("output_tokens") or 0)
    tps = round(out_toks / max(gen_ms / 1000.0, 1e-6), 3) if out_toks > 0 else 0.0
    peak_vram = float(metrics.get("peak_vram_mb") or 0.0)

    print(f"  [PASS] prepare={prep_ms/1000:.2f}s | generate={gen_ms/1000:.2f}s | out_tokens={out_toks} | tps={tps} tok/s", flush=True)
    print(f"  [PASS] peak_vram={peak_vram:.1f} MiB | leak_check={'CLEAN' if v_after <= v_before + 64 else 'LEAK'}", flush=True)
    print(f"  [RESP] {str(result_obj.get('response', '')).strip()[:260]}", flush=True)

    # Update rahc_calibration.json with real measured D3 numbers
    if CAL_PATH.exists():
        cal = json.loads(CAL_PATH.read_text(encoding="utf-8"))
        cal.setdefault("d3_airllm_27b", {})
        cal["d3_airllm_27b"].update({
            "tested": True,
            "delta_time_d3_sec": round(wall_s, 1),
            "measured_tps": tps,
            "peak_zram_mib": max(z_before, z_after),
        })
        tmp = CAL_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cal, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, CAL_PATH)
        print(f"  [OK] Updated d3_airllm_27b in {CAL_PATH}", flush=True)

    print("=" * 76, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
