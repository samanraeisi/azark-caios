from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Dict, List, Optional, Protocol, runtime_checkable
import json


@dataclass
class InferenceRequest:
    """Normalized inference request shared by local and external providers."""

    prompt: str
    model: str
    system_prompt: Optional[str] = None
    options: Dict[str, Any] = field(default_factory=dict)
    timeout: int = 120
    json_mode: bool = False
    request_id: Optional[str] = None
    messages: Optional[List[Dict[str, Any]]] = None
    tools: Optional[List[Dict[str, Any]]] = None
    tool_choice: Optional[Any] = None


@dataclass
class InferenceResponse:
    """Normalized inference response with additive tool-calling and usage accounting fields."""

    text: str
    model: str
    provider: str
    status: str = "success"
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    finish_reason: Optional[str] = None
    usage: Dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class InferenceAdapter(Protocol):
    async def health(self) -> Dict[str, Any]: ...
    async def generate_unified(self, request: InferenceRequest) -> InferenceResponse: ...
    async def stream_unified(self, request: InferenceRequest) -> AsyncGenerator[str, None]: ...

    # Backward compatibility for existing LLMProvider / Manager callers
    async def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
        json_mode: bool = False,
    ) -> str: ...
    async def stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.7,
    ) -> AsyncGenerator[str, None]: ...
