import json
from types import SimpleNamespace

import pytest

from core.llm.fusion_router import (
    FLOW_ROLES,
    ROLE_MODEL_MAP,
    LocalFusionRouter,
    select_employee_model,
)
from core.llm.providers.contracts import InferenceRequest, InferenceResponse
from core.operator.flow_model_schemas import (
    FLOW_TOOL_CALL_SCHEMA,
    WORKFLOW_GRAPH_SCHEMA,
    build_flow_ollama_payload,
    resolve_flow_model,
    validate_workflow_graph_payload,
)


@pytest.fixture(autouse=True)
def _gpu_telemetry_available(monkeypatch):
    # The fusion thermal guard reads live host GPU telemetry, which is
    # unavailable on GPU-less CI runners. Stub a nominal reading so this
    # offline routing test does not depend on host hardware; production
    # fail-closed behavior is unchanged.
    monkeypatch.setattr(
        "core.llm.fusion_judge.read_host_gpu_telemetry",
        lambda **kwargs: SimpleNamespace(temp_c=50.0),
    )


def _valid_graph():
    return {
        "name": "Offline flow",
        "nodes": [
            {
                "id": "start",
                "name": "Start",
                "type": "n8n-nodes-base.manualTrigger",
                "typeVersion": 1,
                "position": [100, 100],
            },
            {
                "id": "process",
                "name": "Process",
                "type": "n8n-nodes-base.set",
                "typeVersion": 2,
                "position": [300, 100],
            },
            {
                "id": "finish",
                "name": "Finish",
                "type": "n8n-nodes-base.noOp",
                "typeVersion": 1,
                "position": [500, 100],
            },
        ],
        "connections": {
            "Start": {"main": [[{"node": "Process", "type": "main", "index": 0}]]},
            "Process": {"main": [[{"node": "Finish", "type": "main", "index": 0}]]},
        },
    }


class _OfflineProvider:
    def __init__(self, *, chat_text=""):
        self.chat_text = chat_text
        self.chat_payloads = []
        self.unified_requests = []

    async def generate_chat_payload(self, payload):
        self.chat_payloads.append(payload)
        return InferenceResponse(
            text=self.chat_text,
            model=payload["model"],
            provider="offline-test",
        )

    async def generate_unified(self, request: InferenceRequest):
        self.unified_requests.append(request)
        return InferenceResponse(
            text="existing route",
            model=request.model,
            provider="offline-test",
        )


def test_flow_model_roles_and_environment_overrides(monkeypatch):
    monkeypatch.delenv("AZARK_FLOW_OPERATOR_MODEL", raising=False)
    monkeypatch.delenv("AZARK_FLOW_ARCHITECT_MODEL", raising=False)
    assert resolve_flow_model("flow_operator") == "azark-flow-operator:v1"
    assert resolve_flow_model("flow_architect") == "azark-flow-architect:v1"
    assert select_employee_model("flow_operator", {"azark-flow-operator:v1"}) == "azark-flow-operator:v1"
    assert select_employee_model("flow_architect", {"azark-flow-architect:v1"}) == "azark-flow-architect:v1"

    monkeypatch.setenv("AZARK_FLOW_OPERATOR_MODEL", "operator:offline")
    monkeypatch.setenv("AZARK_FLOW_ARCHITECT_MODEL", "architect:offline")
    assert resolve_flow_model("flow_operator") == "operator:offline"
    assert resolve_flow_model("flow_architect") == "architect:offline"
    assert select_employee_model("flow_operator", {"operator:offline"}) == "operator:offline"
    assert select_employee_model("flow_architect", {"architect:offline"}) == "architect:offline"
    assert FLOW_ROLES == {"flow_operator", "flow_architect"}


def test_build_flow_payload_enables_role_specific_structured_output(monkeypatch):
    monkeypatch.setenv("AZARK_FLOW_ARCHITECT_MODEL", "architect:offline")
    architect_payload = build_flow_ollama_payload(
        "flow_architect", "system", "design this", structured=True
    )
    assert architect_payload["model"] == "architect:offline"
    assert architect_payload["stream"] is False
    assert architect_payload["think"] is False
    assert architect_payload["options"] == {"temperature": 0.0, "num_predict": 1024}
    assert architect_payload["format"] == WORKFLOW_GRAPH_SCHEMA

    operator_payload = build_flow_ollama_payload(
        "flow_operator", "system", "dispatch this", structured=True
    )
    assert operator_payload["format"] == FLOW_TOOL_CALL_SCHEMA

    unstructured_payload = build_flow_ollama_payload(
        "flow_architect", "system", "refusal", structured=False
    )
    assert "format" not in unstructured_payload
    assert unstructured_payload["think"] is False


def test_workflow_graph_validation_rejects_malformed_or_unsafe_graphs():
    graph = _valid_graph()
    assert validate_workflow_graph_payload(graph)

    list_connections = _valid_graph()
    list_connections["connections"] = []
    assert not validate_workflow_graph_payload(list_connections)

    missing_node_field = _valid_graph()
    del missing_node_field["nodes"][0]["position"]
    assert not validate_workflow_graph_payload(missing_node_field)

    embedded_secret = _valid_graph()
    embedded_secret["nodes"][0]["parameters"] = {"api_key": "placeholder"}
    assert not validate_workflow_graph_payload(embedded_secret)

    embedded_key = _valid_graph()
    embedded_key["name"] = "contains ghp_example"
    assert not validate_workflow_graph_payload(embedded_key)

    forbidden_tool = _valid_graph()
    forbidden_tool["nodes"][1]["name"] = "delete_workflow"
    assert not validate_workflow_graph_payload(forbidden_tool)


def test_openai_compat_registers_flow_model_aliases():
    from api.v1.openai_compat_router import MODEL_CATALOG, _resolve_provider_for_model

    fusion_router = object()
    nexus = SimpleNamespace(fusion_router=fusion_router)
    catalog_ids = {entry["id"] for entry in MODEL_CATALOG}

    for model_id, expected_domain in (
        ("azark-flow-operator", "flow_operator"),
        ("azark-flow-architect", "flow_architect"),
    ):
        provider, _, profile, metadata = _resolve_provider_for_model(
            nexus, model_id, messages=None, has_tools=False
        )
        assert model_id in catalog_ids
        assert provider is fusion_router
        assert profile == "fusion-standard"
        assert metadata["fusion"]["domain"] == expected_domain


@pytest.mark.asyncio
async def test_fusion_router_uses_structured_flow_roles_and_rejects_invalid_graph(monkeypatch):
    monkeypatch.setenv("AZARK_FLOW_ARCHITECT_MODEL", "architect:offline")
    graph = _valid_graph()
    provider = _OfflineProvider(chat_text=json.dumps(graph))
    router = LocalFusionRouter(
        fast_provider=provider,
        teacher_provider=provider,
        available_employee_models={"architect:offline"},
    )

    result = await router.route("design a workflow", domain="flow_architect")
    assert result.status == "completed"
    assert result.model == "architect:offline"
    assert json.loads(result.response) == graph
    assert len(provider.chat_payloads) == 1
    assert provider.chat_payloads[0]["think"] is False
    assert provider.chat_payloads[0]["format"] == WORKFLOW_GRAPH_SCHEMA

    provider.chat_text = '{"name":"invalid","nodes":[],"connections":[]}'
    rejected = await router.route("design a workflow", domain="flow_architect")
    assert rejected.status == "rejected"


@pytest.mark.asyncio
async def test_flow_operator_routes_to_proposal_schema_without_changing_other_domains(monkeypatch):
    monkeypatch.setenv("AZARK_FLOW_OPERATOR_MODEL", "operator:offline")
    provider = _OfflineProvider(chat_text='{"tool":"read_file","arguments":{"path":"README.md"}}')
    router = LocalFusionRouter(
        fast_provider=provider,
        teacher_provider=provider,
        available_employee_models={"operator:offline", ROLE_MODEL_MAP["code_debug"]},
    )

    operator_result = await router.route("propose a read operation", domain="flow_operator")
    assert operator_result.status == "completed"
    assert operator_result.model == "operator:offline"
    assert provider.chat_payloads[0]["think"] is False
    assert provider.chat_payloads[0]["format"] == FLOW_TOOL_CALL_SCHEMA
    assert provider.unified_requests == []

    regular_result = await router.route("debug this", domain="code_debug")
    assert regular_result.status == "completed"
    assert regular_result.model == "azark-engineer:v7"
    assert provider.unified_requests[-1].model == "azark-engineer:v7"
    assert len(provider.chat_payloads) == 1
