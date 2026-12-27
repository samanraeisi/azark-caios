from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.v1.distillation_router import router as distillation_router
from core.distillation.collector import RejectionSampler, TraceCollector
from core.distillation.harvester import TeacherHarvester
from core.distillation.schemas import DistillationDomain, DistillationTrace
from core.distillation.store import DistillationStore


PERSIAN_ANSWER = "این یک پاسخ فارسی طبیعی برای توضیح مسئله و راهکار پیشنهادی است."
TOOL_JSON_ANSWER = '{"tool":"workspace_list","arguments":{"path":"."}}'
CODE_DEBUG_ANSWER = (
    "Diagnosis: the parser receives an empty record in `core/memory/manager.py`. "
    "Verify the fix with pytest tests/core/test_memory_engine.py."
)


@pytest.mark.asyncio
async def test_trace_collector_redacts_secrets_and_removes_think_blocks(tmp_path):
    store = DistillationStore(
        sqlite_path=tmp_path / "distillation.sqlite3",
        export_dir=tmp_path / "exports",
    )
    await store.connect()
    collector = TraceCollector(store)
    trace = await collector.collect(
        DistillationDomain.PERSIAN_CHAT,
        "پرسش فارسی با api_key=prompt-secret-value",
        f"<think>hidden internal reasoning</think>{PERSIAN_ANSWER} Bearer abcdefghijklmnop",
    )
    await store.disconnect()

    assert trace.accepted is True
    assert "prompt-secret-value" not in trace.prompt
    assert "hidden internal reasoning" not in trace.response
    assert "Bearer abcdefghijklmnop" not in trace.response
    assert "api_key=[REDACTED]" in trace.prompt
    assert trace.metadata["owner_review_status"] == "pending_owner_review"


def test_rejection_sampler_enforces_all_domain_contracts():
    sampler = RejectionSampler()
    persian = sampler.evaluate(DistillationDomain.PERSIAN_CHAT, PERSIAN_ANSWER)
    weak_persian = sampler.evaluate(
        DistillationDomain.PERSIAN_CHAT,
        "This answer is mostly English, این بخش کوتاه فارسی.",
    )
    valid_tool = sampler.evaluate(
        DistillationDomain.TOOL_JSON,
        TOOL_JSON_ANSWER,
        {"expected_tool": "workspace_list", "expected_arguments": ["path"]},
    )
    invalid_tool = sampler.evaluate(
        DistillationDomain.TOOL_JSON,
        '{"tool":"workspace_list","arguments":[]}',
    )
    valid_diagnosis = sampler.evaluate(DistillationDomain.CODE_DEBUG, CODE_DEBUG_ANSWER)
    invalid_diagnosis = sampler.evaluate(
        DistillationDomain.CODE_DEBUG,
        "Diagnosis: investigate this later.",
    )

    assert persian.accepted and persian.metrics["fa_chars"] >= 16
    assert not weak_persian.accepted
    assert valid_tool.accepted
    assert not invalid_tool.accepted
    assert valid_diagnosis.accepted
    assert not invalid_diagnosis.accepted


@pytest.mark.asyncio
async def test_sqlite_trace_persistence_and_chatml_export_survive_reopen(tmp_path):
    database_path = tmp_path / "distillation.sqlite3"
    export_path = tmp_path / "exports"
    store = DistillationStore(sqlite_path=database_path, export_dir=export_path)
    await store.connect()
    collector = TraceCollector(store)
    accepted = await collector.collect(DistillationDomain.PERSIAN_CHAT, "پرسش فارسی", PERSIAN_ANSWER)
    rejected = await collector.collect(
        DistillationDomain.TOOL_JSON,
        "Produce a JSON tool call.",
        '{"tool":"workspace_list","arguments":[]}',
    )
    await store.disconnect()

    reopened = DistillationStore(sqlite_path=database_path, export_dir=export_path)
    await reopened.connect()
    traces = await reopened.query_traces(limit=10, accepted_only=False)
    stats = await reopened.get_statistics()
    with pytest.raises(ValueError, match="owner-approved"):
        await reopened.export_chatml_jsonl(domain="persian_chat", min_quality=0.7)
    path, exported_count = await reopened.export_chatml_jsonl(
        domain="persian_chat",
        min_quality=0.7,
        include_unreviewed=True,
    )
    await reopened.disconnect()

    assert {trace.trace_id for trace in traces} == {accepted.trace_id, rejected.trace_id}
    assert stats["total_traces"] == 2
    assert stats["accepted_traces"] == 1
    assert stats["rejected_traces"] == 1
    assert stats["by_domain"]["persian_chat"] == 1
    assert exported_count == 1
    assert path.parent == export_path.resolve()
    assert path.is_file()
    exported = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert [message["role"] for message in exported["messages"]] == ["user", "assistant"]
    assert exported["metadata"]["trace_id"] == str(accepted.trace_id)
    assert exported["metadata"]["owner_review_status"] == "pending_owner_review"


@pytest.mark.asyncio
async def test_chatml_export_deduplicates_by_quality_and_most_recent_tie_break(tmp_path):
    store = DistillationStore(
        sqlite_path=tmp_path / "distillation.sqlite3",
        export_dir=tmp_path / "exports",
    )
    await store.connect()
    now = datetime.now(timezone.utc)
    duplicates = [
        DistillationTrace(
            domain=DistillationDomain.TOOL_JSON,
            prompt="Return a workspace_list tool call.",
            response=TOOL_JSON_ANSWER,
            accepted=True,
            quality_score=0.9,
            created_at=now - timedelta(days=3),
            metadata={"owner_review_status": "approved_for_training"},
        ),
        DistillationTrace(
            domain=DistillationDomain.TOOL_JSON,
            prompt="Return a workspace_list tool call.",
            response=TOOL_JSON_ANSWER,
            accepted=True,
            quality_score=0.95,
            created_at=now - timedelta(days=2),
            metadata={"owner_review_status": "approved_for_training"},
        ),
        DistillationTrace(
            domain=DistillationDomain.TOOL_JSON,
            prompt="Return a workspace_list tool call.",
            response=TOOL_JSON_ANSWER,
            accepted=True,
            quality_score=0.95,
            created_at=now - timedelta(days=1),
            metadata={"owner_review_status": "approved_for_training"},
        ),
        DistillationTrace(
            domain=DistillationDomain.TOOL_JSON,
            prompt="Return a workspace_list tool call.",
            response=TOOL_JSON_ANSWER,
            accepted=True,
            quality_score=0.8,
            created_at=now,
            metadata={"owner_review_status": "approved_for_training"},
        ),
    ]
    for trace in duplicates:
        await store.store_trace(trace)

    path, exported_count = await store.export_chatml_jsonl(domain="tool_json")
    await store.disconnect()

    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert exported_count == 1
    assert len(records) == 1
    assert records[0]["metadata"]["quality_score"] == 0.95
    assert records[0]["metadata"]["trace_id"] == str(duplicates[2].trace_id)


@pytest.mark.asyncio
async def test_empty_chatml_export_does_not_create_an_empty_file(tmp_path):
    export_dir = tmp_path / "exports"
    store = DistillationStore(
        sqlite_path=tmp_path / "distillation.sqlite3",
        export_dir=export_dir,
    )
    await store.connect()
    try:
        with pytest.raises(ValueError, match="No accepted distillation traces"):
            await store.export_chatml_jsonl()
    finally:
        await store.disconnect()

    assert not list(export_dir.glob("chatml-*.jsonl"))


@pytest.mark.asyncio
async def test_postgres_trace_persistence_when_test_database_is_configured():
    dsn = os.getenv("AZARK_TEST_POSTGRES_URL")
    if not dsn:
        pytest.skip("Set AZARK_TEST_POSTGRES_URL to run the live PostgreSQL persistence test.")

    store = DistillationStore(dsn=dsn)
    await store.connect()
    collector = TraceCollector(store)
    trace = await collector.collect(
        DistillationDomain.CODE_DEBUG,
        "Diagnose a test failure in core/memory/manager.py.",
        CODE_DEBUG_ANSWER,
    )
    threaded_trace = DistillationTrace(
        domain=DistillationDomain.PERSIAN_CHAT,
        prompt="پرسش فارسی برای ذخیره در نخ worker",
        response=PERSIAN_ANSWER,
        accepted=True,
        quality_score=0.9,
    )
    scheduled = await asyncio.to_thread(store.store_trace_nonblocking, threaded_trace)
    assert scheduled is True
    async with asyncio.timeout(5):
        while True:
            found = await store.query_traces(
                limit=20,
                accepted_only=False,
                domain=DistillationDomain.PERSIAN_CHAT.value,
            )
            if any(item.trace_id == threaded_trace.trace_id for item in found):
                break
            await asyncio.sleep(0.05)
    persisted = await store.query_traces(
        limit=10,
        accepted_only=False,
        domain=DistillationDomain.CODE_DEBUG.value,
    )
    await store.disconnect()

    assert trace.accepted is True
    assert any(item.trace_id == trace.trace_id for item in persisted)


def test_distillation_routes_reject_missing_authentication(tmp_path):
    store = DistillationStore(
        sqlite_path=tmp_path / "distillation.sqlite3",
        export_dir=tmp_path / "exports",
    )
    asyncio.run(store.connect())
    app = FastAPI()
    app.state.distillation_store = store
    app.state.distillation_harvester = TeacherHarvester(store, thermal_wait_seconds=0)
    app.include_router(distillation_router)

    with TestClient(app) as client:
        status_response = client.get("/api/v1/distillation/status")
        harvest_response = client.post(
            "/api/v1/distillation/harvest",
            json={"domain": "persian_chat", "count": 1},
        )

    asyncio.run(store.disconnect())
    assert status_response.status_code == 401
    assert harvest_response.status_code == 401
