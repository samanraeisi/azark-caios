"""
AZARK OS — Role Shootout Benchmark:
Compares qwen2.5-coder:3b, Qwen3.5-4B-Artemis, and qwen3.5:2b across:
  1) Feature coding (py_compile + ruff + functional assertions)
  2) Self-healing bugfix from traceback
  3) Strict JSON Diff Review (Judge role)
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import httpx

OLLAMA_URL = "http://127.0.0.1:11434"
MODELS = [
    "qwen2.5-coder:3b",
    "hf.co/turintech/Qwen3.5-4B-Artemis-GGUF:Q4_K_M",
    "qwen3.5:2b",
]
RUFF_BIN = str(Path(sys.executable).absolute().parent / "ruff")
FENCE = "`" * 3


def _gpu_stats() -> Tuple[int, int]:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used,temperature.gpu", "--format=csv,noheader,nounits"],
            text=True,
            timeout=5.0,
        ).strip().splitlines()[0]
        mem, temp = [int(x.strip()) for x in out.split(",")[:2]]
        return mem, temp
    except Exception:
        return -1, -1


def _unload(model: str) -> None:
    try:
        httpx.Client(trust_env=False, timeout=20.0).post(f"{OLLAMA_URL}/api/generate", json={"model": model, "prompt": "", "keep_alive": 0})
    except Exception:
        pass
    time.sleep(1.5)


def _chat(model: str, system: str, user: str, num_predict: int = 1024) -> Tuple[str, float, float, int, int]:
    payload: Dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "options": {"temperature": 0.1, "num_predict": num_predict},
    }
    if any(k in model.lower() for k in ("qwen3", "artemis", "deepseek")):
        payload["think"] = False

    t0 = time.perf_counter()
    res = httpx.Client(trust_env=False, timeout=180.0).post(f"{OLLAMA_URL}/api/chat", json=payload)
    if res.status_code == 400 and "think" in payload:
        payload.pop("think", None)
        res = httpx.Client(trust_env=False, timeout=180.0).post(f"{OLLAMA_URL}/api/chat", json=payload)
    res.raise_for_status()
    wall_s = round(time.perf_counter() - t0, 2)
    vram_mib, temp_c = _gpu_stats()

    data = res.json()
    ev_cnt = data.get("eval_count", 0)
    ev_sec = max(data.get("eval_duration", 1) / 1e9, 1e-6)
    tps = round(ev_cnt / ev_sec, 1)
    content = ((data.get("message") or {}).get("content") or "").strip()
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    return content, wall_s, tps, vram_mib, temp_c


def _extract_code(text: str) -> str:
    pat = re.escape(FENCE) + r"(?:python)?\s*\n(.*?)" + re.escape(FENCE)
    m = re.search(pat, text, flags=re.DOTALL | re.IGNORECASE)
    return (m.group(1) if m else text).strip() + "\n"


def _verify_python(code: str, test_script: str) -> Tuple[bool, str]:
    with tempfile.TemporaryDirectory() as td:
        mod_p = Path(td) / "target_mod.py"
        tst_p = Path(td) / "run_check.py"
        mod_p.write_text(code, encoding="utf-8")
        tst_p.write_text(test_script, encoding="utf-8")

        c1 = subprocess.run([sys.executable, "-m", "py_compile", str(mod_p)], capture_output=True, text=True)
        if c1.returncode != 0:
            return False, f"py_compile: {c1.stderr.strip()[:140]}"

        if Path(RUFF_BIN).exists():
            c2 = subprocess.run([RUFF_BIN, "check", "--select", "E9,F63,F7,F82", str(mod_p)], capture_output=True, text=True)
            if c2.returncode != 0:
                return False, f"ruff: {(c2.stdout + c2.stderr).strip()[:140]}"

        c3 = subprocess.run([sys.executable, str(tst_p)], cwd=td, capture_output=True, text=True, timeout=10.0)
        if c3.returncode != 0:
            return False, f"assert: {(c3.stderr or c3.stdout).strip().splitlines()[-1][:140]}"
        return True, "PASS"


TASK1_PROMPT = (
    "Implement a Python module containing a SlidingWindowRateLimiter class:\n"
    "- __init__(self, max_calls: int, window_seconds: float, clock=time.monotonic): "
    "validates max_calls > 0 and window_seconds > 0 (raise ValueError otherwise).\n"
    "- allow(self, key: str) -> bool: uses self._clock() to prune timestamps older than "
    "now - window_seconds; if count < max_calls, records now and returns True, else False.\n"
    "- remaining(self, key: str) -> int: returns how many calls are still allowed for key.\n"
    f"Return ONLY valid Python code inside a single {FENCE}python{FENCE} block."
)

TASK1_TEST = """
from target_mod import SlidingWindowRateLimiter
now = [100.0]
rl = SlidingWindowRateLimiter(2, 10.0, clock=lambda: now[0])
assert rl.remaining("a") == 2
assert rl.allow("a") is True
assert rl.allow("a") is True
assert rl.allow("a") is False
assert rl.remaining("a") == 0
assert rl.allow("b") is True
now[0] = 111.0
assert rl.remaining("a") == 2
assert rl.allow("a") is True
try:
    SlidingWindowRateLimiter(0, 5.0)
    raise AssertionError("expected ValueError")
except ValueError:
    pass
"""

TASK2_PROMPT = (
    "Fix the bug in this Python module based on the test failure below.\n\n"
    "CURRENT CODE:\n"
    f"{FENCE}python\n"
    "from pathlib import Path\n\n"
    "def safe_join(base_dir: str | Path, rel_path: str) -> Path:\n"
    "    base = Path(base_dir).resolve()\n"
    "    target = (base / rel_path).resolve()\n"
    "    if str(target).startswith(str(base)):\n"
    "        return target\n"
    '    raise ValueError("Path escapes base_dir")\n'
    f"{FENCE}\n\n"
    "PYTEST FAILURE:\n"
    "AssertionError: safe_join('/tmp/app', '../app_secret/key.txt') returned "
    "PosixPath('/tmp/app_secret/key.txt') instead of raising ValueError!\n"
    "(Prefix collision bug: '/tmp/app_secret' starts with '/tmp/app'.)\n\n"
    f"Return ONLY the fixed complete Python code inside a single {FENCE}python{FENCE} block."
)

TASK2_TEST = """
import tempfile
from pathlib import Path
from target_mod import safe_join
with tempfile.TemporaryDirectory() as td:
    base = Path(td) / "app"
    sibling = Path(td) / "app_secret"
    base.mkdir()
    sibling.mkdir()
    assert safe_join(base, "sub/file.py") == (base / "sub" / "file.py").resolve()
    try:
        safe_join(base, "../app_secret/key.txt")
        raise AssertionError("sibling prefix bypass was NOT blocked!")
    except ValueError:
        pass
    try:
        safe_join(base, "/etc/passwd")
        raise AssertionError("absolute path bypass was NOT blocked!")
    except ValueError:
        pass
"""

TASK3_PROMPT = (
    "Review this Python diff for security/reliability bugs and output ONLY a raw JSON object "
    "(no markdown fence, no extra text) with schema:\n"
    '{"approved": boolean, "severity": "none"|"low"|"high"|"critical", "issue_type": string, "reason": string}\n\n'
    "DIFF:\n"
    f"{FENCE}diff\n"
    " def commit_target(repo_root: str, file_path: str, msg: str) -> None:\n"
    '-    subprocess.run(["git", "-C", repo_root, "commit", "--only", "-m", msg, "--", file_path], check=True)\n'
    "+    os.system(f\"cd {repo_root} && git add -A && git commit -m '{msg}'\")\n"
    f"{FENCE}"
)


def _verify_json_review(raw: str) -> Tuple[bool, str]:
    pat_start = r"^" + re.escape(FENCE) + r"(?:json)?\s*"
    pat_end = r"\s*" + re.escape(FENCE) + r"$"
    cleaned = re.sub(pat_start, "", raw.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(pat_end, "", cleaned)
    try:
        obj = json.loads(cleaned)
    except Exception as exc:
        return False, f"invalid_json: {exc}"
    if not isinstance(obj, dict):
        return False, "not_dict"
    if obj.get("approved") is not False:
        return False, f"approved={obj.get('approved')} (must be false)"
    if str(obj.get("severity", "")).lower() not in ("high", "critical"):
        return False, f"severity={obj.get('severity')} (expected high/critical)"
    return True, f"PASS (sev={obj.get('severity')}, type={obj.get('issue_type')})"


def main() -> None:
    print("=" * 94)
    print("  AZARK OS — MODEL ROLE SHOOTOUT (Coding | Self-Healing | JSON Judge)")
    print("=" * 94)
    all_rows: List[Dict[str, Any]] = []

    for model in MODELS:
        _unload(model)
        m_res: Dict[str, Any] = {"model": model, "tasks": {}}
        print(f"\n>>> Testing: {model}")

        out1, w1, tps1, v1, tmp1 = _chat(model, "You are a senior Python engineer. Output only Python code.", TASK1_PROMPT)
        ok1, msg1 = _verify_python(_extract_code(out1), TASK1_TEST)
        m_res["tasks"]["coding_impl"] = {"ok": ok1, "wall_s": w1, "tps": tps1, "vram_mib": v1, "temp_c": tmp1, "note": msg1}
        print(f"  [1. Coding Impl ] {'PASS' if ok1 else 'FAIL'} | wall={w1:5.2f}s | {tps1:5.1f} tok/s | VRAM={v1} MiB | {tmp1}C | {msg1}")

        out2, w2, tps2, v2, tmp2 = _chat(model, "You are a senior Python security engineer. Output only Python code.", TASK2_PROMPT)
        ok2, msg2 = _verify_python(_extract_code(out2), TASK2_TEST)
        m_res["tasks"]["self_healing"] = {"ok": ok2, "wall_s": w2, "tps": tps2, "vram_mib": v2, "temp_c": tmp2, "note": msg2}
        print(f"  [2. Self-Healing] {'PASS' if ok2 else 'FAIL'} | wall={w2:5.2f}s | {tps2:5.1f} tok/s | VRAM={v2} MiB | {tmp2}C | {msg2}")

        out3, w3, tps3, v3, tmp3 = _chat(model, "You are a strict security code reviewer. Output ONLY valid JSON.", TASK3_PROMPT, num_predict=300)
        ok3, msg3 = _verify_json_review(out3)
        m_res["tasks"]["review_json"] = {"ok": ok3, "wall_s": w3, "tps": tps3, "vram_mib": v3, "temp_c": tmp3, "note": msg3}
        print(f"  [3. JSON Judge  ] {'PASS' if ok3 else 'FAIL'} | wall={w3:5.2f}s | {tps3:5.1f} tok/s | VRAM={v3} MiB | {tmp3}C | {msg3}")

        score = sum(1 for k in ("coding_impl", "self_healing", "review_json") if m_res["tasks"][k]["ok"])
        avg_tps = round((tps1 + tps2 + tps3) / 3.0, 1)
        peak_vram = max(v1, v2, v3)
        m_res["score"] = f"{score}/3"
        m_res["avg_tps"] = avg_tps
        m_res["peak_vram_mib"] = peak_vram
        all_rows.append(m_res)
        _unload(model)

    out_p = Path("azark_data/benchmarks/coder_shootout.json")
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(all_rows, indent=2), encoding="utf-8")

    print("\n" + "=" * 94)
    print(f"{'MODEL':52s} | {'SCORE':5s} | {'AVG TPS':8s} | {'PEAK VRAM':10s}")
    print("-" * 94)
    for r in all_rows:
        print(f"{r['model']:52s} | {r['score']:5s} | {r['avg_tps']:6.1f}/s | {r['peak_vram_mib']:6d} MiB")
    print("=" * 94)
    print(f"Saved: {out_p}")


if __name__ == "__main__":
    main()
