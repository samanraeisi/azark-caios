#!/usr/bin/env python3
"""Opt-in live Phase P3.6 gateway advisory verifier (`azark-cogd` `routing_plastic` profile).

Gate:
  AZARK_RUN_P36_ADVISORY_LIVE=1

When the gate env var is unset (or not "1"), exits 0 immediately and writes a
SKIPPED JSON report to ``data/verification/p36_gateway_advisory_report.json``.

When enabled, boots the real ``--release`` ``azark-cogd`` binary with
``AZARK_COGD_GRAPH_PROFILE=routing_plastic`` and ``CUDA_VISIBLE_DEVICES=""`` on
an isolated temp Unix Domain Socket (Unix) or loopback TCP port (Windows) with a
temp ``redb`` snapshot DB and verifies:

  1. HealthCheck -> available=True, graph_version=1, baseline_vram_mb=0
  2. Shadow SkillRouter consultation -> ExecuteWave + QueryMemoryPrior
     (priors_count > 0, read_only_advisory=True) with exact baseline order
  3. Cross-session isolation (Session A vs Session B) + reset_session (0% bleed)
  4. PolicyGate-denied outcome rejected fail-closed; valid verified outcome
     advances graph_version v1 -> v2 with applied_updates_count > 0
  5. RollbackSnapshot("version:1") -> bit-exact restoration of v1 digest
  6. Daemon RSS < 30 MiB RAM, 0 MiB VRAM, clean SIGTERM shutdown, 0 orphans,
     UDS socket removed

Zero mocks, zero fabricated scores, zero hardcoded personal home paths.
"""

from __future__ import annotations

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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend" / "azark_backend"
REPORT_PATH = REPO_ROOT / "data" / "verification" / "p36_gateway_advisory_report.json"
GATE_ENV = "AZARK_RUN_P36_ADVISORY_LIVE"
BINARY_NAME = "azark-cogd.exe" if os.name == "nt" else "azark-cogd"
DEFAULT_BINARY_PATH = REPO_ROOT / "azark-cognitive" / "target" / "release" / BINARY_NAME

PASS = "PASS"
FAIL = "FAIL"
SKIPPED = "SKIPPED"

RSS_LIMIT_MIB = 30.0
STARTUP_TIMEOUT_S = 10.0
SHUTDOWN_TIMEOUT_S = 10.0
ROUTER_QUERY = "security audit code review"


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
                        return round(float(parts[1]) / 1024.0, 3)
        except OSError:
            return None
    return None


def _write_report(report: dict[str, Any]) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def _stage(
    name: str,
    ok: bool,
    elapsed_ms: float,
    evidence: dict[str, Any],
    error: str = "",
) -> dict[str, Any]:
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
    from core.cognitive import (
        GRAPH_DOMAIN_COGNITIVE_GRAPH,
        CogdClient,
        CognitiveAdvisoryBridge,
        derive_session_id,
        is_transport_available,
    )
    from core.skills.skill_compiler import SkillRouter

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

    tmp_dir = Path(tempfile.mkdtemp(prefix="azark_p36_"))
    use_uds = os.name != "nt"
    sock_path = tmp_dir / "cogd.sock"
    tcp_addr = f"127.0.0.1:{_allocate_loopback_port()}" if not use_uds else None
    snapshot_db = tmp_dir / "snapshots.redb"

    cmd = [
        str(binary_path),
        "--graph-profile",
        "routing_plastic",
        "--snapshot-db",
        str(snapshot_db),
    ]
    if use_uds:
        cmd.extend(["--uds", str(sock_path)])
    else:
        cmd.extend(["--tcp", str(tcp_addr)])

    env = dict(os.environ)
    env["AZARK_COGD_GRAPH_PROFILE"] = "routing_plastic"
    env["CUDA_VISIBLE_DEVICES"] = ""
    env["RUST_LOG"] = "warn"

    proc: subprocess.Popen[str] | None = None
    client: CogdClient | None = None
    failures: list[str] = []
    metrics: dict[str, Any] = {
        "transport": "uds" if use_uds else "tcp",
        "graph_profile": "routing_plastic",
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
            raise RuntimeError("aborting P3.6 verification after health_check failure")

        # Capture clean initial v1 snapshot & probe wave digest before Stages 2/3 dirty trace_buffer.
        snap_v1 = client.create_snapshot("p36-baseline-v1", reason="clean initial v1 baseline")
        probe_sid = derive_session_id("p36-rollback-probe")
        probe_vec = [0.3, -0.2, 0.7, 0.1, 0.5, -0.4]
        probe_v1 = client.execute_wave(
            session_id=probe_sid,
            trace_id="p36-rollback-probe",
            entry_node_id=0,
            input_vector=probe_vec,
        )
        baseline_digest = probe_v1.state_digest_hex

        # Stage 2: Shadow consultation via SkillRouter + CognitiveAdvisoryBridge
        t0 = time.perf_counter()
        off_bridge = CognitiveAdvisoryBridge(client=client, mode="off", consult_timeout_s=0.25)
        shadow_bridge = CognitiveAdvisoryBridge(
            client=client, mode="shadow", consult_timeout_s=0.25
        )
        baseline_router = SkillRouter(advisory_bridge=off_bridge)
        shadow_router = SkillRouter(advisory_bridge=shadow_bridge)

        baseline_skills = baseline_router.select(
            ROUTER_QUERY, session_key="p36-session-baseline"
        )
        shadow_skills = shadow_router.select(ROUTER_QUERY, session_key="p36-session-a")
        baseline_names = [str(s.name) for s in baseline_skills]
        shadow_names = [str(s.name) for s in shadow_skills]
        adv_res = shadow_router.last_advisory_result

        s2_ok = bool(
            baseline_names
            and shadow_names == baseline_names
            and adv_res is not None
            and adv_res.available
            and adv_res.mode == "shadow"
            and adv_res.reranked is False
            and adv_res.read_only_advisory is True
            and adv_res.priors_count > 0
            and len(adv_res.state_digest_hex) == 64
        )
        metrics["shadow_consult_ms"] = round(adv_res.latency_ms, 4) if adv_res else None
        metrics["priors_count"] = adv_res.priors_count if adv_res else 0
        if not s2_ok:
            failures.append("shadow SkillRouter advisory check failed")
        stages.append(
            _stage(
                "shadow_skill_router",
                s2_ok,
                (time.perf_counter() - t0) * 1000.0,
                {
                    "baseline_skills": baseline_names,
                    "shadow_skills": shadow_names,
                    "order_preserved": shadow_names == baseline_names,
                    "available": adv_res.available if adv_res else False,
                    "mode": adv_res.mode if adv_res else "",
                    "priors_count": adv_res.priors_count if adv_res else 0,
                    "read_only_advisory": adv_res.read_only_advisory if adv_res else False,
                    "reranked": adv_res.reranked if adv_res else None,
                    "agreement": adv_res.agreement if adv_res else None,
                    "latency_ms": round(adv_res.latency_ms, 4) if adv_res else None,
                },
                "" if s2_ok else "shadow mode altered order or priors_count was 0",
            )
        )

        # Stage 3: Cross-session isolation (Session A vs Session B) + reset_session
        t0 = time.perf_counter()
        sid_a = derive_session_id("p36-session-a")
        sid_b = derive_session_id("p36-session-b")
        priors_a_before = client.query_memory_prior(
            sid_a,
            query_text=ROUTER_QUERY,
            target_node_id=0,
            source_domain=GRAPH_DOMAIN_COGNITIVE_GRAPH,
            max_priors=4,
        )
        # Session B has not run a wave yet: must see zero priors from Session A.
        priors_b_clean = client.query_memory_prior(
            sid_b,
            query_text=ROUTER_QUERY,
            target_node_id=0,
            source_domain=GRAPH_DOMAIN_COGNITIVE_GRAPH,
            max_priors=4,
        )
        # Now run a wave for Session B, then capture its priors before resetting A.
        shadow_bridge.consult_skills(
            "database backup migration workflow",
            baseline_skills,
            session_key="p36-session-b",
            key_fn=lambda s: str(s.name),
        )
        priors_b_before = client.query_memory_prior(
            sid_b,
            query_text="database backup migration workflow",
            target_node_id=0,
            source_domain=GRAPH_DOMAIN_COGNITIVE_GRAPH,
            max_priors=4,
        )
        reset_a_ok = shadow_bridge.reset_session("p36-session-a", reason="p36_isolation_check")
        priors_a_after = client.query_memory_prior(
            sid_a,
            query_text=ROUTER_QUERY,
            target_node_id=0,
            source_domain=GRAPH_DOMAIN_COGNITIVE_GRAPH,
            max_priors=4,
        )
        priors_b_after = client.query_memory_prior(
            sid_b,
            query_text="database backup migration workflow",
            target_node_id=0,
            source_domain=GRAPH_DOMAIN_COGNITIVE_GRAPH,
            max_priors=4,
        )
        a_digests = [p.source_digest_hex for p in priors_a_before]
        b_digests_before = [p.source_digest_hex for p in priors_b_before]
        b_digests_after = [p.source_digest_hex for p in priors_b_after]
        all_advisory = all(
            p.read_only_advisory
            for p in (*priors_a_before, *priors_b_clean, *priors_b_before, *priors_a_after, *priors_b_after)
        )
        bleed_detected = bool(priors_b_clean) or bool(set(a_digests) & set(b_digests_before))
        reset_b_ok = shadow_bridge.reset_session("p36-session-b", reason="p36_cleanup")
        s3_ok = bool(
            sid_a != sid_b
            and len(priors_a_before) > 0
            and len(priors_b_clean) == 0
            and len(priors_b_before) > 0
            and not bleed_detected
            and all_advisory
            and reset_a_ok
            and len(priors_a_after) == 0
            and b_digests_before == b_digests_after
            and reset_b_ok
        )
        if not s3_ok:
            failures.append("session isolation or reset_session failed")
        stages.append(
            _stage(
                "session_isolation_and_reset",
                s3_ok,
                (time.perf_counter() - t0) * 1000.0,
                {
                    "priors_a_before": len(priors_a_before),
                    "priors_b_before_wave": len(priors_b_clean),
                    "priors_b_after_wave": len(priors_b_before),
                    "priors_a_after_reset": len(priors_a_after),
                    "priors_b_after_a_reset": len(priors_b_after),
                    "cross_session_bleed": bleed_detected,
                    "all_read_only_advisory": all_advisory,
                    "reset_a_cleared": reset_a_ok,
                    "reset_b_cleared": reset_b_ok,
                },
                "" if s3_ok else "cross-session bleed detected or reset did not isolate Session A",
            )
        )

        # Stage 4: Policy-denied rejected fail-closed; valid outcome commits applied_updates > 0
        t0 = time.perf_counter()
        denied_res = shadow_bridge.record_verified_outcome(
            workflow_id="p36-denied-wf",
            session_key="p36-rollback-probe",
            verifier_id="p36-verifier",
            policy_clearance_id="",
            reward_signal=0.9,
            evidence_payload={"gate": "policy_denied"},
            blocked_by_policy=True,
        )
        health_after_denied = client.health_check()
        valid_res = shadow_bridge.record_verified_outcome(
            workflow_id="p36-valid-wf-001",
            session_key="p36-rollback-probe",
            verifier_id="p36-live-verifier",
            policy_clearance_id="clearance-p36-001",
            reward_signal=0.85,
            evidence_payload={"gate": "p36", "verified": True},
            blocked_by_policy=False,
        )
        bridge_metrics = shadow_bridge.get_metrics()
        applied_count = len(valid_res.applied_updates) if valid_res else 0
        probe_v2 = client.execute_wave(
            session_id=probe_sid,
            trace_id="p36-rollback-probe",
            entry_node_id=0,
            input_vector=probe_vec,
        )
        s4_ok = bool(
            snap_v1.graph_version == 1
            and denied_res is None
            and bridge_metrics["outcomes_rejected_fail_closed"] >= 1
            and health_after_denied.graph_version == 1
            and valid_res is not None
            and valid_res.accepted
            and valid_res.new_graph_version == 2
            and applied_count > 0
            and probe_v2.graph_version == 2
            and probe_v2.state_digest_hex != baseline_digest
            and all(math.isfinite(s) for s in probe_v2.node_scores)
        )
        metrics["applied_updates_count"] = applied_count
        metrics["outcomes_rejected_fail_closed"] = bridge_metrics["outcomes_rejected_fail_closed"]
        metrics["outcomes_committed"] = bridge_metrics["outcomes_committed"]
        if not s4_ok:
            failures.append("verified outcome commit or fail-closed policy rejection failed")
        stages.append(
            _stage(
                "commit_outcome_and_policy_block",
                s4_ok,
                (time.perf_counter() - t0) * 1000.0,
                {
                    "snapshot_v1_id": snap_v1.snapshot_id,
                    "policy_denied_returned_none": denied_res is None,
                    "outcomes_rejected_fail_closed": bridge_metrics["outcomes_rejected_fail_closed"],
                    "version_after_denied": health_after_denied.graph_version,
                    "valid_commit_accepted": bool(valid_res and valid_res.accepted),
                    "new_graph_version": valid_res.new_graph_version if valid_res else None,
                    "applied_updates_count": applied_count,
                    "v2_digest_prefix": probe_v2.state_digest_hex[:16],
                    "digest_changed_from_v1": probe_v2.state_digest_hex != baseline_digest,
                },
                ""
                if s4_ok
                else "policy-denied outcome was not rejected or valid commit had 0 applied updates",
            )
        )

        # Stage 5: Bit-exact RollbackSnapshot("version:1")
        t0 = time.perf_counter()
        rollback_res = client.rollback_snapshot("version:1", reason="p36 bit-exact rollback")
        snap_restored = client.create_snapshot("p36-post-rollback", reason="verify restored v1")
        client.reset_session_memory(probe_sid, reason="p36_rollback_clean")
        probe_restored = client.execute_wave(
            session_id=probe_sid,
            trace_id="p36-rollback-probe",
            entry_node_id=0,
            input_vector=probe_vec,
        )
        bit_exact = probe_restored.state_digest_hex == baseline_digest
        snapshot_bit_exact = snap_restored.snapshot_sha256_hex == snap_v1.snapshot_sha256_hex
        s5_ok = bool(
            rollback_res.rolled_back
            and rollback_res.restored_graph_version == 1
            and probe_restored.graph_version == 1
            and bit_exact
            and snapshot_bit_exact
        )
        metrics["rollback_bit_exact"] = bit_exact
        metrics["rollback_snapshot_bit_exact"] = snapshot_bit_exact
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
                    "restored_digest_prefix": probe_restored.state_digest_hex[:16],
                    "bit_exact_match": bit_exact,
                    "snapshot_v1_sha_prefix": snap_v1.snapshot_sha256_hex[:16],
                    "snapshot_restored_sha_prefix": snap_restored.snapshot_sha256_hex[:16],
                    "snapshot_bit_exact_match": snapshot_bit_exact,
                },
                "" if s5_ok else "restored graph state digest did not match v1 baseline",
            )
        )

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

        # Stage 6: RSS + clean SIGTERM shutdown + socket cleanup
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
            "gate": "p36_gateway_advisory",
            "status": SKIPPED,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "detail": f"set {GATE_ENV}=1 to run the opt-in live P3.6 gateway advisory verifier",
        }
        _write_report(report)
        print(f"[p36-advisory-live] SKIPPED (set {GATE_ENV}=1); report={REPORT_PATH}")
        return 0

    result = _run_live_verification()
    report = {
        "gate": "p36_gateway_advisory",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **result,
    }
    _write_report(report)
    for stage in result.get("stages", ()):
        print(f"[p36-advisory-live] {stage['name']}: {stage['status']} ({stage['elapsed_ms']}ms)")
    for failure in result.get("failures", ()):
        print(f"[p36-advisory-live] FAIL: {failure}")
    print(f"[p36-advisory-live] overall={report['status']} report={REPORT_PATH}")
    return 1 if report["status"] == FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
