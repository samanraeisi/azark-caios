"""Database connection configuration shared by the runtime composition roots."""

from __future__ import annotations

import os
from urllib.parse import quote


def docker_dbs_enabled() -> bool:
    """Returns whether the persistent Docker database profile is explicitly enabled."""
    return os.getenv("USE_DOCKER_DBS", "false").strip().lower() == "true"


def persistent_stores_required() -> bool:
    """Returns whether startup must abort rather than use local in-memory fallback stores."""
    return os.getenv("AZARK_REQUIRE_PERSISTENT_STORES", "false").strip().lower() == "true"


def postgres_dsn_from_env() -> str:
    """Builds a PostgreSQL DSN from explicit environment configuration."""
    host = os.getenv("POSTGRES_HOST", "").strip()
    if not host:
        dsn = os.getenv("POSTGRES_URL", "").strip()
        if dsn:
            return dsn
        raise RuntimeError("PostgreSQL requires POSTGRES_HOST or POSTGRES_URL configuration.")

    user = os.getenv("POSTGRES_USER", "").strip()
    password = os.getenv("POSTGRES_PASSWORD", "")
    database = os.getenv("POSTGRES_DB", "").strip()
    raw_port = os.getenv("POSTGRES_PORT", "").strip()
    if not user or not password or not database or not raw_port:
        raise RuntimeError(
            "PostgreSQL host configuration requires POSTGRES_USER, POSTGRES_PASSWORD, "
            "POSTGRES_DB, and POSTGRES_PORT."
        )
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise RuntimeError("POSTGRES_PORT must be a valid TCP port.") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError("POSTGRES_PORT must be a valid TCP port.")

    return (
        f"postgresql://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{host}:{port}/{quote(database, safe='')}"
    )
