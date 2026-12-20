"""Offline tests for Phase 3 Bi-Temporal Live Memory & Fail-Closed Retrieval ACL."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.memory import (
    BiTemporalMemoryStore,
    BiTemporalRecord,
    RetrievalACL,
    RetrievalDecision,
)
from core.memory.bitemporal import _StoredEntry
from core.memory.bitemporal_graph import BiTemporalGraphStore
from core.memory.retrieval_acl import RetrievalACL as LegacyRetrievalACL


def _dt(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def _acl(
    *,
    owner_id: str = "owner",
    tenant_or_scope: str = "workspace",
    classification: str = "INTERNAL",
    allowed_principals: frozenset[str] = frozenset({"owner", "agent-a"}),
    allowed_purposes: frozenset[str] = frozenset({"chat", "operator", "audit"}),
) -> RetrievalACL:
    return RetrievalACL(
        owner_id=owner_id,
        tenant_or_scope=tenant_or_scope,
        classification=classification,  # type: ignore[arg-type]
        allowed_principals=allowed_principals,
        allowed_purposes=allowed_purposes,
    )


def test_package_exports_do_not_break_existing_modules() -> None:
    assert BiTemporalMemoryStore is not None
    assert BiTemporalRecord is not None
    assert RetrievalACL is not None
    assert RetrievalDecision is not None
    assert LegacyRetrievalACL is not RetrievalACL
    assert BiTemporalGraphStore is not None


def test_retroactive_correction_both_temporal_axes() -> None:
    store = BiTemporalMemoryStore()
    acl = _acl()

    v1 = store.ingest(
        "user.city",
        "Tokyo",
        acl=acl,
        valid_from=_dt(2026, 1, 1),
        ingested_at=_dt(2026, 1, 1),
        source_ref="chat:1",
    )
    # Retroactive correction learned on Feb 1: the city was actually Kyoto since Jan 1
    v2 = store.ingest(
        "user.city",
        "Kyoto",
        acl=acl,
        valid_from=_dt(2026, 1, 1),
        ingested_at=_dt(2026, 2, 1),
        source_ref="chat:2",
        confidence=0.95,
    )

    assert v1.version == 1
    assert v2.version == 2
    assert v2.supersedes_id == v1.record_id

    # Before Feb 1 correction was known, system still reports Tokyo for Jan 10
    before = store.query_at(
        valid_at=_dt(2026, 1, 10),
        known_at=_dt(2026, 1, 15),
        caller_principal="agent-a",
        caller_clearance="INTERNAL",
        purpose="chat",
        fact_key="user.city",
    )
    assert before.returned == 1
    assert before.filtered_by_time == 1
    assert before.denied_by_acl == 0
    assert [r.content for r in before.records] == ["Tokyo"]

    # After Feb 1 correction was known, system reports Kyoto for Jan 10
    after = store.query_at(
        valid_at=_dt(2026, 1, 10),
        known_at=_dt(2026, 2, 5),
        caller_principal="agent-a",
        caller_clearance="INTERNAL",
        purpose="chat",
        fact_key="user.city",
    )
    assert after.returned == 1
    assert after.filtered_by_time == 1
    assert after.denied_by_acl == 0
    assert [r.content for r in after.records] == ["Kyoto"]

    # Querying before ingestion time returns nothing
    too_early = store.query_at(
        valid_at=_dt(2026, 1, 10),
        known_at=_dt(2025, 12, 31),
        caller_principal="agent-a",
        caller_clearance="INTERNAL",
        purpose="chat",
        fact_key="user.city",
    )
    assert too_early.returned == 0
    assert too_early.filtered_by_time == 2


def test_supersede_and_retraction_chain_preserves_history() -> None:
    store = BiTemporalMemoryStore()
    acl = _acl()

    v1 = store.ingest(
        "deploy.target",
        "staging",
        acl=acl,
        valid_from=_dt(2026, 1, 1),
        ingested_at=_dt(2026, 1, 1),
        source_ref="doc:1",
    )
    v2 = store.ingest(
        "deploy.target",
        "production",
        acl=acl,
        valid_from=_dt(2026, 2, 1),
        ingested_at=_dt(2026, 2, 10),
        source_ref="doc:2",
    )

    retracted = store.retract(
        "deploy.target",
        as_of=_dt(2026, 3, 1),
        reason="service decommissioned",
        actor="owner",
        retracted_at=_dt(2026, 3, 5),
    )
    assert len(retracted) == 1
    assert retracted[0].record_id == v2.record_id
    assert retracted[0].retracted is True
    assert retracted[0].retraction_reason == "service decommissioned"
    assert retracted[0].retracted_by == "owner"

    # Full chronological chain preserved (never deleted)
    chain = store.history(
        "deploy.target",
        caller_principal="owner",
        caller_clearance="INTERNAL",
        purpose="audit",
    )
    assert len(chain) == 2
    assert chain[0].record_id == v1.record_id
    assert chain[0].superseded_by_id == v2.record_id
    assert chain[0].valid_to == _dt(2026, 2, 1)
    assert chain[0].invalidated_at == _dt(2026, 2, 10)
    assert chain[1].record_id == v2.record_id
    assert chain[1].supersedes_id == v1.record_id
    assert chain[1].valid_to == _dt(2026, 3, 1)
    assert chain[1].invalidated_at == _dt(2026, 3, 5)
    assert chain[1].retracted is True

    # Jan 15 still resolves to v1 both before and after v2 ingestion
    assert [
        r.content
        for r in store.query_at(
            valid_at=_dt(2026, 1, 15),
            known_at=_dt(2026, 1, 20),
            caller_principal="agent-a",
            caller_clearance="INTERNAL",
            purpose="chat",
        ).records
    ] == ["staging"]
    assert [
        r.content
        for r in store.query_at(
            valid_at=_dt(2026, 1, 15),
            known_at=_dt(2026, 3, 10),
            caller_principal="agent-a",
            caller_clearance="INTERNAL",
            purpose="chat",
        ).records
    ] == ["staging"]

    # Feb 5 before Feb 10 ingestion still thought "staging"
    assert [
        r.content
        for r in store.query_at(
            valid_at=_dt(2026, 2, 5),
            known_at=_dt(2026, 2, 5),
            caller_principal="agent-a",
            caller_clearance="INTERNAL",
            purpose="chat",
        ).records
    ] == ["staging"]

    # Feb 5 after retraction still resolves to "production" (valid Feb 1..Mar 1)
    assert [
        r.content
        for r in store.query_at(
            valid_at=_dt(2026, 2, 5),
            known_at=_dt(2026, 3, 10),
            caller_principal="agent-a",
            caller_clearance="INTERNAL",
            purpose="chat",
        ).records
    ] == ["production"]

    # Mar 15 before Mar 5 retraction still believed "production"
    assert [
        r.content
        for r in store.query_at(
            valid_at=_dt(2026, 3, 15),
            known_at=_dt(2026, 3, 1),
            caller_principal="agent-a",
            caller_clearance="INTERNAL",
            purpose="chat",
        ).records
    ] == ["production"]

    # Mar 15 after Mar 5 retraction is closed (empty)
    after_retract = store.query_at(
        valid_at=_dt(2026, 3, 15),
        known_at=_dt(2026, 3, 10),
        caller_principal="agent-a",
        caller_clearance="INTERNAL",
        purpose="chat",
    )
    assert after_retract.returned == 0
    assert after_retract.records == []


def test_mid_interval_override_preserves_prefix_and_suffix() -> None:
    store = BiTemporalMemoryStore()
    acl = _acl()

    store.ingest(
        "oncall.owner",
        "alice",
        acl=acl,
        valid_from=_dt(2026, 1, 1),
        valid_to=_dt(2026, 4, 1),
        ingested_at=_dt(2026, 1, 1),
    )
    store.ingest(
        "oncall.owner",
        "bob",
        acl=acl,
        valid_from=_dt(2026, 2, 1),
        valid_to=_dt(2026, 3, 1),
        ingested_at=_dt(2026, 1, 15),
    )

    known = _dt(2026, 1, 20)
    assert [
        r.content
        for r in store.query_at(
            valid_at=_dt(2026, 1, 15),
            known_at=known,
            caller_principal="owner",
            caller_clearance="INTERNAL",
            purpose="operator",
        ).records
    ] == ["alice"]
    assert [
        r.content
        for r in store.query_at(
            valid_at=_dt(2026, 2, 15),
            known_at=known,
            caller_principal="owner",
            caller_clearance="INTERNAL",
            purpose="operator",
        ).records
    ] == ["bob"]
    assert [
        r.content
        for r in store.query_at(
            valid_at=_dt(2026, 3, 15),
            known_at=known,
            caller_principal="owner",
            caller_clearance="INTERNAL",
            purpose="operator",
        ).records
    ] == ["alice"]


def test_half_open_boundaries_exact() -> None:
    store = BiTemporalMemoryStore()
    t0 = _dt(2026, 1, 1)
    t1 = _dt(2026, 2, 1)
    t2 = _dt(2026, 3, 1)
    store.ingest(
        "window.test",
        "value",
        acl=_acl(),
        valid_from=t0,
        valid_to=t1,
        ingested_at=t0,
    )
    # valid_from is inclusive
    assert store.query_at(
        valid_at=t0,
        known_at=t0,
        caller_principal="owner",
        caller_clearance="INTERNAL",
        purpose="chat",
    ).returned == 1
    # valid_to is exclusive
    assert store.query_at(
        valid_at=t1,
        known_at=t2,
        caller_principal="owner",
        caller_clearance="INTERNAL",
        purpose="chat",
    ).returned == 0


def test_acl_fail_closed_zero_leakage() -> None:
    store = BiTemporalMemoryStore()
    secret_text = "ULTRA_SENSITIVE_LAUNCH_CODE_987654"
    consolidation_text = "NIGHTLY_CONSOLIDATION_INTERNAL_NOTE_42"

    store.ingest(
        "vault.code",
        secret_text,
        acl=_acl(
            owner_id="alice",
            tenant_or_scope="owner_private",
            classification="SECRET",
            allowed_principals=frozenset({"security-agent"}),
            allowed_purposes=frozenset({"audit"}),
        ),
        valid_from=_dt(2026, 1, 1),
        ingested_at=_dt(2026, 1, 1),
    )
    store.ingest(
        "ops.note",
        consolidation_text,
        acl=_acl(
            owner_id="alice",
            tenant_or_scope="workspace",
            classification="INTERNAL",
            allowed_principals=frozenset({"alice", "agent-a"}),
            allowed_purposes=frozenset({"nightly_consolidation"}),
        ),
        valid_from=_dt(2026, 1, 1),
        ingested_at=_dt(2026, 1, 1),
    )

    now = _dt(2026, 1, 15)

    # 1. Insufficient clearance: SECRET vs INTERNAL
    low_clearance = store.query_at(
        valid_at=now,
        known_at=now,
        caller_principal="security-agent",
        caller_clearance="INTERNAL",
        purpose="audit",
        fact_key="vault.code",
    )
    assert low_clearance.returned == 0
    assert low_clearance.denied_by_acl == 1
    assert low_clearance.denial_reasons == {"insufficient_clearance": 1}
    assert secret_text not in low_clearance.model_dump_json()

    # 2. Wrong principal (even with SECRET clearance and allowed purpose)
    wrong_principal = store.query_at(
        valid_at=now,
        known_at=now,
        caller_principal="mallory",
        caller_clearance="SECRET",
        purpose="audit",
        fact_key="vault.code",
    )
    assert wrong_principal.returned == 0
    assert wrong_principal.denied_by_acl == 1
    assert wrong_principal.denial_reasons == {"principal_not_allowed": 1}
    assert secret_text not in wrong_principal.model_dump_json()

    # 3. Owner principal without explicit owner_clearance flag is denied if not listed
    owner_without_flag = store.query_at(
        valid_at=now,
        known_at=now,
        caller_principal="alice",
        caller_clearance="SECRET",
        purpose="audit",
        fact_key="vault.code",
    )
    assert owner_without_flag.returned == 0
    assert owner_without_flag.denied_by_acl == 1

    # 4. Owner principal WITH explicit owner_clearance=True succeeds (clearance & purpose still checked)
    owner_with_flag = store.query_at(
        valid_at=now,
        known_at=now,
        caller_principal="alice",
        caller_clearance="SECRET",
        purpose="audit",
        fact_key="vault.code",
        owner_clearance=True,
    )
    assert owner_with_flag.returned == 1
    assert owner_with_flag.records[0].content == secret_text

    # 5. Disallowed purpose: chat vs nightly_consolidation
    wrong_purpose = store.query_at(
        valid_at=now,
        known_at=now,
        caller_principal="agent-a",
        caller_clearance="INTERNAL",
        purpose="chat",
        fact_key="ops.note",
    )
    assert wrong_purpose.returned == 0
    assert wrong_purpose.denied_by_acl == 1
    assert wrong_purpose.denial_reasons == {"purpose_not_allowed": 1}
    assert consolidation_text not in wrong_purpose.model_dump_json()

    # 6. Allowed purpose succeeds
    right_purpose = store.query_at(
        valid_at=now,
        known_at=now,
        caller_principal="agent-a",
        caller_clearance="INTERNAL",
        purpose="nightly_consolidation",
        fact_key="ops.note",
    )
    assert right_purpose.returned == 1
    assert right_purpose.records[0].content == consolidation_text

    # 7. Malformed caller clearance fails closed
    bad_clearance = store.query_at(
        valid_at=now,
        known_at=now,
        caller_principal="security-agent",
        caller_clearance="TOP_SECRET_UNKNOWN",
        purpose="audit",
        fact_key="vault.code",
    )
    assert bad_clearance.returned == 0
    assert bad_clearance.denied_by_acl == 1
    assert bad_clearance.denial_reasons == {"invalid_caller_clearance": 1}
    assert secret_text not in bad_clearance.model_dump_json()

    # 8. history() strictly omits denied records
    assert (
        store.history(
            "vault.code",
            caller_principal="agent-a",
            caller_clearance="INTERNAL",
            purpose="chat",
        )
        == []
    )
    assert len(
        store.history(
            "vault.code",
            caller_principal="security-agent",
            caller_clearance="SECRET",
            purpose="audit",
        )
    ) == 1


def test_malformed_acl_in_memory_and_sqlite_fails_closed(tmp_path: Path) -> None:
    # Part A: tampered in-memory record using model_construct bypassing Pydantic
    store = BiTemporalMemoryStore()
    sensitive = "SHOULD_NEVER_LEAK_MALFORMED_ACL"
    tampered = BiTemporalRecord.model_construct(
        record_id="bad-1",
        fact_key="secret.key",
        version=1,
        supersedes_id=None,
        superseded_by_id=None,
        valid_from=_dt(2026, 1, 1),
        valid_to=None,
        ingested_at=_dt(2026, 1, 1),
        invalidated_at=None,
        content=sensitive,
        metadata={},
        source_ref="tampered",
        confidence=1.0,
        acl={"owner_id": "owner"},  # malformed dict instead of RetrievalACL
        retracted=False,
        retraction_reason=None,
        retracted_by=None,
    )
    store._entries["bad-1"] = _StoredEntry(
        record_id="bad-1", fact_key="secret.key", record=tampered, malformed=False
    )
    store._entry_order.append("bad-1")

    res = store.query_at(
        valid_at=_dt(2026, 1, 10),
        known_at=_dt(2026, 1, 10),
        caller_principal="owner",
        caller_clearance="SECRET",
        purpose="audit",
        scope_filter="workspace",
    )
    assert res.returned == 0
    assert res.denied_by_acl == 1
    assert res.denial_reasons == {"malformed_acl": 1}
    assert sensitive not in res.model_dump_json()

    # Part B: tampered SQLite row with missing/invalid ACL fields
    db_path = tmp_path / "tampered.sqlite3"
    with BiTemporalMemoryStore(db_path) as s1:
        rec = s1.ingest(
            "secret.key",
            sensitive,
            acl=_acl(classification="SECRET"),
            valid_from=_dt(2026, 1, 1),
            ingested_at=_dt(2026, 1, 1),
        )
    conn = sqlite3.connect(str(db_path))
    row = conn.execute("SELECT payload FROM bitemporal_records WHERE record_id = ?", (rec.record_id,)).fetchone()
    corrupted = json.loads(row[0])
    corrupted["acl"]["classification"] = "CORRUPT_LEVEL"
    conn.execute(
        "UPDATE bitemporal_records SET payload = ? WHERE record_id = ?",
        (json.dumps(corrupted), rec.record_id),
    )
    conn.commit()
    conn.close()

    with BiTemporalMemoryStore(db_path) as s2:
        res2 = s2.query_at(
            valid_at=_dt(2026, 1, 10),
            known_at=_dt(2026, 1, 10),
            caller_principal="owner",
            caller_clearance="SECRET",
            purpose="audit",
        )
        assert res2.returned == 0
        assert res2.denied_by_acl == 1
        assert res2.denial_reasons == {"malformed_acl": 1}
        assert sensitive not in res2.model_dump_json()
        assert (
            s2.history(
                "secret.key",
                caller_principal="owner",
                caller_clearance="SECRET",
                purpose="audit",
            )
            == []
        )


def test_acl_rejects_bare_string_principals_and_purposes() -> None:
    with pytest.raises(Exception):
        RetrievalACL(
            owner_id="owner",
            tenant_or_scope="workspace",
            classification="INTERNAL",
            allowed_principals="owner",  # type: ignore[arg-type]
            allowed_purposes=frozenset({"chat"}),
        )
    with pytest.raises(Exception):
        RetrievalACL(
            owner_id="owner",
            tenant_or_scope="workspace",
            classification="INTERNAL",
            allowed_principals=frozenset({"owner"}),
            allowed_purposes="chat",  # type: ignore[arg-type]
        )


def test_scope_isolation_prevents_cross_tenant_overwrite() -> None:
    store = BiTemporalMemoryStore()
    store.ingest(
        "project.lead",
        "alice",
        acl=_acl(tenant_or_scope="project:alpha"),
        valid_from=_dt(2026, 1, 1),
        ingested_at=_dt(2026, 1, 1),
    )
    store.ingest(
        "project.lead",
        "bob",
        acl=_acl(tenant_or_scope="project:beta"),
        valid_from=_dt(2026, 1, 1),
        ingested_at=_dt(2026, 1, 5),
    )

    alpha = store.query_at(
        valid_at=_dt(2026, 1, 10),
        known_at=_dt(2026, 1, 10),
        caller_principal="owner",
        caller_clearance="INTERNAL",
        purpose="chat",
        scope_filter="project:alpha",
        fact_key="project.lead",
    )
    assert alpha.returned == 1
    assert alpha.filtered_by_scope == 1
    assert [r.content for r in alpha.records] == ["alice"]

    beta = store.query_at(
        valid_at=_dt(2026, 1, 10),
        known_at=_dt(2026, 1, 10),
        caller_principal="owner",
        caller_clearance="INTERNAL",
        purpose="chat",
        scope_filter="project:beta",
        fact_key="project.lead",
    )
    assert beta.returned == 1
    assert beta.filtered_by_scope == 1
    assert [r.content for r in beta.records] == ["bob"]


@pytest.mark.parametrize("filename", ["memory.sqlite3", "memory.json"])
def test_persistence_round_trip(tmp_path: Path, filename: str) -> None:
    path = tmp_path / filename
    acl = _acl(
        classification="PRIVATE",
        allowed_principals=frozenset({"owner", "agent-p"}),
        allowed_purposes=frozenset({"operator", "audit"}),
    )

    with BiTemporalMemoryStore(path) as writer:
        assert writer.is_persistent is True
        v1 = writer.ingest(
            "api.endpoint",
            "https://v1.example.invalid",
            acl=acl,
            valid_from=_dt(2026, 1, 1),
            ingested_at=_dt(2026, 1, 1),
            metadata={"env": "staging"},
            source_ref="cfg:1",
            confidence=0.9,
        )
        v2 = writer.ingest(
            "api.endpoint",
            "https://v2.example.invalid",
            acl=acl,
            valid_from=_dt(2026, 2, 1),
            ingested_at=_dt(2026, 2, 1),
            metadata={"env": "prod"},
            source_ref="cfg:2",
            confidence=1.0,
        )
        writer.retract(
            "api.endpoint",
            as_of=_dt(2026, 3, 1),
            reason="migrated",
            actor="owner",
            retracted_at=_dt(2026, 3, 2),
        )

    assert path.exists()

    with BiTemporalMemoryStore(path) as reader:
        # Before v2
        r1 = reader.query_at(
            valid_at=_dt(2026, 1, 15),
            known_at=_dt(2026, 1, 15),
            caller_principal="agent-p",
            caller_clearance="PRIVATE",
            purpose="operator",
        )
        assert [r.content for r in r1.records] == ["https://v1.example.invalid"]

        # During v2
        r2 = reader.query_at(
            valid_at=_dt(2026, 2, 15),
            known_at=_dt(2026, 3, 10),
            caller_principal="agent-p",
            caller_clearance="PRIVATE",
            purpose="operator",
        )
        assert [r.content for r in r2.records] == ["https://v2.example.invalid"]

        # After retraction
        r3 = reader.query_at(
            valid_at=_dt(2026, 3, 15),
            known_at=_dt(2026, 3, 10),
            caller_principal="agent-p",
            caller_clearance="PRIVATE",
            purpose="operator",
        )
        assert r3.returned == 0

        # ACL still enforced after reload
        denied = reader.query_at(
            valid_at=_dt(2026, 2, 15),
            known_at=_dt(2026, 3, 10),
            caller_principal="agent-p",
            caller_clearance="INTERNAL",
            purpose="operator",
        )
        assert denied.returned == 0
        assert denied.denied_by_acl == 1

        chain = reader.history(
            "api.endpoint",
            caller_principal="owner",
            caller_clearance="PRIVATE",
            purpose="audit",
        )
        assert [c.record_id for c in chain] == [v1.record_id, v2.record_id]
        assert chain[1].retracted is True
        assert chain[1].retraction_reason == "migrated"


def test_thread_safe_concurrent_ingest_and_query(tmp_path: Path) -> None:
    store = BiTemporalMemoryStore(tmp_path / "concurrent.sqlite3")
    acl = _acl()
    errors: list[Exception] = []
    base = _dt(2026, 1, 1)

    def worker(idx: int) -> None:
        try:
            ts = base + timedelta(minutes=idx)
            store.ingest(f"metric.{idx % 3}", f"val-{idx}", acl=acl, valid_from=ts, ingested_at=ts)
            store.query_at(
                valid_at=ts,
                known_at=ts,
                caller_principal="agent-a",
                caller_clearance="INTERNAL",
                purpose="chat",
            )
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(18)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    store.close()
    assert errors == []
