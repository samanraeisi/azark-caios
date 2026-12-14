from enum import Enum
from typing import List

class SecurityScope(str, Enum):
    """
    Defines the standard granular permission scopes across AZARK OS.
    Follows the principle of Least Privilege.
    """
    SYSTEM_ADMIN = "system:admin"          # Full OS control
    AGENT_EXECUTE = "agent:execute"        # Permission to trigger an agent
    MEMORY_READ = "memory:read"            # Permission to query ChromaDB
    MEMORY_WRITE = "memory:write"          # Permission to insert into ChromaDB
    EVENT_STREAM = "event:stream"          # Permission to connect to WebSocket