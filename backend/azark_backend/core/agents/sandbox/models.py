"""
AZARK OS — Agent Sandbox Contracts & Policies (AG-03).
Defines abstract execution specifications, filesystem access modes,
and process handles for containerized and isolated agent environments.
"""

from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable
from pydantic import BaseModel, ConfigDict, Field


class SandboxAccessMode(str, Enum):
    """Filesystem mount authorization mode for the agent workspace."""
    READ_ONLY = "ro"
    READ_WRITE = "rw"


class SandboxPolicy(BaseModel):
    """
    Strict security policy governing containerized agent execution boundaries.
    Defaults to absolute minimum privilege (Zero-Trust / Fail-Closed).
    """
    model_config = ConfigDict(arbitrary_types_allowed=True)

    session_id: str
    workspace_dir: Path
    access_mode: SandboxAccessMode = SandboxAccessMode.READ_ONLY
    image_name: str = "azark-opencode-sandbox:v2.2.6"
    network_enabled: bool = True
    network_mode: str = "bridge"
    network_profile: str = "open_bridge"
    env_vars: Dict[str, str] = Field(default_factory=dict)
    memory_limit: str = "2g"
    cpu_limit: float = 2.0
    pids_limit: int = 128
    shm_size: str = "64m"
    read_only_root: bool = True
    drop_all_caps: bool = True
    no_new_privileges: bool = True
    user: str = "1000:1000"
    container_workspace_mount: str = "/workspace"
    labels: Dict[str, str] = Field(default_factory=lambda: {
        "azark.managed": "true",
        "azark.subsystem": "agent_sandbox"
    })


@runtime_checkable
class SandboxProcessHandle(Protocol):
    """
    Process interface compatible with asyncio.subprocess.Process.
    Provides standard stdio pipes and container lifecycle management.
    """
    @property
    def stdin(self) -> Any: ...

    @property
    def stdout(self) -> Any: ...

    @property
    def stderr(self) -> Any: ...

    @property
    def returncode(self) -> Optional[int]: ...

    async def wait(self) -> int: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    async def cleanup(self) -> None: ...
