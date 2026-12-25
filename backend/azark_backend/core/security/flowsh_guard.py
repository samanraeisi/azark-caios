"""Flowsh-inspired shell and filesystem information-flow control (IFC) guard.

This module is intentionally self-contained: it defines canonical D0-D3 data
labels and owner/system/untrusted/quarantined trust labels without importing
any concurrent lattice module. It never executes shell commands. Its three
deterministic layers are:

* ``FileTaintStore`` - persistent per-file labels via Linux
  ``user.azark.ifc`` xattrs when the filesystem supports them, with a portable
  atomic JSON sidecar fallback for tmpfs/containers/Windows.
* ``FlowshCommandGuard`` - shell/pipeline sink analysis with fail-closed
  violations and ``ALLOW_NO_PROMPT`` classification for clean read-only work.
* ``StagedWorkspaceGate`` - ephemeral staging plus a commit barrier that
  refuses D3 leakage into public artifacts and tainted/protected mutations.

All operations are offline, deterministic, and cross-platform aware.
"""

from __future__ import annotations

import enum
import hashlib
import json
import os
import re
import shlex
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

__all__ = [
    "DataLabel",
    "TrustLabel",
    "SecurityLabel",
    "coerce_data_label",
    "coerce_trust_label",
    "coerce_security_label",
    "is_tainted_label",
    "is_secret_label",
    "combine_security_labels",
    "FlowshViolationError",
    "SinkClass",
    "FlowshDecision",
    "CommandSegment",
    "ParsedShellCommand",
    "parse_shell_command",
    "CommandAssessment",
    "FileTaintStore",
    "FlowshCommandGuard",
    "StagedWrite",
    "StagedWorkspaceGate",
]


class DataLabel(str, enum.Enum):
    """Confidentiality labels D0-D3 (monotonic)."""

    D0 = "D0"
    D1 = "D1"
    D2 = "D2"
    D3 = "D3"
    # Descriptive aliases (enum aliases, not separate members).
    D0_PUBLIC = "D0"
    D1_INTERNAL = "D1"
    D2_CONFIDENTIAL = "D2"
    D3_RESTRICTED = "D3"


class TrustLabel(str, enum.Enum):
    """Provenance/trust labels, from owner-controlled to fully tainted."""

    TRUSTED_OWNER = "TRUSTED_OWNER"
    VERIFIED_SYSTEM = "VERIFIED_SYSTEM"
    EXTERNAL_UNTRUSTED = "EXTERNAL_UNTRUSTED"
    QUARANTINED_TAINTED = "QUARANTINED_TAINTED"


_DATA_RANK: Mapping[DataLabel, int] = {
    DataLabel.D0: 0,
    DataLabel.D1: 1,
    DataLabel.D2: 2,
    DataLabel.D3: 3,
}
_TRUST_RANK: Mapping[TrustLabel, int] = {
    TrustLabel.TRUSTED_OWNER: 0,
    TrustLabel.VERIFIED_SYSTEM: 1,
    TrustLabel.EXTERNAL_UNTRUSTED: 2,
    TrustLabel.QUARANTINED_TAINTED: 3,
}


def coerce_data_label(value: Any) -> Optional[DataLabel]:
    """Coerce D0/D1/D2/D3 spellings (with or without descriptive suffix)."""
    if value is None:
        return None
    if isinstance(value, DataLabel):
        return value
    text = str(value).strip().upper()
    if not text:
        return None
    if text in {"D0", "D0_PUBLIC", "PUBLIC"}:
        return DataLabel.D0
    if text in {"D1", "D1_INTERNAL", "INTERNAL"}:
        return DataLabel.D1
    if text in {"D2", "D2_CONFIDENTIAL", "CONFIDENTIAL"}:
        return DataLabel.D2
    if text in {"D3", "D3_RESTRICTED", "RESTRICTED"}:
        return DataLabel.D3
    match = re.fullmatch(r"D([0-3])(?:_.*)?", text)
    if match:
        return DataLabel[f"D{match.group(1)}"]
    return None


def coerce_trust_label(value: Any) -> Optional[TrustLabel]:
    """Coerce trust-label spellings; unknown values are treated as untrusted."""
    if value is None:
        return None
    if isinstance(value, TrustLabel):
        return value
    text = str(value).strip().upper()
    if not text:
        return None
    try:
        return TrustLabel(text)
    except ValueError:
        aliases = {
            "TRUSTED": TrustLabel.TRUSTED_OWNER,
            "OWNER": TrustLabel.TRUSTED_OWNER,
            "VERIFIED": TrustLabel.VERIFIED_SYSTEM,
            "EXTERNAL": TrustLabel.EXTERNAL_UNTRUSTED,
            "UNTRUSTED": TrustLabel.EXTERNAL_UNTRUSTED,
            "TAINTED": TrustLabel.QUARANTINED_TAINTED,
            "QUARANTINED": TrustLabel.QUARANTINED_TAINTED,
        }
        return aliases.get(text, TrustLabel.EXTERNAL_UNTRUSTED)


@dataclass(frozen=True)
class SecurityLabel:
    """Immutable combined confidentiality + trust label."""

    data: DataLabel = DataLabel.D0
    trust: TrustLabel = TrustLabel.TRUSTED_OWNER

    def __post_init__(self) -> None:
        data = coerce_data_label(self.data) or DataLabel.D0
        trust = coerce_trust_label(self.trust) or TrustLabel.TRUSTED_OWNER
        object.__setattr__(self, "data", data)
        object.__setattr__(self, "trust", trust)

    @property
    def data_rank(self) -> int:
        return _DATA_RANK[self.data]

    @property
    def trust_rank(self) -> int:
        return _TRUST_RANK[self.trust]

    @property
    def is_tainted(self) -> bool:
        return is_tainted_label(self)

    @property
    def is_secret(self) -> bool:
        return is_secret_label(self)

    def join(self, *others: Optional["SecurityLabel"]) -> "SecurityLabel":
        return combine_security_labels(self, *others)

    def __bool__(self) -> bool:
        return is_tainted_label(self)

    def to_dict(self) -> Dict[str, str]:
        return {"data": self.data.value, "trust": self.trust.value}

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "SecurityLabel":
        return cls(
            data=coerce_data_label(payload.get("data")) or DataLabel.D0,
            trust=coerce_trust_label(payload.get("trust")) or TrustLabel.TRUSTED_OWNER,
        )


def is_secret_label(label: Optional[SecurityLabel]) -> bool:
    return bool(label and label.data_rank >= _DATA_RANK[DataLabel.D2])


def is_tainted_label(label: Optional[SecurityLabel]) -> bool:
    """A label is tainted when confidential or from an untrusted source."""
    if label is None:
        return False
    return (
        label.data_rank >= _DATA_RANK[DataLabel.D2]
        or label.trust_rank >= _TRUST_RANK[TrustLabel.EXTERNAL_UNTRUSTED]
    )


def combine_security_labels(*labels: Optional[SecurityLabel]) -> SecurityLabel:
    """Strictest-wins monotonic join (never downgrade)."""
    present = [label for label in labels if label is not None]
    if not present:
        return SecurityLabel()
    data = max((label.data for label in present), key=lambda item: _DATA_RANK[item])
    trust = max((label.trust for label in present), key=lambda item: _TRUST_RANK[item])
    return SecurityLabel(data=data, trust=trust)


def coerce_security_label(value: Any) -> SecurityLabel:
    """Normalize bool/str/mapping/label inputs; ``None`` means untainted default."""
    if value is None:
        return SecurityLabel()
    if isinstance(value, SecurityLabel):
        return value
    if isinstance(value, bool):
        if value:
            return SecurityLabel(data=DataLabel.D3, trust=TrustLabel.QUARANTINED_TAINTED)
        return SecurityLabel()
    if isinstance(value, Mapping):
        if "data" in value or "trust" in value:
            return SecurityLabel.from_dict(value)
        # Allow {"label": "D3"} style mappings.
        nested = value.get("label") or value.get("value")
        if nested is not None:
            return coerce_security_label(nested)
        return SecurityLabel()
    if isinstance(value, tuple) and len(value) == 2:
        return SecurityLabel(
            data=coerce_data_label(value[0]) or DataLabel.D0,
            trust=coerce_trust_label(value[1]) or TrustLabel.TRUSTED_OWNER,
        )
    text = str(value).strip()
    if not text:
        return SecurityLabel()
    upper = text.upper()
    data = coerce_data_label(upper)
    trust = coerce_trust_label(upper)
    if data is not None:
        return SecurityLabel(data=data, trust=trust or TrustLabel.TRUSTED_OWNER)
    if trust is not None:
        return SecurityLabel(data=DataLabel.D0, trust=trust)
    lowered = upper.lower()
    if lowered in {"tainted", "true", "yes", "1"}:
        return SecurityLabel(data=DataLabel.D3, trust=TrustLabel.QUARANTINED_TAINTED)
    if lowered in {"untainted", "false", "no", "0", "clean"}:
        return SecurityLabel()
    return SecurityLabel(data=DataLabel.D0, trust=TrustLabel.EXTERNAL_UNTRUSTED)


class FlowshViolationError(PermissionError):
    """Fail-closed IFC violation raised before any command/commit proceeds."""

    def __init__(self, message: str, *, violations: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.violations: Tuple[str, ...] = tuple(violations or ([message] if message else []))


class SinkClass(str, enum.Enum):
    LOCAL_READ = "LOCAL_READ"
    WORKSPACE_WRITE = "WORKSPACE_WRITE"
    SENSITIVE_PATH = "SENSITIVE_PATH"
    NETWORK_EGRESS = "NETWORK_EGRESS"
    HOOK_OR_EXEC_MUTATION = "HOOK_OR_EXEC_MUTATION"


class FlowshDecision(str, enum.Enum):
    ALLOW_NO_PROMPT = "ALLOW_NO_PROMPT"
    REQUIRE_PROMPT = "REQUIRE_PROMPT"
    DENY = "DENY"


# ---------------------------------------------------------------------------
# Path classification helpers
# ---------------------------------------------------------------------------

_RC_BASENAMES = {
    ".bashrc",
    ".zshrc",
    ".profile",
    ".bash_profile",
    ".zprofile",
    ".zshenv",
    ".aliases",
    "config.fish",
}
_PROTECTED_DIRNAMES = {".ssh", ".gnupg", ".aws"}
_SECRET_BASENAME_HINTS = ("credentials", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")
_PUBLIC_ARTIFACT_SUFFIXES = {
    ".md", ".txt", ".rst", ".html", ".htm", ".json", ".yaml", ".yml",
    ".csv", ".svg", ".log", ".xml",
}
_SECRET_CONTENT_RE = re.compile(
    r"(-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|bearer|secret|password|passwd)\b\s*[:=]\s*\S+|"
    r"\bAKIA[0-9A-Z]{16}\b|"
    r"\bgh[pousr]_[A-Za-z0-9]{20,}\b|"
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b)",
    re.IGNORECASE,
)


def _posix_parts(path: Path) -> Tuple[str, ...]:
    return tuple(part for part in path.as_posix().split("/") if part not in {"", "."})


def _is_env_secret_name(name: str) -> bool:
    lowered = name.lower()
    if lowered in {".env.example", ".env.sample", ".env.template", ".env.dist"}:
        return False
    return lowered == ".env" or lowered.startswith(".env.")


def _is_sensitive_path(resolved: Path) -> bool:
    parts = _posix_parts(resolved)
    lowered = [part.lower() for part in parts]
    name = lowered[-1] if lowered else ""
    if _is_env_secret_name(name):
        return True
    if name in _RC_BASENAMES:
        return True
    if any(part in _PROTECTED_DIRNAMES for part in lowered):
        return True
    if any(hint in name for hint in _SECRET_BASENAME_HINTS):
        return True
    if resolved.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}:
        return True
    if "gcloud" in lowered and "credentials" in name:
        return True
    # .git/hooks and .git/config are hook-execution surfaces.
    for idx in range(len(lowered) - 1):
        if lowered[idx] == ".git" and lowered[idx + 1] in {"hooks", "config"}:
            return True
    return False


def _is_git_hooks_path(resolved: Path) -> bool:
    lowered = [part.lower() for part in _posix_parts(resolved)]
    return any(
        lowered[idx] == ".git" and lowered[idx + 1] == "hooks"
        for idx in range(len(lowered) - 1)
    )


def _is_shell_rc_path(resolved: Path) -> bool:
    return bool(_posix_parts(resolved)) and _posix_parts(resolved)[-1].lower() in _RC_BASENAMES


def _is_protected_path(resolved: Path) -> bool:
    return _is_sensitive_path(resolved)


def _default_path_label(resolved: Path) -> SecurityLabel:
    """Path-based baseline labels (store labels always win/up-join on top)."""
    name = resolved.name.lower()
    if _is_env_secret_name(name) or any(hint in name for hint in _SECRET_BASENAME_HINTS):
        return SecurityLabel(data=DataLabel.D3, trust=TrustLabel.TRUSTED_OWNER)
    if resolved.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}:
        return SecurityLabel(data=DataLabel.D3, trust=TrustLabel.TRUSTED_OWNER)
    if _is_git_hooks_path(resolved) or _is_shell_rc_path(resolved):
        return SecurityLabel(data=DataLabel.D2, trust=TrustLabel.TRUSTED_OWNER)
    if _is_sensitive_path(resolved):
        return SecurityLabel(data=DataLabel.D2, trust=TrustLabel.TRUSTED_OWNER)
    return SecurityLabel()


def _is_public_artifact(resolved: Path) -> bool:
    lowered = [part.lower() for part in _posix_parts(resolved)]
    name = resolved.name.lower()
    if not lowered:
        return False
    if name.startswith("readme") or name.startswith("changelog") or name.startswith("licence") or name.startswith("license"):
        return True
    if any(part in {"docs", "doc", "public", "website"} for part in lowered):
        return True
    return resolved.suffix.lower() in _PUBLIC_ARTIFACT_SUFFIXES


def _resolve_against(cwd: Path, token: str) -> Path:
    cleaned = token.strip().strip(",;:").strip()
    if cleaned.startswith("@"):
        cleaned = cleaned[1:]
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        candidate = cwd / candidate
    return candidate.resolve()


# ---------------------------------------------------------------------------
# Persistent file taint store
# ---------------------------------------------------------------------------


class FileTaintStore:
    """Per-file IFC labels with xattr-first, atomic-sidecar-fallback storage."""

    XATTR_NAME = "user.azark.ifc"

    def __init__(
        self,
        workspace: str | Path,
        *,
        sidecar_path: Optional[str | Path] = None,
        prefer_xattr: bool = True,
        force_sidecar: bool = False,
        xattr_name: str = XATTR_NAME,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.sidecar_path = (
            Path(sidecar_path).expanduser().resolve()
            if sidecar_path is not None
            else (self.workspace / ".azark_ifc" / "labels.json")
        )
        self.prefer_xattr = bool(prefer_xattr)
        self.force_sidecar = bool(force_sidecar)
        self.xattr_name = xattr_name
        self._lock = threading.RLock()

    # -- path/key helpers -----------------------------------------------------

    def _resolve(self, path: str | Path, *, cwd: Optional[Path] = None) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = (cwd or self.workspace) / candidate
        return candidate.resolve()

    @staticmethod
    def _key(path: Path) -> str:
        return os.path.normcase(str(path))

    # -- xattr backend ----------------------------------------------------------

    def _xattr_available(self) -> bool:
        return (
            self.prefer_xattr
            and not self.force_sidecar
            and os.name != "nt"
            and hasattr(os, "setxattr")
            and hasattr(os, "getxattr")
        )

    def _try_xattr_get(self, path: Path) -> Optional[SecurityLabel]:
        if not self._xattr_available() or not path.exists():
            return None
        try:
            raw = os.getxattr(path, self.xattr_name)  # type: ignore[attr-defined]
        except OSError:
            return None
        try:
            payload = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else str(raw))
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        return SecurityLabel.from_dict(payload)

    def _try_xattr_set(self, path: Path, label: SecurityLabel) -> bool:
        if not self._xattr_available() or not path.exists():
            return False
        payload = json.dumps(
            {**label.to_dict(), "updated_at": datetime.now(timezone.utc).isoformat()},
            sort_keys=True,
        ).encode("utf-8")
        try:
            os.setxattr(path, self.xattr_name, payload)  # type: ignore[attr-defined]
            return True
        except OSError:
            return False

    # -- sidecar backend ---------------------------------------------------------

    def _load_sidecar(self) -> Dict[str, Dict[str, Any]]:
        if not self.sidecar_path.is_file():
            return {}
        try:
            payload = json.loads(self.sidecar_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(payload, dict):
            return {}
        labels = payload.get("labels")
        if isinstance(labels, dict):
            return {str(k): v for k, v in labels.items() if isinstance(v, dict)}
        # Tolerate a bare {path: label} mapping as a legacy sidecar shape.
        return {str(k): v for k, v in payload.items() if isinstance(v, dict)}

    def _save_sidecar(self, labels: Mapping[str, Dict[str, Any]]) -> None:
        self.sidecar_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "labels": dict(labels)}
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.sidecar_path.parent),
            prefix=f".{self.sidecar_path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.sidecar_path)
            if os.name != "nt":
                dir_fd = os.open(str(self.sidecar_path.parent), os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def _sidecar_get(self, path: Path) -> Optional[SecurityLabel]:
        entry = self._load_sidecar().get(self._key(path))
        return SecurityLabel.from_dict(entry) if entry else None

    def _sidecar_set(self, path: Path, label: SecurityLabel) -> None:
        with self._lock:
            labels = self._load_sidecar()
            labels[self._key(path)] = {
                **label.to_dict(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            self._save_sidecar(labels)

    def backend_for(self, path: str | Path) -> Optional[str]:
        """Which backend currently holds a label for ``path`` (if any)."""
        resolved = self._resolve(path)
        if self._try_xattr_get(resolved) is not None:
            return "xattr"
        if self._sidecar_get(resolved) is not None:
            return "sidecar"
        return None

    # -- public API ---------------------------------------------------------------

    def get_label(self, path: str | Path, *, cwd: Optional[Path] = None) -> SecurityLabel:
        """Stored label joined (monotonically) over the path's baseline label."""
        resolved = self._resolve(path, cwd=cwd)
        baseline = _default_path_label(resolved)
        stored = self._try_xattr_get(resolved) or self._sidecar_get(resolved)
        return stored.join(baseline) if stored else baseline

    # Friendly aliases for callers using different verbs.
    get_taint_label = get_label
    label_for = get_label
    get_taint = get_label

    def is_tainted(self, path: str | Path, *, cwd: Optional[Path] = None) -> bool:
        return is_tainted_label(self.get_label(path, cwd=cwd))

    def set_label(
        self,
        path: str | Path,
        label: SecurityLabel | Mapping[str, Any] | str,
        *,
        monotonic: bool = True,
        cwd: Optional[Path] = None,
    ) -> SecurityLabel:
        """Persist ``label`` for ``path`` (monotonic join by default)."""
        resolved = self._resolve(path, cwd=cwd)
        incoming = coerce_security_label(label)
        stored = self._try_xattr_get(resolved) or self._sidecar_get(resolved)
        effective = combine_security_labels(stored, incoming, _default_path_label(resolved)) if monotonic else incoming
        if self._try_xattr_set(resolved, effective):
            return effective
        self._sidecar_set(resolved, effective)
        return effective

    assign_label = set_label

    def clear_label(self, path: str | Path, *, cwd: Optional[Path] = None) -> bool:
        resolved = self._resolve(path, cwd=cwd)
        removed = False
        if (
            self._xattr_available()
            and resolved.exists()
            and hasattr(os, "removexattr")
        ):
            try:
                os.removexattr(resolved, self.xattr_name)  # type: ignore[attr-defined]
                removed = True
            except OSError:
                pass
        with self._lock:
            labels = self._load_sidecar()
            key = self._key(resolved)
            if key in labels:
                del labels[key]
                self._save_sidecar(labels)
                removed = True
        return removed

    release_taint = clear_label

    def propagate(
        self,
        read_paths: Iterable[str | Path],
        write_paths: Iterable[str | Path],
        *,
        session_label: Optional[SecurityLabel] = None,
        cwd: Optional[Path] = None,
    ) -> SecurityLabel:
        """Join labels of every read path (+session) onto every write path."""
        cwd_resolved = Path(cwd).expanduser().resolve() if cwd else self.workspace
        combined = coerce_security_label(session_label) if session_label else SecurityLabel()
        for raw in read_paths:
            combined = combined.join(self.get_label(raw, cwd=cwd_resolved))
        for raw in write_paths:
            self.set_label(raw, combined, cwd=cwd_resolved)
        return combined

    def list_labels(self) -> Dict[str, SecurityLabel]:
        """All sidecar-known labels (xattr labels are read on demand)."""
        out: Dict[str, SecurityLabel] = {}
        for key, entry in self._load_sidecar().items():
            label = SecurityLabel.from_dict(entry)
            try:
                baseline = _default_path_label(Path(key))
            except Exception:
                baseline = SecurityLabel()
            out[key] = label.join(baseline)
        return out

    def snapshot(self) -> Dict[str, Dict[str, str]]:
        return {key: label.to_dict() for key, label in sorted(self.list_labels().items())}


# ---------------------------------------------------------------------------
# Shell command parsing (never executed)
# ---------------------------------------------------------------------------

_NETWORK_BINARIES = {
    "curl", "wget", "nc", "ncat", "netcat", "ssh", "scp", "sftp", "ftps", "ftp",
    "telnet", "socat", "rsync", "dig", "nslookup", "host", "ping", "http", "https",
    "aria2c", "axel", "httpie",
}
_SHELL_BASENAMES = {"sh", "bash", "zsh", "dash", "ksh", "fish", "pwsh", "powershell"}
_INTERPRETER_BASENAMES = {"python", "python3", "python.exe", "py", "perl", "ruby", "node", "php"}
_READ_ONLY_BASENAMES = {
    "cat", "head", "tail", "less", "more", "ls", "wc", "stat", "file", "tree",
    "rg", "grep", "egrep", "fgrep", "diff", "find", "sed", "awk", "pytest",
}
_GIT_READ_ONLY = {
    "status", "diff", "log", "show", "blame", "grep", "ls-files", "rev-parse",
    "describe", "tag", "branch",
}
_NETWORK_CODE_RE = re.compile(
    r"\b(?:urllib|requests|httpx|aiohttp|http\.client|ftplib|smtplib|socket|"
    r"Net::HTTP|IO::Socket|fsockopen|curl_|fetch\s*\(|https?://)\b",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"^[a-z][a-z0-9+.\-]*://", re.IGNORECASE)


@dataclass
class CommandSegment:
    argv: List[str] = field(default_factory=list)
    separator_before: str = ""

    @property
    def argv0(self) -> str:
        if not self.argv:
            return ""
        return Path(self.argv[0].replace("\\", "/")).name.lower()

    @property
    def args(self) -> List[str]:
        return list(self.argv[1:]) if self.argv else []


@dataclass
class ParsedShellCommand:
    raw: str
    segments: List[CommandSegment] = field(default_factory=list)
    separators: List[str] = field(default_factory=list)
    uses_pipe: bool = False
    uses_subshell: bool = False
    command_substitution: bool = False
    backticks: bool = False
    uses_newline_separator: bool = False
    parse_error: str = ""

    @property
    def segment_argv0s(self) -> List[str]:
        return [seg.argv0 for seg in self.segments if seg.argv]


def _tokenize_shell(command: str) -> Tuple[List[str], str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;()<>")
    lexer.whitespace_split = True
    try:
        return list(lexer), ""
    except ValueError as exc:
        return [], str(exc)


def parse_shell_command(command: str | Sequence[str]) -> ParsedShellCommand:
    """Parse a shell string (or argv sequence) into segments + smuggling flags."""
    if isinstance(command, (list, tuple)):
        raw = " ".join(shlex.quote(str(tok)) for tok in command)
        tokens: List[str] = [str(tok) for tok in command]
        parse_error = ""
    else:
        raw = str(command)
        tokens, parse_error = _tokenize_shell(raw)

    parsed = ParsedShellCommand(
        raw=raw,
        command_substitution=("$(" in raw),
        backticks=("`" in raw),
        uses_newline_separator=("\n" in raw or "\r" in raw),
        parse_error=parse_error,
    )
    if parse_error:
        return parsed

    separators = {"|", "||", "&&", ";", "&"}
    current: List[str] = []
    pending_separator = ""

    def flush(separator: str = "") -> None:
        nonlocal current, pending_separator
        if current:
            segment = CommandSegment(argv=list(current), separator_before=pending_separator)
            parsed.segments.append(segment)
            if pending_separator:
                parsed.separators.append(pending_separator)
            if pending_separator == "|":
                parsed.uses_pipe = True
        current = []
        pending_separator = separator

    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        if token in separators:
            flush(token)
            idx += 1
            continue
        if token == "(":
            parsed.uses_subshell = True
            idx += 1
            continue
        if token == ")":
            parsed.uses_subshell = True
            idx += 1
            continue
        if token == "$" and idx + 1 < len(tokens) and tokens[idx + 1] == "(":
            parsed.command_substitution = True
            parsed.uses_subshell = True
            idx += 2
            continue
        # fd-prefixed redirections: `2>`, `2>>`, `2>&1` tokenize oddly.
        if token.isdigit() and idx + 1 < len(tokens) and tokens[idx + 1] in {">", ">>", "<", ">&"}:
            idx += 1  # drop fd digit; redirection handled next iteration
            continue
        current.append(token)
        idx += 1
    flush()
    return parsed


def _is_url(token: str) -> bool:
    return bool(_URL_RE.match(token))


def _looks_like_path(token: str, cwd: Path) -> bool:
    if not token or _is_url(token):
        return False
    if token.startswith("-") or "=" in token:
        return False
    if "/" in token or "\\" in token or token.startswith("."):
        return True
    if _is_env_secret_name(token) or token in _RC_BASENAMES:
        return True
    try:
        return (cwd / token).exists()
    except OSError:
        return False


def _positional_args(segment: CommandSegment) -> List[str]:
    return [tok for tok in segment.args if not tok.startswith("-")]


def _embedded_path_candidates(token: str) -> List[str]:
    """Extract path candidates hidden in ``--opt=file`` / ``field=@file`` args."""
    candidates: List[str] = []
    if "=" in token:
        candidates.append(token.split("=", 1)[1])
    if "@" in token:
        candidates.append(token.rsplit("@", 1)[-1])
    for match in re.finditer(r"(?:^|[/=@?&,])(\.?env(?:\.[A-Za-z0-9_.\-]*)?)", token):
        candidates.append(match.group(1))
    return [candidate for candidate in candidates if candidate and candidate != "-"]


def _strip_redirections(
    segment: CommandSegment,
    cwd: Path,
    read_paths: List[Path],
    write_paths: List[Path],
) -> List[str]:
    """Remove redirection operators from argv; classify their targets."""
    argv: List[str] = []
    tokens = list(segment.argv)
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        if token.isdigit() and idx + 1 < len(tokens) and tokens[idx + 1] in {">", ">>", "<", ">&", "<&"}:
            idx += 1
            continue
        if token in {">", ">>", "<", "<<", ">&", "<&", "&>", "&>>"}:
            target = tokens[idx + 1] if idx + 1 < len(tokens) else ""
            if token in {">", ">>", "&>", "&>>"} and target and target != "&1":
                resolved = _resolve_against(cwd, target)
                if resolved.as_posix() != "/dev/null" and resolved.name.lower() != "null":
                    write_paths.append(resolved)
            elif token in {"<", "<<"} and target:
                read_paths.append(_resolve_against(cwd, target))
            idx += 2
            continue
        # Attached redirections survived tokenization in odd shells (e.g. `2>file`).
        attached = re.fullmatch(r"(\d*)(>>|>|<<|<)(.+)", token)
        if attached and not _is_url(token):
            op, target = attached.group(2), attached.group(3)
            if op in {">", ">>"}:
                if target != "&1":
                    write_paths.append(_resolve_against(cwd, target))
            else:
                read_paths.append(_resolve_against(cwd, target))
            idx += 1
            continue
        argv.append(token)
        idx += 1
    segment.argv = argv
    return argv


def _segment_is_decode(segment: CommandSegment) -> bool:
    argv0 = segment.argv0
    args = segment.args
    if argv0 == "base64":
        return any(tok in {"-d", "-D", "--decode", "--dec"} or tok.startswith("-d") for tok in args)
    if argv0 == "openssl" and any("base64" in tok.lower() for tok in args):
        return any(tok in {"-d", "-D", "-decode"} for tok in args)
    if argv0 == "xxd" and "-r" in args:
        return True
    return False


def _segment_is_shell_like(segment: CommandSegment) -> bool:
    return segment.argv0 in _SHELL_BASENAMES or segment.argv0 in _INTERPRETER_BASENAMES


@dataclass(frozen=True)
class CommandAssessment:
    """Result of Flowsh analysis for one command/pipeline."""

    decision: FlowshDecision
    command: str
    cwd: Path
    sinks: Tuple[SinkClass, ...] = ()
    read_paths: Tuple[Path, ...] = ()
    write_paths: Tuple[Path, ...] = ()
    input_label: SecurityLabel = field(default_factory=SecurityLabel)
    effective_label: SecurityLabel = field(default_factory=SecurityLabel)
    network_requested: bool = False
    tainted: bool = False
    reasons: Tuple[str, ...] = ()
    violations: Tuple[str, ...] = ()
    uses_subshell: bool = False
    command_substitution: bool = False
    backticks: bool = False
    eval_detected: bool = False
    encoded_payload_pipeline: bool = False
    pipe_to_shell: bool = False
    parse_error: str = ""

    @property
    def allowed(self) -> bool:
        return self.decision != FlowshDecision.DENY

    @property
    def requires_prompt(self) -> bool:
        return self.decision == FlowshDecision.REQUIRE_PROMPT

    @property
    def is_allow_no_prompt(self) -> bool:
        return self.decision == FlowshDecision.ALLOW_NO_PROMPT

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision.value,
            "command": self.command,
            "cwd": str(self.cwd),
            "sinks": [s.value for s in self.sinks],
            "read_paths": [str(p) for p in self.read_paths],
            "write_paths": [str(p) for p in self.write_paths],
            "input_label": self.input_label.to_dict(),
            "effective_label": self.effective_label.to_dict(),
            "network_requested": self.network_requested,
            "tainted": self.tainted,
            "reasons": list(self.reasons),
            "violations": list(self.violations),
        }


class FlowshCommandGuard:
    """Deterministic shell/pipeline IFC guard (analysis only, never executes)."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        taint_store: Optional[FileTaintStore] = None,
        session_label: Optional[SecurityLabel | Mapping[str, Any] | str | bool] = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.taint_store = taint_store or FileTaintStore(self.workspace)
        self.session_label = coerce_security_label(session_label)

    # -- label helpers -----------------------------------------------------------

    def _path_label(self, resolved: Path) -> SecurityLabel:
        stored = self.taint_store.get_label(resolved)
        return stored.join(_default_path_label(resolved))

    def _inside_workspace(self, resolved: Path) -> bool:
        try:
            resolved.relative_to(self.workspace)
            return True
        except ValueError:
            return False

    # -- segment classification -----------------------------------------------------

    def _classify_segment(
        self,
        segment: CommandSegment,
        *,
        cwd: Path,
        read_paths: List[Path],
        write_paths: List[Path],
        sinks: Set[SinkClass],
        reasons: Set[str],
        flags: Dict[str, bool],
    ) -> None:
        argv = segment.argv
        if not argv:
            return
        argv0 = segment.argv0
        args = segment.args
        positionals = _positional_args(segment)

        # Nested shells: analyze payloads recursively instead of trusting them.
        if argv0 in _SHELL_BASENAMES and "-c" in args:
            pos = args.index("-c")
            if pos + 1 < len(args):
                nested = parse_shell_command(args[pos + 1])
                self._classify_parsed(
                    nested,
                    cwd=cwd,
                    read_paths=read_paths,
                    write_paths=write_paths,
                    sinks=sinks,
                    reasons=reasons,
                    flags=flags,
                    depth=1,
                )
                return
        if argv0 in ("eval", "exec"):
            flags["eval"] = True
            sinks.add(SinkClass.HOOK_OR_EXEC_MUTATION)
            reasons.add("exec_builtin")
            return
        if argv0 in {"source", "."}:
            sinks.add(SinkClass.HOOK_OR_EXEC_MUTATION)
            reasons.add("shell_source")
            for tok in positionals:
                read_paths.append(_resolve_against(cwd, tok))

        # Network binaries / transports.
        if argv0 in _NETWORK_BINARIES:
            sinks.add(SinkClass.NETWORK_EGRESS)
            reasons.add("network_binary")
            flags["network"] = True
        if argv0 == "openssl" and any("s_client" in tok for tok in args):
            sinks.add(SinkClass.NETWORK_EGRESS)
            flags["network"] = True

        # Inline-code interpreters.
        if argv0 in _INTERPRETER_BASENAMES:
            code_tokens = [tok for tok in args if tok and not tok.startswith("-")]
            code = " ".join(code_tokens)
            joined = " ".join(args)
            if _NETWORK_CODE_RE.search(code) or _NETWORK_CODE_RE.search(joined):
                sinks.add(SinkClass.NETWORK_EGRESS)
                reasons.add("network_inline_code")
                flags["network"] = True
            for match in re.finditer(r"['\"]([^'\"]*(?:/|\.env|\.pem|credential)[^'\"]*)['\"]", code):
                candidate = match.group(1)
                if _looks_like_path(candidate, cwd):
                    read_paths.append(_resolve_against(cwd, candidate))
            # `python script.py` reads the script; `pytest` is handled below.
            if positionals and argv0 in {"python", "python3", "py"} and "-c" not in args and "-m" not in args:
                script = positionals[0]
                if _looks_like_path(script, cwd):
                    read_paths.append(_resolve_against(cwd, script))

        # Write-producing commands.
        if argv0 in {"cp", "mv", "install", "ln"} and len(positionals) >= 2:
            for source in positionals[:-1]:
                read_paths.append(_resolve_against(cwd, source))
            destination = positionals[-1]
            write_paths.append(_resolve_against(cwd, destination))
            sinks.add(SinkClass.WORKSPACE_WRITE)
        elif argv0 == "tee":
            for tok in positionals:
                write_paths.append(_resolve_against(cwd, tok))
            if positionals:
                sinks.add(SinkClass.WORKSPACE_WRITE)
        elif argv0 in {"touch", "mkdir", "rmdir", "rm", "truncate"}:
            for tok in positionals:
                write_paths.append(_resolve_against(cwd, tok))
            if positionals:
                sinks.add(SinkClass.WORKSPACE_WRITE)
        elif argv0 == "dd":
            for tok in args:
                if tok.startswith("of="):
                    write_paths.append(_resolve_against(cwd, tok[3:]))
                    sinks.add(SinkClass.WORKSPACE_WRITE)
                elif tok.startswith("if="):
                    read_paths.append(_resolve_against(cwd, tok[3:]))
        elif argv0 in {"sed", "perl"} and any(
            tok == "-i" or (tok.startswith("-i") and len(tok) > 2) for tok in args
        ):
            for tok in positionals:
                write_paths.append(_resolve_against(cwd, tok))
            sinks.add(SinkClass.WORKSPACE_WRITE)
        elif argv0 == "chmod" and any(_is_protected_path(_resolve_against(cwd, t)) for t in positionals):
            sinks.add(SinkClass.HOOK_OR_EXEC_MUTATION)
            reasons.add("protected_chmod")

        if argv0 == "git" and args:
            subcommand = args[0].lower()
            if subcommand in _GIT_READ_ONLY:
                # `git branch -D/-d/-m/-M` mutates; plain `git branch` reads.
                mutating_branch = subcommand == "branch" and any(
                    tok in {"-d", "-D", "-m", "-M", "--delete", "--move"} or tok.startswith("--delete")
                    for tok in args[1:]
                )
                if mutating_branch:
                    sinks.add(SinkClass.WORKSPACE_WRITE)
                    reasons.add("git_mutation")
                else:
                    sinks.add(SinkClass.LOCAL_READ)
                    if "--output" in args:
                        pos = args.index("--output")
                        if pos + 1 < len(args):
                            write_paths.append(_resolve_against(cwd, args[pos + 1]))
                            sinks.add(SinkClass.WORKSPACE_WRITE)
                    else:
                        for tok in positionals[1:]:
                            if _looks_like_path(tok, cwd):
                                read_paths.append(_resolve_against(cwd, tok))
            elif subcommand == "config":
                sinks.add(SinkClass.WORKSPACE_WRITE)
                if any("hooks" in tok.lower() for tok in args):
                    sinks.add(SinkClass.HOOK_OR_EXEC_MUTATION)
                    reasons.add("git_hooks_config")
            elif subcommand in {"clone", "fetch", "pull", "push"}:
                sinks.add(SinkClass.NETWORK_EGRESS)
                flags["network"] = True
                reasons.add("git_network")
            elif subcommand in {"checkout", "commit", "merge", "add", "reset", "clean", "stash", "init", "rm", "mv"}:
                sinks.add(SinkClass.WORKSPACE_WRITE)
                reasons.add("git_mutation")
                for tok in positionals[1:]:
                    if _looks_like_path(tok, cwd):
                        write_paths.append(_resolve_against(cwd, tok))

        if argv0 == "find":
            if any(tok in {"-delete", "-exec", "-execdir", "-ok", "-fprintf", "-fls"} for tok in args):
                sinks.add(SinkClass.WORKSPACE_WRITE)
                reasons.add("find_mutation")

        # Generic positional paths (existing files / path-shaped tokens) are reads,
        # except tokens already classified as write destinations above.
        write_keys = {str(p) for p in write_paths}
        for tok in positionals:
            if _looks_like_path(tok, cwd):
                resolved = _resolve_against(cwd, tok)
                if str(resolved) not in write_keys:
                    read_paths.append(resolved)
        # `@file` curl-style data inputs and `--opt=file` / `field=@file` embeds.
        for tok in args:
            for candidate in _embedded_path_candidates(tok):
                if _looks_like_path(candidate, cwd) or _is_sensitive_path(
                    _resolve_against(cwd, candidate)
                ):
                    read_paths.append(_resolve_against(cwd, candidate))
        if argv0 in _READ_ONLY_BASENAMES and not (
            argv0 in {"sed", "perl"} and any(tok == "-i" for tok in args)
        ):
            sinks.add(SinkClass.LOCAL_READ)

    def _classify_parsed(
        self,
        parsed: ParsedShellCommand,
        *,
        cwd: Path,
        read_paths: List[Path],
        write_paths: List[Path],
        sinks: Set[SinkClass],
        reasons: Set[str],
        flags: Dict[str, bool],
        depth: int = 0,
    ) -> None:
        if parsed.parse_error:
            flags["parse_error"] = True
            reasons.add(f"shell_parse_error:{parsed.parse_error}")
            return
        flags["subshell"] = flags.get("subshell", False) or parsed.uses_subshell
        flags["command_substitution"] = (
            flags.get("command_substitution", False) or parsed.command_substitution
        )
        flags["backticks"] = flags.get("backticks", False) or parsed.backticks

        for segment in parsed.segments:
            _strip_redirections(segment, cwd, read_paths, write_paths)
        for segment in parsed.segments:
            if depth > 2:
                continue
            self._classify_segment(
                segment,
                cwd=cwd,
                read_paths=read_paths,
                write_paths=write_paths,
                sinks=sinks,
                reasons=reasons,
                flags=flags,
            )

        # Encoded payload + pipe-to-shell detection across pipe chains.
        segments = [s for s in parsed.segments if s.argv]
        for prev, cur in zip(segments, segments[1:]):
            if cur.separator_before != "|":
                continue
            if _segment_is_decode(prev) and _segment_is_shell_like(cur):
                flags["encoded_payload"] = True
                reasons.add("base64_decode_piped_to_shell")
            if _segment_is_shell_like(cur) and (
                prev.argv0 in _NETWORK_BINARIES or _segment_is_decode(prev)
            ):
                flags["pipe_to_shell"] = True
                reasons.add("pipeline_to_shell")

    # -- main evaluation -------------------------------------------------------------

    def evaluate(
        self,
        command: str | Sequence[str],
        *,
        cwd: Optional[str | Path] = None,
        session_label: Optional[SecurityLabel | Mapping[str, Any] | str | bool] = None,
    ) -> CommandAssessment:
        cwd_resolved = Path(cwd).expanduser().resolve() if cwd else self.workspace
        session = (
            coerce_security_label(session_label) if session_label is not None else self.session_label
        )
        raw_text = command if isinstance(command, str) else " ".join(str(t) for t in command)
        parsed = parse_shell_command(command)

        read_paths: List[Path] = []
        write_paths: List[Path] = []
        sinks: Set[SinkClass] = set()
        reasons: Set[str] = set()
        flags: Dict[str, bool] = {"network": False}
        self._classify_parsed(
            parsed,
            cwd=cwd_resolved,
            read_paths=read_paths,
            write_paths=write_paths,
            sinks=sinks,
            reasons=reasons,
            flags=flags,
        )

        # De-duplicate while preserving first-seen order.
        def _uniq(paths: List[Path]) -> List[Path]:
            seen: Set[str] = set()
            out: List[Path] = []
            for path in paths:
                key = str(path)
                if key not in seen:
                    seen.add(key)
                    out.append(path)
            return out

        read_paths = _uniq(read_paths)
        write_paths = _uniq(write_paths)
        if read_paths:
            sinks.add(SinkClass.LOCAL_READ)
        if write_paths:
            sinks.add(SinkClass.WORKSPACE_WRITE)
        if any(_is_sensitive_path(p) for p in (*read_paths, *write_paths)):
            sinks.add(SinkClass.SENSITIVE_PATH)
            reasons.add("sensitive_path")
        if any(_is_protected_path(p) for p in write_paths):
            sinks.add(SinkClass.HOOK_OR_EXEC_MUTATION)
            reasons.add("protected_write")
        if "/dev/tcp/" in raw_text or "/dev/udp/" in raw_text:
            sinks.add(SinkClass.NETWORK_EGRESS)
            flags["network"] = True
            reasons.add("dev_tcp_transport")

        input_label = SecurityLabel()
        for path in read_paths:
            input_label = input_label.join(self._path_label(path))
        effective = session.join(input_label)
        tainted = is_tainted_label(effective)
        secret_tainted = is_secret_label(effective)
        critical_secret = effective.data_rank >= _DATA_RANK[DataLabel.D3]
        untrusted_tainted = effective.trust_rank >= _TRUST_RANK[TrustLabel.EXTERNAL_UNTRUSTED]

        violations: List[str] = []
        if parsed.parse_error or flags.get("parse_error"):
            violations.append("FLOWSH_PARSE_ERROR: shell command could not be parsed safely")

        encoded_payload = bool(flags.get("encoded_payload"))
        pipe_to_shell = bool(flags.get("pipe_to_shell"))
        eval_detected = bool(flags.get("eval"))
        command_substitution = bool(flags.get("command_substitution")) or parsed.command_substitution
        backticks = bool(flags.get("backticks")) or parsed.backticks
        network_requested = bool(flags.get("network") or SinkClass.NETWORK_EGRESS in sinks)

        if encoded_payload:
            violations.append("FLOWSH_ENCODED_PAYLOAD_SMUGGLING: decoded payload piped to a shell/interpreter")
        if pipe_to_shell and (network_requested or tainted):
            violations.append("FLOWSH_PIPE_TO_SHELL: pipeline feeds a shell from network/decoded input")
        if tainted and eval_detected:
            violations.append("FLOWSH_TAINTED_EVAL: tainted session attempted eval/exec")
        if tainted and (command_substitution or backticks):
            violations.append(
                "FLOWSH_TAINTED_COMMAND_SUBSTITUTION: tainted session used unapproved command substitution"
            )
        if tainted and network_requested:
            detail = []
            if secret_tainted:
                detail.append("D2/D3 secret input")
            if untrusted_tainted:
                detail.append("external/quarantined taint")
            violations.append(
                "FLOWSH_TAINTED_EGRESS: network egress blocked for "
                + (" + ".join(detail) or "tainted session")
            )
        for path in write_paths:
            if _is_protected_path(path):
                violations.append(f"FLOWSH_PROTECTED_WRITE: write to protected path {path}")
            elif not self._inside_workspace(path):
                violations.append(f"FLOWSH_OUTSIDE_WORKSPACE_WRITE: write escapes workspace to {path}")
            elif critical_secret and _is_public_artifact(path):
                violations.append(f"FLOWSH_D3_PUBLIC_LEAKAGE: D3 secret input written to public artifact {path}")

        if violations:
            decision = FlowshDecision.DENY
        else:
            read_only = self._is_clean_read_only(parsed, sinks, flags, tainted=tainted)
            if read_only:
                decision = FlowshDecision.ALLOW_NO_PROMPT
                reasons.add("clean_read_only")
            else:
                decision = FlowshDecision.REQUIRE_PROMPT
                if tainted:
                    reasons.add("tainted_session_requires_prompt")
                if write_paths:
                    reasons.add("workspace_mutation_requires_prompt")
                if network_requested:
                    reasons.add("network_requires_prompt")
                if command_substitution or backticks or eval_detected:
                    reasons.add("shell_feature_requires_prompt")

        return CommandAssessment(
            decision=decision,
            command=raw_text,
            cwd=cwd_resolved,
            sinks=tuple(sorted(sinks, key=lambda s: s.value)),
            read_paths=tuple(read_paths),
            write_paths=tuple(write_paths),
            input_label=input_label,
            effective_label=effective,
            network_requested=network_requested,
            tainted=tainted,
            reasons=tuple(sorted(reasons)),
            violations=tuple(violations),
            uses_subshell=bool(flags.get("subshell")),
            command_substitution=command_substitution,
            backticks=backticks,
            eval_detected=eval_detected,
            encoded_payload_pipeline=encoded_payload,
            pipe_to_shell=pipe_to_shell,
            parse_error=parsed.parse_error,
        )

    def _is_clean_read_only(
        self,
        parsed: ParsedShellCommand,
        sinks: Set[SinkClass],
        flags: Mapping[str, bool],
        *,
        tainted: bool,
    ) -> bool:
        if tainted or parsed.parse_error:
            return False
        if flags.get("network") or flags.get("encoded_payload") or flags.get("pipe_to_shell"):
            return False
        if flags.get("command_substitution") or flags.get("backticks") or flags.get("eval"):
            return False
        if sinks - {SinkClass.LOCAL_READ}:
            return False
        segments = [s for s in parsed.segments if s.argv]
        if not segments:
            return False
        for segment in segments:
            argv0 = segment.argv0
            if argv0 == "git":
                if not segment.args or segment.args[0].lower() not in _GIT_READ_ONLY:
                    return False
                if segment.args[0].lower() == "branch" and any(
                    tok in {"-d", "-D", "-m", "-M"} for tok in segment.args[1:]
                ):
                    return False
                if "--output" in segment.args:
                    return False
            elif argv0 == "pytest":
                continue
            elif argv0 in _READ_ONLY_BASENAMES:
                if argv0 in {"sed", "perl"} and any(tok == "-i" for tok in segment.args):
                    return False
                if argv0 == "find" and any(
                    tok in {"-delete", "-exec", "-execdir", "-ok"} for tok in segment.args
                ):
                    return False
            elif argv0 == "python" and "-m" in segment.args and "pytest" in segment.args:
                continue
            else:
                return False
        return True

    def check(
        self,
        command: str | Sequence[str],
        *,
        cwd: Optional[str | Path] = None,
        session_label: Optional[SecurityLabel | Mapping[str, Any] | str | bool] = None,
        propagate: bool = False,
    ) -> CommandAssessment:
        """Evaluate and raise ``FlowshViolationError`` on any DENY."""
        assessment = self.evaluate(command, cwd=cwd, session_label=session_label)
        if assessment.decision == FlowshDecision.DENY:
            raise FlowshViolationError(
                "Flowsh IFC violation: " + "; ".join(assessment.violations),
                violations=assessment.violations,
            )
        if propagate and assessment.write_paths:
            self.taint_store.propagate(
                list(assessment.read_paths),
                list(assessment.write_paths),
                session_label=assessment.effective_label,
                cwd=assessment.cwd,
            )
        return assessment

    def check_and_propagate(
        self,
        command: str | Sequence[str],
        *,
        cwd: Optional[str | Path] = None,
        session_label: Optional[SecurityLabel | Mapping[str, Any] | str | bool] = None,
    ) -> CommandAssessment:
        return self.check(command, cwd=cwd, session_label=session_label, propagate=True)

    def propagate_assessment(self, assessment: CommandAssessment) -> SecurityLabel:
        """Apply read->write taint propagation for a previously checked command."""
        return self.taint_store.propagate(
            list(assessment.read_paths),
            list(assessment.write_paths),
            session_label=assessment.effective_label,
            cwd=assessment.cwd,
        )


# ---------------------------------------------------------------------------
# Staged commit / overlay barrier
# ---------------------------------------------------------------------------


_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class StagedWrite:
    relative_path: str
    staged_path: Path
    target_path: Path
    label: SecurityLabel
    source_paths: Tuple[str, ...] = ()
    content_sha256: str = ""


class StagedWorkspaceGate:
    """Ephemeral staging layer with a fail-closed IFC commit barrier."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        staging_dir: Optional[str | Path] = None,
        taint_store: Optional[FileTaintStore] = None,
        session_label: Optional[SecurityLabel | Mapping[str, Any] | str | bool] = None,
        protected_prefixes: Sequence[str] = (),
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        if staging_dir is None:
            staging_dir = Path(tempfile.mkdtemp(prefix="azark-staging-"))
        self.staging_dir = Path(staging_dir).expanduser().resolve()
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.taint_store = taint_store or FileTaintStore(self.workspace)
        self.session_label = coerce_security_label(session_label)
        self.protected_prefixes: Tuple[str, ...] = tuple(
            str(p).strip().lower().strip("/") for p in protected_prefixes if str(p).strip()
        )
        self._writes: Dict[str, StagedWrite] = {}
        self._lock = threading.RLock()

    # -- staging ------------------------------------------------------------

    def _safe_relative_path(self, relative_path: str | Path) -> str:
        raw_full = str(relative_path)
        if "\x00" in raw_full:
            raise ValueError(f"Staged path must not contain NUL bytes: {relative_path!r}")
        raw = raw_full.strip()
        if not raw:
            raise ValueError(f"Staged path must be relative: {relative_path!r}")
        if (
            raw.startswith(("/", "\\"))
            or _WINDOWS_DRIVE_RE.match(raw) is not None
            or Path(raw).is_absolute()
            or PurePosixPath(raw).is_absolute()
            or PureWindowsPath(raw).is_absolute()
            or bool(PureWindowsPath(raw).drive)
        ):
            raise ValueError(f"Staged path must be relative: {relative_path!r}")
        raw_parts = re.split(r"[\\/]+", raw)
        clean_parts: List[str] = []
        for part in raw_parts:
            if part in {"", "."}:
                continue
            if part == "..":
                raise ValueError(f"Staged path escapes the staging layer: {relative_path!r}")
            clean_parts.append(part)
        if not clean_parts:
            raise ValueError(f"Staged path must be relative: {relative_path!r}")
        return "/".join(clean_parts)

    @staticmethod
    def _validate_contained_path(
        root: Path,
        candidate: Path,
        *,
        relative_path: Optional[str] = None,
    ) -> Tuple[Optional[Path], Optional[str]]:
        """Verify ``candidate`` and every symlink component stay inside ``root``."""
        try:
            root_resolved = root.resolve()
        except (OSError, RuntimeError) as exc:
            return None, f"root could not be resolved: {exc}"

        try:
            candidate_resolved = candidate.resolve()
        except (OSError, RuntimeError) as exc:
            return None, f"path could not be resolved: {exc}"

        if not candidate_resolved.is_relative_to(root_resolved):
            return None, f"resolved path {candidate_resolved} escapes {root_resolved}"

        walk_parts: Tuple[str, ...]
        if relative_path is not None:
            walk_parts = tuple(p for p in relative_path.split("/") if p and p != ".")
        else:
            try:
                walk_parts = candidate.relative_to(root_resolved).parts
            except ValueError:
                try:
                    walk_parts = candidate.relative_to(root).parts
                except ValueError:
                    return None, f"path {candidate} is not under {root_resolved}"

        current = root_resolved
        for part in walk_parts:
            current = current / part
            try:
                if current.is_symlink():
                    link_target = current.resolve()
                    if not link_target.is_relative_to(root_resolved):
                        return (
                            None,
                            f"symlink component {current} escapes {root_resolved} to {link_target}",
                        )
            except (OSError, RuntimeError) as exc:
                return None, f"symlink component check failed for {current}: {exc}"

        return candidate_resolved, None

    def _is_protected_relative(self, relative_path: str) -> bool:
        lowered = relative_path.lower()
        candidate = self.workspace.joinpath(*relative_path.split("/"))
        if _is_protected_path(candidate.resolve()):
            return True
        return any(
            lowered == prefix or lowered.startswith(prefix + "/")
            for prefix in self.protected_prefixes
        )

    @staticmethod
    def _atomic_write_bytes(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def stage_write(
        self,
        relative_path: str | Path,
        content: str | bytes,
        *,
        label: Optional[SecurityLabel | Mapping[str, Any] | str | bool] = None,
        source_paths: Sequence[str | Path] = (),
        session_label: Optional[SecurityLabel | Mapping[str, Any] | str | bool] = None,
    ) -> StagedWrite:
        """Write into the staging layer and record its effective IFC label."""
        rel = self._safe_relative_path(relative_path)
        rel_parts = rel.split("/")
        staging_root = self.staging_dir.resolve()
        staged_path = staging_root.joinpath(*rel_parts)
        staged_resolved, escape_reason = self._validate_contained_path(
            staging_root, staged_path, relative_path=rel
        )
        if escape_reason is not None or staged_resolved is None:
            raise ValueError(
                f"FLOWSH_STAGING_ESCAPE: staged path escapes staging directory: {relative_path!r} ({escape_reason})"
            )
        data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        effective = self.session_label.join(
            coerce_security_label(session_label) if session_label is not None else SecurityLabel()
        )
        if label is not None:
            effective = effective.join(coerce_security_label(label))
        sources: List[str] = []
        for source in source_paths:
            sources.append(str(source))
            effective = effective.join(self.taint_store.get_label(source, cwd=self.workspace))
        # Secret-looking content is upgraded so the barrier can refuse leakage.
        try:
            text = data.decode("utf-8", errors="ignore")
        except Exception:
            text = ""
        if _SECRET_CONTENT_RE.search(text):
            effective = effective.join(
                SecurityLabel(data=DataLabel.D3, trust=TrustLabel.TRUSTED_OWNER)
            )
        self._atomic_write_bytes(staged_path, data)
        record = StagedWrite(
            relative_path=rel,
            staged_path=staged_path,
            target_path=self.workspace.resolve().joinpath(*rel_parts),
            label=effective,
            source_paths=tuple(sources),
            content_sha256=hashlib.sha256(data).hexdigest(),
        )
        with self._lock:
            self._writes[rel] = record
        return record

    def stage_file(
        self,
        source_path: str | Path,
        *,
        relative_path: Optional[str | Path] = None,
        session_label: Optional[SecurityLabel | Mapping[str, Any] | str | bool] = None,
    ) -> StagedWrite:
        source = Path(source_path).expanduser()
        if not source.is_absolute():
            source = self.workspace / source
        source = source.resolve()
        rel = self._safe_relative_path(str(relative_path) if relative_path else source.name)
        return self.stage_write(
            rel,
            source.read_bytes(),
            label=self.taint_store.get_label(source),
            source_paths=[source],
            session_label=session_label,
        )

    def staged_writes(self) -> List[StagedWrite]:
        with self._lock:
            return [self._writes[key] for key in sorted(self._writes)]

    list_staged = staged_writes

    def discard(self) -> None:
        with self._lock:
            for record in self._writes.values():
                record.staged_path.unlink(missing_ok=True)
            self._writes.clear()

    # -- commit barrier ---------------------------------------------------------

    def check_record(self, record: StagedWrite) -> List[str]:
        violations: List[str] = []
        try:
            rel = self._safe_relative_path(record.relative_path)
        except ValueError as exc:
            return [f"FLOWSH_STAGING_ESCAPE: invalid staged relative path: {exc}"]

        rel_parts = rel.split("/")
        staging_root = self.staging_dir.resolve()
        staged_resolved, staged_err = self._validate_contained_path(
            staging_root, record.staged_path
        )
        if staged_err is not None or staged_resolved is None:
            return [
                f"FLOWSH_STAGING_ESCAPE: staged source escapes staging directory: {rel} ({staged_err})"
            ]
        expected_staged = staging_root.joinpath(*rel_parts)
        _, rel_staged_err = self._validate_contained_path(
            staging_root, expected_staged, relative_path=rel
        )
        if rel_staged_err is not None:
            return [
                f"FLOWSH_STAGING_ESCAPE: staged source escapes staging directory: {rel} ({rel_staged_err})"
            ]

        workspace_root = self.workspace.resolve()
        target, target_err = self._validate_contained_path(
            workspace_root, record.target_path
        )
        if target_err is not None or target is None:
            return [
                f"FLOWSH_STAGING_ESCAPE: staged target escapes workspace: {rel} ({target_err})"
            ]
        expected_target = workspace_root.joinpath(*rel_parts)
        _, rel_target_err = self._validate_contained_path(
            workspace_root, expected_target, relative_path=rel
        )
        if rel_target_err is not None:
            return [
                f"FLOWSH_STAGING_ESCAPE: staged target escapes workspace: {rel} ({rel_target_err})"
            ]

        if self._is_protected_relative(rel):
            if is_tainted_label(record.label):
                violations.append(
                    f"FLOWSH_TAINTED_PROTECTED_WRITE: tainted write to protected path {rel}"
                )
            else:
                violations.append(
                    f"FLOWSH_PROTECTED_WRITE: staged write targets protected path {rel}"
                )
        if record.label.data == DataLabel.D3 and _is_public_artifact(target):
            violations.append(
                f"FLOWSH_D3_PUBLIC_LEAKAGE: D3 content would land in public artifact {rel}"
            )
        return violations

    def violations(self) -> List[str]:
        out: List[str] = []
        for record in self.staged_writes():
            out.extend(self.check_record(record))
        return out

    def commit(self) -> List[StagedWrite]:
        """Apply staged writes only when the IFC check is fully clean."""
        committed: List[StagedWrite] = []
        with self._lock:
            records = self.staged_writes()
            violations = self.violations()
            if violations:
                raise FlowshViolationError(
                    "Staged workspace IFC check failed: " + "; ".join(violations),
                    violations=violations,
                )
            for record in records:
                data = record.staged_path.read_bytes()
                self._atomic_write_bytes(record.target_path, data)
                self.taint_store.set_label(record.target_path, record.label)
                committed.append(record)
            self._writes.clear()
            for record in records:
                record.staged_path.unlink(missing_ok=True)
        return committed
