import logging
from typing import List, Dict, Any
from nexus.domain.providers import ContextStore

logger = logging.getLogger("AZARK.Adapters.LocalContext")

class LocalContextAdapter(ContextStore):
    """
    A lightweight, in-memory implementation of the ContextStore contract.
    Simulates a virtual filesystem context with progressive loading.
    """
    def __init__(self):
        self._virtual_fs: Dict[str, Any] = {
            "vfs://session/current": "Active session context",
            "vfs://knowledge/domain": "Core trading and dev rules",
        }
        self._session_history = []
        logger.info("LocalContextAdapter initialized.")

    def resolve(self, uri: str) -> str:
        if uri in self._virtual_fs:
            return f"Resolved {uri}"
        raise ValueError(f"URI not found in ContextStore: {uri}")

    def list(self, uri: str) -> List[str]:
        return [k for k in self._virtual_fs.keys() if k.startswith(uri)]

    def read(self, uri: str) -> str:
        return self._virtual_fs.get(uri, "")

    def search(self, query: str, scope: str) -> List[str]:
        results = [v for k, v in self._virtual_fs.items() if scope in k and query.lower() in str(v).lower()]
        return results

    def commit_session(self, session_data: dict) -> bool:
        self._session_history.append(session_data)
        logger.info(f"Committed session data to long-term storage. Total sessions: {len(self._session_history)}")
        return True
