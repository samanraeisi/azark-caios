"""
AZARK OS — Native Hardware Telemetry & Bounded Control Tools.
Bridges the ToolRegistry and PolicyGate 3-profile capability matrix to the
zero-dependency Rust `azark-hwctl` engine (NVIDIA NVML, AMD iGPU, CPU, RAM, ZRAM).
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from core.hardware.hwctl_bridge import get_hwctl_client
from core.llm.gpu_arbiter import evict_ollama_models_sync
from core.security.policy_gate import ExecutionProfile, PolicyGate
from core.tools.base import BaseTool
from core.tools.schemas import RiskLevel, ToolContract, ToolResult

_ACTION_TO_HWCTL_TARGET: Dict[str, str] = {
    "cpu_governor": "cpu-governor",
    "cpu_epp": "cpu-epp",
    "amd_dpm": "amd-dpm",
    "nvidia_power_limit": "nvidia-power-limit",
    "zram_compact": "zram-compact",
    "drop_caches": "drop-caches",
}


def normalize_hardware_action(raw: str) -> str:
    """Normalizes action identifiers (hyphens or underscores) to canonical snake_case."""
    return (raw or "").strip().lower().replace("-", "_")


class HardwareTelemetryTool(BaseTool):
    """Low-risk native 5-subsystem telemetry sensor backed by Rust `azark-hwctl`."""

    @property
    def name(self) -> str:
        return "hardware_telemetry"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Reads live multi-subsystem hardware telemetry (NVIDIA RTX GPU via NVML, "
                "AMD Radeon iGPU via sysfs, CPU governor/EPP/frequency, RAM, and ZRAM) "
                "using the native Rust azark-hwctl engine."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "include_capabilities": {
                        "type": "boolean",
                        "description": "Include the 3-profile PolicyGate hardware capability matrix.",
                    }
                },
                "required": [],
            },
            output_schema={
                "type": "object",
                "properties": {
                    "engine": {"type": "string"},
                    "nvidia": {"type": "object"},
                    "amd_igpu": {"type": "object"},
                    "cpu": {"type": "object"},
                    "ram": {"type": "object"},
                    "zram": {"type": "object"},
                },
            },
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
            permissions=["hardware:read"],
            timeout_seconds=5.0,
            locality="local_offline",
            offline_capable=True,
            audit_behavior="ledger_mutations",
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        include_caps = bool(kwargs.get("include_capabilities", False))
        client = get_hwctl_client()
        snap = client.snapshot()
        if not snap:
            return ToolResult(
                success=False,
                data={},
                evidence="azark-hwctl binary unavailable or IPC failed",
                error_message="Native Rust hardware telemetry engine is unavailable.",
            )

        data: Dict[str, Any] = dict(snap)
        if include_caps:
            data["capability_profiles"] = {
                profile.value: sorted(actions)
                for profile, actions in PolicyGate._HARDWARE_ACTIONS_BY_PROFILE.items()
            }

        nv = snap.get("nvidia") or {}
        amd = snap.get("amd_igpu") or {}
        cpu = snap.get("cpu") or {}
        zram = snap.get("zram") or {}
        evidence = (
            f"engine={snap.get('engine')} collect_us={snap.get('collect_us')} "
            f"nv={nv.get('pstate')}/{nv.get('temp_c')}C/{nv.get('vram_used_mib')}MiB "
            f"amd={amd.get('dpm_level')}/{amd.get('temp_c')}C "
            f"cpu={cpu.get('governor')}/{cpu.get('avg_freq_mhz')}MHz "
            f"zram={zram.get('mem_used_mib')}MiB"
        )
        return ToolResult(success=True, data=data, evidence=evidence)


class HardwareControlTool(BaseTool):
    """
    Role-bounded hardware actuator for NVIDIA GPU, AMD iGPU, CPU, RAM, and ZRAM.
    Strictly enforces PolicyGate._HARDWARE_ACTIONS_BY_PROFILE per ExecutionProfile.
    """

    @property
    def name(self) -> str:
        return "hardware_control"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Executes bounded hardware control actions up to the caller's ExecutionProfile ceiling: "
                "snapshot, evict_vram, set_process_nice (Autonomous+); cpu_epp, amd_dpm, zram_compact "
                "(Operator+); cpu_governor, nvidia_power_limit, drop_caches (Interactive Admin)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "description": (
                            "Target action: snapshot | evict_vram | set_process_nice | cpu_epp | "
                            "amd_dpm | zram_compact | cpu_governor | nvidia_power_limit | drop_caches"
                        ),
                    },
                    "value": {
                        "type": "string",
                        "description": "Bounded value for the action (e.g., 'performance', 'high', '45', '10', '3').",
                    },
                    "profile": {
                        "type": "string",
                        "description": "Execution profile ceiling: AUTONOMOUS_SANDBOX | OPERATOR_REALTIME | INTERACTIVE_ADMIN",
                    },
                    "pid": {
                        "type": "integer",
                        "description": "Optional process ID for set_process_nice (defaults to current process).",
                    },
                    "allow_sudo": {
                        "type": "boolean",
                        "description": "Attempt scoped non-interactive sudo elevation on sysfs/NVML permission denial.",
                    },
                },
                "required": ["action"],
            },
            output_schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string"},
                    "profile": {"type": "string"},
                    "result": {"type": "object"},
                },
            },
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True,
            permissions=["hardware:control"],
            timeout_seconds=30.0,
            locality="local_offline",
            offline_capable=True,
            audit_behavior="ledger_all",
        )

    @staticmethod
    def _resolve_profile(raw_profile: Optional[str]) -> ExecutionProfile:
        if not raw_profile:
            return ExecutionProfile.AUTONOMOUS_SANDBOX
        norm = raw_profile.strip().upper()
        for prof in ExecutionProfile:
            if prof.value == norm:
                return prof
        raise ValueError(
            f"Unknown execution profile '{raw_profile}'. "
            f"Expected one of {[p.value for p in ExecutionProfile]}."
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        action = normalize_hardware_action(str(kwargs.get("action", "")))
        value = str(kwargs.get("value", "") or "").strip()
        allow_sudo = bool(kwargs.get("allow_sudo", False))

        try:
            profile = self._resolve_profile(kwargs.get("profile"))
        except ValueError as exc:
            return ToolResult(success=False, data={}, evidence="profile_error", error_message=str(exc))

        allowed = PolicyGate._HARDWARE_ACTIONS_BY_PROFILE.get(profile, frozenset())
        if action not in allowed:
            return ToolResult(
                success=False,
                data={"action": action, "profile": profile.value, "allowed_actions": sorted(allowed)},
                evidence=f"policy_denied:{profile.value}:{action}",
                error_message=(
                    f"Action '{action}' exceeds capability ceiling of profile '{profile.value}'. "
                    f"Allowed actions: {sorted(allowed)}"
                ),
            )

        client = get_hwctl_client()

        if action == "snapshot":
            snap = client.snapshot()
            if not snap:
                return ToolResult(
                    success=False,
                    data={},
                    evidence="hwctl_unavailable",
                    error_message="Native azark-hwctl snapshot failed.",
                )
            return ToolResult(
                success=True,
                data={"action": action, "profile": profile.value, "result": snap},
                evidence=f"snapshot ok ({snap.get('collect_us')}us)",
            )

        if action == "evict_vram":
            before = client.snapshot() or {}
            evict_ollama_models_sync()
            after = client.snapshot() or {}
            before_vram = (before.get("nvidia") or {}).get("vram_used_mib")
            after_vram = (after.get("nvidia") or {}).get("vram_used_mib")
            res = {"ok": True, "vram_before_mib": before_vram, "vram_after_mib": after_vram}
            return ToolResult(
                success=True,
                data={"action": action, "profile": profile.value, "result": res},
                evidence=f"evict_vram {before_vram}MiB -> {after_vram}MiB",
            )

        if action == "set_process_nice":
            try:
                nice_val = int(value) if value else 5
            except ValueError:
                return ToolResult(
                    success=False,
                    data={},
                    evidence="invalid_nice_value",
                    error_message=f"Invalid nice priority value: '{value}'",
                )
            min_nice = -5 if profile == ExecutionProfile.INTERACTIVE_ADMIN else 0
            if nice_val < min_nice or nice_val > 19:
                return ToolResult(
                    success=False,
                    data={},
                    evidence="nice_out_of_bounds",
                    error_message=f"Nice value {nice_val} outside safe bounds [{min_nice}, 19] for {profile.value}.",
                )
            target_pid = int(kwargs.get("pid") or os.getpid())
            try:
                os.setpriority(os.PRIO_PROCESS, target_pid, nice_val)
                res = {"ok": True, "pid": target_pid, "nice": nice_val}
                return ToolResult(
                    success=True,
                    data={"action": action, "profile": profile.value, "result": res},
                    evidence=f"setpriority pid={target_pid} nice={nice_val}",
                )
            except OSError as exc:
                return ToolResult(
                    success=False,
                    data={"pid": target_pid, "nice": nice_val},
                    evidence="setpriority_failed",
                    error_message=str(exc),
                )

        hwctl_target = _ACTION_TO_HWCTL_TARGET.get(action)
        if not hwctl_target:
            return ToolResult(
                success=False,
                data={},
                evidence="unsupported_action",
                error_message=f"Unsupported hardware action '{action}'.",
            )

        # Permit scoped non-interactive sudo fallback for Operator/Admin profiles when requested
        effective_sudo = allow_sudo and profile in (
            ExecutionProfile.OPERATOR_REALTIME,
            ExecutionProfile.INTERACTIVE_ADMIN,
        )
        res = client.apply(hwctl_target, value, allow_sudo=effective_sudo)
        ok = bool(res.get("ok"))
        return ToolResult(
            success=ok,
            data={"action": action, "profile": profile.value, "result": res},
            evidence=f"hwctl apply {hwctl_target} {value} -> ok={ok}",
            error_message=None if ok else str(res.get("error") or "Hardware apply failed"),
        )
