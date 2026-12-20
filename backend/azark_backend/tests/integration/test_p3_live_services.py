"""Opt-in live-service and host-isolation checks for Phase 3 integrations."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import pytest
from core.llm.gpu_arbiter import Priority, UnifiedGPUGovernor
from core.memory.bitemporal_graph import (
    BiTemporalFact,
    BiTemporalGraphStore,
    CypherQueryBuilder,
    Neo4jFactBackend,
    SQLiteFactBackend,
)
from core.memory.database_config import postgres_dsn_from_env
from core.operator.durable_queue import MISSION_EVENTS_CHANNEL, PostgresMissionStore
from core.operator.mission_runner import MissionSpec
from core.operator.mission_worker import WorkerTaskRecord

pytestmark = pytest.mark.skipif(
    os.getenv("AZARK_RUN_LIVE_INTEGRATION") != "1",
    reason="opt-in live service integration suite",
)

_AZARK_BACKEND = Path(__file__).resolve().parents[2]
_POSTGRES_HOST = "127.0.0.1"
_POSTGRES_PORT = 15432
_NEO4J_URI = "bolt://127.0.0.1:17687"
_QDRANT_URL = "http://127.0.0.1:16333"


@pytest.fixture(scope="session", autouse=True)
def _load_live_environment() -> None:
    from dotenv import load_dotenv

    load_dotenv(_AZARK_BACKEND / ".env", override=False)


def _postgres_dsn_for_live_host() -> str:
    configured = postgres_dsn_from_env()
    parsed = urlsplit(configured)
    if not parsed.scheme.startswith("postgres"):
        raise RuntimeError("PostgreSQL configuration must use a PostgreSQL URL.")
    user_info, separator, _host = parsed.netloc.rpartition("@")
    host_port = f"{_POSTGRES_HOST}:{_POSTGRES_PORT}"
    netloc = f"{user_info}{separator}{host_port}" if separator else host_port
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _task_record(task_id: str) -> WorkerTaskRecord:
    return WorkerTaskRecord(
        id=task_id,
        spec=MissionSpec(
            goal=f"isolated live integration task {task_id}",
            target_file=f"{task_id}.txt",
            dry_run=True,
        ),
    )


async def _insert_task(store: PostgresMissionStore, task_id: str) -> None:
    assert store.pool is not None
    async with store.pool.acquire() as conn:
        await store._upsert_task(conn, _task_record(task_id))


async def _delete_test_tasks(store: PostgresMissionStore, task_ids: list[str]) -> None:
    if not task_ids or store.pool is None:
        return
    async with store.pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM azark_mission_checkpoints WHERE task_id = ANY($1::varchar[])",
            task_ids,
        )
        await conn.execute(
            "DELETE FROM azark_missions WHERE task_id = ANY($1::varchar[])",
            task_ids,
        )


async def _remove_listener_callbacks(store: PostgresMissionStore) -> None:
    conn = store._listener_conn
    listeners = getattr(conn, "_listeners", {}) if conn is not None else {}
    callbacks = tuple(listeners.get(MISSION_EVENTS_CHANNEL, ()))
    for callback in callbacks:
        callback = getattr(callback, "cb", callback)
        await conn.remove_listener(MISSION_EVENTS_CHANNEL, callback)


@asynccontextmanager
async def _isolated_postgres_stores(count: int):
    import asyncpg

    dsn = _postgres_dsn_for_live_host()
    schema = f"p3_live_test_{uuid4().hex}"
    schema_created = False
    stores: list[PostgresMissionStore] = []
    try:
        admin = await asyncpg.connect(dsn=dsn, timeout=5.0)
        try:
            await admin.execute(f'CREATE SCHEMA "{schema}"')
            schema_created = True
        finally:
            await admin.close()
        for _ in range(count):
            pool = await asyncpg.create_pool(
                dsn=dsn,
                min_size=1,
                max_size=5,
                timeout=5.0,
                server_settings={"search_path": schema},
            )
            store = PostgresMissionStore(dsn=dsn, pool=pool)
            stores.append(store)
            async with pool.acquire() as conn:
                await store.ensure_schema(conn)
        yield schema, stores
    finally:
        try:
            await asyncio.gather(*(store.disconnect() for store in stores))
        finally:
            if schema_created:
                cleanup = await asyncpg.connect(dsn=dsn, timeout=5.0)
                try:
                    await cleanup.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
                finally:
                    await cleanup.close()


@pytest.mark.asyncio
async def test_live_postgres_concurrent_atomic_claim_has_no_duplicates_or_losses():
    async with _isolated_postgres_stores(2) as (prefix, stores):
        assert stores[0].pool is not stores[1].pool
        task_ids = [f"{prefix}_task_{index}" for index in range(6)]
        for task_id in task_ids:
            await _insert_task(stores[0], task_id)

        async def claim_loop(store: PostgresMissionStore) -> list[str]:
            assert store.pool is not None
            claimed: list[str] = []
            while True:
                async with store.pool.acquire() as conn:
                    task_id = await store.claim_next_task(conn)
                if task_id is None:
                    return claimed
                claimed.append(task_id)

        worker_claims = await asyncio.gather(*(claim_loop(store) for store in stores))
        all_claims = [task_id for worker in worker_claims for task_id in worker]
        claim_counts = Counter(all_claims)
        assert set(all_claims) == set(task_ids)
        assert len(all_claims) == len(task_ids)
        assert all(count == 1 for count in claim_counts.values())
        print(
            "postgres_claims="
            f"{len(all_claims)} unique={len(claim_counts)} "
            f"per_worker={[len(items) for items in worker_claims]}"
        )
        await _delete_test_tasks(stores[0], task_ids)


@pytest.mark.asyncio
async def test_live_postgres_listen_notify_wakes_immediately():
    async with _isolated_postgres_stores(2) as (prefix, stores):
        listener, producer = stores
        task_id = f"{prefix}_notify"
        listener.safety_poll_seconds = 20.0
        waiter: asyncio.Task[bool] | None = None
        assert await listener.start_listening(), "PostgreSQL LISTEN registration failed."

        try:
            waiter = asyncio.create_task(listener.wait_for_wakeup(timeout=20.0))
            await asyncio.sleep(0.2)
            await _insert_task(producer, task_id)
            notification_started = time.perf_counter()
            assert producer.pool is not None
            async with producer.pool.acquire() as conn:
                assert await producer.notify_mission_event(
                    conn=conn,
                    task_id=task_id,
                    payload=prefix,
                )
            assert await asyncio.wait_for(waiter, timeout=3.0)
            elapsed = time.perf_counter() - notification_started
            assert elapsed < 3.0
            print(f"postgres_listen_notify_latency_ms={elapsed * 1000:.1f}")
        finally:
            if waiter is not None and not waiter.done():
                waiter.cancel()
                with suppress(asyncio.CancelledError):
                    await waiter
            await _delete_test_tasks(producer, [task_id])
            await _remove_listener_callbacks(listener)
            await listener.stop_listening()


def _fact(scope: str, fact_id: str) -> BiTemporalFact:
    return BiTemporalFact(
        fact_id=fact_id,
        subject=f"{scope}:subject",
        predicate="verified_for",
        object_value=f"{scope}:value",
        valid_from=datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC),
        created_at=datetime(2025, 6, 7, 8, 9, 10, tzinfo=UTC),
        source_origin="p3_live_integration",
        trust_tier="UNTRUSTED_EXTERNAL",
        owner_id=f"{scope}:owner",
        project_scope=scope,
        data_class="D1",
    )


def _assert_fact_round_trip(
    store: BiTemporalGraphStore,
    fact: BiTemporalFact,
) -> None:
    matches = store.query_facts(
        project_scope=fact.project_scope,
        as_of=datetime(2024, 2, 1, tzinfo=UTC),
        system_as_of=datetime(2025, 7, 1, tzinfo=UTC),
        subject=fact.subject,
    )
    assert len(matches) == 1
    assert matches[0].fact_id == fact.fact_id
    assert matches[0].valid_from == fact.valid_from
    assert matches[0].created_at == fact.created_at
    assert store.query_facts(
        project_scope=fact.project_scope,
        as_of=datetime(2024, 1, 1, tzinfo=UTC),
        system_as_of=datetime(2025, 7, 1, tzinfo=UTC),
        subject=fact.subject,
    ) == []
    assert store.query_facts(
        project_scope=fact.project_scope,
        as_of=datetime(2024, 2, 1, tzinfo=UTC),
        system_as_of=datetime(2025, 6, 1, tzinfo=UTC),
        subject=fact.subject,
    ) == []


def _assert_neo4j_fact_round_trip(driver, fact: BiTemporalFact) -> None:
    # Keep this storage probe independent of Neo4j's DateTime-to-Pydantic decoder.
    def query(as_of: datetime, system_as_of: datetime):
        records, _summary, _keys = driver.execute_query(
            CypherQueryBuilder.QUERY,
            parameters_={
                "project_scope": fact.project_scope,
                "as_of": as_of,
                "system_as_of": system_as_of,
                "subject": fact.subject,
            },
        )
        return [record["fact"] for record in records]

    matches = query(
        datetime(2024, 2, 1, tzinfo=UTC),
        datetime(2025, 7, 1, tzinfo=UTC),
    )
    assert len(matches) == 1
    values = dict(matches[0])
    valid_from = values["valid_from"]
    created_at = values["created_at"]
    if callable(getattr(valid_from, "to_native", None)):
        valid_from = valid_from.to_native()
    if callable(getattr(created_at, "to_native", None)):
        created_at = created_at.to_native()
    assert values["fact_id"] == fact.fact_id
    assert valid_from == fact.valid_from
    assert created_at == fact.created_at
    assert query(datetime(2024, 1, 1, tzinfo=UTC), datetime(2025, 7, 1, tzinfo=UTC)) == []
    assert query(datetime(2024, 2, 1, tzinfo=UTC), datetime(2025, 6, 1, tzinfo=UTC)) == []


def test_live_sqlite_bitemporal_fact_survives_fresh_store_instance(tmp_path: Path):
    scope = f"p3_live_test_{uuid4().hex}"
    fact = _fact(scope, f"{scope}:fact")
    db_path = tmp_path / "live_bitemporal.sqlite3"

    first_store = BiTemporalGraphStore(SQLiteFactBackend(db_path))
    try:
        first_store.insert_fact(fact)
    finally:
        first_store.close()

    restarted_store = BiTemporalGraphStore(SQLiteFactBackend(db_path))
    try:
        assert restarted_store.backend_mode == "sqlite"
        _assert_fact_round_trip(restarted_store, fact)
    finally:
        restarted_store.close()
    print("bitemporal_sqlite_restart=verified")


def _neo4j_auth() -> tuple[str, str] | None:
    user = (
        os.getenv("AZARK_NEO4J_USER")
        or os.getenv("NEO4J_USER")
        or os.getenv("NEO4J_USERNAME")
        or ""
    ).strip()
    password = os.getenv("AZARK_NEO4J_PASSWORD") or os.getenv("NEO4J_PASSWORD") or ""
    auth_value = os.getenv("NEO4J_AUTH", "").strip()
    if auth_value.casefold() == "none":
        return None
    if auth_value and "/" in auth_value and not (user and password):
        auth_user, auth_password = auth_value.split("/", 1)
        if auth_user and auth_password:
            return auth_user, auth_password
    if user and password:
        return user, password
    if password:
        return "neo4j", password
    return None


def test_live_neo4j_bitemporal_fact_survives_fresh_store_instance():
    try:
        from neo4j import GraphDatabase
        from neo4j.exceptions import Neo4jError
    except ImportError:
        pytest.skip("Neo4j Python driver is unavailable.")

    auth = _neo4j_auth()
    driver = GraphDatabase.driver(_NEO4J_URI, auth=auth)
    try:
        try:
            driver.verify_connectivity()
        except Neo4jError as exc:
            if auth is None:
                pytest.skip("Neo4j authentication is required but no credentials are configured.")
            pytest.fail(f"Neo4j connectivity failed ({type(exc).__name__}).")

        scope = f"p3_live_test_{uuid4().hex}"
        fact = _fact(scope, f"{scope}:fact")
        first_store = BiTemporalGraphStore(Neo4jFactBackend(driver))
        restarted_store: BiTemporalGraphStore | None = None
        try:
            first_store.insert_fact(fact)
            first_store.close()
            restarted_store = BiTemporalGraphStore(Neo4jFactBackend(driver))
            assert restarted_store.backend_mode == "neo4j"
            _assert_neo4j_fact_round_trip(driver, fact)
        finally:
            if restarted_store is not None:
                restarted_store.close()
            driver.execute_query(
                "MATCH (fact:MemoryFact {fact_id: $fact_id}) DETACH DELETE fact",
                parameters_={"fact_id": fact.fact_id},
            )
        print("bitemporal_neo4j_restart=verified")
    finally:
        driver.close()


def test_live_qdrant_is_reachable_and_isolated_collection_round_trips():
    try:
        from qdrant_client import QdrantClient, models
    except ImportError:
        pytest.skip("Qdrant Python client is unavailable.")

    prefix = f"p3_live_test_{uuid4().hex}"
    collection_name = prefix
    point_id = str(uuid4())
    vector = [0.125, 0.25, 0.5, 1.0]
    client = QdrantClient(url=_QDRANT_URL, timeout=10.0)
    created = False
    try:
        client.get_collections()
        client.create_collection(
            collection_name=collection_name,
            vectors_config=models.VectorParams(size=len(vector), distance=models.Distance.COSINE),
        )
        created = True
        client.upsert(
            collection_name=collection_name,
            points=[
                models.PointStruct(
                    id=point_id,
                    vector=vector,
                    payload={"test_prefix": prefix},
                )
            ],
            wait=True,
        )
        response = client.query_points(
            collection_name=collection_name,
            query=vector,
            limit=1,
            with_payload=True,
        )
        assert len(response.points) == 1
        assert str(response.points[0].id) == point_id
        assert response.points[0].payload == {"test_prefix": prefix}
        print("qdrant_collection_round_trip=verified")
    finally:
        if created:
            client.delete_collection(collection_name=collection_name)
        client.close()


def _cross_process_lock_probe(lock_path: Path, *, timeout_s: float) -> str:
    script = """
import sys
from core.llm.gpu_arbiter import GPULockTimeoutError, Priority, UnifiedGPUGovernor
governor = UnifiedGPUGovernor(lock_path=sys.argv[1], poll_s=0.01)
try:
    lease = governor.acquire_sync_lease(
        Priority.P2_MISSION, "p3-live-child", "general", timeout_s=float(sys.argv[2])
    )
except GPULockTimeoutError:
    print("blocked")
else:
    lease.release()
    print("acquired")
"""
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(_AZARK_BACKEND), existing_pythonpath) if part
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(lock_path), str(timeout_s)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10.0,
        env=env,
    )
    assert result.returncode == 0, f"GPU lock child probe failed ({result.returncode})."
    return result.stdout.strip()


def test_live_host_hardware_gpu_lock_and_kernel_sandbox_probe(tmp_path: Path):
    lock_path = tmp_path / "p3_live_test_gpu.lock"
    governor = UnifiedGPUGovernor(lock_path=lock_path, poll_s=0.01)
    lease = governor.acquire_sync_lease(
        Priority.P2_MISSION,
        "p3-live-parent",
        "general",
        timeout_s=3.0,
    )
    try:
        assert _cross_process_lock_probe(lock_path, timeout_s=0.2) == "blocked"
    finally:
        lease.release()
    assert _cross_process_lock_probe(lock_path, timeout_s=3.0) == "acquired"

    gpu_name = "unavailable"
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        probe = subprocess.run(
            [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if probe.returncode == 0 and probe.stdout.strip():
            gpu_name = probe.stdout.strip().splitlines()[0][:160]

    bwrap = shutil.which("bwrap")
    sandbox_result = "unavailable"
    if bwrap:
        host_netns_inode = str(os.stat("/proc/self/ns/net").st_ino)
        readonly_probe = f"/tmp/p3_live_test_{uuid4().hex}"
        sandbox_script = (
            "test -r /etc/os-release || exit 10; "
            f"touch {readonly_probe} 2>/dev/null && exit 11; "
            'test "$(stat -Lc "%i" /proc/self/ns/net)" != "$P3_HOST_NETNS_INODE" '
            "|| exit 12; "
            "printf isolated"
        )
        result = subprocess.run(
            [
                bwrap,
                "--ro-bind",
                "/",
                "/",
                "--unshare-net",
                "--setenv",
                "P3_HOST_NETNS_INODE",
                host_netns_inode,
                "--",
                "/bin/sh",
                "-c",
                sandbox_script,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        assert result.returncode == 0, (
            f"Installed bwrap did not provide read-only/network isolation "
            f"(exit {result.returncode})."
        )
        assert result.stdout.strip() == "isolated"
        sandbox_result = "verified"

    cpu_count = os.cpu_count() or 0
    assert cpu_count > 0
    print(
        f"host_cpu_count={cpu_count} gpu={gpu_name} "
        f"bwrap={sandbox_result} cross_process_gpu_lock=verified"
    )
