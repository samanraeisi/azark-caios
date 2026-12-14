"""
Shared pytest configuration and valid non-placeholder security credentials
for AZARK OS test suites (AZK-R11A-API-AUTH-BOUNDARY-01).
"""

from __future__ import annotations

import os
import atexit
import tempfile
from pathlib import Path
from dotenv import load_dotenv
import pytest

load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)

_SECURITY_STATE_TEMP = tempfile.TemporaryDirectory(prefix="azark-test-security-")
os.environ["AZARK_SECURITY_STATE_DB"] = str(Path(_SECURITY_STATE_TEMP.name) / "security-state.sqlite3")
atexit.register(_SECURITY_STATE_TEMP.cleanup)

TEST_VIEWER_KEY = os.environ.setdefault("AZARK_VIEWER_KEY", "test-viewer-key-strong-2026-alpha")
TEST_OPERATOR_KEY = os.environ.setdefault("AZARK_API_KEY", "test-operator-key-strong-2026-beta")
TEST_ADMIN_KEY = os.environ.setdefault("AZARK_ADMIN_KEY", "test-admin-key-strong-2026-gamma")
TEST_EDGE_TOKEN = os.environ.setdefault("EDGE_AUTH_TOKEN", "test-edge-token-strong-2026-delta")
os.environ.setdefault("AZARK_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")


@pytest.fixture(autouse=True)
def isolate_security_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AZARK_SECURITY_STATE_DB", str(tmp_path / "security-state.sqlite3"))
