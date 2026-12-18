"""
AZARK OS — Zero-LLM OS event sensors (read-only, bounded, cross-platform).

Sensors only *observe*: they never execute, approve, or call any LLM.
``SensorHub`` aggregates their events with cooldown deduplication and, only
when a severity threshold is crossed, nudges the existing zero-LLM
``ProactiveObserver`` tick. Idle ticks therefore cost zero LLM calls.

* ``JournaldServiceSensor`` — Linux ``journalctl -o json`` reader for
  ``OOMKilled`` and failed ``azark-*`` units, with a bounded cursor.
  On Windows (``os.name == "nt"``) or without ``journalctl`` it is a no-op.
* ``WorkspaceWatchSensor`` — bounded mtime change detector (cross-platform
  fallback; no heavy tree walks, debounced/coalesced emission).
* ``SensorHub`` — fan-in + rate limiting/cooldowns + observer tick feeding.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import time
from abc import ABC
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from pydantic import BaseModel, Field

logger = logging.getLogger("AZARK.Operator.OS Sensors")

SEVERITY_RANK: Dict[str, int] = {"info": 0, "warning": 1, "critical": 2}

DEFAULT_EXCLUDE_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "node_modules",
        ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def severity_rank(severity: str) -> int:
    return SEVERITY_RANK.get(str(severity).lower(), 0)


class SensorEvent(BaseModel):
    """One bounded, read-only sensor observation."""

    source: str
    kind: str
    severity: str = "info"
    message: str = ""
    occurred_at: str = Field(default_factory=_utc_now_iso)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @property
    def dedup_key(self) -> str:
        stable = str(
            self.metadata.get("dedup")
            or self.metadata.get("unit")
            or self.metadata.get("path")
            or re.sub(r"\s+", " ", self.message).strip()[:80]
        )
        return f"{self.source}:{self.kind}:{stable}"

    @property
    def is_alert(self) -> bool:
        return severity_rank(self.severity) >= SEVERITY_RANK["critical"]


class EventSensor(ABC):
    """Unified read-only sensor interface. ``collect`` must never raise."""

    name: str = "sensor"

    @property
    def available(self) -> bool:
        return True

    def collect(self) -> List[SensorEvent]:
        return []

    async def poll(self) -> List[SensorEvent]:
        result = self.collect()
        if inspect.isawaitable(result):
            result = await result
        return list(result or [])


# -- journald -------------------------------------------------------------------

_OOM_RE = re.compile(r"OOMKilled|oom-killer|Out of memory", re.IGNORECASE)
_UNIT_FAIL_RE = re.compile(
    r"Failed to (?:start|restart)|unit .* failed|Main process exited|service .* failed",
    re.IGNORECASE,
)


def _is_azark_unit(unit: str) -> bool:
    lowered = unit.lower()
    return "azark" in lowered


def parse_journal_text(text: str, *, source: str = "journald", max_events: int = 20,
                       unit_prefix: str = "azark-") -> List[SensorEvent]:
    """Parse ``journalctl -o json`` output (tolerates plain lines) — pure fn."""
    events: List[SensorEvent] = []
    for line in (text or "").splitlines():
        if len(events) >= max_events:
            break
        raw = line.strip()
        if not raw:
            continue
        unit = ""
        message = raw
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                message = str(obj.get("MESSAGE") or obj.get("message") or raw)
                unit = str(obj.get("_SYSTEMD_UNIT") or obj.get("SYSLOG_IDENTIFIER") or "")
        except ValueError:
            pass
        kind: Optional[str] = None
        severity = "info"
        if _OOM_RE.search(message) or _OOM_RE.search(raw):
            kind, severity = "oom_killed", "critical"
        elif _UNIT_FAIL_RE.search(message) or _UNIT_FAIL_RE.search(raw):
            if (unit and _is_azark_unit(unit)) or unit_prefix in message or unit_prefix in raw:
                kind, severity = "unit_failed", "critical"
        if kind is None:
            continue
        events.append(
            SensorEvent(
                source=source,
                kind=kind,
                severity=severity,
                message=message[:500],
                metadata={"unit": unit or "azark-*", "dedup": f"{unit or 'azark'}:{kind}"},
            )
        )
    return events


class JournaldServiceSensor(EventSensor):
    """Linux journald reader for OOM kills / failed ``azark-*`` units.

    Degrades to a silent no-op on Windows or when ``journalctl`` is absent.
    ``runner`` is injectable for offline tests: ``runner(cmd) -> stdout str``.
    """

    name = "journald"

    def __init__(
        self,
        *,
        units: Optional[Sequence[str]] = None,
        unit_prefix: str = "azark-",
        max_events: int = 20,
        runner: Optional[Callable[[List[str]], str]] = None,
        os_name: Optional[str] = None,
        journalctl_path: Optional[str] = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.units = tuple(units) if units else (f"{unit_prefix}*.service",)
        self.unit_prefix = unit_prefix
        self.max_events = max(1, int(max_events))
        self._runner = runner
        self._os_name = os_name or os.name
        self._journalctl_path = journalctl_path
        self._timeout = float(timeout_seconds)
        self._cursor = ""

    @property
    def available(self) -> bool:
        if self._os_name == "nt":
            return False
        if self._runner is not None:
            return True
        return shutil.which(self._journalctl_path or "journalctl") is not None

    @property
    def cursor(self) -> str:
        return self._cursor

    def reset_cursor(self) -> None:
        self._cursor = ""

    def _command(self) -> List[str]:
        cmd = [self._journalctl_path or "journalctl", "--no-pager", "--priority=err", "-o", "json"]
        for unit in self.units:
            cmd += ["--unit", unit]
        if self._cursor:
            cmd += ["--after-cursor", self._cursor]
        cmd += ["--lines", str(max(1, self.max_events * 4))]
        return cmd

    def _run(self, cmd: List[str]) -> str:
        if self._runner is not None:
            return str(self._runner(cmd) or "")
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=self._timeout, check=False
        )
        return proc.stdout or ""

    def collect(self) -> List[SensorEvent]:
        if not self.available:
            return []
        try:
            output = self._run(self._command())
        except Exception as exc:  # missing binary / timeout: stay silent, never crash
            logger.debug("JournaldServiceSensor unavailable (%s); no-op.", exc)
            return []
        events = parse_journal_text(
            output, source=self.name, max_events=self.max_events, unit_prefix=self.unit_prefix
        )
        # Advance the bounded cursor from structured __CURSOR fields when present.
        for line in output.splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("__CURSOR"):
                self._cursor = str(obj["__CURSOR"])
        return events


# -- workspace watcher -------------------------------------------------------------

class WorkspaceWatchSensor(EventSensor):
    """Bounded mtime change detector (cross-platform, no heavy polling).

    First ``collect()`` establishes the baseline snapshot and emits nothing.
    Later collects emit one coalesced event per changed path, honoring a
    debounce window: changes inside the window stay pending (snapshot is not
    advanced) until the window elapses. Directory walks are bounded by
    ``max_files``/``max_events`` and skip VCS/venv/cache trees.
    """

    name = "workspace_watch"

    def __init__(
        self,
        roots: Sequence[str | Path] | str | Path,
        *,
        max_files: int = 5000,
        max_events: int = 100,
        debounce_seconds: float = 0.0,
        clock: Optional[Callable[[], float]] = None,
        exclude_dirs: Optional[Sequence[str]] = None,
    ) -> None:
        if isinstance(roots, (str, Path)):
            roots = [roots]
        self.roots: List[Path] = [Path(r) for r in roots]
        self.max_files = max(1, int(max_files))
        self.max_events = max(1, int(max_events))
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self._clock = clock or time.time
        self._exclude = frozenset(exclude_dirs) if exclude_dirs else DEFAULT_EXCLUDE_DIRS
        self._snapshot: Optional[Dict[str, int]] = None
        self._last_emit_at: Optional[float] = None
        self._truncated = False

    @property
    def backend(self) -> str:
        return "mtime"

    def _scan(self) -> Dict[str, int]:
        snapshot: Dict[str, int] = {}
        truncated = False
        for root in self.roots:
            if not root.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in self._exclude)
                for filename in sorted(filenames):
                    if len(snapshot) >= self.max_files:
                        truncated = True
                        break
                    path = Path(dirpath) / filename
                    try:
                        snapshot[str(path)] = path.stat().st_mtime_ns
                    except OSError:
                        continue
                if truncated:
                    break
            if truncated:
                break
        self._truncated = truncated
        return snapshot

    def collect(self) -> List[SensorEvent]:
        try:
            current = self._scan()
        except Exception as exc:  # read-only sensor: never propagate
            logger.debug("WorkspaceWatchSensor scan failed (%s); no-op.", exc)
            return []
        if self._snapshot is None:
            self._snapshot = current
            self._last_emit_at = float(self._clock())
            return []

        previous = self._snapshot
        changes: List[tuple[str, str]] = []
        for path in sorted(set(previous) | set(current)):
            if path not in previous:
                changes.append((path, "created"))
            elif path not in current:
                changes.append((path, "deleted"))
            elif previous[path] != current[path]:
                changes.append((path, "modified"))

        now = float(self._clock())
        if (
            changes
            and self.debounce_seconds > 0
            and self._last_emit_at is not None
            and (now - self._last_emit_at) < self.debounce_seconds
        ):
            return []  # pending: snapshot intentionally not advanced

        self._snapshot = current
        if not changes:
            return []
        self._last_emit_at = now
        events = [
            SensorEvent(
                source=self.name,
                kind="workspace_change",
                severity="info",
                message=f"{change}: {path}"[:500],
                metadata={"path": path, "change": change, "dedup": f"{path}:{change}"},
            )
            for path, change in changes[: self.max_events]
        ]
        if self._truncated:
            events.append(
                SensorEvent(
                    source=self.name,
                    kind="workspace_scan_truncated",
                    severity="warning",
                    message=f"scan bounded at {self.max_files} files",
                    metadata={"dedup": "workspace_scan_truncated"},
                )
            )
        return events


# -- hub ---------------------------------------------------------------------------

class SensorHub:
    """Fan-in for sensors: cooldown dedup + threshold-gated observer ticks.

    The hub never calls an LLM. When no event reaches ``alert_severity`` a
    tick is pure bookkeeping (``llm_calls == 0``). When alerts fire, the
    optional observer tick runs — in production that is the worker's
    zero-LLM ``ProactiveObserver`` tick (``use_system_one=False``).
    """

    def __init__(
        self,
        sensors: Optional[Sequence[EventSensor]] = None,
        *,
        cooldown_seconds: float = 60.0,
        max_events_per_tick: int = 100,
        clock: Optional[Callable[[], float]] = None,
        alert_severity: str = "critical",
        observer_tick: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.sensors: List[EventSensor] = list(sensors or [])
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.max_events_per_tick = max(1, int(max_events_per_tick))
        self._clock = clock or time.monotonic
        self.alert_severity = alert_severity.lower()
        self._observer_tick = observer_tick
        self._seen_at: Dict[str, float] = {}
        self.last_suppressed = 0
        self.last_events: List[SensorEvent] = []

    def add_sensor(self, sensor: EventSensor) -> None:
        self.sensors.append(sensor)

    def collect(self) -> List[SensorEvent]:
        now = float(self._clock())
        emitted: List[SensorEvent] = []
        suppressed = 0
        for sensor in self.sensors:
            try:
                found = sensor.collect()
            except Exception as exc:  # one bad sensor must not blind the hub
                logger.warning("sensor %s failed (advisory): %s", getattr(sensor, "name", "?"), exc)
                continue
            for event in found or []:
                key = event.dedup_key
                last = self._seen_at.get(key)
                if last is not None and (now - last) < self.cooldown_seconds:
                    suppressed += 1
                    continue
                if len(emitted) >= self.max_events_per_tick:
                    suppressed += 1
                    continue
                self._seen_at[key] = now
                emitted.append(event)
        self.last_suppressed = suppressed
        self.last_events = emitted
        return emitted

    async def poll(self) -> List[SensorEvent]:
        return self.collect()

    def poll_once(self) -> List[SensorEvent]:
        return self.collect()

    async def tick(
        self,
        observer_tick: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        """One hub cycle. Zero LLM calls unless an alert threshold is crossed."""
        events = self.collect()
        threshold = SEVERITY_RANK.get(self.alert_severity, SEVERITY_RANK["critical"])
        alerts = [e for e in events if severity_rank(e.severity) >= threshold]
        observer_ran = False
        tick_fn = observer_tick or self._observer_tick
        if alerts and tick_fn is not None:
            result = tick_fn()
            if inspect.isawaitable(result):
                await result
            observer_ran = True
        return {
            "events": [e.model_dump(mode="json") for e in events],
            "event_count": len(events),
            "alert_count": len(alerts),
            "suppressed": self.last_suppressed,
            "observer_tick_ran": observer_ran,
            "llm_calls": 0,
        }


def default_sensor_hub(workspace_roots: Optional[Sequence[str | Path]] = None, **kwargs: Any) -> SensorHub:
    sensors: List[EventSensor] = [JournaldServiceSensor()]
    if workspace_roots:
        sensors.append(WorkspaceWatchSensor(list(workspace_roots)))
    return SensorHub(sensors, **kwargs)


__all__ = [
    "SEVERITY_RANK",
    "severity_rank",
    "SensorEvent",
    "EventSensor",
    "JournaldServiceSensor",
    "WorkspaceWatchSensor",
    "SensorHub",
    "default_sensor_hub",
    "parse_journal_text",
]
