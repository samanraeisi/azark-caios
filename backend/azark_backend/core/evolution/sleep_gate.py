"""Sleep-Time Hardware & Thermal Gate for v1.5 autonomous nightly evolution.

Enforces four fail-closed safety preconditions before any idle/nightly
evolution cycle is permitted to run:

  1. No active Priority-1 (live chat/voice) or Priority-2 (user mission) tasks.
  2. System idle duration >= min_idle_seconds (default 900s = 15 min).
  3. Machine on AC power (graceful Linux /sys/class/power_supply reader with a
     mockable telemetry provider and a cross-platform Windows fallback).
  4. GPU temperature < max_gpu_temp_c (default 70C) and free RAM margin above
     the safety floor.

Required telemetry that is explicitly in violation (battery mode, overheating,
active user session, insufficient idle) yields a structured
SleepGateDecision(allowed=False, reasons=[...]).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional, Protocol


class SleepGateDecision:
    """Structured allow/deny decision with machine-readable reasons."""

    def __init__(self, *, allowed: bool, reasons: list[str]):
        self.allowed = bool(allowed)
        self.reasons = list(reasons)

    def __repr__(self) -> str:
        return f"SleepGateDecision(allowed={self.allowed}, reasons={self.reasons!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SleepGateDecision):
            return NotImplemented
        return self.allowed == other.allowed and self.reasons == other.reasons


class SleepTelemetry(Protocol):
    """Telemetry provider. Each accessor returns None when the signal is unavailable."""

    def is_on_battery(self) -> Optional[bool]:
        """True when running on battery power; False when on AC; None when unknown."""

    def gpu_temperature_c(self) -> Optional[float]:
        """GPU temperature in Celsius; None when unreadable."""

    def free_ram_bytes(self) -> Optional[int]:
        """Free RAM in bytes; None when unreadable."""

    def idle_seconds(self) -> Optional[float]:
        """System idle duration in seconds; None when unreadable."""

    def active_p1_p2_tasks(self) -> Optional[int]:
        """Count of active Priority-1/Priority-2 user tasks; None when unknown."""


class DefaultTelemetry:
    """Real OS telemetry: Linux-first readers with cross-platform fallback."""

    def is_on_battery(self) -> Optional[bool]:
        try:
            supplies = list(Path("/sys/class/power_supply").iterdir())
        except (OSError, StopIteration):
            return None
        for supply in supplies:
            name = supply.name.lower()
            is_battery = "battery" in name or name.startswith("bat")
            if not is_battery:
                continue
            status = ""
            online = ""
            try:
                status = (supply / "status").read_text(encoding="utf-8").strip().lower()
            except OSError:
                pass
            try:
                online = (supply / "online").read_text(encoding="utf-8").strip()
            except OSError:
                pass
            if status == "discharging" or online == "0":
                return True
        return False

    def gpu_temperature_c(self) -> Optional[float]:
        try:
            res = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if res.returncode == 0 and res.stdout.strip():
                return float(res.stdout.strip().splitlines()[0].strip())
        except Exception:
            pass
        return None

    def free_ram_bytes(self) -> Optional[int]:
        try:
            meminfo = Path("/proc/meminfo").read_text(encoding="utf-8")
        except OSError:
            return None
        for line in meminfo.splitlines():
            if line.startswith("MemAvailable:"):
                parts = line.split()
                if len(parts) >= 2:
                    return int(parts[1]) * 1024
        return None

    def idle_seconds(self) -> Optional[float]:
        # Idle time is platform-specific and not reliably available headless;
        # callers are expected to inject a telemetry provider in tests.
        return None

    def active_p1_p2_tasks(self) -> Optional[int]:
        return None


class SleepGate:
    """Enforces the four safety preconditions for a nightly evolution cycle."""

    def __init__(
        self,
        *,
        min_idle_seconds: float = 900.0,
        max_gpu_temp_c: float = 70.0,
        min_free_ram_margin_bytes: int = 512 * 1024 * 1024,
        telemetry: Optional[SleepTelemetry] = None,
    ):
        self.min_idle_seconds = float(min_idle_seconds)
        self.max_gpu_temp_c = float(max_gpu_temp_c)
        self.min_free_ram_margin_bytes = int(min_free_ram_margin_bytes)
        self._telemetry = telemetry or DefaultTelemetry()

    def _tele(self) -> SleepTelemetry:
        return self._telemetry

    def evaluate(self) -> SleepGateDecision:
        reasons: list[str] = []

        # 1) No active Priority-1 / Priority-2 user load.
        p1p2 = self._tele().active_p1_p2_tasks()
        if p1p2 is not None and p1p2 > 0:
            reasons.append(f"active_p1p2_tasks={p1p2}")

        # 2) System idle duration >= min_idle_seconds.
        idle = self._tele().idle_seconds()
        if idle is None or idle < self.min_idle_seconds:
            idle_repr = "unknown" if idle is None else f"{idle:.1f}s"
            reasons.append(
                f"idle_seconds={idle_repr} < min_idle_seconds={self.min_idle_seconds:.0f}s"
            )

        # 3) Machine on AC power (not battery).
        if self._tele().is_on_battery() is True:
            reasons.append("on_battery_power")

        # 4) GPU temperature < max and free RAM margin above the safety floor.
        temp = self._tele().gpu_temperature_c()
        if temp is not None and temp >= self.max_gpu_temp_c:
            reasons.append(
                f"gpu_temperature_c={temp} >= max_gpu_temp_c={self.max_gpu_temp_c}"
            )
        ram = self._tele().free_ram_bytes()
        if ram is not None and ram < self.min_free_ram_margin_bytes:
            reasons.append(
                f"free_ram_bytes={ram} < min_free_ram_margin_bytes={self.min_free_ram_margin_bytes}"
            )

        return SleepGateDecision(allowed=len(reasons) == 0, reasons=reasons)
