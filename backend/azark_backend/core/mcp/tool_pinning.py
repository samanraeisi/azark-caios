"""
AZARK OS — MCP Tool Definition SHA-256 Hash Pinning (OWASP MCP03: Rug Pull).

Defends against tool poisoning where a compromised or malicious MCP server
silently mutates a tool's ``description`` (hidden prompt injection) or
``inputSchema`` between ``tools/list`` calls — including the classic
``notifications/tools/list_changed`` rug pull — after the tool was already
trusted and allowlisted.

Model (fail-closed on drift):
  * First observation of a tool from an enabled server is pinned (TOFU:
    trust on first use) unless the store is created in strict mode
    (``tofu=False``), where unpinned tools are rejected.
  * Every later observation is re-hashed over the canonical payload
    ``(server_name, tool_name, description, inputSchema)`` serialized as
    sorted-key JSON. Any drift quarantines the tool for the rest of the
    session and raises :class:`ToolPinMismatchError` with a SECURITY AUDIT
    warning on the ``AZARK.MCP.ToolPinning`` logger.
  * The owner (and only the owner, via an explicit call) may restore access
    with :meth:`ToolPinStore.repin_tool`, which records the new digest and
    clears the quarantine. Re-pinning is audit-logged as a WARNING.

Pins persist atomically (temp file + ``os.replace``) to a per-user path:
``AZARK_MCP_TOOL_PINS_PATH`` when set, else
``%LOCALAPPDATA%/azark-core/mcp_tool_pins.json`` on Windows and
``~/.local/share/azark-core/mcp_tool_pins.json`` on POSIX. A corrupt or
unsupported pin file fails closed at load time instead of silently
re-trusting everything (an attacker deleting the pins must not re-TOFU
poisoned tools).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

logger = logging.getLogger("AZARK.MCP.ToolPinning")

TOOL_PINS_ENV_VAR = "AZARK_MCP_TOOL_PINS_PATH"
PIN_STORE_VERSION = 1

__all__ = [
    "PIN_STORE_VERSION",
    "TOOL_PINS_ENV_VAR",
    "ToolPinMismatchError",
    "ToolPinRecord",
    "ToolPinStore",
    "ToolPinStoreError",
    "UnpinnedToolError",
    "canonical_tool_payload",
    "compute_tool_digest",
    "default_tool_pins_path",
    "tool_digest_from_definition",
]


class ToolPinStoreError(RuntimeError):
    """The persisted pin store is corrupt, unreadable, or unsupported (fail-closed)."""


class ToolPinMismatchError(PermissionError):
    """A tool definition drifted from its pinned digest (rug pull / poisoning)."""

    def __init__(
        self,
        message: str,
        *,
        server_name: str = "",
        tool_name: str = "",
        expected_digest: Optional[str] = None,
        actual_digest: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.server_name = server_name
        self.tool_name = tool_name
        self.expected_digest = expected_digest
        self.actual_digest = actual_digest


class UnpinnedToolError(ToolPinMismatchError):
    """Strict mode: tool has no pin and TOFU pinning is disabled."""


def default_tool_pins_path(*, os_name: Optional[str] = None) -> Path:
    """Portable per-user pin-store path (env override, then OS default).

    ``os_name`` defaults to ``os.name`` and exists so offline tests can
    exercise the Windows branch on a POSIX host (patching ``os.name`` itself
    would flip ``pathlib.Path`` to an uninstantiable flavor).
    """
    override = (os.getenv(TOOL_PINS_ENV_VAR) or "").strip()
    if override:
        return Path(override).expanduser()
    if (os_name or os.name) == "nt":
        local_app_data = (os.getenv("LOCALAPPDATA") or "").strip()
        if local_app_data:
            return Path(local_app_data) / "azark-core" / "mcp_tool_pins.json"
        return Path.home() / "AppData" / "Local" / "azark-core" / "mcp_tool_pins.json"
    return Path.home() / ".local" / "share" / "azark-core" / "mcp_tool_pins.json"


def _normalize_schema(input_schema: Any) -> Any:
    """Canonical schema form: a missing schema is the adapter's empty-object default."""
    if input_schema is None:
        return {"type": "object"}
    return input_schema


def canonical_tool_payload(
    server_name: str,
    tool_name: str,
    description: Optional[str],
    input_schema: Any,
) -> dict[str, Any]:
    """The exact dict hashed for a tool definition (sorted-key JSON downstream)."""
    return {
        "server_name": str(server_name),
        "tool_name": str(tool_name),
        "description": "" if description is None else str(description),
        "inputSchema": _normalize_schema(input_schema),
    }


def compute_tool_digest(
    server_name: str,
    tool_name: str,
    description: Optional[str],
    input_schema: Any,
) -> str:
    """Deterministic SHA-256 over the canonical (sorted-key JSON) tool payload."""
    canonical = json.dumps(
        canonical_tool_payload(server_name, tool_name, description, input_schema),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def tool_digest_from_definition(server_name: str, definition: Mapping[str, Any]) -> str:
    """Digest for an MCP tool definition mapping (``name``/``description``/``inputSchema``)."""
    schema = definition.get("inputSchema", definition.get("input_schema"))
    return compute_tool_digest(
        server_name,
        str(definition.get("name") or definition.get("tool_name") or ""),
        definition.get("description"),
        schema,
    )


@dataclass
class ToolPinRecord:
    """One trusted tool-definition pin."""

    server_name: str
    tool_name: str
    digest: str
    pinned_at: str
    last_verified_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sha256": self.digest,
            "pinned_at": self.pinned_at,
            "last_verified_at": self.last_verified_at,
        }

    @classmethod
    def from_dict(cls, server_name: str, tool_name: str, raw: Mapping[str, Any]) -> "ToolPinRecord":
        digest = str(raw.get("sha256") or raw.get("digest") or "").strip().lower()
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ToolPinStoreError(
                f"Pin for tool '{server_name}.{tool_name}' has a malformed SHA-256 digest."
            )
        return cls(
            server_name=server_name,
            tool_name=tool_name,
            digest=digest,
            pinned_at=str(raw.get("pinned_at") or ""),
            last_verified_at=raw.get("last_verified_at"),
        )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ToolPinStore:
    """Atomic, fail-closed store of trusted MCP tool-definition digests.

    ``path=None`` resolves :func:`default_tool_pins_path`. ``tofu=True``
    (default) pins a tool the first time it is observed; ``tofu=False`` is
    strict mode where unpinned tools are rejected until explicitly pinned.
    """

    path: Optional[Path] = None
    tofu: bool = True
    _pins: dict[tuple[str, str], ToolPinRecord] = field(default_factory=dict, repr=False)
    _quarantined: set[tuple[str, str]] = field(default_factory=set, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        if self.path is None:
            self.path = default_tool_pins_path()
        else:
            self.path = Path(self.path).expanduser()
        self._load()

    # -- persistence -----------------------------------------------------

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ToolPinStoreError(
                f"MCP tool pin store at {self.path} is unreadable/corrupt; "
                f"refusing to start fail-closed: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise ToolPinStoreError(f"MCP tool pin store at {self.path} has an invalid shape.")
        version = raw.get("version", PIN_STORE_VERSION)
        if not isinstance(version, int) or version > PIN_STORE_VERSION:
            raise ToolPinStoreError(
                f"MCP tool pin store version {version!r} is unsupported (max {PIN_STORE_VERSION})."
            )
        tools = raw.get("tools") or {}
        if not isinstance(tools, dict):
            raise ToolPinStoreError("MCP tool pin store 'tools' section is malformed.")
        pins: dict[tuple[str, str], ToolPinRecord] = {}
        for server_name, server_tools in tools.items():
            if not isinstance(server_tools, dict):
                raise ToolPinStoreError(f"MCP tool pin store entry for '{server_name}' is malformed.")
            for tool_name, record_raw in server_tools.items():
                if not isinstance(record_raw, dict):
                    raise ToolPinStoreError(
                        f"MCP tool pin for '{server_name}.{tool_name}' is malformed."
                    )
                record = ToolPinRecord.from_dict(str(server_name), str(tool_name), record_raw)
                pins[(record.server_name, record.tool_name)] = record
        self._pins = pins

    def _save_locked(self) -> None:
        """Atomically persist pins (temp file in same dir + os.replace). Caller holds the lock."""
        assert self.path is not None
        payload: dict[str, Any] = {"version": PIN_STORE_VERSION, "tools": {}}
        for (server_name, tool_name), record in sorted(self._pins.items()):
            payload["tools"].setdefault(server_name, {})[tool_name] = record.to_dict()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), suffix=".tmp", prefix=self.path.name + "."
        )
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, sort_keys=True, ensure_ascii=False)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    # -- queries ----------------------------------------------------------

    def get_pin(self, server_name: str, tool_name: str) -> Optional[ToolPinRecord]:
        with self._lock:
            return self._pins.get((str(server_name), str(tool_name)))

    def list_pins(self) -> dict[str, dict[str, ToolPinRecord]]:
        with self._lock:
            grouped: dict[str, dict[str, ToolPinRecord]] = {}
            for (server_name, tool_name), record in self._pins.items():
                grouped.setdefault(server_name, {})[tool_name] = record
            return grouped

    def is_quarantined(self, server_name: str, tool_name: str) -> bool:
        with self._lock:
            return (str(server_name), str(tool_name)) in self._quarantined

    def quarantined_tools(self) -> frozenset[tuple[str, str]]:
        with self._lock:
            return frozenset(self._quarantined)

    # -- pinning ----------------------------------------------------------

    def _new_record(self, server_name: str, tool_name: str, digest: str) -> ToolPinRecord:
        now = _utc_now_iso()
        return ToolPinRecord(
            server_name=server_name,
            tool_name=tool_name,
            digest=digest,
            pinned_at=now,
            last_verified_at=now,
        )

    def pin_tool(
        self,
        server_name: str,
        tool_name: str,
        description: Optional[str],
        input_schema: Any,
    ) -> ToolPinRecord:
        """Explicitly pin a tool. Refuses to overwrite a differing existing pin.

        Use :meth:`repin_tool` for the deliberate owner override.
        """
        server_name, tool_name = str(server_name), str(tool_name)
        digest = compute_tool_digest(server_name, tool_name, description, input_schema)
        with self._lock:
            existing = self._pins.get((server_name, tool_name))
            if existing is not None:
                if existing.digest == digest:
                    return existing
                raise ToolPinMismatchError(
                    f"MCP tool '{server_name}.{tool_name}' is already pinned to a different "
                    f"definition (pinned sha256={existing.digest[:12]}…, observed "
                    f"{digest[:12]}…). Refusing to overwrite; use repin_tool() for an "
                    "explicit owner re-pin.",
                    server_name=server_name,
                    tool_name=tool_name,
                    expected_digest=existing.digest,
                    actual_digest=digest,
                )
            record = self._new_record(server_name, tool_name, digest)
            self._pins[(server_name, tool_name)] = record
            self._save_locked()
            logger.info(
                "SECURITY AUDIT: pinned MCP tool '%s.%s' sha256=%s (explicit pin)",
                server_name, tool_name, digest,
            )
            return record

    def repin_tool(
        self,
        server_name: str,
        tool_name: str,
        description: Optional[str],
        input_schema: Any,
    ) -> ToolPinRecord:
        """Owner-explicit re-pin: replace the trusted digest and clear quarantine."""
        server_name, tool_name = str(server_name), str(tool_name)
        digest = compute_tool_digest(server_name, tool_name, description, input_schema)
        with self._lock:
            previous = self._pins.get((server_name, tool_name))
            record = self._new_record(server_name, tool_name, digest)
            self._pins[(server_name, tool_name)] = record
            self._quarantined.discard((server_name, tool_name))
            self._save_locked()
            logger.warning(
                "SECURITY AUDIT: owner RE-PINNED MCP tool '%s.%s' sha256 %s -> %s",
                server_name,
                tool_name,
                (previous.digest[:12] + "…") if previous else "(none)",
                digest,
            )
            return record

    def remove_pin(self, server_name: str, tool_name: str) -> bool:
        """Remove a pin (owner action; the tool must then re-TOFU or be re-pinned)."""
        key = (str(server_name), str(tool_name))
        with self._lock:
            removed = self._pins.pop(key, None) is not None
            self._quarantined.discard(key)
            if removed:
                self._save_locked()
                logger.warning(
                    "SECURITY AUDIT: owner REMOVED pin for MCP tool '%s.%s'",
                    key[0], key[1],
                )
            return removed

    # -- verification -------------------------------------------------------

    def verify_tool(
        self,
        server_name: str,
        tool_name: str,
        description: Optional[str],
        input_schema: Any,
    ) -> ToolPinRecord:
        """Verify one tool definition against its pin (TOFU-pinning on first sight).

        Raises :class:`ToolPinMismatchError` (tool quarantined) on drift, or
        :class:`UnpinnedToolError` in strict mode for a never-pinned tool.
        """
        server_name, tool_name = str(server_name), str(tool_name)
        if not server_name or not tool_name:
            raise ToolPinMismatchError(
                "MCP tool definition is missing server/tool name; refusing fail-closed.",
                server_name=server_name,
                tool_name=tool_name,
            )
        digest = compute_tool_digest(server_name, tool_name, description, input_schema)
        with self._lock:
            record = self._pins.get((server_name, tool_name))
            if record is None:
                if not self.tofu:
                    raise UnpinnedToolError(
                        f"MCP tool '{server_name}.{tool_name}' has no pin and TOFU is "
                        "disabled (strict mode); refusing fail-closed.",
                        server_name=server_name,
                        tool_name=tool_name,
                        actual_digest=digest,
                    )
                record = self._new_record(server_name, tool_name, digest)
                self._pins[(server_name, tool_name)] = record
                self._save_locked()
                logger.info(
                    "SECURITY AUDIT: TOFU-pinned MCP tool '%s.%s' sha256=%s",
                    server_name, tool_name, digest,
                )
                return record
            if record.digest != digest:
                self._quarantined.add((server_name, tool_name))
                logger.warning(
                    "SECURITY AUDIT: MCP tool definition DRIFT (possible rug pull / tool "
                    "poisoning) for '%s.%s': pinned sha256=%s observed sha256=%s — tool "
                    "QUARANTINED until owner re-pin via repin_tool().",
                    server_name, tool_name, record.digest, digest,
                )
                raise ToolPinMismatchError(
                    f"MCP tool '{server_name}.{tool_name}' definition changed since it was "
                    f"pinned (pinned sha256={record.digest[:12]}…, observed "
                    f"{digest[:12]}…). Tool quarantined fail-closed; owner must explicitly "
                    "re-pin via repin_tool() to restore access.",
                    server_name=server_name,
                    tool_name=tool_name,
                    expected_digest=record.digest,
                    actual_digest=digest,
                )
            record.last_verified_at = _utc_now_iso()
            return record

    def verify_tools(
        self,
        server_name: str,
        definitions: Iterable[Mapping[str, Any]],
    ) -> list[ToolPinRecord]:
        """Verify a discovered ``tools/list`` batch fail-closed.

        Definitions are mappings with ``name``, ``description`` and
        ``inputSchema`` (``input_schema`` accepted). The first drifted tool
        is quarantined and raises :class:`ToolPinMismatchError`; tools
        already verified/pinned earlier in the batch keep their pins.
        """
        records: list[ToolPinRecord] = []
        for definition in definitions:
            tool_name = str(definition.get("name") or definition.get("tool_name") or "")
            schema = definition.get("inputSchema", definition.get("input_schema"))
            records.append(
                self.verify_tool(
                    server_name,
                    tool_name,
                    definition.get("description"),
                    schema,
                )
            )
        return records
