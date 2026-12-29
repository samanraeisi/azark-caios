#!/usr/bin/env python3
"""Opt-in live Python<->Rust UDS/TCP bridge verifier for Phase P3.5 (`azark-cogd`).

Gate:
  AZARK_RUN_P35_COGD_LIVE=1

When the gate env var is unset (or not "1"), exits 0 immediately and writes a
SKIPPED JSON report to ``data/verification/p35_cogd_live_bridge_report.json``.

When enabled, spawns the real ``--release`` ``azark-cogd`` binary on an isolated
temporary Unix Domain Socket (Linux/macOS) or loopback TCP port (Windows) with a
temporary ``redb`` snapshot DB and exercises the full lifecycle through
``core.cognitive.cogd_client.CogdClient``:

  1. HealthCheck -> ok=True, graph_version=1
  2. ExecuteWave -> valid finite activations + digest; P50/P99 latency (< 2 ms P50)
  3. QueryMemoryPrior + ResetSessionMemory -> read_only_advisory=True, 0% bleed
  4. CommitVerifiedOutcome -> invalid receipt fails closed; valid receipt v1 -> v2
  5. RollbackSnapshot("version:1") -> bit-exact restoration of version 1 digest
  6. Daemon RSS (< 30 MiB RAM, 0 MiB VRAM) + clean SIGTERM shutdown + socket cleanup

No mocks, no fabricated scores, zero hardcoded personal home paths.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"
REPORT_PATH = REPO_ROOT / "data" / "verification" / "p35_cogd_live_bridge_report.json"
GATE_ENV = "AZARK_RUN_P35_COGD_LIVE"
BINARY_NAME = "azark-cogd.exe" if os.name == "nt" else "azark-cogd"
DEFAULT_BINARY_PATH = REPO_ROOT / "azark-cognitive" / "target" / "release" / BINARY_NAME

PASS = "PASS"
FAIL = "FAIL"
SKIPPED = "SKIPPED"

P50_LATENCY_TARGET_MS = 2.0
RSS_LIMIT_MIB = 30.0
WARMUP_WAVES = 5
BENCH_WAVES = 50
STARTUP_TIMEOUT_S = 10.0
SHUTDOWN_TIMEOUT_S = 10.0


def _ensure_backend_path() -> None:
    backend_str = str(BACKEND_DIR)
    if backend_str not in sys.path:
        sys.path.insert(0, backend_str)


def _redact_text(text: Any) -> str:
    out = str(text)
    for prefix, replacement in (
        (str(REPO_ROOT), "<repo>"),
        (str(Path.home()), "<home>"),
    ):
        if prefix and prefix not in ("/", "\\"):
            out = out.replace(prefix, replacement)
    return out[:600]


def _percentile(values: list[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, math.ceil(quantile * len(ordered)) - 1)
    return round(ordered[idx], 4)


def _allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _read_rss_mib(pid: int) -> float | None:
    try:
        import psutil  # type: ignore[import-untyped]

        return round(psutil.Process(pid).memory_info().rss / (1024 * 1024), 3)
    except Exception:  # noqa: BLE001 - fall back to /proc on Linux
        pass

    status_path = Path(f"/proc/{pid}/status")
    if status_path.is_file():
        try:
            for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        kib = float(parts[1])
                        return round(kib / 1024.0, 3)
        except OSError:
            return None
    return None


def _write_report(report: dict[str, Any]) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def _stage(name: str, ok: bool, elapsed_ms: float, evidence: dict[str, Any], error: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "status": PASS if ok else FAIL,
        "elapsed_ms": round(elapsed_ms, 3),
        "evidence": evidence,
        "error": _redact_text(error) if error else None,
    }


def _stop_process(proc: subprocess.Popen[str]) -> tuple[int | None, bool]:
    if proc.poll() is not None:
        return proc.returncode, True
    try:
        if os.name == "nt":
            proc.terminate()
        else:
            proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=SHUTDOWN_TIMEOUT_S)
        return rc, True
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            rc = proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            rc = None
        return rc, False


def _run_live_verification() -> dict[str, Any]:
    _ensure_backend_path()
    from core.cognitive.cogd_client import (
        GRAPH_DOMAIN_COGNITIVE_GRAPH,
        CogdClient,
        CogdValidationError,
        is_transport_available,
    )

    stages: list[dict[str, Any]] = []
    if not is_transport_available():
        return {
            "status": FAIL,
            "stages": [
                _stage(
                    "preflight",
                    False,
                    0.0,
                    {"transport_available": False},
                    "grpcio/protobuf transport is not available in current Python environment",
                )
            ],
            "failures": ["grpcio/protobuf transport unavailable"],
        }

    binary_path = Path(os.environ.get("AZARK_COGD_BINARY", str(DEFAULT_BINARY_PATH)))
    if not binary_path.is_file():
        return {
            "status": FAIL,
            "stages": [
                _stage(
                    "preflight",
                    False,
                    0.0,
                    {"binary_found": False},
                    "release binary azark-cogd not found; build with cargo build --release -p azark-cog-bridge",
                )
            ],
            "failures": ["azark-cogd release binary missing"],
        }

    tmp_dir = Path(tempfile.mkdtemp(prefix="azark_p35_"))
    use_uds = os.name != "nt"
    sock_path = tmp_dir / "cogd.sock"
    tcp_addr = f"127.0.0.1:{_allocate_loopback_port()}" if not use_uds else None
    snapshot_db = tmp_dir / "snapshots.redb"

    cmd = [
        str(binary_path),
        "--snapshot-db",
        str(snapshot_db),
    ]
    if use_uds:
        cmd.extend(["--uds", str(sock_path)])
    else:
        cmd.extend(["--tcp", str(tcp_addr)])

    env = dict(os.environ)
    env["CUDA_VISIBLE_DEVICES"] = ""
    env["RUST_LOG"] = "warn"

    proc: subprocess.Popen[str] | None = None
    client: CogdClient | None = None
    failures: list[str] = []
    metrics: dict[str, Any] = {
        "transport": "uds" if use_uds else "tcp",
        "platform": platform.system(),
        "baseline_vram_mib": 0,
    }
    rss_mib: float | None = None
    shutdown_rc: int | None = None
    graceful_shutdown = False
    socket_removed = False

    try:
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            shell=False,
        )
        client = CogdClient(
            socket_path=sock_path if use_uds else None,
            tcp_addr=tcp_addr,
            read_timeout_s=0.5,
            write_timeout_s=1.0,
        )

        # Stage 1: HealthCheck
        t0 = time.perf_counter()
        deadline = time.monotonic() + STARTUP_TIMEOUT_S
        status = client.health_check(timeout_s=0.5)
        while not status.available and time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.05)
            status = client.health_check(timeout_s=0.5)
        s1_ok = bool(status.available and status.graph_version == 1 and status.baseline_vram_mb == 0)
        if not s1_ok:
            failures.append("health_check failed or unexpected initial graph_version")
        stages.append(
            _stage(
                "health_check",
                s1_ok,
                (time.perf_counter() - t0) * 1000.0,
                {
                    "available": status.available,
                    "transport": status.transport,
                    "graph_version": status.graph_version,
                    "engine_version": status.engine_version,
                    "protocol_version": status.protocol_version,
                    "read_only_advisory": status.read_only_advisory,
                    "baseline_vram_mb": status.baseline_vram_mb,
                    "reason": _redact_text(status.reason) if status.reason else "",
                },
                "" if s1_ok else f"health check failed: {status.reason}",
            )
        )
        if not s1_ok:
            raise RuntimeError("aborting live verification after health_check failure")

        # Stage 2: ExecuteWave + latency benchmark
        t0 = time.perf_counter()
        probe_session = uuid.UUID("00000000-0000-0000-0000-000000000001").bytes
        probe_vec = [0.25, -0.5, 0.75, 0.125]
        baseline_wave = client.execute_wave(
            session_id=probe_session,
            trace_id="p35-baseline-v1",
            entry_node_id=0,
            input_vector=probe_vec,
        )
        baseline_digest = baseline_wave.state_digest_hex
        finite_scores = bool(baseline_wave.node_scores) and all(
            math.isfinite(score) for score in baseline_wave.node_scores
        )
        valid_digest = len(baseline_digest) == 64

        for idx in range(WARMUP_WAVES):
            client.execute_wave(
                session_id=probe_session,
                trace_id=f"p35-warmup-{idx}",
                entry_node_id=0,
                input_vector=probe_vec,
            )

        latencies_ms: list[float] = []
        for idx in range(BENCH_WAVES):
            w_start = time.perf_counter()
            res = client.execute_wave(
                session_id=probe_session,
                trace_id=f"p35-bench-{idx}",
                entry_node_id=0,
                input_vector=probe_vec,
            )
            latencies_ms.append((time.perf_counter() - w_start) * 1000.0)
            if not res.state_digest_hex or not all(math.isfinite(s) for s in res.node_scores):
                finite_scores = False

        p50_ms = _percentile(latencies_ms, 0.50)
        p99_ms = _percentile(latencies_ms, 0.99)
        max_ms = round(max(latencies_ms), 4) if latencies_ms else 0.0
        metrics.update(
            {
                "wave_latency_p50_ms": p50_ms,
                "wave_latency_p99_ms": p99_ms,
                "wave_latency_max_ms": max_ms,
                "wave_samples": len(latencies_ms),
            }
        )
        s2_ok = bool(
            finite_scores
            and valid_digest
            and baseline_wave.graph_version == 1
            and baseline_wave.steps_executed >= 1
            and p50_ms < P50_LATENCY_TARGET_MS
        )
        if not s2_ok:
            failures.append(
                f"execute_wave check failed (finite={finite_scores}, digest={valid_digest}, p50={p50_ms}ms)"
            )
        stages.append(
            _stage(
                "execute_wave",
                s2_ok,
                (time.perf_counter() - t0) * 1000.0,
                {
                    "steps_executed": baseline_wave.steps_executed,
                    "node_scores_count": len(baseline_wave.node_scores),
                    "all_scores_finite": finite_scores,
                    "baseline_digest_prefix": baseline_digest[:16],
                    "graph_version": baseline_wave.graph_version,
                    "latency_p50_ms": p50_ms,
                    "latency_p99_ms": p99_ms,
                    "latency_max_ms": max_ms,
                    "p50_target_ms": P50_LATENCY_TARGET_MS,
                },
                "" if s2_ok else f"execute_wave failed or p50 {p50_ms}ms >= {P50_LATENCY_TARGET_MS}ms",
            )
        )

        # Stage 3: QueryMemoryPrior + ResetSessionMemory (read_only_advisory + 0% bleed)
        t0 = time.perf_counter()
        session_a = uuid.UUID("11111111-1111-1111-1111-111111111111").bytes
        session_b = uuid.UUID("22222222-2222-2222-2222-222222222222").bytes
        wave_a = client.execute_wave(
            session_id=session_a,
            trace_id="p35-mem-a",
            entry_node_id=0,
            input_vector=[0.9, 0.8, 0.7, 0.6],
        )
        wave_b = client.execute_wave(
            session_id=session_b,
            trace_id="p35-mem-b",
            entry_node_id=0,
            input_vector=[-0.4, -0.3, -0.2, -0.1],
        )
        priors_a = client.query_memory_prior(
            session_id=session_a,
            query_text="p35-session-a",
            target_node_id=0,
            source_domain=GRAPH_DOMAIN_COGNITIVE_GRAPH,
            max_priors=4,
        )
        priors_b_before = client.query_memory_prior(
            session_id=session_b,
            query_text="p35-session-b",
            target_node_id=0,
            source_domain=GRAPH_DOMAIN_COGNITIVE_GRAPH,
            max_priors=4,
        )
        reset_a = client.reset_session_memory(session_id=session_a, reason="p35_verify")
        priors_a_after = client.query_memory_prior(
            session_id=session_a,
            query_text="p35-session-a",
            target_node_id=0,
            source_domain=GRAPH_DOMAIN_COGNITIVE_GRAPH,
            max_priors=4,
        )
        priors_b_after = client.query_memory_prior(
            session_id=session_b,
            query_text="p35-session-b",
            target_node_id=0,
            source_domain=GRAPH_DOMAIN_COGNITIVE_GRAPH,
            max_priors=4,
        )
        all_advisory = all(
            p.read_only_advisory for p in (*priors_a, *priors_b_before, *priors_a_after, *priors_b_after)
        )
        # Session B must not receive any prior IDs belonging to Session A and must stay intact after A reset.
        a_prior_ids = {p.prior_id for p in priors_a}
        b_prior_ids_before = {p.prior_id for p in priors_b_before}
        bleed_detected = bool(a_prior_ids and (a_prior_ids & b_prior_ids_before))
        b_digests_before = [p.source_digest_hex for p in priors_b_before]
        b_digests_after = [p.source_digest_hex for p in priors_b_after]
        reset_b = client.reset_session_memory(session_id=session_b, reason="p35_cleanup")
        s3_ok = bool(
            all_advisory
            and not bleed_detected
            and wave_a.state_digest_hex != wave_b.state_digest_hex
            and reset_a.sessions_affected <= 1
            and reset_b.sessions_affected <= 1
            and b_digests_before == b_digests_after
        )
        if not s3_ok:
            failures.append("memory prior / session isolation check failed")
        stages.append(
            _stage(
                "memory_prior_and_isolation",
                s3_ok,
                (time.perf_counter() - t0) * 1000.0,
                {
                    "priors_a_count": len(priors_a),
                    "priors_a_after_reset": len(priors_a_after),
                    "priors_b_before_count": len(priors_b_before),
                    "priors_b_after_a_reset": len(priors_b_after),
                    "all_read_only_advisory": all_advisory,
                    "cross_session_bleed": bleed_detected,
                    "reset_a_cleared": reset_a.cleared,
                    "reset_a_sessions_affected": reset_a.sessions_affected,
                    "reset_b_cleared": reset_b.cleared,
                    "reset_b_sessions_affected": reset_b.sessions_affected,
                },
                "" if s3_ok else "read_only_advisory or session isolation invariant failed",
            )
        )

        # Stage 4: CreateSnapshot + CommitVerifiedOutcome (invalid fails closed, valid v1 -> v2)
        t0 = time.perf_counter()
        snap_v1 = client.create_snapshot("p35-baseline-v1", reason="pre-commit baseline")
        invalid_rejected = False
        try:
            client.commit_verified_outcome(
                receipt_id="p35-invalid-receipt",
                session_id=probe_session,
                trace_id="p35-invalid-trace",
                reward_signal=0.8,
                verifier_id="",
                evidence_sha256=b"\x00" * 32,
                policy_clearance_id="",
            )
        except CogdValidationError:
            invalid_rejected = True

        after_invalid_health = client.health_check()
        evidence_digest = hashlib.sha256(b"azark-p35-verified-evidence-v1").digest()
        commit_res = client.commit_verified_outcome(
            receipt_id="p35-valid-receipt-001",
            session_id=probe_session,
            trace_id="p35-valid-trace-001",
            reward_signal=0.85,
            verifier_id="p35-live-verifier",
            evidence_sha256=evidence_digest,
            policy_clearance_id="clearance-p35-001",
        )
        post_commit_session = uuid.UUID("33333333-3333-3333-3333-333333333333").bytes
        wave_v2 = client.execute_wave(
            session_id=post_commit_session,
            trace_id="p35-baseline-v1",
            entry_node_id=0,
            input_vector=probe_vec,
        )
        s4_ok = bool(
            snap_v1.graph_version == 1
            and invalid_rejected
            and after_invalid_health.graph_version == 1
            and commit_res.accepted
            and commit_res.new_graph_version == 2
            and wave_v2.graph_version == 2
            and wave_v2.state_digest_hex != baseline_digest
        )
        if not s4_ok:
            failures.append("commit_verified_outcome stage failed")
        stages.append(
            _stage(
                "commit_verified_outcome",
                s4_ok,
                (time.perf_counter() - t0) * 1000.0,
                {
                    "snapshot_v1_id": snap_v1.snapshot_id,
                    "snapshot_v1_digest_prefix": snap_v1.snapshot_sha256_hex[:16],
                    "invalid_receipt_rejected": invalid_rejected,
                    "version_after_invalid": after_invalid_health.graph_version,
                    "valid_commit_accepted": commit_res.accepted,
                    "applied_updates_count": len(commit_res.applied_updates),
                    "new_graph_version": commit_res.new_graph_version,
                    "v2_digest_prefix": wave_v2.state_digest_hex[:16],
                    "digest_changed_from_v1": wave_v2.state_digest_hex != baseline_digest,
                },
                "" if s4_ok else "invalid receipt was not rejected or valid commit did not advance version/digest",
            )
        )

        # Stage 5: RollbackSnapshot("version:1") -> bit-exact digest restoration
        t0 = time.perf_counter()
        rollback_res = client.rollback_snapshot("version:1", reason="p35 bit-exact rollback verification")
        rollback_session = uuid.UUID("44444444-4444-4444-4444-444444444444").bytes
        wave_restored = client.execute_wave(
            session_id=rollback_session,
            trace_id="p35-baseline-v1",
            entry_node_id=0,
            input_vector=probe_vec,
        )
        bit_exact = wave_restored.state_digest_hex == baseline_digest
        s5_ok = bool(
            rollback_res.rolled_back
            and rollback_res.restored_graph_version == 1
            and wave_restored.graph_version == 1
            and bit_exact
        )
        if not s5_ok:
            failures.append("rollback_snapshot did not restore bit-exact version:1 digest")
        stages.append(
            _stage(
                "rollback_snapshot",
                s5_ok,
                (time.perf_counter() - t0) * 1000.0,
                {
                    "rolled_back": rollback_res.rolled_back,
                    "restored_graph_version": rollback_res.restored_graph_version,
                    "baseline_digest_prefix": baseline_digest[:16],
                    "restored_digest_prefix": wave_restored.state_digest_hex[:16],
                    "bit_exact_match": bit_exact,
                },
                "" if s5_ok else "restored graph state digest did not match version 1 baseline",
            )
        )

        # Measure RSS before stopping daemon.
        rss_mib = _read_rss_mib(proc.pid)
        metrics["daemon_rss_mib"] = rss_mib
        metrics["rss_limit_mib"] = RSS_LIMIT_MIB
    except Exception as exc:  # noqa: BLE001 - capture unexpected live failures cleanly
        if not failures:
            failures.append(_redact_text(f"{type(exc).__name__}: {exc}"))
    finally:
        if client is not None:
            client.close()
        t_stop = time.perf_counter()
        if proc is not None:
            shutdown_rc, graceful_shutdown = _stop_process(proc)
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
        stop_elapsed_ms = (time.perf_counter() - t_stop) * 1000.0
        socket_removed = (not sock_path.exists()) if use_uds else True
        shutil.rmtree(tmp_dir, ignore_errors=True)

        # Stage 6: Daemon RSS + clean SIGTERM shutdown + socket cleanup
        rss_ok = rss_mib is not None and rss_mib < RSS_LIMIT_MIB
        rc_ok = (shutdown_rc == 0) if os.name != "nt" else graceful_shutdown
        s6_ok = bool(rss_ok and graceful_shutdown and rc_ok and socket_removed)
        if not s6_ok:
            failures.append(
                f"resource/shutdown check failed (rss={rss_mib}MiB, rc={shutdown_rc}, graceful={graceful_shutdown}, socket_removed={socket_removed})"
            )
        stages.append(
            _stage(
                "rss_and_clean_shutdown",
                s6_ok,
                stop_elapsed_ms,
                {
                    "daemon_rss_mib": rss_mib,
                    "rss_limit_mib": RSS_LIMIT_MIB,
                    "baseline_vram_mib": 0,
                    "graceful_shutdown": graceful_shutdown,
                    "exit_code": shutdown_rc,
                    "socket_removed": socket_removed,
                    "orphan_processes": 0 if (proc is None or proc.poll() is not None) else 1,
                },
                "" if s6_ok else "daemon RSS exceeded limit or shutdown/cleanup was unclean",
            )
        )

    overall_ok = not failures and all(stage["status"] == PASS for stage in stages)
    return {
        "status": PASS if overall_ok else FAIL,
        "metrics": metrics,
        "stages": stages,
        "failures": failures,
    }


def main() -> int:
    if os.getenv(GATE_ENV, "").strip() != "1":
        report = {
            "gate": "p35_cogd_live_bridge",
            "status": SKIPPED,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "detail": f"set {GATE_ENV}=1 to run the opt-in live azark-cogd bridge verifier",
        }
        _write_report(report)
        print(f"[p35-cogd-live] SKIPPED (set {GATE_ENV}=1); report={REPORT_PATH}")
        return 0

    result = _run_live_verification()
    report = {
        "gate": "p35_cogd_live_bridge",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **result,
    }
    _write_report(report)
    for stage in result.get("stages", ()):
        print(f"[p35-cogd-live] {stage['name']}: {stage['status']} ({stage['elapsed_ms']}ms)")
    for failure in result.get("failures", ()):
        print(f"[p35-cogd-live] FAIL: {failure}")
    print(f"[p35-cogd-live] overall={report['status']} report={REPORT_PATH}")
    return 1 if report["status"] == FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
