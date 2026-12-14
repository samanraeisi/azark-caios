import asyncio
import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api.v1.memory_router import router as memory_router
from core.memory.database_config import postgres_dsn_from_env
from core.memory.fallbacks import InMemoryEpisodicMemory
from core.memory.manager import build_episodic_record
from core.memory.promoter import ControlledMemoryPromoter, MemoryPromotionRecord
from core.memory.schemas import EpisodicRecord
from core.llm.rahc_schemas import ActionRisk, CognitiveComplexity, OperationalPath, ResourceState, TaskImpact
from core.llm.router import ModelRouter
from core.security.api_auth import (
    ENV_ADMIN_KEY,
    ENV_EDGE_TOKEN,
    ENV_OPERATOR_KEY,
    ENV_TENANT_ID,
    ENV_VIEWER_KEY,
    Role,
    require_role,
    validate_auth_configuration,
)
from nexus.domain.events import AzarkEvent

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKEND_ROOT = REPO_ROOT / "backend" / "azark_backend"


def _random_secret() -> str:
    return secrets.token_urlsafe(32)


def test_compose_uses_loopback_secrets_profiles_and_database_readiness():
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker Compose is required to parse the real Compose configuration.")

    env = {
        **os.environ,
        "POSTGRES_PASSWORD": _random_secret(),
        "NEO4J_PASSWORD": _random_secret(),
        "AZARK_VIEWER_KEY": _random_secret(),
        "AZARK_API_KEY": _random_secret(),
        "AZARK_ADMIN_KEY": _random_secret(),
        "EDGE_AUTH_TOKEN": _random_secret(),
    }
    result = subprocess.run(
        [
            docker,
            "compose",
            "--profile",
            "app",
            "-f",
            str(BACKEND_ROOT / "docker-compose.yml"),
            "config",
            "--format",
            "json",
        ],
        cwd=BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, "Docker Compose rejected the checked-in configuration."
    config = json.loads(result.stdout)
    services = config["services"]
    api_service = services["roadmap_os_brain"]

    for service in services.values():
        for port in service.get("ports", []):
            assert port["host_ip"] == "127.0.0.1"

    assert api_service["profiles"] == ["app"]
    assert api_service["environment"]["USE_DOCKER_DBS"] == "true"
    assert api_service["environment"]["AZARK_REQUIRE_PERSISTENT_STORES"] == "true"
    assert all(
        api_service["environment"][key]
        for key in ("AZARK_VIEWER_KEY", "AZARK_API_KEY", "AZARK_ADMIN_KEY", "EDGE_AUTH_TOKEN")
    )
    assert all(
        dependency["condition"] == "service_healthy"
        for dependency in api_service["depends_on"].values()
    )
    assert all("healthcheck" in services[name] for name in ("postgres", "redis", "qdrant", "neo4j"))


def test_api_authentication_returns_explicit_principal_and_tenant(monkeypatch):
    env_values = {
        ENV_VIEWER_KEY: _random_secret(),
        ENV_OPERATOR_KEY: _random_secret(),
        ENV_ADMIN_KEY: _random_secret(),
        ENV_EDGE_TOKEN: _random_secret(),
        ENV_TENANT_ID: "tenant-local-test",
        "AZARK_VIEWER_PRINCIPAL_ID": "viewer-test",
        "AZARK_OPERATOR_PRINCIPAL_ID": "operator-test",
        "AZARK_ADMIN_PRINCIPAL_ID": "admin-test",
    }
    for name, value in env_values.items():
        monkeypatch.setenv(name, value)
    validate_auth_configuration()

    app = FastAPI()

    @app.get("/identity")
    async def identity(principal=Depends(require_role(Role.READ))):
        return {
            "role": principal.role.name,
            "actor": principal.actor,
            "principal_id": principal.principal_id,
            "tenant_id": principal.tenant_id,
        }

    @app.get("/admin")
    async def admin_only(_principal=Depends(require_role(Role.ADMIN))):
        return {"authorized": True}

    app.include_router(memory_router)

    with TestClient(app) as client:
        assert client.get("/identity").status_code == 401
        viewer = client.get(
            "/identity",
            headers={"X-AZARK-API-KEY": env_values[ENV_VIEWER_KEY]},
        )
        assert viewer.status_code == 200
        assert viewer.json() == {
            "role": "READ",
            "actor": "viewer-test",
            "principal_id": "viewer-test",
            "tenant_id": "tenant-local-test",
        }
        assert client.get(
            "/admin",
            headers={"X-AZARK-API-KEY": env_values[ENV_VIEWER_KEY]},
        ).status_code == 403
        denied_promotion = client.post(
            "/api/v1/memory/inject",
            headers={"X-AZARK-API-KEY": env_values[ENV_OPERATOR_KEY]},
            json={
                "type": "SEMANTIC_VECTOR",
                "subject": "Private memory",
                "content": "This memory is not eligible for persistent promotion.",
                "sensitivity": "personal",
            },
        )
        assert denied_promotion.status_code == 403


def test_postgres_dsn_requires_explicit_credentials_and_escapes_password(monkeypatch):
    for name in ("POSTGRES_URL", "POSTGRES_HOST", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "POSTGRES_PORT"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="POSTGRES_HOST or POSTGRES_URL"):
        postgres_dsn_from_env()

    monkeypatch.setenv("POSTGRES_HOST", "postgres")
    monkeypatch.setenv("POSTGRES_USER", "azark_user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "db@pass:word")
    monkeypatch.setenv("POSTGRES_DB", "azark_db")
    monkeypatch.setenv("POSTGRES_PORT", "5432")
    assert postgres_dsn_from_env() == "postgresql://azark_user:db%40pass%3Aword@postgres:5432/azark_db"


def test_resource_router_without_governor_does_not_escalate_to_d3():
    router = ModelRouter()
    result = router.evaluate_task(
        complexity=CognitiveComplexity.HIGH,
        task_impact=TaskImpact.CRITICAL,
        action_risk=ActionRisk.LOW,
    )
    assert router._resolve_resource_state() == ResourceState.UNAVAILABLE
    assert result.resource_constraints == ResourceState.UNAVAILABLE
    assert result.selected_route != OperationalPath.D3_DEEP_WORKER


def test_event_memory_uses_event_identity_and_redacts_sensitive_content(monkeypatch):
    monkeypatch.setenv(ENV_TENANT_ID, "tenant-memory-test")
    event = AzarkEvent(
        type="task.completed",
        source="agent-real-17",
        trace_id=uuid4(),
        data={
            "agent_id": "agent-real-17",
            "session_id": "session-real-31",
            "importance_score": 0.63,
            "sensitivity": "personal",
            "response": "Completed with Authorization: Bearer abcdefghijklmnop1234",
        },
    )

    record = build_episodic_record(event)

    assert record.agent_id == "agent-real-17"
    assert record.session_id == "session-real-31"
    assert record.tenant_id == "tenant-memory-test"
    assert record.importance_score == 0.63
    assert record.sensitivity == "personal"
    assert "abcdefghijklmnop1234" not in record.content
    assert "azark-dev-01" not in record.agent_id


def test_local_memory_reads_are_scoped_to_the_configured_tenant():
    memory = InMemoryEpisodicMemory()
    asyncio.run(
        memory.store_event(
            EpisodicRecord(
                agent_id="agent-1",
                session_id="session-1",
                tenant_id="tenant-one",
                event_type="test",
                content="one",
            )
        )
    )
    asyncio.run(
        memory.store_event(
            EpisodicRecord(
                agent_id="agent-1",
                session_id="session-2",
                tenant_id="tenant-two",
                event_type="test",
                content="two",
            )
        )
    )

    records = asyncio.run(memory.get_recent_timeline_for_tenant("tenant-one"))
    assert [record.content for record in records] == ["one"]


def test_memory_promotion_ledger_and_rollback_are_tenant_scoped(tmp_path: Path):
    ledger_path = tmp_path / "promotion-ledger.json"
    records = [
        MemoryPromotionRecord(subject="One", content="one", tenant_id="tenant-one"),
        MemoryPromotionRecord(subject="Two", content="two", tenant_id="tenant-two"),
    ]
    ledger_path.write_text(
        json.dumps([record.model_dump(mode="json") for record in records]),
        encoding="utf-8",
    )
    promoter = ControlledMemoryPromoter(ledger_path=ledger_path)

    assert [record.subject for record in promoter.list_promotions(tenant_id="tenant-one")] == ["One"]
    with pytest.raises(KeyError):
        asyncio.run(promoter.rollback(records[1].promotion_id, tenant_id="tenant-one"))
    assert len(json.loads(ledger_path.read_text(encoding="utf-8"))) == 2


def test_sensitive_memory_cannot_be_promoted(tmp_path: Path):
    ledger_path = tmp_path / "promotion-ledger.json"
    promoter = ControlledMemoryPromoter(ledger_path=ledger_path)
    with pytest.raises(ValueError, match="Only public_reference or internal"):
        asyncio.run(
            promoter.promote(
                subject="Private",
                content="This content must not enter persistent semantic memory.",
                sensitivity="personal",
            )
        )
    assert not ledger_path.exists()


def test_launcher_has_scoped_process_shutdown_and_valid_shell_syntax():
    launcher = REPO_ROOT / "run_azark.sh"
    source = launcher.read_text(encoding="utf-8")
    assert "fuser -k" not in source
    assert "pkill -9 -f" not in source
    assert "docker ps --filter" not in source
    assert "docker stop" not in source
    syntax = subprocess.run(["bash", "-n", str(launcher)], capture_output=True, text=True, check=False)
    assert syntax.returncode == 0, "The launcher contains invalid Bash syntax."
