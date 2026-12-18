"""Ephemeral agent identities with fixed least-privilege role profiles."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Dict, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field


AgentRole = Literal["architect", "builder", "validator"]
AgentStatus = Literal["active", "suspended", "revoked"]

_ROLE_CAPABILITIES = {
    "architect": ("read", "analyze"),
    "builder": ("read", "write", "test"),
    "validator": ("read", "test"),
}
_ROLE_DATA_SCOPES = {
    "architect": ("repository_source", "repository_metadata"),
    "builder": ("workspace_source", "test_results"),
    "validator": ("repository_source", "test_results"),
}


class AgentIdentity(BaseModel):
    """Immutable identity record; effective privileges are defined by its role."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_id: str = Field(min_length=1, max_length=256)
    role: AgentRole
    status: AgentStatus = "active"
    capabilities: Tuple[str, ...]
    allowed_paths: Tuple[str, ...]
    data_scopes: Tuple[str, ...]
    issued_at: datetime
    expires_at: datetime
    ephemeral_token_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class AgentIdentityRegistry:
    """In-memory registry whose authorization checks observe revocation immediately."""

    def __init__(self):
        self._identities: Dict[str, AgentIdentity] = {}
        self._lock = RLock()

    def register(
        self,
        agent_id: str,
        role: AgentRole,
        ephemeral_token: str,
        *,
        workspace_path: str | Path,
        ttl_seconds: int = 900,
    ) -> AgentIdentity:
        if role not in _ROLE_CAPABILITIES:
            raise ValueError("Unknown agent role.")
        if not ephemeral_token or ttl_seconds <= 0:
            raise ValueError("A non-empty ephemeral token and positive TTL are required.")
        allowed_root = str(Path(workspace_path).expanduser().resolve())
        now = datetime.now(timezone.utc)
        identity = AgentIdentity(
            agent_id=agent_id,
            role=role,
            capabilities=_ROLE_CAPABILITIES[role],
            allowed_paths=(allowed_root,),
            data_scopes=_ROLE_DATA_SCOPES[role],
            issued_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
            ephemeral_token_hash=hashlib.sha256(ephemeral_token.encode("utf-8")).hexdigest(),
        )
        with self._lock:
            if agent_id in self._identities:
                raise ValueError("Agent identity already exists.")
            self._identities[agent_id] = identity
        return identity

    def get(self, agent_id: str) -> Optional[AgentIdentity]:
        with self._lock:
            return self._identities.get(agent_id)

    def revoke(self, agent_id: str) -> bool:
        with self._lock:
            identity = self._identities.get(agent_id)
            if identity is None or identity.status == "revoked":
                return False
            self._identities[agent_id] = identity.model_copy(update={"status": "revoked"})
            return True

    def authorize(
        self,
        agent_id: str,
        capability: str,
        *,
        ephemeral_token: str,
        path: Optional[str | Path] = None,
    ) -> bool:
        with self._lock:
            identity = self._identities.get(agent_id)
        if identity is None or identity.status != "active":
            return False
        now = datetime.now(timezone.utc)
        if identity.expires_at.tzinfo is None or identity.expires_at <= now:
            return False
        candidate_hash = hashlib.sha256(ephemeral_token.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(identity.ephemeral_token_hash, candidate_hash):
            return False
        if capability not in identity.capabilities:
            return False
        if path is None:
            return True
        target = Path(path).expanduser().resolve()
        for allowed in identity.allowed_paths:
            try:
                target.relative_to(Path(allowed))
                return True
            except ValueError:
                continue
        return False

    @staticmethod
    def new_ephemeral_token() -> str:
        return secrets.token_urlsafe(32)
