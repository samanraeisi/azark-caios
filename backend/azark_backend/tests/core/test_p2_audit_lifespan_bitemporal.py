from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import api.server as server
from core.memory.bitemporal_graph import BiTemporalFact
from core.runtime.v2_wiring import V2DefenseRuntime
from core.skills.loader import SkillRegistry


class _ConnectedStore:
    def __init__(self, *, pool: bool = False) -> None:
        self.pool = object() if pool else None
        self.disconnect_calls = 0

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        self.disconnect_calls += 1


class _FailingDistillationStore:
    def __init__(self, dsn: str | None) -> None:
        self.dsn = dsn
        self.disconnect_calls = 0

    async def connect(self) -> None:
        raise OSError("database unavailable")

    async def disconnect(self) -> None:
        self.disconnect_calls += 1


class _Journal:
    def set_store(self, _store: object) -> None:
        return None

    async def recover_after_restart(self) -> None:
        return None


def _wire_lifespan_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    *,
    require_persistent: bool,
    stores: list[_ConnectedStore],
    distillation_stores: list[_FailingDistillationStore],
) -> None:
    monkeypatch.setenv("AZARK_24X7_WORKER_ENABLED", "0")

    async def _initialize() -> None:
        return None

    gateway = SimpleNamespace(
        memory_manager=SimpleNamespace(initialize_subsystems=_initialize),
        event_bus=SimpleNamespace(subscribe=lambda *_args: None),
        tool_registry=SimpleNamespace(_tools={"opencode_engine": object()}),
        operator_journal=_Journal(),
    )
    monkeypatch.setattr(server, "validate_auth_configuration", lambda: None)
    monkeypatch.setattr(server, "persistent_stores_required", lambda: require_persistent)
    monkeypatch.setattr(server, "NexusGateway", lambda: gateway)
    monkeypatch.setattr(server, "postgres_dsn_from_env", lambda: "postgresql://test")
    monkeypatch.setattr(server, "docker_dbs_enabled", lambda: False)
    monkeypatch.setattr(server, "security_state_path", lambda: Path("unused-security.sqlite"))

    def _local_store(*_args: object, **_kwargs: object) -> _ConnectedStore:
        store = _ConnectedStore()
        stores.append(store)
        return store

    def _postgres_store(*_args: object, **_kwargs: object) -> _ConnectedStore:
        store = _ConnectedStore(pool=True)
        stores.append(store)
        return store

    monkeypatch.setattr(server, "SQLiteNetworkAuditStore", _local_store)
    monkeypatch.setattr(server, "SQLiteToolAuditStore", _local_store)
    monkeypatch.setattr(server, "PostgresNetworkAuditStore", _postgres_store)
    monkeypatch.setattr(server, "PostgresToolAuditStore", _postgres_store)
    monkeypatch.setattr(server, "PostgresTaskJournalStore", _postgres_store)

    def _distillation_store(dsn: str | None) -> _FailingDistillationStore:
        store = _FailingDistillationStore(dsn)
        distillation_stores.append(store)
        return store

    monkeypatch.setattr(server, "DistillationStore", _distillation_store)
    monkeypatch.setattr(server, "TeacherHarvester", lambda _store: object())
    monkeypatch.setattr(server, "OllamaProvider", lambda: object())
    monkeypatch.setattr(
        server,
        "AirLLMProvider",
        lambda: SimpleNamespace(for_profile=lambda _profile: object()),
    )
    monkeypatch.setattr(server, "GPUResourceArbiter", lambda: object())
    monkeypatch.setattr(server, "LocalFusionJudge", lambda **_kwargs: object())
    monkeypatch.setattr(
        server,
        "LocalFusionRouter",
        lambda **_kwargs: SimpleNamespace(),
    )


@pytest.mark.asyncio
async def test_lifespan_degrades_when_distillation_database_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
):
    connected_stores: list[_ConnectedStore] = []
    distillation_stores: list[_FailingDistillationStore] = []
    _wire_lifespan_dependencies(
        monkeypatch,
        require_persistent=False,
        stores=connected_stores,
        distillation_stores=distillation_stores,
    )
    app = SimpleNamespace(state=SimpleNamespace())

    async with server.lifespan(app):
        assert app.state.distillation_store is distillation_stores[0]
        assert app.state.distillation_store_degraded is True
        assert app.state.distillation_harvester is not None
        assert distillation_stores[0] not in connected_stores

    assert distillation_stores[0].disconnect_calls == 0
    assert all(store.disconnect_calls == 1 for store in connected_stores)


@pytest.mark.asyncio
async def test_lifespan_fails_closed_when_distillation_storage_is_required(
    monkeypatch: pytest.MonkeyPatch,
):
    connected_stores: list[_ConnectedStore] = []
    distillation_stores: list[_FailingDistillationStore] = []
    _wire_lifespan_dependencies(
        monkeypatch,
        require_persistent=True,
        stores=connected_stores,
        distillation_stores=distillation_stores,
    )
    app = SimpleNamespace(state=SimpleNamespace())

    with pytest.raises(RuntimeError, match="Persistent distillation storage is required"):
        async with server.lifespan(app):
            pytest.fail("Lifespan should not yield when required storage is unavailable")


def _runtime(tmp_path: Path, *, store_path: Path) -> V2DefenseRuntime:
    return V2DefenseRuntime(
        workspace=tmp_path,
        tool_pins_path=tmp_path / "mcp_tool_pins.json",
        skill_registry=SkillRegistry([]),
        env={"AZARK_BITEMPORAL_BACKEND": "sqlite"},
        bitemporal_sqlite_path=store_path,
    )


def test_v2_bitemporal_sqlite_survives_runtime_reinstantiation(tmp_path: Path):
    store_path = tmp_path / "facts.sqlite3"
    fact = BiTemporalFact(
        fact_id="restart-roundtrip",
        subject="service",
        predicate="endpoint",
        object_value="https://v1.example.invalid",
        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
        created_at=datetime(2026, 1, 3, tzinfo=UTC),
        source_origin="owner",
        trust_tier="OWNER_VERIFIED",
        owner_id="owner-1",
        project_scope="project-a",
    )
    first_runtime = _runtime(tmp_path, store_path=store_path)
    first_runtime.bitemporal_store.insert_fact(fact)
    first_runtime.bitemporal_store.close()

    restarted_runtime = _runtime(tmp_path, store_path=store_path)
    recovered = restarted_runtime.bitemporal_store.query_facts(
        project_scope="project-a",
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        system_as_of=datetime(2026, 1, 4, tzinfo=UTC),
        subject="service",
    )
    before_valid_time = restarted_runtime.bitemporal_store.query_facts(
        project_scope="project-a",
        as_of=datetime(2025, 12, 31, tzinfo=UTC),
        system_as_of=datetime(2026, 1, 4, tzinfo=UTC),
        subject="service",
    )
    before_system_time = restarted_runtime.bitemporal_store.query_facts(
        project_scope="project-a",
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        system_as_of=datetime(2026, 1, 2, tzinfo=UTC),
        subject="service",
    )

    assert restarted_runtime.bitemporal_store.backend_mode == "sqlite"
    assert restarted_runtime.bitemporal_store.is_persistent is True
    assert len(recovered) == 1
    assert before_valid_time == []
    assert before_system_time == []
    assert recovered[0].fact_id == fact.fact_id
    assert recovered[0].valid_from == fact.valid_from
    assert recovered[0].created_at == fact.created_at
    restarted_runtime.bitemporal_store.close()


def test_v2_default_backend_is_durable_and_status_reports_actual_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    for name in (
        "AZARK_BITEMPORAL_BACKEND",
        "AZARK_BITEMPORAL_SQLITE_PATH",
        "AZARK_NEO4J_URI",
        "NEO4J_URI",
    ):
        monkeypatch.delenv(name, raising=False)
    default_runtime = V2DefenseRuntime(
        workspace=tmp_path,
        tool_pins_path=tmp_path / "default-pins.json",
        skill_registry=SkillRegistry([]),
    )
    default_status = default_runtime.defense_status()["defenses"]["living_memory"]
    assert default_status["backend_mode"] == "sqlite"
    assert default_status["persistent"] is True
    default_runtime.bitemporal_store.close()

    sqlite_runtime = _runtime(tmp_path, store_path=tmp_path / "status.sqlite3")
    sqlite_status = sqlite_runtime.defense_status()["defenses"]["living_memory"]
    assert sqlite_status["backend_mode"] == "sqlite"
    assert sqlite_status["persistent"] is True
    sqlite_runtime.bitemporal_store.close()

    memory_runtime = V2DefenseRuntime(
        workspace=tmp_path,
        tool_pins_path=tmp_path / "memory-pins.json",
        skill_registry=SkillRegistry([]),
        env={},
    )
    memory_status = memory_runtime.defense_status()["defenses"]["living_memory"]
    assert memory_status["backend_mode"] == "in_memory"
    assert memory_status["persistent"] is False
