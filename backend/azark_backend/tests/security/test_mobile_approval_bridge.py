"""Offline tests for content-free mobile approval alerts and host allowlisting."""

from __future__ import annotations

from pathlib import Path

import pytest
from core.notifications import ntfy_notifier
from core.operator import mission_worker as mission_worker_module
from core.operator.mission_runner import MissionReport, MissionSpec
from core.operator.mission_worker import (
    STATE_PENDING_APPROVAL,
    MissionWorker,
)
from core.security.dns_rebinding import DNSRebindingGuardMiddleware
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _clean_mobile_env(monkeypatch):
    for name in (
        "AZARK_ALLOWED_HOSTS",
        "AZARK_ALLOWED_ORIGINS",
        "AZARK_NTFY_URL",
        "AZARK_NTFY_TOPIC",
        "AZARK_NTFY_TOKEN",
        "AZARK_MOBILE_CONSOLE_URL",
    ):
        monkeypatch.delenv(name, raising=False)


def _report(reason: str = "PolicyGate denied the mission.") -> MissionReport:
    return MissionReport(
        mission_id="msn-mobile-test",
        task_id="worker-task",
        branch="azark/mission-test",
        target_file="core/operator/example.py",
        model_name="test-model",
        status="blocked",
        reason=reason,
        dry_run=False,
        started_at_utc="2026-12-17T00:00:00+00:00",
        finished_at_utc="2026-12-17T00:00:01+00:00",
        total_elapsed_s=1.0,
    )


class _BlockedExecutor:
    def __init__(self, reason: str) -> None:
        self.reason = reason

    def __call__(self, _spec: MissionSpec) -> MissionReport:
        return _report(self.reason)


class _Observer:
    async def __call__(self) -> dict:
        return {"ok": True}


class _Response:
    def raise_for_status(self) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "expected_tier"),
    [
        ("PolicyGate denied the mission.", "Tier 2"),
        ("Founder Gate approval is required.", "Tier 3"),
    ],
)
async def test_worker_sends_only_content_free_approval_alert(
    tmp_path: Path, monkeypatch, reason: str, expected_tier: str
) -> None:
    monkeypatch.setenv("AZARK_NTFY_URL", "http://ntfy.invalid")
    monkeypatch.setenv("AZARK_NTFY_TOPIC", "approvals")
    monkeypatch.setenv("AZARK_NTFY_TOKEN", "test-publish-token")
    monkeypatch.setenv(
        "AZARK_MOBILE_CONSOLE_URL",
        "https://mobile.example.ts.net/?tab=overview&leak=SYNTHETIC_URL_SECRET",
    )
    captured: list[tuple[str, str, dict[str, str]]] = []

    class _Client:
        def __init__(self, **_kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, url: str, *, content: str, headers: dict[str, str]):
            captured.append((url, content, headers))
            return _Response()

    monkeypatch.setattr(ntfy_notifier.httpx, "AsyncClient", _Client)
    worker = MissionWorker(
        queue_path=tmp_path / "mission_queue.json",
        mission_executor=_BlockedExecutor(reason),
        observer_tick=_Observer(),
    )
    task = worker.enqueue(
        MissionSpec(
            goal="Review diff containing SYNTHETIC_PROMPT_SECRET=do-not-send",
            target_file="core/operator/example.py",
            constraints="Patch text: SYNTHETIC_DIFF_SECRET",
        )
    )

    await worker.tick_once()

    assert worker.get_task(task.id).state == STATE_PENDING_APPROVAL
    assert len(captured) == 1
    url, body, headers = captured[0]
    assert url == "http://ntfy.invalid/approvals"
    assert body.startswith(f"{expected_tier} | mission_id: msn-mobile-test | action_fingerprint: ")
    assert len(body.rsplit(" ", 1)[-1]) == 8
    assert headers["Actions"] == (
        "view,Open approval,"
        "https://mobile.example.ts.net/?tab=overview&approval=msn-mobile-test"
    )
    assert headers["Authorization"] == "Bearer test-publish-token"
    outbound = body + repr(headers)
    assert "SYNTHETIC_PROMPT_SECRET" not in outbound
    assert "SYNTHETIC_DIFF_SECRET" not in outbound
    assert "SYNTHETIC_URL_SECRET" not in outbound
    assert "/file/" not in outbound


@pytest.mark.asyncio
async def test_worker_keeps_pending_approval_durable_when_ntfy_fails(
    tmp_path: Path, monkeypatch
) -> None:
    async def _fail_notification(**_kwargs) -> bool:
        raise OSError("ntfy unavailable")

    monkeypatch.setattr(
        mission_worker_module, "notify_pending_approval", _fail_notification
    )
    worker = MissionWorker(
        queue_path=tmp_path / "mission_queue.json",
        mission_executor=_BlockedExecutor("PolicyGate denied the mission."),
        observer_tick=_Observer(),
    )
    task = worker.enqueue(
        MissionSpec(goal="Wait for approval.", target_file="core/operator/example.py")
    )

    result = await worker.tick_once()

    assert result["dispatched_state"] == STATE_PENDING_APPROVAL
    assert worker.get_task(task.id).state == STATE_PENDING_APPROVAL
    restarted = MissionWorker(queue_path=tmp_path / "mission_queue.json")
    assert restarted.get_task(task.id).state == STATE_PENDING_APPROVAL


def _guarded_client() -> TestClient:
    app = FastAPI()
    app.add_middleware(DNSRebindingGuardMiddleware)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    return TestClient(app, raise_server_exceptions=False)


def test_dns_guard_allows_exact_configured_tailscale_host(monkeypatch) -> None:
    monkeypatch.setenv("AZARK_ALLOWED_HOSTS", "laptop.tail12345.ts.net")
    response = _guarded_client().get(
        "/ping", headers={"Host": "laptop.tail12345.ts.net:8443"}
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}


@pytest.mark.parametrize(
    ("allowlist", "host"),
    [
        ("*", "attacker.example"),
        ("*.tail12345.ts.net", "laptop.tail12345.ts.net"),
        ("laptop.tail12345.ts.net", "other.tail12345.ts.net"),
        ("laptop.tail12345.ts.net", "attacker.example"),
    ],
)
def test_dns_guard_rejects_wildcards_and_unlisted_hosts(
    monkeypatch, allowlist: str, host: str
) -> None:
    monkeypatch.setenv("AZARK_ALLOWED_HOSTS", allowlist)
    response = _guarded_client().get("/ping", headers={"Host": host})
    assert response.status_code == 403
