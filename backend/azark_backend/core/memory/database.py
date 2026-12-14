import sqlite3
import os
import logging
from typing import List, Dict, Any
from contextlib import closing  # <--- اضافه شدن ابزار بستن خودکار اتصالات

logger = logging.getLogger("AZARK.Memory.Database")

class AzarkDatabase:
    """
    Local SQLite Database Manager for AZARK OS.
    Handles schema creation and persistent storage for chat history and agent state.
    """
    
    def __init__(self, db_path: str = "data/azark_memory.db"):
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._create_schema()

    def _get_connection(self) -> sqlite3.Connection:
        """Returns a thread-safe connection to the local database."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _create_schema(self) -> None:
        """Initializes database tables if they do not exist."""
        query = """
        CREATE TABLE IF NOT EXISTS chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            sender TEXT NOT NULL,
            message TEXT NOT NULL,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        """
        try:
            # استفاده از closing برای اطمینان از بسته شدن فایل پس از اجرای کوئری
            with closing(self._get_connection()) as conn:
                conn.execute(query)
                conn.commit()
            logger.info("Local SQLite schema validated successfully.")
        except Exception as e:
            logger.critical(f"Failed to initialize memory database schema: {str(e)}")
            raise RuntimeError(f"Database boot failure: {str(e)}")

    def execute_insert(self, query: str, params: tuple) -> None:
        """Executes a destructive or modification query safely."""
        try:
            with closing(self._get_connection()) as conn:
                conn.execute(query, params)
                conn.commit()
        except Exception as e:
            logger.error(f"Database write operation failed: {str(e)}")
            raise

    def execute_select(self, query: str, params: tuple = ()) -> List[Dict[str, Any]]:
        """Executes a selection query and returns structured results."""
        try:
            with closing(self._get_connection()) as conn:
                cursor = conn.execute(query, params)
                return [dict(row) for row in cursor.fetchall()]
        except Exception as e:
            logger.error(f"Database read operation failed: {str(e)}")
            raise