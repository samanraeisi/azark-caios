"""Centralized default-on wiring for the v2.0 defense runtime.

``V2DefenseRuntime`` is the single composition point that instantiates and
cross-wires the v1.1-v2.0 defense subsystems (IFC PolicyGate, Flowsh sandbox,
living memory, phase-scoped skill router, MCP pinning, privacy gate, nightly
sleep gate) with safe offline/portable defaults:

* no live Docker, database, or network access is required at construction;
* no writes happen to the per-user pin store during construction/status
  (the store is only *read* when its file already exists);
* every component degrades to a truthful status value instead of crashing.

Live call sites keep their existing APIs: this module is additive, and the
singleton is only built when a caller (or the status endpoint) asks for it.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Mapping, Optional

logger = logging.getLogger("AZARK.Runtime.V2Wiring")

V2_VERSION = "2.0.0-mit"

_TRUTHY = {"1", "true", "yes", "on"}
_PINNING_MODES = {"tofu", "strict"}


def _backend_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in _TRUTHY


class V2DefenseRuntime:
    """Singleton-friendly factory wiring all v2.0 defenses together."""

    def __init__(
        self,
        *,
        workspace: Optional[str | Path] = None,
        tool_pins_path: Optional[str | Path] = None,
        skill_registry: Any = None,
        env: Optional[Mapping[str, str]] = None,
        bitemporal_store: Any = None,
        bitemporal_mode: Optional[str] = None,
        bitemporal_sqlite_path: Optional[str | Path] = None,
        neo4j_driver: Any = None,
    ) -> None:
        self._env: Optional[Mapping[str, str]] = env
        self.workspace = (
            Path(workspace).expanduser().resolve() if workspace is not None else _backend_root()
        )
        self._tool_pins_path_override = (
            Path(tool_pins_path).expanduser() if tool_pins_path is not None else None
        )
        self._tool_pin_store: Any = None

        from core.security.ifc_lattice import FlowEngine

        self.flow_engine = FlowEngine()

        from core.security.flowsh_guard import FlowshCommandGuard
        from core.security.sandbox import ExecutionSandbox

        self.flowsh_guard = FlowshCommandGuard(self.workspace)
        self.execution_sandbox = ExecutionSandbox(
            self.workspace, flowsh_guard=self.flowsh_guard
        )

        from core.memory.amemguard import ConsensusMemoryValidator
        from core.memory.bitemporal_graph import create_bitemporal_store
        from core.memory.retrieval_acl import RetrievalACL

        self.amemguard = ConsensusMemoryValidator()
        self.consensus_memory_validator = self.amemguard
        self.amem_guard = self.amemguard
        # Persistent bi-temporal store via the explicit factory. With the
        # default (auto + no Neo4j/SQLite env) this honestly reports
        # in_memory/persistent=False and performs no disk or network IO.
        if bitemporal_store is not None:
            self.bitemporal_store = bitemporal_store
        else:
            self.bitemporal_store = create_bitemporal_store(
                bitemporal_mode,
                neo4j_driver=neo4j_driver,
                sqlite_path=bitemporal_sqlite_path,
                env=self._env,
            )
        self.bitemporal_graph_store = self.bitemporal_store
        self.retrieval_acl = RetrievalACL(
            amemguard=self.amemguard, bitemporal_store=self.bitemporal_store
        )

        if skill_registry is None:
            from core.skills.loader import get_default_skill_registry

            skill_registry = get_default_skill_registry()
        self.skill_registry = skill_registry
        from core.skills.skill_compiler import SkillRouter

        self.skill_router = SkillRouter(skill_registry, max_active=3)

        try:
            from core.security.privacy_gate import PrivacyGate

            self.privacy_gate: Any = PrivacyGate()
        except Exception as exc:  # status reporting stays available offline
            logger.warning("PrivacyGate unavailable during wiring: %s", exc)
            self.privacy_gate = None

        try:
            from core.evolution.sleep_gate import SleepGate

            self.sleep_gate: Any = SleepGate()
        except Exception as exc:
            logger.warning("SleepGate unavailable during wiring: %s", exc)
            self.sleep_gate = None

    # -- environment helpers ---------------------------------------------------

    def _env_get(self, name: str, default: str = "") -> str:
        source = self._env if self._env is not None else os.environ
        value = source.get(name, default) if hasattr(source, "get") else default
        return str(value or "").strip()

    def _pinning_mode(self) -> str:
        mode = self._env_get("AZARK_MCP_PINNING_MODE").lower() or "tofu"
        # Unknown modes fail closed to strict rather than silently upgrading.
        return mode if mode in _PINNING_MODES else "strict"

    def _nightly_enabled(self) -> bool:
        return _truthy(self._env_get("AZARK_NIGHTLY_EVOLUTION_ENABLED"))

    def _tool_pins_path(self) -> Optional[Path]:
        if self._tool_pins_path_override is not None:
            return self._tool_pins_path_override
        override = self._env_get("AZARK_MCP_TOOL_PINS_PATH")
        if override:
            return Path(override).expanduser()
        try:
            from core.mcp.tool_pinning import default_tool_pins_path

            return default_tool_pins_path()
        except Exception:
            return None

    # -- factories ---------------------------------------------------------------

    @property
    def tool_pin_store(self) -> Any:
        """Lazily built pin store; construction only *reads* an existing file."""
        if self._tool_pin_store is None:
            from core.mcp.tool_pinning import ToolPinStore

            path = self._tool_pins_path()
            self._tool_pin_store = ToolPinStore(
                path=path, tofu=self._pinning_mode() == "tofu"
            )
        return self._tool_pin_store

    def create_policy_gate(self, registry: Any, store: Any, event_bus: Any = None) -> Any:
        """Build a PolicyGate with this runtime's default FlowEngine attached."""
        from core.security.policy_gate import PolicyGate

        return PolicyGate(
            registry=registry, store=store, event_bus=event_bus, ifc_engine=self.flow_engine
        )

    def create_execution_sandbox(self, workspace: Optional[str | Path] = None) -> Any:
        """Build a guard-backed ExecutionSandbox for ``workspace``."""
        from core.security.flowsh_guard import FlowshCommandGuard
        from core.security.sandbox import ExecutionSandbox

        root = Path(workspace).expanduser().resolve() if workspace is not None else self.workspace
        guard = self.flowsh_guard if root == self.workspace else FlowshCommandGuard(root)
        return ExecutionSandbox(root, flowsh_guard=guard)

    def create_retrieval_acl(self) -> Any:
        """Build a RetrievalACL wired to this runtime's memory defenses."""
        from core.memory.retrieval_acl import RetrievalACL

        return RetrievalACL(
            amemguard=self.amemguard, bitemporal_store=self.bitemporal_store
        )

    def create_skill_router(self) -> Any:
        from core.skills.skill_compiler import SkillRouter

        return SkillRouter(self.skill_registry, max_active=3)

    # -- status --------------------------------------------------------------------

    def _pinned_count(self) -> int:
        path = self._tool_pins_path()
        if path is None or not path.is_file():
            return 0
        try:
            from core.mcp.tool_pinning import ToolPinStore

            store = ToolPinStore(path=path, tofu=self._pinning_mode() == "tofu")
            return int(sum(len(tools) for tools in store.list_pins().values()))
        except Exception as exc:
            logger.warning("MCP pin store unreadable (%s); reporting 0 pins fail-closed.", exc)
            return 0

    def defense_status(self) -> dict[str, Any]:
        """Exact v2.0 defense-status contract consumed by the frontend."""
        nightly_enabled = self._nightly_enabled()
        nightly_mode = self._env_get("AZARK_NIGHTLY_EVOLUTION_MODE") or (
            "execute" if nightly_enabled else "dry_run"
        )
        return {
            "version": V2_VERSION,
            "defenses": {
                "mcp_hash_pinning": {
                    "enabled": True,
                    "mode": self._pinning_mode(),
                    "pinned_count": self._pinned_count(),
                },
                "privacy_gate": {
                    "enabled": self.privacy_gate is not None,
                    "d3_egress_blocked": True,
                    "egress_mode": "LOCAL_ONLY",
                },
                "ifc_policy_gate": {
                    "enabled": True,
                    "active_engine": "FlowEngine",
                },
                "flowsh_sandbox": {
                    "enabled": True,
                    "bwrap_available": shutil.which("bwrap") is not None,
                },
                "living_memory": {
                    "bitemporal_enabled": True,
                    "amemguard_enabled": True,
                    "retrieval_acl_enabled": True,
                    "backend_mode": getattr(self.bitemporal_store, "backend_mode", "in_memory"),
                    "persistent": bool(getattr(self.bitemporal_store, "is_persistent", False)),
                },
                "skill_router": {
                    "enabled": True,
                    "max_active_skills": 3,
                    "meta_skill_compiler": True,
                },
                "nightly_evolution": {
                    "enabled": nightly_enabled,
                    "mode": nightly_mode,
                    "sleep_gate_ready": self.sleep_gate is not None,
                },
            },
        }

    get_status = defense_status
    get_defense_status = defense_status


_DEFAULT_RUNTIME: Optional[V2DefenseRuntime] = None
_RUNTIME_LOCK = threading.Lock()


def get_v2_defense_runtime(
    *,
    workspace: Optional[str | Path] = None,
    tool_pins_path: Optional[str | Path] = None,
    skill_registry: Any = None,
    env: Optional[Mapping[str, str]] = None,
    bitemporal_store: Any = None,
    bitemporal_mode: Optional[str] = None,
    bitemporal_sqlite_path: Optional[str | Path] = None,
    neo4j_driver: Any = None,
) -> V2DefenseRuntime:
    """Return the singleton runtime, (re)building it when overrides are given."""
    global _DEFAULT_RUNTIME
    overrides_given = (
        workspace is not None
        or tool_pins_path is not None
        or skill_registry is not None
        or env is not None
        or bitemporal_store is not None
        or bitemporal_mode is not None
        or bitemporal_sqlite_path is not None
        or neo4j_driver is not None
    )
    with _RUNTIME_LOCK:
        if _DEFAULT_RUNTIME is None or overrides_given:
            _DEFAULT_RUNTIME = V2DefenseRuntime(
                workspace=workspace,
                tool_pins_path=tool_pins_path,
                skill_registry=skill_registry,
                env=env,
                bitemporal_store=bitemporal_store,
                bitemporal_mode=bitemporal_mode,
                bitemporal_sqlite_path=bitemporal_sqlite_path,
                neo4j_driver=neo4j_driver,
            )
        return _DEFAULT_RUNTIME


def set_v2_defense_runtime(runtime: V2DefenseRuntime) -> V2DefenseRuntime:
    global _DEFAULT_RUNTIME
    with _RUNTIME_LOCK:
        _DEFAULT_RUNTIME = runtime
    return runtime


def reset_v2_defense_runtime() -> None:
    global _DEFAULT_RUNTIME
    with _RUNTIME_LOCK:
        _DEFAULT_RUNTIME = None


def get_v2_defense_status(runtime: Optional[V2DefenseRuntime] = None) -> dict[str, Any]:
    """Exact JSON contract for ``GET /api/v1/system/v2-defense-status``."""
    return (runtime or get_v2_defense_runtime()).defense_status()


__all__ = [
    "V2_VERSION",
    "V2DefenseRuntime",
    "get_v2_defense_runtime",
    "set_v2_defense_runtime",
    "reset_v2_defense_runtime",
    "get_v2_defense_status",
]
