"""
Isolated Sandbox File Inspection and Controlled Patch Tools for AZARK OS (AZK-R10).
Enforces strict workspace containment, sensitive-file denylists, cryptographic patch
binding (SHA-256), and PolicyGate human approval before any filesystem mutation.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.tools.base import BaseTool
from core.tools.schemas import RiskLevel, ToolContract, ToolResult

SENSITIVE_PATH_PARTS = frozenset({".git", ".ssh", ".gnupg", "__pycache__", ".venv", "venv"})
SENSITIVE_FILE_NAMES = frozenset({".env", ".env.local", ".env.production", "id_rsa", "id_ed25519"})
SENSITIVE_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".sqlite", ".db"})
MAX_READ_BYTES = 65_536


def _resolve_sandbox_target(workspace_root: Path, raw_path: Any, *, must_exist: bool = True) -> Path:
    """
    Validates and resolves a relative file path strictly inside workspace_root.
    Blocks absolute paths, null bytes, symlink escapes, and sensitive secret files.
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("file_path must be a non-empty relative string.")

    cleaned = raw_path.strip()
    if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise PermissionError("Control characters are prohibited in file_path.")

    rel_candidate = Path(cleaned)
    if rel_candidate.is_absolute():
        raise PermissionError(f"Absolute paths are prohibited: '{cleaned}'.")

    for part in rel_candidate.parts:
        lower_part = part.lower()
        if lower_part in SENSITIVE_PATH_PARTS or lower_part.startswith(".env"):
            raise PermissionError(f"Access to sensitive path component '{part}' is blocked.")

    base = workspace_root.resolve()
    candidate = base / rel_candidate

    # Resolve symlinks on existing parent/target to prevent symlink escape
    resolved = candidate.resolve()
    if not resolved.is_relative_to(base):
        raise PermissionError(f"Path boundary violation: '{cleaned}' resolves outside sandbox '{base}'.")

    if resolved.name.lower() in SENSITIVE_FILE_NAMES or resolved.suffix.lower() in SENSITIVE_SUFFIXES:
        raise PermissionError(f"Access to sensitive file '{resolved.name}' is blocked.")

    if must_exist:
        if not resolved.exists():
            raise FileNotFoundError(f"File '{cleaned}' does not exist in sandbox workspace.")
        if not resolved.is_file():
            raise IsADirectoryError(f"Target '{cleaned}' is a directory, not a regular file.")

    return resolved


def _compute_unified_diff(
    rel_path: str,
    original_text: str,
    updated_text: str,
) -> Tuple[str, str, int, int]:
    """Computes deterministic Unified Diff, SHA-256 fingerprint, and line delta counts."""
    orig_lines = original_text.splitlines(keepends=True)
    new_lines = updated_text.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            orig_lines,
            new_lines,
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            lineterm="",
        )
    )
    diff_text = "\n".join(diff_lines)
    patch_sha256 = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()

    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    return diff_text, patch_sha256, added, removed


class SandboxReadFileTool(BaseTool):
    """
    Read-only sandbox file reader (LOW risk).
    Reads bounded UTF-8 text slices from files strictly inside the isolated workspace.
    """

    def __init__(self, workspace_root: Path = Path("./azark_workspace")):
        self.workspace_root = workspace_root.resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        super().__init__()

    @property
    def name(self) -> str:
        return "sandbox_read_file"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Reads UTF-8 text content from a file inside the isolated AZARK sandbox workspace "
                "with strict path containment and sensitive-file protection."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "Relative path to file inside the sandbox workspace.",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "Optional 1-based start line.",
                        "default": 1,
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "Optional 1-based inclusive end line.",
                        "default": 250,
                    },
                },
                "required": ["file_path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "content": {"type": "string"},
                    "total_lines": {"type": "integer"},
                    "sha256": {"type": "string"},
                },
            },
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        allowed_keys = {"file_path", "start_line", "end_line"}
        extra_keys = [k for k in kwargs if k not in allowed_keys]
        if extra_keys:
            return ToolResult(
                success=False,
                data=None,
                evidence="ARGUMENT_BOUNDARY_VIOLATION",
                error_message=f"Unexpected arguments rejected: {extra_keys}.",
            )

        raw_path = kwargs.get("file_path")
        start_line = kwargs.get("start_line", 1)
        end_line = kwargs.get("end_line", 250)
        if not isinstance(start_line, int) or not isinstance(end_line, int) or start_line < 1 or end_line < start_line:
            return ToolResult(
                success=False,
                data=None,
                evidence="INVALID_LINE_RANGE",
                error_message="start_line and end_line must be positive integers with end_line >= start_line.",
            )

        try:
            target = _resolve_sandbox_target(self.workspace_root, raw_path, must_exist=True)
            raw_bytes = target.read_bytes()
            if len(raw_bytes) > MAX_READ_BYTES:
                return ToolResult(
                    success=False,
                    data=None,
                    evidence="FILE_TOO_LARGE",
                    error_message=f"File exceeds maximum allowed sandbox read size ({MAX_READ_BYTES} bytes).",
                )
            text = raw_bytes.decode("utf-8")
        except (ValueError, PermissionError, FileNotFoundError, IsADirectoryError, UnicodeDecodeError) as exc:
            return ToolResult(
                success=False,
                data=None,
                evidence="SANDBOX_READ_DENIED",
                error_message=str(exc),
            )

        lines = text.splitlines()
        sliced = "\n".join(lines[start_line - 1 : min(end_line, len(lines))])
        rel_display = str(target.relative_to(self.workspace_root))
        file_sha = hashlib.sha256(raw_bytes).hexdigest()

        return ToolResult(
            success=True,
            data={
                "file_path": rel_display,
                "content": sliced,
                "total_lines": len(lines),
                "sha256": file_sha,
            },
            evidence=f"Read '{rel_display}' lines {start_line}..{min(end_line, len(lines))} (sha256={file_sha[:12]})",
            error_message=None,
        )


class SandboxProposePatchTool(BaseTool):
    """
    Dry-run Unified Diff generator (LOW risk).
    Validates exact snippet match inside a sandbox file and produces a cryptographic
    patch_sha256 without mutating the filesystem.
    """

    def __init__(self, workspace_root: Path = Path("./azark_workspace")):
        self.workspace_root = workspace_root.resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        super().__init__()

    @property
    def name(self) -> str:
        return "sandbox_propose_patch"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Generates a dry-run Unified Diff and SHA-256 patch fingerprint for a target file "
                "in the sandbox workspace without modifying disk state."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "expected_original": {"type": "string"},
                    "replacement_content": {"type": "string"},
                },
                "required": ["file_path", "expected_original", "replacement_content"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "unified_diff": {"type": "string"},
                    "patch_sha256": {"type": "string"},
                    "lines_added": {"type": "integer"},
                    "lines_removed": {"type": "integer"},
                },
            },
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        allowed_keys = {"file_path", "expected_original", "replacement_content"}
        extra_keys = [k for k in kwargs if k not in allowed_keys]
        if extra_keys:
            return ToolResult(
                success=False,
                data=None,
                evidence="ARGUMENT_BOUNDARY_VIOLATION",
                error_message=f"Unexpected arguments rejected: {extra_keys}.",
            )

        raw_path = kwargs.get("file_path")
        expected_original = kwargs.get("expected_original")
        replacement_content = kwargs.get("replacement_content")
        if not isinstance(expected_original, str) or not expected_original:
            return ToolResult(
                success=False,
                data=None,
                evidence="INVALID_PATCH_SPEC",
                error_message="expected_original must be a non-empty string.",
            )
        if not isinstance(replacement_content, str):
            return ToolResult(
                success=False,
                data=None,
                evidence="INVALID_PATCH_SPEC",
                error_message="replacement_content must be a string.",
            )

        try:
            target = _resolve_sandbox_target(self.workspace_root, raw_path, must_exist=True)
            current_text = target.read_text(encoding="utf-8")
        except (ValueError, PermissionError, FileNotFoundError, IsADirectoryError, UnicodeDecodeError) as exc:
            return ToolResult(
                success=False,
                data=None,
                evidence="SANDBOX_PATCH_PROPOSAL_DENIED",
                error_message=str(exc),
            )

        match_count = current_text.count(expected_original)
        if match_count == 0:
            return ToolResult(
                success=False,
                data=None,
                evidence="PATCH_CONTEXT_MISMATCH",
                error_message="expected_original snippet was not found in target file.",
            )
        if match_count > 1:
            return ToolResult(
                success=False,
                data=None,
                evidence="PATCH_AMBIGUOUS_MATCH",
                error_message=f"expected_original matched {match_count} locations; provide more surrounding context.",
            )

        updated_text = current_text.replace(expected_original, replacement_content, 1)
        rel_display = str(target.relative_to(self.workspace_root))
        diff_text, patch_sha256, added, removed = _compute_unified_diff(
            rel_display, current_text, updated_text
        )

        return ToolResult(
            success=True,
            data={
                "file_path": rel_display,
                "unified_diff": diff_text,
                "patch_sha256": patch_sha256,
                "lines_added": added,
                "lines_removed": removed,
            },
            evidence=f"Proposed patch on '{rel_display}' (+{added}/-{removed}, sha256={patch_sha256[:12]})",
            error_message=None,
        )


class SandboxApplyPatchTool(BaseTool):
    """
    Controlled sandbox file patch applier (HIGH risk).
    Requires PolicyGate single-use ApprovalGrant via TrustedExecutionContext and verifies
    exact SHA-256 patch binding before performing an atomic filesystem replacement.
    """

    def __init__(self, workspace_root: Path = Path("./azark_workspace")):
        self.workspace_root = workspace_root.resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        super().__init__()

    @property
    def name(self) -> str:
        return "sandbox_apply_patch"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Applies a PolicyGate-approved code patch atomically to a file inside the isolated "
                "AZARK sandbox workspace after verifying expected_patch_sha256."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "expected_original": {"type": "string"},
                    "replacement_content": {"type": "string"},
                    "expected_patch_sha256": {"type": "string"},
                },
                "required": [
                    "file_path",
                    "expected_original",
                    "replacement_content",
                    "expected_patch_sha256",
                ],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "patch_sha256": {"type": "string"},
                    "lines_added": {"type": "integer"},
                    "lines_removed": {"type": "integer"},
                    "applied": {"type": "boolean"},
                },
            },
            risk_level=RiskLevel.HIGH,
            requires_human_approval=True,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        allowed_keys = {
            "file_path",
            "expected_original",
            "replacement_content",
            "expected_patch_sha256",
        }
        extra_keys = [k for k in kwargs if k not in allowed_keys]
        if extra_keys:
            return ToolResult(
                success=False,
                data=None,
                evidence="ARGUMENT_BOUNDARY_VIOLATION",
                error_message=f"Unexpected arguments rejected: {extra_keys}.",
            )

        raw_path = kwargs.get("file_path")
        expected_original = kwargs.get("expected_original")
        replacement_content = kwargs.get("replacement_content")
        expected_sha = kwargs.get("expected_patch_sha256")

        if not isinstance(expected_original, str) or not expected_original:
            return ToolResult(
                success=False,
                data=None,
                evidence="INVALID_PATCH_SPEC",
                error_message="expected_original must be a non-empty string.",
            )
        if not isinstance(replacement_content, str):
            return ToolResult(
                success=False,
                data=None,
                evidence="INVALID_PATCH_SPEC",
                error_message="replacement_content must be a string.",
            )
        if not isinstance(expected_sha, str) or len(expected_sha.strip()) != 64:
            return ToolResult(
                success=False,
                data=None,
                evidence="INVALID_PATCH_DIGEST",
                error_message="expected_patch_sha256 must be a valid 64-character SHA-256 hex digest.",
            )

        try:
            target = _resolve_sandbox_target(self.workspace_root, raw_path, must_exist=True)
            current_text = target.read_text(encoding="utf-8")
        except (ValueError, PermissionError, FileNotFoundError, IsADirectoryError, UnicodeDecodeError) as exc:
            return ToolResult(
                success=False,
                data=None,
                evidence="SANDBOX_PATCH_APPLY_DENIED",
                error_message=str(exc),
            )

        match_count = current_text.count(expected_original)
        if match_count != 1:
            return ToolResult(
                success=False,
                data=None,
                evidence="PATCH_CONTEXT_MISMATCH",
                error_message=f"expected_original matched {match_count} locations (expected exactly 1).",
            )

        updated_text = current_text.replace(expected_original, replacement_content, 1)
        rel_display = str(target.relative_to(self.workspace_root))
        _, actual_sha256, added, removed = _compute_unified_diff(
            rel_display, current_text, updated_text
        )

        if actual_sha256 != expected_sha.strip().lower():
            return ToolResult(
                success=False,
                data=None,
                evidence="PATCH_DIGEST_MISMATCH",
                error_message=(
                    f"Patch SHA-256 mismatch: expected '{expected_sha.strip().lower()}', "
                    f"computed '{actual_sha256}'."
                ),
            )

        # Atomic replacement inside sandbox directory
        tmp_fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".azark_patch_")
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as tmp_file:
                tmp_file.write(updated_text)
            os.replace(tmp_name, str(target))
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        return ToolResult(
            success=True,
            data={
                "file_path": rel_display,
                "patch_sha256": actual_sha256,
                "lines_added": added,
                "lines_removed": removed,
                "applied": True,
            },
            evidence=f"Applied approved patch to '{rel_display}' (+{added}/-{removed}, sha256={actual_sha256[:12]})",
            error_message=None,
        )
