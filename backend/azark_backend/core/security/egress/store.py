"""
AZARK OS — SENTINEL-ARCHIVE Persistent PostgreSQL Audit Store (AG06-04).
"""
import asyncio
import json
import logging
from typing import Any, Dict, List, Optional
from uuid import UUID
import asyncpg

logger = logging.getLogger("AZARK.Security.AuditStore")

SCHEMA_QUERY = """
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

CREATE TABLE IF NOT EXISTS sentinel_network_audit_events (
    event_id UUID PRIMARY KEY,
    timestamp TIMESTAMPTZ NOT NULL,
    session_id VARCHAR(255) NOT NULL,
    task_id VARCHAR(255) NOT NULL,
    agent_id VARCHAR(255),
    requested_profile VARCHAR(64) NOT NULL,
    authorized_profile VARCHAR(64) NOT NULL,
    effective_network_mode VARCHAR(64) NOT NULL,
    decision_source VARCHAR(64) NOT NULL,
    reason TEXT,
    is_unrestricted BOOLEAN NOT NULL DEFAULT FALSE,
    injected_destinations_count INTEGER NOT NULL DEFAULT 0,
    masked_env_keys JSONB NOT NULL DEFAULT '[]'::jsonb,
    egress_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS idx_sent_audit_timestamp ON sentinel_network_audit_events(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_sent_audit_task_id ON sentinel_network_audit_events(task_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_sent_audit_session_id ON sentinel_network_audit_events(session_id);
CREATE INDEX IF NOT EXISTS idx_sent_audit_auth_profile ON sentinel_network_audit_events(authorized_profile, timestamp DESC);

CREATE OR REPLACE FUNCTION enforce_sentinel_audit_immutability()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'SENTINEL SECURITY ALERT: Modification or deletion of audit logs is strictly prohibited.';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_prevent_audit_tampering ON sentinel_network_audit_events;
CREATE TRIGGER trg_prevent_audit_tampering
BEFORE UPDATE OR DELETE ON sentinel_network_audit_events
FOR EACH ROW EXECUTE FUNCTION enforce_sentinel_audit_immutability();
"""

def _normalize_profile(val: Any) -> str:
    if val is None:
        return "open_bridge"
    if hasattr(val, "value"):
        return str(val.value).strip().lower()
    s = str(val).strip()
    if s.startswith("NetworkProfile."):
        s = s.split(".", 1)[1]
    return s.lower()

class PostgresNetworkAuditStore:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.pool: Optional[asyncpg.Pool] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def owning_loop(self) -> Optional[asyncio.AbstractEventLoop]:
        loop = self._loop
        if loop is not None and loop.is_running() and not loop.is_closed():
            return loop
        return None

    async def connect(self) -> None:
        self._loop = asyncio.get_running_loop()
        try:
            self.pool = await asyncpg.create_pool(dsn=self.dsn, min_size=1, max_size=5)
            async with self.pool.acquire() as conn:
                await conn.execute(SCHEMA_QUERY)
            logger.info("Connected to PostgreSQL Network Audit store and verified schema.")
        except Exception as e:
            logger.warning(f"Could not connect to PostgreSQL Audit Store: {e}")
            self.pool = None
            self._loop = None

    async def disconnect(self) -> None:
        pool, self.pool = self.pool, None
        try:
            if pool:
                await pool.close()
        finally:
            self._loop = None

    async def store_event(self, event_data: Dict[str, Any]) -> bool:
        if not self.pool:
            return False
        query = """
        INSERT INTO sentinel_network_audit_events (
            event_id, timestamp, session_id, task_id, agent_id,
            requested_profile, authorized_profile, effective_network_mode,
            decision_source, reason, is_unrestricted,
            injected_destinations_count, masked_env_keys, egress_metadata
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
        ON CONFLICT (event_id) DO NOTHING;
        """
        try:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    query,
                    UUID(str(event_data["event_id"])),
                    event_data["timestamp"],
                    event_data["session_id"],
                    event_data["task_id"],
                    event_data.get("agent_id"),
                    _normalize_profile(event_data.get("requested_profile")),
                    _normalize_profile(event_data.get("authorized_profile")),
                    event_data.get("effective_network_mode", "bridge"),
                    event_data.get("decision_source", "system_default"),
                    event_data.get("reason"),
                    event_data.get("is_unrestricted", False),
                    event_data.get("injected_destinations_count", 0),
                    json.dumps(event_data.get("masked_env_keys", [])),
                    json.dumps(event_data.get("egress_metadata", {}))
                )
            return True
        except Exception as e:
            logger.error(f"Failed to persist network audit record: {e}")
            return False

    async def query_events(
        self,
        limit: int = 50,
        offset: int = 0,
        profile: Optional[str] = None,
        task_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not self.pool:
            return []
        conditions, params = [], []
        idx = 1
        if profile:
            profile_clean = _normalize_profile(profile)
            conditions.append(f"LOWER(authorized_profile) IN (${idx}, ${idx+1})")
            params.extend([profile_clean, f"networkprofile.{profile_clean}"])
            idx += 2
        if task_id:
            conditions.append(f"task_id = ${idx}")
            params.append(task_id)
            idx += 1
        if session_id:
            conditions.append(f"session_id = ${idx}")
            params.append(session_id)
            idx += 1

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        query = f"""
        SELECT event_id, timestamp, session_id, task_id, agent_id,
               requested_profile, authorized_profile, effective_network_mode,
               decision_source, reason, is_unrestricted,
               injected_destinations_count, masked_env_keys, egress_metadata, created_at
        FROM sentinel_network_audit_events
        {where_clause} ORDER BY timestamp DESC LIMIT ${idx} OFFSET ${idx + 1};
        """
        params.extend([limit, offset])

        try:
            async with self.pool.acquire() as conn:
                records = await conn.fetch(query, *params)
                results = []
                for r in records:
                    item = dict(r)
                    item["event_id"] = str(item["event_id"])
                    item["timestamp"] = item["timestamp"].isoformat()
                    item["created_at"] = item["created_at"].isoformat()
                    item["requested_profile"] = _normalize_profile(item.get("requested_profile"))
                    item["authorized_profile"] = _normalize_profile(item.get("authorized_profile"))
                    item["masked_env_keys"] = json.loads(item["masked_env_keys"]) if isinstance(item["masked_env_keys"], str) else item["masked_env_keys"]
                    item["egress_metadata"] = json.loads(item["egress_metadata"]) if isinstance(item["egress_metadata"], str) else item["egress_metadata"]
                    results.append(item)
                return results
        except Exception as e:
            logger.error(f"Failed to query network audit events: {e}")
            return []
