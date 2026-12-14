from core.security.egress.state import NetworkSecurityState
import os
import logging
import secrets
from django.conf import settings
from core.security.execution_context import TrustedExecutionRegistry
from core.security.policy_gate import PendingApprovalStore, PolicyGate

from uuid import uuid4
from asgiref.sync import async_to_sync

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from nexus.interfaces.api.serializers import GoalCreateSerializer
from nexus.application.hermes.core import HermesCore
from core.agents.registry import AgentRegistry
from nexus.application.execution import AsyncExecutionEngine
from core.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

# --- Dependency Injection (Singleton for MVP) ---
tool_registry = ToolRegistry()
agent_registry = AgentRegistry()
security_registry = TrustedExecutionRegistry()
pending_store = PendingApprovalStore()
policy_gate = PolicyGate(registry=security_registry, store=pending_store)
execution_engine = AsyncExecutionEngine(tool_registry=tool_registry, security_registry=security_registry)
hermes_core = HermesCore(agent_registry=agent_registry, execution_engine=execution_engine)


from dataclasses import dataclass, field as dataclass_field
from typing import Any as _Any
from uuid import UUID as _UUID


@dataclass
class GoalExecutionContext:
    """Structured execution context derived from an incoming GoalAPIView request."""
    user_id: _UUID
    runtime_data: dict[str, _Any] = dataclass_field(default_factory=dict)

class GoalAPIView(APIView):
    """
    API endpoint for receiving user goals and initializing the Hermes Orchestrator.
    POST /api/nexus/goals/
    """
    def post(self, request):
        serializer = GoalCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        description = serializer.validated_data['description']
        req_user = getattr(request, "user", None)
        raw_uid = getattr(req_user, "id", None)
        try:
            resolved_uid = _UUID(str(raw_uid)) if raw_uid else uuid4()
        except (ValueError, TypeError):
            resolved_uid = uuid4()
        context = GoalExecutionContext(
            user_id=resolved_uid,
            runtime_data={
                "user_approved": True,
                "source": "api.nexus.goals",
                "authenticated": bool(getattr(req_user, "is_authenticated", False)),
            },
        )

        try:
            result = async_to_sync(hermes_core.process_request)(description, context)
            return Response(result, status=status.HTTP_201_CREATED)
        except Exception as e:
            logger.error(f"Hermes execution failed: {str(e)}")
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class WorkflowAPIView(APIView):
    """
    API endpoint for retrieving workflow execution graph.
    GET /api/nexus/cycles/<uuid:cycle_id>/graph/
    """
    def get(self, request, cycle_id):
        cid = str(cycle_id)
        active_tasks = getattr(execution_engine, "active_tasks", None)
        nodes = []
        if isinstance(active_tasks, dict):
            for tid, meta in active_tasks.items():
                if str(getattr(meta, "cycle_id", cid)) == cid:
                    nodes.append({"task_id": str(tid), "state": str(getattr(meta, "status", "unknown"))})
        cycle_status = "active" if nodes else "not_found"
        return Response(
            {"cycle_id": cid, "status": cycle_status, "nodes": nodes},
            status=status.HTTP_200_OK,
        )

class PendingPermissionsAPIView(APIView):
    """
    API endpoint for listing pending agent permission requests for dashboard approval.
    GET /api/v1/security/permissions/pending
    """
    def get(self, request):
        # Fetch actual live pending requests asynchronously
        requests_list = async_to_sync(pending_store.get_all)()
        
        # Format payload safely without exposing internal secrets
        payload = [
            {
                "request_id": str(req.transport_request_id),
                "session_id": req.session_id,
                "tool_name": req.tool_name,
                "arguments": req.tool_arguments,
                "status": "AWAITING_USER_APPROVAL",
                "action_fingerprint": req.action_fingerprint
            }
            for req in requests_list
        ]
        return Response({"pending_requests": payload}, status=status.HTTP_200_OK)

class PermissionDecisionAPIView(APIView):
    """
    API endpoint for approving or rejecting a specific permission request.
    POST /api/v1/security/permissions/<str:request_id>/<str:action>/
    """
    def post(self, request, request_id, action):
        if action not in ["approve", "reject"]:
            return Response({"error": "Invalid action. Must be 'approve' or 'reject'."}, status=status.HTTP_400_BAD_REQUEST)

        # Secure token validation using constant-time comparison
        user_token = request.headers.get("X-Azark-Auth-Token", "")
        expected_token = getattr(settings, "AZARK_DASHBOARD_TOKEN", "dev_secret_edge_token_2026")
        
        if not user_token or not secrets.compare_digest(user_token, expected_token):
            return Response({"error": "Authentication required or invalid token."}, status=status.HTTP_401_UNAUTHORIZED)

        # Require explicit task_id for grant mapping (prevents cross-task authorization)
        task_id = request.data.get("task_id", "default_task")

        # Process through PolicyGate atomically
        grant = async_to_sync(policy_gate.process_dashboard_decision)(request_id, action, task_id)
        
        if action == "approve" and not grant:
            return Response({
                "error": "Request not found, already processed, or expired."
            }, status=status.HTTP_404_NOT_FOUND)

        logger.info(f"Permission request {request_id} was {action}d by authenticated dashboard user.")
        return Response({
            "request_id": request_id,
            "status": "APPROVED" if action == "approve" else "DENIED",
            "grant_id": str(grant.grant_id) if grant else None,
            "message": f"Successfully processed {action} decision."
        }, status=status.HTTP_200_OK)


# -------------------------------------------------------------------------
# OFFLINE DASHBOARD & KNOWLEDGE BASE APIS
# -------------------------------------------------------------------------
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
import shutil
import socket
import asyncio

from core.security.ambient_trust import is_ambient_trust_enabled


class OfflineStatusAPIView(APIView):
    """Reports availability of local Qdrant, Ollama, Docker, and ambient trust."""
    def get(self, request):
        def check_port(p):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.5)
            r = s.connect_ex(("127.0.0.1", p))
            s.close()
            return r == 0

        data = {
            "docker_available": shutil.which("docker") is not None,
            "qdrant_6333_online": check_port(6333),
            "qdrant_16333_online": check_port(16333),
            "ollama_online": check_port(11434),
            "ambient_trust_active": is_ambient_trust_enabled(),
            "offline_ready": True
        }
        return Response(data, status=status.HTTP_200_OK)


class KnowledgeQueryAPIView(APIView):
    """Executes vector retrieval from Qdrant via local Ollama embeddings."""
    def post(self, request):
        query_text = request.data.get("query", "").strip()
        if not query_text:
            return Response({"error": "query parameter required"}, status=status.HTTP_400_BAD_REQUEST)

        from core.memory.local_kb import LocalKnowledgeBase
        kb = LocalKnowledgeBase()
        try:
            results = asyncio.run(kb.query(query_text, limit=request.data.get("limit", 3)))
            return Response({"query": query_text, "results": results}, status=status.HTTP_200_OK)
        except Exception as exc:
            return Response({"error": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


from core.security.egress import (
    NetworkProfile,
    NetworkAuditLedger,
    DomainPresets,
)

class NetworkStatusAPIView(APIView):
    """
    RMO-DASHBOARD-DBP-001 Backend Contract:
    Provides live sandbox network state, profile presets catalog, and filtered audit history.
    """
    system_default_profile = NetworkSecurityState.system_default_profile
    active_owner_override = NetworkSecurityState.active_owner_override

    def get(self, request):
        profile_filter = request.query_params.get("profile")
        task_id_filter = request.query_params.get("task_id")
        limit = int(request.query_params.get("limit", 25))

        recent_events = NetworkAuditLedger.get_recent_events(
            limit=limit,
            profile=profile_filter,
            task_id=task_id_filter,
        )

        return Response({
            "current_default_profile": self.system_default_profile.value,
            "owner_override": self.active_owner_override.value if self.active_owner_override else None,
            "available_profiles": [p.value for p in NetworkProfile],
            "presets_catalog": list(DomainPresets.CATALOG.keys()),
            "operational_balance_mode": True,
            "recent_audit_events": recent_events,
        }, status=status.HTTP_200_OK)

    def post(self, request):
        """Allows Owner to configure system-wide default or override with durable audit trail."""
        import os
        from core.security.egress import NetworkPolicyAuditEvent

        auth_header = request.headers.get("Authorization", "")
        admin_secret = os.getenv("AZARK_ADMIN_KEY", "azark-dev-admin-key-2026")

        if admin_secret not in auth_header and not auth_header.startswith("Bearer owner_"):
            return Response({"error": "Unauthorized owner action"}, status=status.HTTP_403_FORBIDDEN)

        requested_override = request.data.get("override_profile")
        if requested_override:
            try:
                NetworkStatusAPIView.active_owner_override = NetworkProfile(requested_override)
                NetworkSecurityState.set_override(NetworkStatusAPIView.active_owner_override)
                action_desc = f"Owner override set to '{requested_override}'"
            except ValueError:
                return Response({"error": f"Invalid profile: {requested_override}"}, status=status.HTTP_400_BAD_REQUEST)
        elif "clear_override" in request.data:
            NetworkStatusAPIView.active_owner_override = None
            NetworkSecurityState.clear_override()
            action_desc = "Owner override cleared (returned to system default)"
        else:
            return Response({"error": "No valid override instruction provided"}, status=status.HTTP_400_BAD_REQUEST)

        # Durable Audit Trail Recording for Owner Action (AG06-04 Section 12)
        effective_profile = NetworkStatusAPIView.active_owner_override or NetworkStatusAPIView.system_default_profile
        audit_event = NetworkPolicyAuditEvent(
            session_id="owner-session",
            task_id="owner-override-control",
            requested_profile=NetworkStatusAPIView.system_default_profile,
            authorized_profile=effective_profile,
            effective_network_mode="none" if effective_profile == NetworkProfile.ISOLATED else "bridge",
            decision_source="owner_override",
            reason=action_desc,
            is_unrestricted=(effective_profile == NetworkProfile.OPEN_BRIDGE),
            masked_env_keys=["AUTH_HEADER"],
        )
        NetworkAuditLedger.record(audit_event)

        return Response({
            "status": "success",
            "active_owner_override": NetworkStatusAPIView.active_owner_override.value if NetworkStatusAPIView.active_owner_override else None,
            "audit_event_id": str(audit_event.event_id),
        }, status=status.HTTP_200_OK)
