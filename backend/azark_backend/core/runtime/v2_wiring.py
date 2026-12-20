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
        bitemporal_memory: Any = None,
        nightly_evolution: Any = None,
        ifc_guard: Any = None,
        perception_guard: Any = None,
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
        if bitemporal_store is not None:
            self.bitemporal_store = bitemporal_store
        else:
            selected_mode = (
                bitemporal_mode or self._env_get("AZARK_BITEMPORAL_BACKEND") or None
            )
            sqlite_path = (
                bitemporal_sqlite_path
                or self._env_get("AZARK_BITEMPORAL_SQLITE_PATH")
                or None
            )
            has_explicit_backend = bool(
                selected_mode
                or sqlite_path
                or neo4j_driver is not None
                or self._env_get("AZARK_NEO4J_URI")
                or self._env_get("NEO4J_URI")
            )
            if selected_mode is None:
                # An injected environment with no storage settings is an
                # explicit offline/test override; normal runtime or explicit
                # backend hints (driver/URI/sqlite_path) default to auto.
                selected_mode = (
                    "auto" if (self._env is None or has_explicit_backend) else "memory"
                )
            if (
                selected_mode.strip().lower() in {"auto", "sqlite"}
                and not sqlite_path
                and (self._env is None or has_explicit_backend)
            ):
                sqlite_path = self.workspace / "azark_data" / "bitemporal_facts.sqlite3"
            self.bitemporal_store = create_bitemporal_store(
                selected_mode,
                neo4j_driver=neo4j_driver,
                sqlite_path=sqlite_path,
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

        # -- Phase 3 & 4 wired runtime handles (additive, fail-closed safe) --
        if bitemporal_memory is not None:
            self.bitemporal_memory: Any = bitemporal_memory
        else:
            try:
                from core.memory.bitemporal import BiTemporalMemoryStore

                mem_sqlite = self._env_get("AZARK_BITEMPORAL_MEMORY_SQLITE_PATH")
                self.bitemporal_memory = (
                    BiTemporalMemoryStore(db_path=mem_sqlite)
                    if mem_sqlite
                    else BiTemporalMemoryStore()
                )
            except Exception as exc:
                logger.warning("BiTemporalMemoryStore unavailable during wiring: %s", exc)
                self.bitemporal_memory = None

        if nightly_evolution is not None:
            self.nightly_evolution: Any = nightly_evolution
        else:
            try:
                from core.evolution.pipeline import FileProposalStore, NightlyEvolutionPipeline

                evo_dir = self._env_get("AZARK_EVOLUTION_STATE_DIR")
                if evo_dir:
                    evo_path = Path(evo_dir).expanduser() / "evolution_proposals.json"
                else:
                    evo_path = _backend_root() / ".azark_evolution_state" / "evolution_proposals.json"
                self.nightly_evolution = NightlyEvolutionPipeline(
                    proposal_store=FileProposalStore(evo_path)
                )
            except Exception as exc:
                logger.warning("NightlyEvolutionPipeline unavailable during wiring: %s", exc)
                self.nightly_evolution = None

        try:
            from core.agents.sandbox.hardening import get_hardened_sandbox_status

            self.hardened_sandbox: Any = get_hardened_sandbox_status
        except Exception as exc:
            logger.warning("Hardened sandbox status unavailable during wiring: %s", exc)
            self.hardened_sandbox = None

        if ifc_guard is not None:
            self.ifc_guard: Any = ifc_guard
        else:
            try:
                from core.security.ifc.runtime_guard import get_ifc_runtime_guard

                self.ifc_guard = get_ifc_runtime_guard()
            except Exception as exc:
                logger.warning("IFCRuntimeGuard unavailable during wiring: %s", exc)
                self.ifc_guard = None

        # -- Phase 5 desktop-perception handle (additive, disabled by default) --
        if perception_guard is not None:
            self.perception_guard: Any = perception_guard
        else:
            try:
                from core.perception.perception_guard import get_perception_guard

                self.perception_guard = get_perception_guard()
            except Exception as exc:
                logger.warning("PerceptionGuard unavailable during wiring: %s", exc)
                self.perception_guard = None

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

    def _phase3_4_engines_status(self) -> dict[str, Any]:
        """Truthful additive status for Phase 3/4 wired engines (fail-closed degraded)."""
        # 1. Bi-temporal live memory
        bitemp_status: dict[str, Any]
        if self.bitemporal_memory is None:
            bitemp_status = {"available": False, "degraded": True, "fail_closed": True}
        else:
            try:
                entries = getattr(self.bitemporal_memory, "_entries", None)
                record_count = len(entries) if isinstance(entries, dict) else 0
                bitemp_status = {
                    "available": True,
                    "backend_mode": getattr(self.bitemporal_memory, "backend_mode", "memory"),
                    "persistent": bool(getattr(self.bitemporal_memory, "is_persistent", False)),
                    "record_count": int(record_count),
                    "fail_closed_acl": True,
                }
            except Exception as exc:
                logger.warning("BiTemporalMemoryStore status check failed: %s", exc)
                bitemp_status = {
                    "available": False,
                    "degraded": True,
                    "fail_closed": True,
                    "error": type(exc).__name__,
                }

        # 2. Nightly evolution (strictly non-autonomous)
        evo_status: dict[str, Any]
        if self.nightly_evolution is None:
            evo_status = {
                "available": False,
                "degraded": True,
                "auto_apply_enabled": False,
            }
        else:
            try:
                pending_count = 0
                approved_count = 0
                rejected_count = 0
                store = getattr(self.nightly_evolution, "proposal_store", None)
                list_fn = getattr(store, "list_proposals", None)
                if callable(list_fn):
                    for prop in list_fn():
                        st = str(
                            getattr(prop, "status", "")
                            or (prop.get("status", "") if isinstance(prop, dict) else "")
                        )
                        if st == "PENDING_OWNER_APPROVAL":
                            pending_count += 1
                        elif st == "APPROVED":
                            approved_count += 1
                        elif st == "REJECTED":
                            rejected_count += 1
                evo_status = {
                    "available": True,
                    "enabled": self._nightly_enabled(),
                    "auto_apply_enabled": False,
                    "pending_count": pending_count,
                    "approved_count": approved_count,
                    "rejected_count": rejected_count,
                }
            except Exception as exc:
                logger.warning("NightlyEvolutionPipeline status check failed: %s", exc)
                evo_status = {
                    "available": False,
                    "degraded": True,
                    "auto_apply_enabled": False,
                    "error": type(exc).__name__,
                }

        # 3. Hardened sandbox
        sandbox_status: dict[str, Any]
        if self.hardened_sandbox is None:
            sandbox_status = {"available": False, "degraded": True, "fail_closed": True}
        else:
            try:
                raw_sb = (
                    self.hardened_sandbox()
                    if callable(self.hardened_sandbox)
                    else dict(self.hardened_sandbox)
                )
                sandbox_status = {"available": True, **dict(raw_sb)}
            except Exception as exc:
                logger.warning("Hardened sandbox status check failed: %s", exc)
                sandbox_status = {
                    "available": False,
                    "degraded": True,
                    "fail_closed": True,
                    "error": type(exc).__name__,
                }

        # 4. IFC & data lineage guard
        ifc_status: dict[str, Any]
        if self.ifc_guard is None:
            ifc_status = {"available": False, "degraded": True, "chain_valid": False}
        else:
            try:
                snap = self.ifc_guard.status_snapshot()
                ifc_status = {
                    "available": True,
                    "chain_valid": bool(snap.get("chain_valid", False)),
                    "total_nodes": int(snap.get("total_nodes", 0)),
                    "total_decisions": int(snap.get("total_decisions", 0)),
                    "denied_count": int(snap.get("denied_count", 0)),
                    "declassified_count": int(snap.get("declassified_count", 0)),
                    "registered_sink_ids": list(snap.get("registered_sink_ids", ())),
                }
            except Exception as exc:
                logger.warning("IFCRuntimeGuard status check failed: %s", exc)
                ifc_status = {
                    "available": False,
                    "degraded": True,
                    "chain_valid": False,
                    "error": type(exc).__name__,
                }

        return {
            "bitemporal_memory": bitemp_status,
            "nightly_evolution": evo_status,
            "hardened_sandbox": sandbox_status,
            "ifc_lineage": ifc_status,
        }

    def _desktop_perception_status(self) -> dict[str, Any]:
        """Truthful additive status for the Phase 5 desktop-perception guard."""
        guard = getattr(self, "perception_guard", None)
        if guard is None:
            return {
                "available": False,
                "degraded": True,
                "enabled": False,
                "kill_switch_engaged": False,
                "chain_valid": False,
            }
        try:
            snap = guard.status_snapshot()
            return {
                "available": True,
                "enabled": bool(snap.get("enabled", False)),
                "kill_switch_engaged": bool(snap.get("kill_switch_engaged", False)),
                "chain_valid": bool(snap.get("chain_valid", False)),
                "total_observations": int(snap.get("total_observations", 0)),
                "denied_count": int(snap.get("denied_count", 0)),
                "audit_entries": int(snap.get("audit_entries", 0)),
                "max_observations_per_minute": int(
                    snap.get("max_observations_per_minute", 0)
                ),
                "providers_configured": {
                    str(kind): bool(configured)
                    for kind, configured in dict(
                        snap.get("providers_configured", {})
                    ).items()
                },
            }
        except Exception as exc:
            logger.warning("PerceptionGuard status check failed: %s", exc)
            return {
                "available": False,
                "degraded": True,
                "enabled": False,
                "kill_switch_engaged": False,
                "chain_valid": False,
                "error": type(exc).__name__,
            }

    def _acie_status(self) -> dict[str, Any]:
        """Report the governed skill catalog without weakening status on failure."""
        try:
            from core.acie.skill_crystallizer import get_acie_catalog

            snapshot = get_acie_catalog().status_snapshot()
            return {
                "available": True,
                "degraded": False,
                "proposal_count": int(snapshot.get("proposal_count", 0)),
                "promoted_count": int(snapshot.get("promoted_count", 0)),
                "min_evidence_count": int(snapshot.get("min_evidence_count", 3)),
                "founder_gate_required": True,
            }
        except Exception as exc:
            logger.warning("ACIE governed skill catalog status check failed: %s", exc)
            return {
                "available": False,
                "degraded": True,
                "proposal_count": 0,
                "promoted_count": 0,
                "min_evidence_count": 3,
                "founder_gate_required": True,
                "error": type(exc).__name__,
            }

    def defense_status(self) -> dict[str, Any]:
        """Exact v2.0 defense-status contract consumed by the frontend (+ additive phase3_4_engines)."""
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
            "phase3_4_engines": self._phase3_4_engines_status(),
            "desktop_perception": self._desktop_perception_status(),
            "acie": self._acie_status(),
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
    bitemporal_memory: Any = None,
    nightly_evolution: Any = None,
    ifc_guard: Any = None,
    perception_guard: Any = None,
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
        or bitemporal_memory is not None
        or nightly_evolution is not None
        or ifc_guard is not None
        or perception_guard is not None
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
                bitemporal_memory=bitemporal_memory,
                nightly_evolution=nightly_evolution,
                ifc_guard=ifc_guard,
                perception_guard=perception_guard,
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
