"""
AZARK OS — Unified Roadmap Overview Telemetry Router (Phase 1 Daily MVP).
Delivers truthful 10-second clarity snapshot: system health, active tasks,
pending approvals with exact arguments/expiration, recent errors, and live AirLLM queue telemetry.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Optional, Any, Dict, List

import psutil
import json
import subprocess
from pathlib import Path
import httpx
from core.llm.gpu_arbiter import check_gpu_power_health
from fastapi import APIRouter, Depends, Request

from core.communication.ws_manager import ws_manager
from core.operator.models import INFLIGHT_OPERATOR_STATES, OperatorTaskState
from core.security.api_auth import AuthPrincipal, Role, require_role
from core.security.egress.audit import NetworkAuditLedger
from core.security.egress.state import NetworkSecurityState
from api.v1.atlas_router import collect_atlas_overview_snapshot, _workspace_root
from api.v1.cognitive_router import collect_cognitive_engine_overview
from api.v1.mcp_router import collect_mcp_servers_telemetry
from api.v1.shell_router import shell_manager
from core.operator.decision_engine import collect_system_one_telemetry

logger = logging.getLogger("AZARK.API.Overview")

router = APIRouter(prefix="/api/v1/overview", tags=["Roadmap Overview Telemetry"])

_PROCESS_BOOT_TIME = time.time()



_GPU_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}
_BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _safe_float(raw: str) -> Optional[float]:
    val = raw.strip()
    if not val or "N/A" in val.upper():
        return None
    try:
        return round(float(val), 2)
    except ValueError:
        return None


def _collect_gpu_telemetry() -> Dict[str, Any]:
    """Reads live RTX 2050 metrics + SW Power Cap health with a 2s cache."""
    now = time.monotonic()
    if _GPU_CACHE["data"] is not None and (now - float(_GPU_CACHE["ts"])) < 2.0:
        return _GPU_CACHE["data"]

    gpu: Dict[str, Any] = {
        "available": False,
        "name": "Unavailable",
        "pstate": "unknown",
        "temp_c": None,
        "power_w": None,
        "power_limit_w": 50.0,
        "util_percent": None,
        "vram_used_mb": 0.0,
        "vram_total_mb": 0.0,
        "vram_percent": 0.0,
        "core_clock_mhz": None,
        "mem_clock_mhz": None,
        "power_healthy": True,
        "sw_power_cap_active": False,
        "health_reason": "ok",
    }
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,pstate,temperature.gpu,power.draw,power.limit,utilization.gpu,memory.used,memory.total,clocks.gr,clocks.mem",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=2.0,
        ).strip().splitlines()[0]
        parts = [x.strip() for x in out.split(",")]
        if len(parts) >= 10:
            v_used = _safe_float(parts[6]) or 0.0
            v_tot = _safe_float(parts[7]) or 0.0
            gpu.update({
                "available": True,
                "name": parts[0],
                "pstate": parts[1],
                "temp_c": _safe_float(parts[2]),
                "power_w": _safe_float(parts[3]),
                "power_limit_w": _safe_float(parts[4]) or 50.0,
                "util_percent": _safe_float(parts[5]),
                "vram_used_mb": v_used,
                "vram_total_mb": v_tot,
                "vram_percent": round((v_used / v_tot) * 100.0, 1) if v_tot > 0 else 0.0,
                "core_clock_mhz": _safe_float(parts[8]),
                "mem_clock_mhz": _safe_float(parts[9]),
            })
        health = check_gpu_power_health()
        gpu["power_healthy"] = bool(health.get("healthy", True))
        gpu["sw_power_cap_active"] = bool(health.get("sw_power_cap_active", False))
        gpu["health_reason"] = str(health.get("reason", "ok"))
    except Exception as exc:
        gpu["health_reason"] = f"probe_error:{exc}"

    _GPU_CACHE["ts"] = now
    _GPU_CACHE["data"] = gpu
    return gpu


def _read_gpu_arbiter_lock() -> Dict[str, Any]:
    lock_p = _BACKEND_ROOT / "azark_data" / "locks" / "gpu_compute.lock"
    if not lock_p.exists():
        return {"locked": False, "owner": None, "engine": None}
    try:
        data = json.loads(lock_p.read_text(encoding="utf-8"))
        pid = data.get("pid")
        raw_locked = bool(data.get("locked", False))
        pid_alive = isinstance(pid, int) and pid > 0 and psutil.pid_exists(pid)
        is_locked = raw_locked and (pid is None or pid_alive)
        return {
            "locked": is_locked,
            "owner": data.get("owner") or data.get("last_owner"),
            "engine": data.get("engine") or data.get("last_engine"),
            "pid": pid if is_locked else None,
            "timestamp_utc": data.get("acquired_at_utc") or data.get("released_at_utc"),
        }
    except Exception:
        return {"locked": False, "owner": None, "engine": None}


def _read_rahc_calibration() -> Optional[Dict[str, Any]]:
    cal_p = _BACKEND_ROOT / "azark_data" / "calibration" / "rahc_calibration.json"
    if not cal_p.exists():
        return None
    try:
        return json.loads(cal_p.read_text(encoding="utf-8"))
    except Exception:
        return None


async def _collect_ollama_runtime() -> Dict[str, Any]:
    base = "http://127.0.0.1:11434"
    res: Dict[str, Any] = {"online": False, "loaded": [], "installed": []}
    try:
        async with httpx.AsyncClient(timeout=1.5, trust_env=False) as cli:
            ps_r = await cli.get(f"{base}/api/ps")
            if ps_r.status_code == 200:
                res["online"] = True
                for m in ps_r.json().get("models", []):
                    res["loaded"].append({
                        "name": m.get("name", ""),
                        "size_vram_mb": round((m.get("size_vram") or 0) / (1024 * 1024), 1),
                        "size_mb": round((m.get("size") or 0) / (1024 * 1024), 1),
                        "expires_at": m.get("expires_at"),
                    })
            tags_r = await cli.get(f"{base}/api/tags")
            if tags_r.status_code == 200:
                res["online"] = True
                for m in tags_r.json().get("models", []):
                    details = m.get("details") or {}
                    res["installed"].append({
                        "name": m.get("name", ""),
                        "size_gb": round((m.get("size") or 0) / (1024 ** 3), 2),
                        "parameter_size": details.get("parameter_size", ""),
                        "quantization": details.get("quantization_level", ""),
                        "family": details.get("family", ""),
                    })
    except Exception:
        pass
    return res


def _collect_hardware_metrics() -> Dict[str, Any]:
    """Collects truthful host hardware utilization using psutil without fabricated fallbacks."""
    try:
        cpu_percent = psutil.cpu_percent(interval=None)
        cpu_count = psutil.cpu_count(logical=True) or 1
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("/")
        uptime_seconds = int(time.time() - _PROCESS_BOOT_TIME)

        return {
            "data_state": "real",
            "cpu_percent": round(cpu_percent, 1),
            "cpu_cores": cpu_count,
            "ram_used_mb": round(mem.used / (1024 * 1024), 1),
            "ram_total_mb": round(mem.total / (1024 * 1024), 1),
            "ram_percent": round(mem.percent, 1),
            "disk_used_gb": round(disk.used / (1024 ** 3), 2),
            "disk_total_gb": round(disk.total / (1024 ** 3), 2),
            "disk_percent": round(disk.percent, 1),
            "zram_used_mb": round(psutil.swap_memory().used / (1024 * 1024), 1),
            "zram_total_mb": round(psutil.swap_memory().total / (1024 * 1024), 1),
            "gpu": _collect_gpu_telemetry(),
            "uptime_seconds": uptime_seconds,
        }
    except Exception as exc:
        logger.warning("Hardware metric collection failed: %s", exc)
        return {
            "data_state": "unavailable",
            "error": str(exc),
            "uptime_seconds": int(time.time() - _PROCESS_BOOT_TIME),
        }


async def _collect_airllm_telemetry(nexus: Any) -> Dict[str, Any]:
    """Queries live readiness and bounded queue telemetry from the single serialized AirLLM worker."""
    airllm = getattr(nexus, "airllm_provider", None) if nexus else None
    if airllm is None and nexus is not None:
        deep_candidate = getattr(nexus, "deep_provider", None)
        airllm = getattr(deep_candidate, "parent", deep_candidate)

    if airllm is None or not hasattr(airllm, "health"):
        return {
            "data_state": "unavailable",
            "status": "unavailable",
            "engine": "airllm_single_serialized_worker",
            "warm_worker_active": False,
            "active_jobs": 0,
            "waiting_jobs": 0,
            "max_queue_size": 5,
        }

    try:
        health = await airllm.health()
        has_python = bool(health.get("runtime_python_exists"))
        has_fast = bool(health.get("fast_model_path_exists"))
        has_deep = bool(health.get("model_path_exists"))

        if has_python and has_fast and has_deep:
            data_state = "real"
            readiness = "healthy"
        elif has_python and (has_fast or has_deep):
            data_state = "degraded"
            readiness = "degraded"
        else:
            data_state = "unavailable"
            readiness = "unhealthy"

        return {
            "data_state": data_state,
            "status": readiness,
            "engine": "airllm_single_serialized_worker",
            "runtime_python_exists": has_python,
            "fast_model_path_exists": has_fast,
            "deep_model_path_exists": has_deep,
            "warm_worker_active": bool(health.get("warm_worker_active", False)),
            "active_jobs": int(health.get("active_jobs", 0)),
            "waiting_jobs": int(health.get("waiting_jobs", 0)),
            "max_queue_size": int(health.get("max_queue_size", 5)),
            "idle_ttl_seconds": float(health.get("idle_ttl_seconds", 300.0)),
        }
    except Exception as exc:
        logger.warning("AirLLM health probe failed: %s", exc)
        return {
            "data_state": "unavailable",
            "status": "error",
            "error": str(exc),
            "engine": "airllm_single_serialized_worker",
            "warm_worker_active": False,
            "active_jobs": 0,
            "waiting_jobs": 0,
            "max_queue_size": 5,
        }


def _collect_skills_telemetry() -> Dict[str, Any]:
    """Reads live SKILL.md catalog directly from core.skills without synthetic data."""
    try:
        from core.skills import get_default_skill_registry

        reg = get_default_skill_registry()
        skills = reg.list_skills()
        by_tier: Dict[str, int] = {"tiny": 0, "fast": 0, "deep": 0, "agent": 0}
        items: List[Dict[str, Any]] = []
        for s in skills:
            for t in s.tiers:
                if t in by_tier:
                    by_tier[t] += 1
            items.append(
                {
                    "name": s.name,
                    "description": s.description,
                    "tiers": list(s.tiers),
                    "domains": list(s.domains),
                    "priority": s.priority,
                    "estimated_tokens": s.estimated_tokens,
                    "max_tokens": s.max_tokens,
                    "source": s.source,
                    "triggers_count": len(s.triggers),
                }
            )
        return {
            "data_state": "real",
            "count": len(items),
            "by_tier": by_tier,
            "items": items,
        }
    except Exception as exc:
        logger.warning("SkillRegistry telemetry collection failed: %s", exc)
        return {
            "data_state": "unavailable",
            "count": 0,
            "by_tier": {"tiny": 0, "fast": 0, "deep": 0, "agent": 0},
            "items": [],
            "error": str(exc),
        }


@router.get("")
@router.get("/")
async def get_overview_telemetry(
    request: Request,
    _principal: AuthPrincipal = Depends(require_role(Role.READ)),
) -> Dict[str, Any]:
    """
    Returns unified truthful 10-second snapshot for the AZARK OS Daily Interactive Dashboard.
    Explicitly classifies subsystem data states as real, degraded, unavailable, or simulated.
    """
    nexus = getattr(request.app.state, "nexus", None)
    active_components = getattr(request.app.state, "active_components", [])

    # 1. Registered Agents & Tools
    agents_list: List[Dict[str, Any]] = []
    tools_list: List[str] = []

    if nexus:
        if hasattr(nexus, "agent_registry") and hasattr(nexus.agent_registry, "_agents"):
            for agent_id, agent in nexus.agent_registry._agents.items():
                cfg = getattr(agent, "config", None)
                meta = getattr(cfg, "metadata", None) or {}
                agents_list.append(
                    {
                        "agent_id": agent_id,
                        "name": getattr(cfg, "name", agent_id),
                        "role": getattr(cfg, "role", "Autonomous Agent"),
                        "domain": getattr(cfg, "domain", "general"),
                        "capabilities": list(getattr(cfg, "capabilities", [])),
                        "tools": list(getattr(cfg, "tools", [])),
                        "risk_level": getattr(cfg, "risk_level", "LOW"),
                        "health": getattr(cfg, "health", "HEALTHY"),
                        "default_tier": str(meta.get("default_tier") or "D1"),
                        "skill_tier": str(meta.get("skill_tier") or "agent"),
                        "source_pattern": str(meta.get("source_pattern") or "core-builtin"),
                    }
                )

        if hasattr(nexus, "tool_registry") and hasattr(nexus.tool_registry, "_tools"):
            tools_list = list(nexus.tool_registry._tools.keys())

    adapters_list: List[Dict[str, Any]] = []
    if nexus and hasattr(nexus, "adapter_catalog"):
        adapters_list = await nexus.adapter_catalog.get_health_matrix()

    # 2. Authoritative Pending Approvals (exact arguments + expiration timestamps)
    pending_approvals: List[Dict[str, Any]] = []
    approvals_data_state = "unavailable"
    if nexus and hasattr(nexus, "approval_store"):
        try:
            raw_pending = await nexus.approval_store.get_all_pending()
            approvals_data_state = "real"
            for req in raw_pending:
                pending_approvals.append(
                    {
                        "request_id": str(req.request_id),
                        "task_id": str(req.task_id),
                        "session_id": str(req.session_id),
                        "tool_name": req.tool_name,
                        "tool_arguments": dict(req.tool_arguments or {}),
                        "risk_level": "CRITICAL"
                        if req.tool_name in ("terminal_exec", "write_file", "bash", "opencode_engine")
                        else "HIGH",
                        "action_fingerprint": req.action_fingerprint,
                        "requested_at": req.requested_at.isoformat(),
                        "expires_at": req.expires_at.isoformat(),
                    }
                )
        except Exception as exc:
            logger.warning("Authoritative approval_store query failed: %s", exc)
            approvals_data_state = "degraded"

    # 3. Active Tasks & Recent Errors from durable Operator Journal
    active_tasks: List[Dict[str, Any]] = []
    recent_errors: List[Dict[str, Any]] = []
    tasks_data_state = "unavailable"
    recent_tasks_count = 0

    journal = getattr(nexus, "operator_journal", None) if nexus else None
    if journal is not None and hasattr(journal, "list_tasks"):
        try:
            recent_records = await journal.list_tasks(limit=25, offset=0)
            recent_tasks_count = len(recent_records)
            tasks_data_state = "real"
            for rec in recent_records:
                summary = rec.to_summary_dict()
                if rec.state in INFLIGHT_OPERATOR_STATES or rec.state == OperatorTaskState.PAUSED_FOR_APPROVAL:
                    active_tasks.append(summary)
                if rec.state in (OperatorTaskState.FAILED, OperatorTaskState.INTERRUPTED) or rec.error_message:
                    recent_errors.append(
                        {
                            "task_id": rec.task_id,
                            "state": rec.state.value,
                            "lifecycle_stage": summary.get("lifecycle_stage"),
                            "error_message": rec.error_message or "Task failed without detail",
                            "updated_at": rec.updated_at.isoformat(),
                        }
                    )
        except Exception as exc:
            logger.warning("Operator task journal query failed: %s", exc)
            tasks_data_state = "degraded"

    # 4. Live AirLLM Single-Worker Readiness & Bounded Queue Telemetry
    airllm_telemetry = await _collect_airllm_telemetry(nexus)

    # 5. Sentinel Network Security & Persistent Audit Status
    recent_audits = await NetworkAuditLedger.get_recent_events_async(limit=5)
    default_prof = NetworkSecurityState.system_default_profile.value
    override_prof = (
        NetworkSecurityState.active_owner_override.value
        if NetworkSecurityState.active_owner_override
        else None
    )
    effective_prof = override_prof or default_prof

    store_instance = getattr(NetworkAuditLedger, "_store", None)
    db_connected = bool(store_instance and getattr(store_instance, "pool", None) is not None)
    security_data_state = "real" if db_connected else "degraded"

    # 6. Truthful AI Core Operational State
    if len(pending_approvals) > 0:
        core_state = "WAITING_APPROVAL"
    elif airllm_telemetry.get("active_jobs", 0) > 0 or len(active_tasks) > 0:
        core_state = "RUNNING"
    elif len(ws_manager.active_connections) > 0:
        core_state = "ACTIVE_STREAM"
    else:
        core_state = "IDLE"

    hardware_metrics = _collect_hardware_metrics()
    subsystem_states = {
        "ai_core": airllm_telemetry.get("data_state", "unavailable"),
        "hardware": hardware_metrics.get("data_state", "unavailable"),
        "tasks": tasks_data_state,
        "approvals": approvals_data_state,
        "security": security_data_state,
    }
    if all(v == "real" for v in subsystem_states.values()):
        overall_data_state = "real"
    elif any(v == "unavailable" for v in (subsystem_states["ai_core"], subsystem_states["approvals"])):
        overall_data_state = "degraded"
    else:
        overall_data_state = "degraded"

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "status": "online" if nexus else "degraded",
        "runtime": "Nexus Canonical (AirLLM-Only Option A)",
        "data_states": {
            "overall": overall_data_state,
            **subsystem_states,
        },
        "ai_core": {
            "state": core_state,
            "inference_policy": "hybrid_gpu_arbiter_cascade",
            "fast_model": "qwen3:1.7b",
            "coder_fast_model": "qwen2.5-coder:3b",
            "coder_core_model": "hf.co/turintech/Qwen3.5-4B-Artemis-GGUF:Q4_K_M",
            "deep_model": "qwen3.8-27b (airllm_4bit_isolated)",
            "gpu_arbiter": _read_gpu_arbiter_lock(),
            "ollama_runtime": await _collect_ollama_runtime(),
            "rahc_calibration": _read_rahc_calibration(),
            "readiness": airllm_telemetry,
            "queue": {
                "active_jobs": airllm_telemetry.get("active_jobs", 0),
                "waiting_jobs": airllm_telemetry.get("waiting_jobs", 0),
                "max_queue_size": airllm_telemetry.get("max_queue_size", 5),
                "warm_worker_active": airllm_telemetry.get("warm_worker_active", False),
            },
            "active_ws_clients": len(ws_manager.active_connections),
            "active_components": active_components,
        },
        "hardware": hardware_metrics,
        "tasks": {
            "data_state": tasks_data_state,
            "active_count": len(active_tasks),
            "active": active_tasks[:10],
            "recent_errors_count": len(recent_errors),
            "recent_errors": recent_errors[:10],
            "recent_total": recent_tasks_count,
        },
        "agents": agents_list,
        "skills": _collect_skills_telemetry(),
        "tools": tools_list,
        "adapters": adapters_list,
        "approvals": {
            "data_state": approvals_data_state,
            "pending_count": len(pending_approvals),
            "requests": pending_approvals,
        },
        "atlas": collect_atlas_overview_snapshot(_workspace_root(request)),
        "shell": shell_manager.overview_snapshot(),
        "mcp": collect_mcp_servers_telemetry(nexus),
        "system_one": await collect_system_one_telemetry(),
        "cognitive_engine": await asyncio.to_thread(collect_cognitive_engine_overview),
        "security": {
            "data_state": security_data_state,
            "effective_profile": effective_prof,
            "default_profile": default_prof,
            "owner_override": override_prof,
            "archive_db_connected": db_connected,
            "recent_events_count": len(recent_audits),
            "recent_events": recent_audits,
        },
    }
