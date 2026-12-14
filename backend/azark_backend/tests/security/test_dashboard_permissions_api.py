import os
import django
from django.conf import settings

if not settings.configured:
    settings.configure(
        DEBUG=True,
        ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
        SECRET_KEY="test-secret-key-for-azark-security",
        ROOT_URLCONF="nexus.interfaces.api.urls",
        INSTALLED_APPS=[
            "django.contrib.contenttypes",
            "django.contrib.auth",
            "rest_framework",
        ],
        REST_FRAMEWORK={
            "DEFAULT_RENDERER_CLASSES": [
                "rest_framework.renderers.JSONRenderer",
            ]
        }
    )
if not getattr(settings, "ROOT_URLCONF", None):
    settings.ROOT_URLCONF = "nexus.interfaces.api.urls"
django.setup()

import pytest
from uuid import uuid4
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient
from asgiref.sync import async_to_sync

from core.agents.runtime_contract import AgentPermissionRequest
from core.security.execution_context import generate_action_fingerprint
from nexus.interfaces.api.views import pending_store, security_registry

class TestDashboardPermissionsAPI:
    """Tests for secure dashboard permission management endpoints."""

    def setup_method(self):
        self.client = APIClient()

    def test_pending_permissions_listing(self):
        url = reverse('pending-permissions')
        response = self.client.get(url)
        assert response.status_code == status.HTTP_200_OK
        assert "pending_requests" in response.json()

    def test_permission_decision_requires_auth(self):
        url = reverse('permission-decision', kwargs={'request_id': 'req-test-auth', 'action': 'approve'})
        response = self.client.post(url)
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_permission_decision_success_flow(self):
        req_id = f"req-{uuid4().hex[:8]}"
        task_id = f"task-{uuid4().hex[:8]}"
        action_args = {"path": "azark_workspace/test.txt"}
        fp = generate_action_fingerprint(task_id, req_id, "write_file", action_args)

        # 1. ثبت درخواست آزمایشی در pending_store
        perm_req = AgentPermissionRequest(
            session_id="sess-001",
            transport_request_id=req_id,
            tool_name="write_file",
            tool_arguments=action_args,
            action_fingerprint=fp
        )
        async_to_sync(pending_store.add_request)(perm_req)

        # 2. تأیید درخواست توسط کاربر احراز هویت شده
        url = reverse('permission-decision', kwargs={'request_id': req_id, 'action': 'approve'})
        client = APIClient()
        client.credentials(HTTP_X_AZARK_AUTH_TOKEN="dev_secret_edge_token_2026")

        response = client.post(url, {"task_id": task_id}, format="json")
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["status"] == "APPROVED"
        assert data["grant_id"] is not None

        # 3. اطمینان از خروج درخواست از وضعیت معلق (تک‌بار مصرفی تصمیم)
        repeat_res = client.post(url, {"task_id": task_id}, format="json")
        assert repeat_res.status_code == status.HTTP_404_NOT_FOUND
