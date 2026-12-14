"""
Bounded, single-purpose diagnostic tools for AZARK OS (AZK-R7).
Replaces unrestricted shell/interpreter execution with strictly typed, path-bounded capabilities.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.tools.base import BaseTool
from core.tools.schemas import RiskLevel, ToolContract, ToolResult


def _discover_git_root() -> Path:
    """Walks upward from this module to locate the nearest .git repository root."""
    current = Path(__file__).resolve().parent
    for parent in [current, *current.parents]:
        if (parent / ".git").exists():
            return parent
    return Path.cwd().resolve()


class GitStatusInspectTool(BaseTool):
    """
    Read-only Git repository inspection tool (Scope A).
    Executes fixed, parameterless inspection commands without accepting model CLI flags.
    """

    def __init__(self, repo_root: Optional[Path] = None):
        self.repo_root = (repo_root or _discover_git_root()).resolve()
        super().__init__()

    @property
    def name(self) -> str:
        return "git_status_inspect"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Inspects current Git branch, HEAD commit hash, working tree status, and diff summary "
                "in strictly read-only mode."
            ),
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "branch": {"type": "string"},
                    "head_commit": {"type": "string"},
                    "is_clean": {"type": "boolean"},
                    "status_lines": {"type": "array", "items": {"type": "string"}},
                    "diff_stat": {"type": "string"},
                },
            },
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
        )

    def _run_git(self, args: List[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(self.repo_root),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        if kwargs:
            return ToolResult(
                success=False,
                data=None,
                evidence="ARGUMENT_BOUNDARY_VIOLATION",
                error_message=f"git_status_inspect accepts no arguments; received {list(kwargs.keys())}.",
            )

        if not (self.repo_root / ".git").exists():
            return ToolResult(
                success=False,
                data=None,
                evidence="MISSING_GIT_REPOSITORY",
                error_message=f"No .git directory found at '{self.repo_root}'.",
            )

        try:
            branch_proc = self._run_git(["rev-parse", "--abbrev-ref", "HEAD"])
            head_proc = self._run_git(["rev-parse", "--short", "HEAD"])
            status_proc = self._run_git(["status", "--porcelain=v1"])
            diff_proc = self._run_git(["diff", "--stat"])

            if status_proc.returncode != 0:
                err = status_proc.stderr.strip() or "git status returned non-zero exit code."
                return ToolResult(
                    success=False,
                    data=None,
                    evidence=f"exit_code={status_proc.returncode}",
                    error_message=err,
                )

            status_lines = [line for line in status_proc.stdout.splitlines() if line.strip()]
            payload: Dict[str, Any] = {
                "branch": branch_proc.stdout.strip() if branch_proc.returncode == 0 else "unknown",
                "head_commit": head_proc.stdout.strip() if head_proc.returncode == 0 else "unknown",
                "is_clean": len(status_lines) == 0,
                "status_lines": status_lines[:200],
                "diff_stat": diff_proc.stdout.strip() if diff_proc.returncode == 0 else "",
            }
            return ToolResult(
                success=True,
                data=payload,
                evidence=f"git_status_inspect verified on {payload['branch']}@{payload['head_commit']}",
                error_message=None,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(
                success=False,
                data=None,
                evidence="GIT_INSPECT_TIMEOUT",
                error_message="Git status inspection timed out after 10 seconds.",
            )
        except Exception as exc:
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message=str(exc),
            )


class BoundedPytestTool(BaseTool):
    """
    Controlled diagnostic pytest runner (Scope B).
    Requires TrustedExecutionContext authorization and restricts execution strictly to targets inside tests/.
    """

    def __init__(self, backend_root: Optional[Path] = None, timeout_seconds: int = 30):
        default_root = Path(__file__).resolve().parents[2]
        self.backend_root = (backend_root or default_root).resolve()
        self.timeout_seconds = timeout_seconds
        super().__init__()

    @property
    def name(self) -> str:
        return "bounded_pytest_run"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Runs pytest in isolated mode on a validated relative target path inside tests/ "
                "(e.g. 'tests/security/test_ambient_trust_hardening.py'). Rejects CLI flags and path escapes."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "target_path": {
                        "type": "string",
                        "description": "Relative path inside tests/ directory.",
                    }
                },
                "required": ["target_path"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "exit_code": {"type": "integer"},
                    "target": {"type": "string"},
                    "passed": {"type": "boolean"},
                    "stdout": {"type": "string"},
                    "stderr": {"type": "string"},
                },
            },
            risk_level=RiskLevel.MEDIUM,
            requires_human_approval=True,
        )

    def _validate_target(self, target_path: Any) -> Path:
        if not isinstance(target_path, str) or not target_path.strip():
            raise ValueError("target_path must be a non-empty string.")

        cleaned = target_path.strip()
        if cleaned.startswith("-"):
            raise PermissionError(f"CLI flag injection blocked in target_path: '{cleaned}'.")
        if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
            raise PermissionError("Control characters are prohibited in target_path.")

        rel_candidate = Path(cleaned)
        if rel_candidate.is_absolute():
            raise PermissionError(f"Absolute paths are prohibited: '{cleaned}'.")

        tests_root = (self.backend_root / "tests").resolve()
        resolved_target = (self.backend_root / rel_candidate).resolve()

        if not resolved_target.is_relative_to(tests_root):
            raise PermissionError(
                f"Path boundary violation: '{cleaned}' resolves outside allowed tests/ root."
            )

        if not resolved_target.exists():
            raise FileNotFoundError(f"Test target does not exist: '{cleaned}'.")

        if resolved_target.is_file() and resolved_target.suffix != ".py":
            raise PermissionError(f"Only Python (.py) test files or test directories are allowed: '{cleaned}'.")

        return resolved_target.relative_to(self.backend_root)

    def _run(self, **kwargs: Any) -> ToolResult:
        extra_keys = [k for k in kwargs if k != "target_path"]
        if extra_keys:
            return ToolResult(
                success=False,
                data=None,
                evidence="ARGUMENT_BOUNDARY_VIOLATION",
                error_message=f"Unexpected arguments rejected: {extra_keys}.",
            )

        raw_target = kwargs.get("target_path")
        try:
            safe_rel_path = self._validate_target(raw_target)
        except (PermissionError, ValueError, FileNotFoundError) as exc:
            return ToolResult(
                success=False,
                data=None,
                evidence="BOUNDARY_VIOLATION",
                error_message=str(exc),
            )

        safe_env = os.environ.copy()
        safe_env["PYTHONPATH"] = str(self.backend_root)
        safe_env["AZARK_AMBIENT_TRUST"] = "false"

        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", str(safe_rel_path), "-q", "-p", "no:cacheprovider"],
                cwd=str(self.backend_root),
                env=safe_env,
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
            )
            passed = proc.returncode == 0
            return ToolResult(
                success=passed,
                data={
                    "exit_code": proc.returncode,
                    "target": str(safe_rel_path),
                    "passed": passed,
                    "stdout": proc.stdout[-4000:],
                    "stderr": proc.stderr[-2000:],
                },
                evidence=f"pytest target={safe_rel_path} exit_code={proc.returncode}",
                error_message=None if passed else f"Pytest failed with exit code {proc.returncode}.",
            )
        except subprocess.TimeoutExpired:
            return ToolResult(
                success=False,
                data=None,
                evidence="PYTEST_TIMEOUT",
                error_message=f"Bounded pytest execution timed out after {self.timeout_seconds}s.",
            )
        except Exception as exc:
            return ToolResult(
                success=False,
                data=None,
                evidence=None,
                error_message=str(exc),
            )


class WorkspaceListTool(BaseTool):
    """
    Read-only workspace directory listing tool (Scope A).
    Prevents path traversal and symlink escapes outside the configured workspace root.
    """

    def __init__(self, workspace_root: Path = Path("./azark_workspace")):
        self.workspace_root = workspace_root.resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        super().__init__()

    @property
    def name(self) -> str:
        return "workspace_list_files"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description="Lists files and directories inside the isolated AZARK workspace sandbox.",
            input_schema={
                "type": "object",
                "properties": {
                    "subpath": {
                        "type": "string",
                        "description": "Optional relative directory path inside workspace.",
                        "default": "",
                    }
                },
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "subpath": {"type": "string"},
                    "entries": {"type": "array"},
                },
            },
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
        )

    def _run(self, **kwargs: Any) -> ToolResult:
        extra_keys = [k for k in kwargs if k != "subpath"]
        if extra_keys:
            return ToolResult(
                success=False,
                data=None,
                evidence="ARGUMENT_BOUNDARY_VIOLATION",
                error_message=f"Unexpected arguments rejected: {extra_keys}.",
            )

        subpath = kwargs.get("subpath", "")
        if not isinstance(subpath, str):
            return ToolResult(
                success=False,
                data=None,
                evidence="BOUNDARY_VIOLATION",
                error_message="subpath must be a string.",
            )

        base = self.workspace_root.resolve()
        target = (base / subpath).resolve()
        if not target.is_relative_to(base):
            return ToolResult(
                success=False,
                data=None,
                evidence="PATH_TRAVERSAL_DENIED",
                error_message=f"Path traversal denied: '{subpath}' escapes workspace '{base}'.",
            )

        if not target.exists():
            return ToolResult(
                success=False,
                data=None,
                evidence="PATH_NOT_FOUND",
                error_message=f"Subpath '{subpath}' does not exist in workspace.",
            )

        if target.is_file():
            entries = [
                {
                    "name": target.name,
                    "type": "file",
                    "size_bytes": target.stat().st_size,
                }
            ]
        else:
            entries = []
            for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name))[:200]:
                entries.append(
                    {
                        "name": item.name,
                        "type": "dir" if item.is_dir() else "file",
                        "size_bytes": item.stat().st_size if item.is_file() else None,
                    }
                )

        return ToolResult(
            success=True,
            data={"subpath": subpath, "entries": entries},
            evidence=f"Listed {len(entries)} entries in workspace subpath '{subpath or '.'}'",
            error_message=None,
        )


class KiwixSearchTool(BaseTool):
    """
    Read-only offline ZIM knowledge search & content extraction tool.
    Combines kiwix-search CLI index lookup with local kiwix-serve (127.0.0.1:8090)
    article extraction to return both matched titles and real documentation excerpts.
    """

    def __init__(self, zim_dir: Optional[Path] = None, kiwix_url: Optional[str] = None):
        default_dir = _discover_git_root() / "data" / "kiwix_zim"
        self.zim_dir = (zim_dir or default_dir).resolve()
        self.kiwix_url = (kiwix_url or os.getenv("KIWIX_URL", "http://127.0.0.1:8090")).rstrip("/")
        super().__init__()

    @property
    def name(self) -> str:
        return "kiwix_search"

    @property
    def contract(self) -> ToolContract:
        return ToolContract(
            name=self.name,
            description=(
                "Searches local offline Kiwix ZIM archives and extracts real article content "
                "(Python, FastAPI, PostgreSQL, Docker, Redis, TypeScript, React, Next.js, Git, "
                "Bash, NumPy, PyTorch, CS, Math, Physics, and Persian Wikipedia)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 200},
                    "archive_filter": {"type": "string", "maxLength": 64},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 15},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "archives_searched": {"type": "integer"},
                    "matches": {"type": "array"},
                    "article_excerpt": {"type": "string"},
                    "article_title": {"type": "string"},
                },
            },
            risk_level=RiskLevel.LOW,
            requires_human_approval=False,
        )

    def _fetch_top_article_excerpt(self, query: str, archive_filter: str) -> tuple[str, str]:
        """Fetches top matching article HTML from local kiwix-serve (8090) and extracts clean text."""
        import html as html_lib
        import re
        import urllib.parse
        import urllib.request

        try:
            lang_filter = "fas" if any("\u0600" <= ch <= "\u06ff" for ch in query) else "eng"
            search_url = f"{self.kiwix_url}/search?pattern={urllib.parse.quote(query)}&books.filter.lang={lang_filter}"
            req = urllib.request.Request(search_url, headers={"User-Agent": "AZARK-OS-KiwixClient/1.0"})
            search_html = urllib.request.urlopen(req, timeout=4.0).read().decode("utf-8", errors="ignore")

            links = re.findall(
                r'<a\s+href="(/content/[^"]+)"[^>]*>(.*?)</a>',
                search_html,
                flags=re.DOTALL | re.IGNORECASE,
            )
            if not links:
                return "", ""

            chosen_href, chosen_raw_title = links[0]
            if archive_filter:
                for href, raw_t in links:
                    if archive_filter in href.lower():
                        chosen_href, chosen_raw_title = href, raw_t
                        break

            clean_title = re.sub(r"<[^>]+>", "", html_lib.unescape(chosen_raw_title)).strip()
            art_url = f"{self.kiwix_url}{chosen_href}"
            art_req = urllib.request.Request(art_url, headers={"User-Agent": "AZARK-OS-KiwixClient/1.0"})
            art_html = urllib.request.urlopen(art_req, timeout=5.0).read().decode("utf-8", errors="ignore")

            # Strip scripts, styles, nav tags and extract readable text + code blocks
            art_html = re.sub(r"<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", art_html, flags=re.DOTALL | re.IGNORECASE)
            art_html = re.sub(r"<(br|p|div|h[1-6]|li|pre|tr)[^>]*>", "\n", art_html, flags=re.IGNORECASE)
            text = re.sub(r"<[^>]+>", " ", html_lib.unescape(art_html))
            lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
            cleaned = "\n".join(ln for ln in lines if ln)
            return clean_title, cleaned[:2200]
        except Exception:
            return "", ""

    def _run(self, **kwargs: Any) -> ToolResult:
        allowed_keys = {"query", "archive_filter", "limit"}
        extra_keys = set(kwargs.keys()) - allowed_keys
        if extra_keys:
            return ToolResult(
                success=False,
                data=None,
                evidence="ARGUMENT_BOUNDARY_VIOLATION",
                error_message=f"Unexpected arguments for kiwix_search: {sorted(extra_keys)}",
            )

        query = str(kwargs.get("query", "")).strip()
        if not query:
            return ToolResult(
                success=False,
                data=None,
                evidence="EMPTY_QUERY",
                error_message="kiwix_search requires a non-empty 'query' string.",
            )

        archive_filter = str(kwargs.get("archive_filter", "")).strip().lower()
        try:
            limit = min(max(int(kwargs.get("limit", 6)), 1), 15)
        except (TypeError, ValueError):
            limit = 6

        if not self.zim_dir.exists() or not self.zim_dir.is_dir():
            return ToolResult(
                success=False,
                data=None,
                evidence="MISSING_ZIM_DIRECTORY",
                error_message=f"Kiwix ZIM directory not found at '{self.zim_dir}'.",
            )

        all_zims = sorted(self.zim_dir.glob("*.zim"))
        if not all_zims:
            return ToolResult(
                success=False,
                data=None,
                evidence="NO_ZIM_ARCHIVES",
                error_message="No .zim archives found in local Kiwix vault.",
            )

        has_persian = any("\u0600" <= ch <= "\u06ff" for ch in query)
        if archive_filter:
            selected_zims = [z for z in all_zims if archive_filter in z.name.lower()] or all_zims
        elif has_persian:
            fa_zims = [z for z in all_zims if "_fa_" in z.name.lower()]
            selected_zims = fa_zims or all_zims
        else:
            tech_zims = [z for z in all_zims if "_fa_" not in z.name.lower()]
            selected_zims = tech_zims or all_zims

        import shutil
        kiwix_cli = shutil.which("kiwix-search")
        matches: List[Dict[str, str]] = []
        searched_count = 0
        if kiwix_cli:
            for zim_path in selected_zims:
                if len(matches) >= limit:
                    break
                try:
                    proc = subprocess.run(
                        [kiwix_cli, str(zim_path), query],
                        shell=False,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=8,
                    )
                    searched_count += 1
                    if proc.returncode != 0:
                        continue
                    for line in proc.stdout.splitlines():
                        title = line.strip()
                        if not title or title.startswith("No stemming for language"):
                            continue
                        matches.append({"archive": zim_path.name, "title": title})
                        if len(matches) >= limit:
                            break
                except Exception:
                    continue
        else:
            # Cross-platform fallback (e.g. Windows 11): query local kiwix-serve HTTP index
            import html as html_lib
            import re
            import urllib.parse
            import urllib.request
            try:
                lang_filter = "fas" if has_persian else "eng"
                search_url = f"{self.kiwix_url}/search?pattern={urllib.parse.quote(query)}&books.filter.lang={lang_filter}"
                req = urllib.request.Request(search_url, headers={"User-Agent": "AZARK-OS-KiwixClient/1.0"})
                raw_html = urllib.request.urlopen(req, timeout=4.0).read().decode("utf-8", errors="ignore")
                searched_count = len(selected_zims)
                for href, raw_title in re.findall(r'<a\s+href="(/content/[^"]+)"[^>]*>(.*?)</a>', raw_html, flags=re.DOTALL | re.IGNORECASE):
                    if archive_filter and archive_filter not in href.lower():
                        continue
                    clean_title = re.sub(r"<[^>]+>", "", html_lib.unescape(raw_title)).strip()
                    if clean_title:
                        matches.append({"archive": href.split("/")[2] if len(href.split("/")) > 2 else "kiwix", "title": clean_title})
                    if len(matches) >= limit:
                        break
            except Exception:
                pass

        article_title, article_excerpt = self._fetch_top_article_excerpt(query, archive_filter)

        return ToolResult(
            success=True,
            data={
                "query": query,
                "archives_searched": searched_count,
                "matches": matches,
                "article_title": article_title,
                "article_excerpt": article_excerpt,
            },
            evidence=f"kiwix_search found {len(matches)} offline matches across {searched_count} ZIM archives",
            error_message=None,
        )
