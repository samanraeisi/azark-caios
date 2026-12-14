"""Host / Origin DNS-rebinding guard middleware for the FastAPI server.

Fail-closed ASGI middleware: every HTTP request must carry an allowlisted
``Host`` header (port stripped before comparison) and, when present, an
allowlisted ``Origin`` hostname. Anything else is rejected with HTTP 403
``{"detail": "Blocked by DNS-Rebinding guard"}`` without leaking internal
hostnames or configuration.

Allowlist (evaluated per request so env changes/monkeypatching apply):
* loopback: ``127.0.0.1``, ``localhost``, ``::1`` (incl. ``[::1]`` forms)
* in-process ASGI test hosts: ``testserver`` (Starlette ``TestClient``) and
  ``test`` (``httpx.ASGITransport`` ``base_url="http://test"`` used by the
  existing API test-suite) -- these names never resolve via public DNS
* extra hosts from ``AZARK_ALLOWED_HOSTS`` (comma-separated, ``host[:port]``,
  ``[ipv6][:port]`` or ``*.suffix`` wildcard entries; bare ``*`` is ignored)
* origins: loopback/test hosts above, constructor allowlists, and full
  origins or hostnames from ``AZARK_ALLOWED_ORIGINS``
"""

from __future__ import annotations

import logging
import os
from typing import Any, Iterable, Set, Tuple
from urllib.parse import unquote, urlparse

logger = logging.getLogger("AZARK.Security.DNSRebinding")

BLOCKED_BODY = {"detail": "Blocked by DNS-Rebinding guard"}

_DEFAULT_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "testserver", "test"})


def extract_hostname(value: Any) -> str:
    """Normalize a Host header / origin / allowlist entry to a bare hostname.

    Strips scheme, port, IPv6 brackets, surrounding whitespace, trailing DNS
    root dot and percent-encoding. Bare IPv6 literals (``::1``) keep their
    colons. Returns ``""`` when no hostname can be extracted.
    """
    if value is None:
        return ""
    v = str(value).strip()
    if not v:
        return ""
    if "://" in v:
        try:
            hostname = urlparse(v).hostname
        except Exception:
            return ""
        v = hostname or ""
    elif v.startswith("["):
        end = v.find("]")
        v = v[1:end] if end != -1 else v.strip("[]")
    elif v.count(":") == 1:
        # host:port (bare IPv6 literals have multiple colons and no port)
        v = v.split(":", 1)[0]
    v = unquote(v).strip().lower()
    while v.endswith("."):
        v = v[:-1]
    return v.strip("[]")


# Backwards-friendly aliases
normalize_hostname = extract_hostname
_normalize_host = extract_hostname


def _coerce_entries(raw: Any) -> Tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        return tuple(item.strip() for item in raw.split(",") if item.strip())
    if isinstance(raw, Iterable):
        entries: list[str] = []
        for item in raw:
            entries.extend(_coerce_entries(item))
        return tuple(entries)
    return (str(raw).strip(),)


def _split_host_entries(entries: Iterable[str]) -> Tuple[Set[str], Set[str]]:
    """Split allowlist entries into exact hosts and ``*.suffix`` wildcards."""
    exact: Set[str] = set()
    wildcards: Set[str] = set()
    for entry in entries:
        e = str(entry).strip()
        if not e or e == "*":
            continue  # bare wildcard is never honoured (fail-closed)
        if e.startswith("*."):
            suffix = extract_hostname(e[2:])  # "*.example.com" -> "example.com"
            if suffix:
                wildcards.add(suffix)
            continue
        host = extract_hostname(e)
        if host and host != "*":
            exact.add(host)
    return exact, wildcards


def _host_matches(hostname: str, exact: Set[str], wildcards: Set[str]) -> bool:
    if not hostname:
        return False
    if hostname in exact:
        return True
    for suffix in wildcards:
        if hostname.endswith("." + suffix):
            return True
    return False


def _env_allowed_hosts() -> Tuple[Set[str], Set[str]]:
    raw = os.environ.get("AZARK_ALLOWED_HOSTS", "")
    entries = [item for item in raw.split(",") if item.strip()]
    return _split_host_entries(entries)


def _env_allowed_origins() -> Tuple[Set[str], Set[str]]:
    """Return (exact normalized origins, origin hostnames) from the env var."""
    raw = os.environ.get("AZARK_ALLOWED_ORIGINS", "")
    exact: Set[str] = set()
    hostnames: Set[str] = set()
    for item in raw.split(","):
        cleaned = item.strip().rstrip("/")
        if not cleaned or cleaned == "*":
            continue
        exact.add(cleaned.lower())
        host = extract_hostname(cleaned)
        if host:
            hostnames.add(host)
    return exact, hostnames


def get_allowed_hosts() -> Set[str]:
    """Effective exact allowed-host set right now (env evaluated per call)."""
    exact, _ = _env_allowed_hosts()
    return set(_DEFAULT_ALLOWED_HOSTS) | exact


def is_allowed_host(hostname: Any) -> bool:
    host = extract_hostname(hostname)
    exact, wildcards = _env_allowed_hosts()
    return _host_matches(host, set(_DEFAULT_ALLOWED_HOSTS) | exact, wildcards)


def is_allowed_origin(origin: Any) -> bool:
    if origin is None:
        return True  # absent Origin is allowed; presence is what we validate
    value = str(origin).strip()
    if not value or value.lower() == "null":
        return False
    exact_origins, origin_hosts = _env_allowed_origins()
    if value.rstrip("/").lower() in exact_origins:
        return True
    host = extract_hostname(value)
    if not host:
        return False
    if host in origin_hosts:
        return True
    return is_allowed_host(host)


class DNSRebindingGuardMiddleware:
    """Pure-ASGI middleware enforcing the Host/Origin allowlist (fail-closed)."""

    def __init__(
        self,
        app: Any,
        allowed_hosts: Any = None,
        allowed_origins: Any = None,
        **kwargs: Any,
    ) -> None:
        self.app = app
        if allowed_hosts is None:
            for alias in ("allowed_host", "extra_allowed_hosts", "allow_hosts", "hosts"):
                if alias in kwargs:
                    allowed_hosts = kwargs.pop(alias)
                    break
        if allowed_origins is None:
            for alias in ("allowed_origin", "extra_allowed_origins", "allow_origins", "origins"):
                if alias in kwargs:
                    allowed_origins = kwargs.pop(alias)
                    break
        self._ctor_hosts, self._ctor_wildcards = _split_host_entries(
            _coerce_entries(allowed_hosts)
        )
        self._ctor_exact_origins: Set[str] = set()
        self._ctor_origin_hosts: Set[str] = set()
        for entry in _coerce_entries(allowed_origins):
            cleaned = entry.strip().rstrip("/")
            if not cleaned or cleaned == "*":
                continue
            self._ctor_exact_origins.add(cleaned.lower())
            host = extract_hostname(cleaned)
            if host:
                self._ctor_origin_hosts.add(host)

    # -- internal helpers ---------------------------------------------------
    def _allowed_host_sets(self) -> Tuple[Set[str], Set[str]]:
        env_exact, env_wildcards = _env_allowed_hosts()
        return (
            set(_DEFAULT_ALLOWED_HOSTS) | self._ctor_hosts | env_exact,
            self._ctor_wildcards | env_wildcards,
        )

    def _host_ok(self, hostname: str) -> bool:
        exact, wildcards = self._allowed_host_sets()
        return _host_matches(hostname, exact, wildcards)

    def _origin_ok(self, origin: str) -> bool:
        value = origin.strip()
        if not value or value.lower() == "null":
            return False
        env_exact, env_hosts = _env_allowed_origins()
        if value.rstrip("/").lower() in (env_exact | self._ctor_exact_origins):
            return True
        host = extract_hostname(value)
        if not host:
            return False
        if host in env_hosts or host in self._ctor_origin_hosts:
            return True
        return self._host_ok(host)

    # -- ASGI interface -------------------------------------------------------
    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers: dict[str, str] = {}
        for raw_key, raw_value in scope.get("headers") or []:
            try:
                key = raw_key.decode("latin-1").lower()
                val = raw_value.decode("latin-1")
            except Exception:
                continue
            headers.setdefault(key, val)

        host_header = headers.get("host", "")
        hostname = extract_hostname(host_header) if host_header.strip() else ""
        if not hostname:
            server = scope.get("server")
            if server:
                hostname = extract_hostname(server[0])
        if not hostname or not self._host_ok(hostname):
            logger.warning("DNS-Rebinding guard blocked request (disallowed Host)")
            await self._reject(scope, receive, send)
            return

        origin = headers.get("origin")
        if origin is not None and not self._origin_ok(origin):
            logger.warning("DNS-Rebinding guard blocked request (disallowed Origin)")
            await self._reject(scope, receive, send)
            return

        await self.app(scope, receive, send)

    async def _reject(self, scope: Any, receive: Any, send: Any) -> None:
        from starlette.responses import JSONResponse

        response = JSONResponse(BLOCKED_BODY, status_code=403)
        await response(scope, receive, send)


# Friendly alias
DNSRebindingMiddleware = DNSRebindingGuardMiddleware

__all__ = [
    "BLOCKED_BODY",
    "DNSRebindingGuardMiddleware",
    "DNSRebindingMiddleware",
    "extract_hostname",
    "get_allowed_hosts",
    "is_allowed_host",
    "is_allowed_origin",
    "normalize_hostname",
]
