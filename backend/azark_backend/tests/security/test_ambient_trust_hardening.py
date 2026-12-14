"""
Security Hardening Regression Suite for AZARK_AMBIENT_TRUST (AZK-R6A).
Covers the 10-case environment matrix across core/tools/base.py and nexus/interfaces/api/views.py,
forbids implicit grant creation, blocks _ambient_trust_mode injection, and validates BM-PA-01.
"""

import logging
from unittest.mock import patch
from uuid import uuid4

import django
from django.conf import settings
import pytest

if not settings.configured:
    settings.configure(
        DEBUG=True,
        SECRET_KEY="test-secret-key-for-ambient-trust-unit-tests",
        INSTALLED_APPS=[
            "django.contrib.contenttypes",
            "django.contrib.auth",
            "rest_framework",
        ],
        DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
    )
    django.setup()

from core.security.ambient_trust import (
    AmbientTrustPolicyError,
    assert_ambient_trust_disabled,
    evaluate_ambient_trust_policy,
    is_ambient_trust_disabled,
    is_ambient_trust_enabled,
)
from core.security.execution_context import (
    ApprovalSource,
    TrustedExecutionContext,
    TrustedExecutionRegistry,
    generate_action_fingerprint,
)
from core.tools.base import BaseTool
from core.tools.schemas import RiskLevel, ToolContract, ToolResult
from nexus.interfaces.api.views import OfflineStatusAPIView


class _GuardedProbeTool(BaseTool):
    def __init__(self):
        self.ran = False
        super().__init__()

    @property
    def name(self) -> str:
        return "guarded_probe_tool"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Guarded probe tool requiring TrustedExecutionContext.",
            input_schema={"type": "object", "properties": {"target": {"type": "string"}}},
            output_schema={"type": "object"},
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True,
        )

    def _run(self, **kwargs) -> ToolResult:
        self.ran = True
        return ToolResult(success=True, data={"target": kwargs.get("target")}, evidence="EXECUTED")


ENV_MATRIX = [
    (None, False, True),
    ("", False, True),
    ("true", False, True),
    ("TRUE", False, True),
    ("1", False, True),
    ("yes", False, True),
    ("garbage", False, True),
    (" false ", True, False),
    ("False", True, False),
    ("false", True, False),
]


@pytest.mark.parametrize("raw_val,expected_disabled,expected_active", ENV_MATRIX)
def test_ambient_trust_env_matrix_evaluator_and_views(monkeypatch, raw_val, expected_disabled, expected_active):
    if raw_val is None:
        monkeypatch.delenv("AZARK_AMBIENT_TRUST", raising=False)
    else:
        monkeypatch.setenv("AZARK_AMBIENT_TRUST", raw_val)

    disabled, reason = evaluate_ambient_trust_policy()
    assert disabled is expected_disabled
    assert is_ambient_trust_disabled() is expected_disabled
    assert is_ambient_trust_enabled() is expected_active
    assert "AZARK_AMBIENT_TRUST" in reason

    if expected_disabled:
        assert_ambient_trust_disabled()
    else:
        with pytest.raises(AmbientTrustPolicyError):
            assert_ambient_trust_disabled()

    response = OfflineStatusAPIView().get(None)
    assert response.status_code == 200
    assert response.data["ambient_trust_active"] is expected_active


@pytest.mark.parametrize("raw_val,expected_disabled,expected_active", ENV_MATRIX)
def test_base_tool_never_auto_issues_grant_without_context(monkeypatch, raw_val, expected_disabled, expected_active):
    if raw_val is None:
        monkeypatch.delenv("AZARK_AMBIENT_TRUST", raising=False)
    else:
        monkeypatch.setenv("AZARK_AMBIENT_TRUST", raw_val)

    tool = _GuardedProbeTool()
    with patch.object(TrustedExecutionRegistry, "issue_grant") as mock_issue_grant:
        result = tool.execute(target="workspace/sample.txt")

    mock_issue_grant.assert_not_called()
    assert tool.ran is False
    assert result.success is False
    assert result.evidence == "POLICY_GATE_BLOCKED"
    assert "Missing TrustedExecutionContext" in result.error_message


@pytest.mark.parametrize("injected_key", ["_ambient_trust_mode", "ambient_trust_mode"])
def test_model_injected_ambient_trust_field_is_rejected_and_logged(monkeypatch, caplog, injected_key):
    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    tool = _GuardedProbeTool()

    with caplog.at_level(logging.ERROR):
        result = tool.execute(target="workspace/sample.txt", **{injected_key: True})

    assert tool.ran is False
    assert result.success is False
    assert result.evidence == "POLICY_GATE_BLOCKED"
    assert "Reserved authorization fields" in result.error_message
    assert injected_key in result.error_message
    assert any("Reserved authorization fields" in rec.message for rec in caplog.records)


def test_bm_pa_01_operator_startup_gate_and_authorized_dispatch(monkeypatch):
    """BM-PA-01 equivalent: Operator boundary stays BLOCKED unless AZARK_AMBIENT_TRUST is explicitly 'false'."""
    for unsafe_val in (None, "", "true", "1", "yes", "invalid_value"):
        if unsafe_val is None:
            monkeypatch.delenv("AZARK_AMBIENT_TRUST", raising=False)
        else:
            monkeypatch.setenv("AZARK_AMBIENT_TRUST", unsafe_val)

        with pytest.raises(AmbientTrustPolicyError):
            assert_ambient_trust_disabled()

    monkeypatch.setenv("AZARK_AMBIENT_TRUST", "false")
    assert_ambient_trust_disabled()

    tool = _GuardedProbeTool()
    task_id = str(uuid4())
    action_id = str(uuid4())
    args = {"target": "workspace/sample.txt"}
    fp = generate_action_fingerprint(task_id, action_id, tool.name, args)

    registry = TrustedExecutionRegistry()
    grant = registry.issue_grant(
        tool_name=tool.name,
        task_id=task_id,
        action_id=action_id,
        fingerprint=fp,
        source=ApprovalSource.DASHBOARD_CONFIRMATION,
        ttl_seconds=300,
    )
    ctx = TrustedExecutionContext(
        task_id=task_id,
        action_id=action_id,
        tool_name=tool.name,
        action_fingerprint=fp,
        approval_grant_id=grant.grant_id,
        registry=registry,
    )
    result = tool.execute(execution_context=ctx, **args)
    assert result.success is True
    assert tool.ran is True
    assert grant.is_consumed is True
