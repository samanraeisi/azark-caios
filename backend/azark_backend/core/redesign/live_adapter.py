"""Live-worktree adapter connecting the redesign router to real git worktrees.

Fail-closed contract: if git is unavailable, the resolved repository is not
a valid git worktree, or the target slice is missing/traversing, construction
or ``run`` raises instead of fabricating success (the router maps that to
503/400). Successful dry runs create a real isolated ``git worktree`` on a
``redesign/<run_id>`` branch under a bounded worktree root, inspect the real
slice, compile phase skills, snapshot Props contracts, write a deterministic
dry-run blueprint, and park in ``PENDING_OWNER_APPROVAL``. Approval preserves
the branch for explicit owner merge (never auto-merges); rollback removes
the worktree and deletes the temporary branch, leaving ``main`` untouched.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from threading import RLock
from typing import Any, Literal

from .models import (
    HITLReadyPayload,
    HITLReviewPacket,
    HITLReviewReadyEvent,
    RedesignRun,
    RedesignRunStatus,
    RedesignStage,
    RedesignTaskSpec,
    ScreenshotMetadata,
    StateDeltaEvent,
    StateDeltaPayload,
    StepStartedEvent,
    StepStartedPayload,
    ToolCallStartEvent,
    ToolCallStartPayload,
    VerificationResult,
    WCAGDelta,
    WcagViolation,
)
from .pipeline import REQUIRED_SKILLS, lint_design_document
from .preview_manager import PreviewManager
from .worktree_manager import _MARKER_NAME, WorktreeHandle, WorktreeManager

logger = logging.getLogger("AZARK.Reddesign.LiveAdapter")

_REF_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_INTERFACE_RE = re.compile(
    r"export\s+(?:interface|type)\s+(\w+)(?:\s+extends[^{]+)?\s*\{([^}]*)\}", re.DOTALL
)
_FUNCTION_RE = re.compile(r"export\s+(?:async\s+)?function\s+(\w+)\s*\(([^)]*)\)")
_ARROW_RE = re.compile(r"export\s+const\s+(\w+)\s*=\s*\(([^)]*)\)")
_PERSIAN_RE = re.compile(r"[\u0600-\u06FF]")
_IMG_NO_ALT_RE = re.compile(r"<img(?![^>]*\balt\s*=)[^>]*>", re.IGNORECASE)
_BUTTON_NO_TYPE_RE = re.compile(r"<button(?![^>]*\btype\s*=)[^>]*>", re.IGNORECASE)
_EXCLUDED_DIRS = {".git", "node_modules", ".next", "dist", "build"}
ModelProfile = Literal["auto", "fast", "deep"]
_GATEWAY_LOCK = RLock()
_DEFAULT_GATEWAYS: dict[str, Any] = {}
_DEFAULT_AIRLLM_PROVIDER: Any = None


def _default_gateway_for_profile(profile: str) -> Any:
    """Create lazy gateway facades that share the canonical AirLLM worker."""
    global _DEFAULT_AIRLLM_PROVIDER
    with _GATEWAY_LOCK:
        gateway = _DEFAULT_GATEWAYS.get(profile)
        if gateway is not None:
            return gateway
        from core.llm.gateway import UniversalLLMProvider
        from core.llm.providers.airllm_provider import AirLLMProvider

        if _DEFAULT_AIRLLM_PROVIDER is None:
            _DEFAULT_AIRLLM_PROVIDER = AirLLMProvider()
        gateway = UniversalLLMProvider(
            airllm_provider=_DEFAULT_AIRLLM_PROVIDER,
            profile=profile,
        )
        _DEFAULT_GATEWAYS[profile] = gateway
        return gateway


def _goal_aware_excerpt(content: str, goal: str, budget: int) -> str:
    """Select exact source windows around goal-relevant JSX and styling."""
    lines = content.splitlines()
    if len(content) <= budget:
        return content
    if budget <= 0 or not lines:
        return ""

    goal_terms = {
        term.lower() for term in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", goal)
    }
    synonyms = {
        "status": {"state", "health", "indicator"},
        "pill": {"badge", "chip", "tag"},
        "header": {"title", "heading", "toolbar"},
        "card": {"panel", "summary", "tile"},
        "button": {"action", "control"},
    }
    terms = goal_terms | {
        alias for term in goal_terms for alias in synonyms.get(term, set())
    }
    keyword_re = (
        re.compile(
            r"\b(?:" + "|".join(re.escape(term) for term in sorted(terms)) + r")\b",
            re.IGNORECASE,
        )
        if terms
        else None
    )

    # Locate actual JSX ``return (...)`` / ``return <...>`` blocks so goal
    # keywords inside the rendered markup outrank top-of-file imports.
    return_starts: list[int] = [
        idx
        for idx, line in enumerate(lines)
        if "return (" in line or re.search(r"\breturn\s*<", line)
    ]
    in_return: dict[int, int] = {}
    return_ranges: list[tuple[int, int]] = []
    keyword_block_starts: set[int] = set()
    for start in return_starts:
        first = lines[start]
        if "return (" in first:
            depth = 0
            seen_open = False
            cursor = start
            while cursor < len(lines):
                chunk = lines[cursor]
                depth += chunk.count("(") - chunk.count(")")
                if "(" in chunk:
                    seen_open = True
                cursor += 1
                if seen_open and depth <= 0:
                    break
                if cursor - start >= 120:
                    break
            end = min(len(lines), cursor)
        elif "<" in first and first.rstrip().endswith(";"):
            end = start + 1
        else:
            cursor = start + 1
            end = start + 1
            while cursor < len(lines) and cursor - start < 120:
                end = cursor + 1
                stripped_cursor = lines[cursor].strip()
                if stripped_cursor.endswith(";") or stripped_cursor in {
                    ");",
                    "}",
                    "};",
                }:
                    break
                cursor += 1
        return_ranges.append((start, end))
        if keyword_re is not None and keyword_re.search("\n".join(lines[start:end])):
            keyword_block_starts.add(start)
        for pos in range(start, end):
            in_return.setdefault(pos, start)

    scored: list[tuple[int, int]] = []
    for index, line in enumerate(lines):
        lowered = line.lower()
        score = len(keyword_re.findall(line)) * 4 if keyword_re is not None else 0
        stripped = line.lstrip()
        if re.match(r"import\b", stripped):
            score -= 12
        elif index < 120 and re.match(r"(?:export\s+)?(?:interface|type)\b", stripped):
            score -= 6
        block_start = in_return.get(index)
        if block_start is not None:
            score += 6 if block_start in keyword_block_starts else 2
            if index == block_start and block_start in keyword_block_starts:
                score += 4
        if "return (" in lowered or re.search(r"\breturn\s*<", line):
            score += 3
        if (
            "className" in line
            or "class=" in lowered
            or line.lstrip().startswith(("<", "."))
        ):
            score += 2
        if score > 0:
            scored.append((score, index))

    if not scored:
        fallback_indexes = list(return_starts)
        fallback_indexes.extend(range(min(16, len(lines))))
        return_start_set = set(return_starts)
        scored = [
            (5 if index in return_start_set else 1, index)
            for index in dict.fromkeys(fallback_indexes)
        ]

    candidates: list[tuple[int, int, int]] = []
    for score, index in scored:
        start = max(0, index - 5)
        end = min(len(lines), index + 8)
        block_start = in_return.get(index)
        if block_start is not None and block_start in keyword_block_starts:
            start = min(start, block_start)
        candidates.append((score, start, end))
    # Whole goal-matching JSX return blocks are the highest-value windows.
    scored_by_index = {idx: sc for sc, idx in scored}
    for r_start, r_end in return_ranges:
        if r_start not in keyword_block_starts:
            continue
        b_start = max(0, r_start - 1)
        b_end = r_end
        if b_end < len(lines) and lines[b_end].strip() == "}":
            b_end += 1
        block_score = 100 + sum(
            scored_by_index.get(pos, 0) for pos in range(r_start, r_end)
        )
        candidates.append((block_score, b_start, b_end))
    candidates.sort(key=lambda item: (-item[0], item[1]))

    selected: list[tuple[int, int]] = []
    used_chars = 0
    for _score, start, end in candidates:
        if any(
            start < prev_end and end > prev_start for prev_start, prev_end in selected
        ):
            continue
        block = "\n".join(lines[start:end])
        marker_size = len(f"[lines {start + 1}-{end}]\n")
        if used_chars + len(block) + marker_size > budget:
            continue
        selected.append((start, end))
        used_chars += len(block) + marker_size + 2
        if used_chars >= budget:
            break
    if not selected:
        end = min(len(lines), max(1, budget // 80))
        return "\n".join(lines[:end])[:budget]

    selected.sort()
    separator = "\n\n[… relevant source window …]\n\n"
    while selected:
        chunks = [
            f"[lines {start + 1}-{end}]\n" + "\n".join(lines[start:end])
            for start, end in selected
        ]
        excerpt = separator.join(chunks)
        if len(excerpt) <= budget:
            return excerpt
        selected.pop()
    return ""


class _PersistentGatewayLoop:
    """One dedicated event loop for every async gateway retry in a run.

    Started lazily on a dedicated thread so callers with or without a
    running loop in this thread share the same loop across attempts.
    ``close()`` cancels pending tasks on that loop, then stops and closes
    it, so no task remains bound to a closed loop for a later retry.
    """

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def _thread_main(self, loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            asyncio.set_event_loop(None)
            loop.close()

    def _ensure_started(self) -> asyncio.AbstractEventLoop:
        if self._loop is not None:
            return self._loop
        loop = asyncio.new_event_loop()
        thread = threading.Thread(
            target=self._thread_main,
            args=(loop,),
            name="redesign-gateway-loop",
            daemon=True,
        )
        self._loop = loop
        self._thread = thread
        self._ready.clear()
        thread.start()
        if not self._ready.wait(timeout=5):
            raise RuntimeError("Dedicated gateway event loop did not start.")
        return loop

    def run_awaitable(self, awaitable: Any) -> Any:
        async def _await_value() -> Any:
            return await awaitable

        coro = awaitable if inspect.iscoroutine(awaitable) else _await_value()
        loop = self._ensure_started()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result()

    def close(self) -> None:
        loop = self._loop
        thread = self._thread
        self._loop = None
        self._thread = None
        if loop is None:
            return
        try:

            async def _cancel_pending() -> None:
                current = asyncio.current_task()
                pending = [task for task in asyncio.all_tasks() if task is not current]
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

            if loop.is_running():
                asyncio.run_coroutine_threadsafe(_cancel_pending(), loop).result(
                    timeout=10
                )
        except Exception:
            logger.warning("Gateway loop pending-task cleanup failed.", exc_info=True)
        finally:
            try:
                if loop.is_running():
                    loop.call_soon_threadsafe(loop.stop)
            except Exception:
                logger.warning("Gateway loop stop failed.", exc_info=True)
            if thread is not None:
                thread.join(timeout=10)
                if thread.is_alive():
                    logger.warning("Gateway loop thread did not stop within timeout.")

    def __enter__(self):
        return self

    def __exit__(self, *exc: object) -> bool:
        self.close()
        return False


def _run_awaitable_on_loop(awaitable: Any, loop_runner: Any = None) -> Any:
    """Run ``awaitable`` on the run-wide loop, or a one-off loop if no caller loop."""
    if loop_runner is not None:
        return loop_runner.run_awaitable(awaitable)
    with _PersistentGatewayLoop() as runner:
        return runner.run_awaitable(awaitable)


def _leading_whitespace(text: str) -> str:
    stripped = text.lstrip(" \t")
    return text[: len(text) - len(stripped)]


def _split_line_ending(line_keep: str) -> tuple[str, str]:
    if line_keep.endswith("\r\n"):
        return line_keep[:-2], "\r\n"
    if line_keep.endswith(("\n", "\r")):
        return line_keep[:-1], line_keep[-1]
    return line_keep, ""


def _apply_normalized_search_replace(
    content: str, search: str, replace: str
) -> tuple[str | None, int]:
    """CRLF/trailing-whitespace-normalized fallback; returns (new, match_count)."""
    lines_keep = content.splitlines(keepends=True)
    texts: list[str] = []
    endings: list[str] = []
    for line_keep in lines_keep:
        text, ending = _split_line_ending(line_keep)
        texts.append(text)
        endings.append(ending)
    search_lines = search.splitlines()
    if not search_lines or not lines_keep:
        return None, 0
    norm_content = [text.rstrip() for text in texts]
    norm_search = [line.rstrip() for line in search_lines]
    width = len(norm_search)
    starts = [
        index
        for index in range(len(norm_content) - width + 1)
        if norm_content[index : index + width] == norm_search
    ]
    if len(starts) > 1:
        return None, len(starts)
    if len(starts) == 1:
        start = starts[0]
        replace_lines = replace.splitlines()
        if not replace_lines:
            return (
                "".join(lines_keep[:start] + lines_keep[start + width :]),
                1,
            )
        orig_indents = [
            _leading_whitespace(text) for text in texts[start : start + width]
        ]
        orig_endings = endings[start : start + width]
        search_indents = [_leading_whitespace(line) for line in search_lines]
        out_lines: list[str] = []
        for idx, rline in enumerate(replace_lines):
            if idx == len(replace_lines) - 1 and len(replace_lines) < width:
                ending = orig_endings[-1] if orig_endings else "\n"
            elif idx < len(orig_endings):
                ending = orig_endings[idx]
            else:
                ending = orig_endings[-1] if orig_endings else "\n"
            if not ending and idx < len(replace_lines) - 1:
                ending = "\r\n" if "\r\n" in orig_endings else "\n"
            if not rline.strip():
                text = ""
            else:
                r_indent = _leading_whitespace(rline)
                s_indent = (
                    search_indents[idx]
                    if idx < len(search_indents)
                    else (search_indents[0] if search_indents else "")
                )
                extra = (
                    r_indent[len(s_indent) :] if r_indent.startswith(s_indent) else ""
                )
                o_indent = (
                    orig_indents[idx]
                    if idx < len(orig_indents)
                    else (orig_indents[0] if orig_indents else "")
                )
                text = o_indent + extra + rline.lstrip(" \t")
            out_lines.append(text + ending)
        return (
            "".join(lines_keep[:start] + out_lines + lines_keep[start + width :]),
            1,
        )
    # Single-line partial snippet (e.g. model omitted the original indent
    # or added trailing spaces): only when it occurs exactly once overall.
    if len(search_lines) == 1 and len(replace.splitlines()) <= 1:
        core = search_lines[0].strip()
        if not core:
            return None, 0
        occurrences: list[tuple[int, int]] = []
        for idx, norm_line in enumerate(norm_content):
            pos = norm_line.find(core)
            while pos != -1:
                occurrences.append((idx, pos))
                pos = norm_line.find(core, pos + len(core))
        if len(occurrences) > 1:
            return None, len(occurrences)
        if len(occurrences) == 1:
            idx, pos = occurrences[0]
            orig_text = texts[idx]
            prefix = orig_text[:pos]
            suffix = orig_text[pos + len(core) :]
            new_text = prefix + replace.strip() + (suffix if suffix.strip() else "")
            new_lines = list(lines_keep)
            new_lines[idx] = new_text + endings[idx]
            return "".join(new_lines), 1
    return None, 0


def _apply_search_replace(
    content: str, search: str, replace: str, rel_path: str
) -> tuple[str | None, str | None]:
    """Exact match first, then the guarded normalized fallback. Returns (new, failure)."""
    count = content.count(search)
    if count == 1:
        return content.replace(search, replace, 1), None
    if count > 1:
        return (
            None,
            (
                f"Search snippet matched {count} times in {rel_path}. "
                "Include 2-3 surrounding lines so it matches uniquely."
            ),
        )
    new_content, norm_count = _apply_normalized_search_replace(content, search, replace)
    if new_content is not None:
        return new_content, None
    if norm_count > 1:
        return (
            None,
            (
                f"Search snippet matched {norm_count} times in {rel_path}. "
                "Include 2-3 surrounding lines so it matches uniquely."
            ),
        )
    return (
        None,
        (
            f"Search snippet not found verbatim (0 matches) in {rel_path}. "
            "Copy exact lines from the provided excerpt."
        ),
    )


def _read_text_preserving_newlines(path: Path) -> str:
    with path.open("r", encoding="utf-8", errors="ignore", newline="") as handle:
        return handle.read()


def _write_text_preserving_newlines(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)


class LiveAdapterUnavailableError(RuntimeError):
    """Raised when no real git repository/worktree environment is available."""


class LiveAdapterSliceNotFound(ValueError):
    """Raised when the target slice is missing or escapes the frontend root."""


def _run_git(
    args: list[str], *, cwd: Path | None = None, timeout: float = 60
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def resolve_repo_root(explicit: str | Path | None = None, env: Any = None) -> Path:
    source = os.environ if env is None else env
    if explicit:
        return Path(explicit).expanduser().resolve()
    from_env = str(source.get("AZARK_REPO_ROOT") or "").strip()
    if from_env:
        return Path(from_env).expanduser().resolve()
    return Path(__file__).resolve().parents[4]


def resolve_worktree_root(explicit: str | Path | None = None, env: Any = None) -> Path:
    source = os.environ if env is None else env
    if explicit:
        return Path(explicit).expanduser().resolve()
    from_env = str(source.get("AZARK_REDESIGN_WORKTREE_ROOT") or "").strip()
    if from_env:
        return Path(from_env).expanduser().resolve()
    return Path(tempfile.gettempdir()) / "azark-redesign-worktrees"


class _BranchWorktreeManager(WorktreeManager):
    """WorktreeManager variant that creates a named redesign branch per run."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._branches: dict[str, str] = {}

    def create_worktree_for_run(
        self, *, run_id: str, base_ref: str = "HEAD"
    ) -> WorktreeHandle:
        if (
            not isinstance(base_ref, str)
            or not _REF_RE.fullmatch(base_ref)
            or base_ref.startswith("-")
            or ".." in base_ref
            or "@{" in base_ref
        ):
            raise ValueError("Base ref contains unsafe Git ref characters.")
        branch = f"redesign/{run_id}"
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        path = (self.worktree_root / run_id).resolve()
        if not path.is_relative_to(self.worktree_root):
            raise PermissionError("Resolved worktree path escaped its configured root.")
        port = self._allocate_preview_port()
        try:
            self._run_command(
                [
                    self.git_executable,
                    "-C",
                    str(self.repo_root),
                    "worktree",
                    "add",
                    "-b",
                    branch,
                    str(path),
                    base_ref,
                ],
                check=True,
                capture_output=True,
                text=True,
                shell=False,
            )
            if not path.is_dir():
                raise RuntimeError(
                    "Git reported success but the worktree directory is missing."
                )
            handle = WorktreeHandle(
                worktree_id=run_id,
                repo_root=self.repo_root,
                worktree_path=path,
                base_ref=base_ref,
                preview_port=port,
                env_path=path / ".env",
            )
            with self._lock:
                self._handles[run_id] = handle
                self._branches[run_id] = branch
            marker = {
                "worktree_id": run_id,
                "repo_root": str(self.repo_root),
                "base_ref": base_ref,
                "preview_port": port,
                "branch": branch,
            }
            self._atomic_write(
                path / _MARKER_NAME, json.dumps(marker, sort_keys=True) + "\n"
            )
            self.write_isolated_env(
                handle, {"PORT": str(port), "NODE_ENV": "development"}
            )
            return handle
        except Exception:
            with self._lock:
                self._handles.pop(run_id, None)
                self._branches.pop(run_id, None)
                self._reserved_ports.discard(port)
            if path.is_dir():
                self._run_command(
                    [
                        self.git_executable,
                        "-C",
                        str(self.repo_root),
                        "worktree",
                        "remove",
                        "--force",
                        str(path),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    shell=False,
                )
            self._run_command(
                [
                    self.git_executable,
                    "-C",
                    str(self.repo_root),
                    "branch",
                    "-D",
                    branch,
                ],
                check=False,
                capture_output=True,
                text=True,
                shell=False,
            )
            raise

    def rollback_worktree(self, handle: WorktreeHandle) -> None:
        branch = self._branches.get(handle.worktree_id)
        if branch is None:
            marker_path = handle.worktree_path / _MARKER_NAME
            try:
                marker = json.loads(marker_path.read_text(encoding="utf-8"))
                branch_value = marker.get("branch")
                branch = branch_value if isinstance(branch_value, str) else None
            except Exception:
                branch = None
        super().rollback_worktree(handle)
        self._branches.pop(handle.worktree_id, None)
        if branch:
            self._run_command(
                [
                    self.git_executable,
                    "-C",
                    str(self.repo_root),
                    "branch",
                    "-D",
                    branch,
                ],
                check=False,
                capture_output=True,
                text=True,
                shell=False,
            )


def _validate_slice_relative(value: str) -> str:
    target = str(value or "").strip()
    if not target or "\x00" in target:
        raise LiveAdapterSliceNotFound(
            "Target slice must be a non-empty relative path."
        )
    windows = PureWindowsPath(target)
    posix = PurePosixPath(target)
    if (
        windows.is_absolute()
        or windows.drive
        or posix.is_absolute()
        or target.startswith(("\\\\", "//", "~"))
    ):
        raise LiveAdapterSliceNotFound("Absolute target slice paths are not permitted.")
    segments = [part for part in target.replace("\\", "/").split("/") if part]
    if not segments or any(part in {".", ".."} for part in segments):
        raise LiveAdapterSliceNotFound("Target slice path traversal is not permitted.")
    return "/".join(segments)


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _extract_props_snapshot(slice_dir: Path, slice_rel: str) -> dict[str, str]:
    """Deterministic Props interface signatures for components/hooks in the slice."""
    snapshot: dict[str, str] = {}
    for path in sorted(slice_dir.rglob("*")):
        if not path.is_file() or path.suffix not in {".ts", ".tsx"}:
            continue
        if any(part in _EXCLUDED_DIRS for part in path.relative_to(slice_dir).parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = path.relative_to(slice_dir).as_posix()
        for match in _INTERFACE_RE.finditer(text):
            snapshot[f"{rel}:{match.group(1)}"] = _collapse_ws(match.group(2))
        for pattern in (_FUNCTION_RE, _ARROW_RE):
            for match in pattern.finditer(text):
                snapshot[f"{rel}:{match.group(1)}"] = (
                    f"({_collapse_ws(match.group(2))})"
                )
    return dict(sorted(snapshot.items()))


def _contract_hash(props: dict[str, str], logic: dict[str, str]) -> str:
    locked = {
        **{f"props:{name}": value for name, value in props.items()},
        **{f"logic:{name}": value for name, value in logic.items()},
    }
    return hashlib.sha256(
        json.dumps(locked, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class LiveWorktreeRedesignAdapter:
    """Orchestrator-compatible adapter executing real isolated-worktree runs."""

    def __init__(
        self,
        repo_root: str | Path | None = None,
        *,
        worktree_root: str | Path | None = None,
        skill_registry: Any = None,
        design_document: str | Path | None = None,
        owner_authorizer: Callable[[str], bool] | None = None,
        llm_edit_fn: Callable[[dict[str, Any]], Any] | None = None,
        screenshot_capture_fn: Callable[[Path, Path], Any] | None = None,
        ollama_base_url: str | None = None,
        edge_model: str | None = None,
        dry_run: bool = True,
        model_profile: ModelProfile = "auto",
        llm_gateway: Any = None,
        preview_manager: PreviewManager | None = None,
    ) -> None:
        if model_profile not in {"auto", "fast", "deep"}:
            raise ValueError("model_profile must be auto, fast, or deep.")
        self._llm_edit_fn = llm_edit_fn
        self._llm_gateway = llm_gateway
        self._screenshot_capture_fn = screenshot_capture_fn
        self._ollama_base_url = ollama_base_url
        self._edge_model = edge_model
        self._default_model_profile: ModelProfile = model_profile
        self._default_dry_run = bool(dry_run)
        self.repo_root = resolve_repo_root(repo_root)
        self.worktree_root = resolve_worktree_root(worktree_root)
        if shutil.which("git") is None:
            raise LiveAdapterUnavailableError("git executable is not available.")
        if not self.repo_root.is_dir():
            raise LiveAdapterUnavailableError(
                "Repository root does not exist or is not a directory."
            )
        probe = _run_git(
            ["-C", str(self.repo_root), "rev-parse", "--is-inside-work-tree"]
        )
        if probe.returncode != 0 or (probe.stdout or "").strip() != "true":
            raise LiveAdapterUnavailableError(
                "Repository root is not a valid git worktree."
            )
        self.worktree_manager = _BranchWorktreeManager(
            self.repo_root, self.worktree_root
        )
        self.preview_manager = preview_manager or PreviewManager(self.repo_root)
        self._skill_registry = skill_registry
        self.design_document = (
            Path(design_document).expanduser().resolve()
            if design_document is not None
            else self.repo_root / "DESIGN.md"
        )
        self._owner_authorizer = owner_authorizer or (
            lambda owner_id: bool(str(owner_id).strip())
        )
        self._runs: dict[str, RedesignRun] = {}
        self._handles: dict[str, WorktreeHandle] = {}
        self._branches: dict[str, str] = {}
        self._lock = threading.RLock()

    # -- skill compilation -----------------------------------------------------

    def _skill_router(self):
        if self._skill_registry is None:
            from core.skills.loader import SkillRegistry

            catalog = (
                Path(__file__).resolve().parents[1] / "skills" / "redesign_catalog"
            )
            self._skill_registry = SkillRegistry(catalog_dirs=[catalog])
        from core.skills.skill_compiler import SkillRouter

        return SkillRouter(self._skill_registry, max_active=3)

    def _compile_phase_skills(self) -> dict[str, list[str]]:
        router = self._skill_router()
        available = router.registry.list_skills(tier="agent", domain="frontend")
        found = {skill.name for skill in available}
        missing = set(REQUIRED_SKILLS.values()) - found
        if missing:
            raise ValueError(
                f"Required redesign skills are missing: {sorted(missing)}."
            )
        compiled: dict[str, list[str]] = {}
        for phase, expected in REQUIRED_SKILLS.items():
            selected = router.route(
                available, phase=phase, tier="agent", domain="frontend", max_active=3
            )
            if len(selected) > 3:
                raise PermissionError(
                    "SkillRouter exceeded the three-skill active cap."
                )
            groups = [s.conflict_group for s in selected if s.conflict_group]
            if len(groups) != len(set(groups)):
                raise PermissionError(
                    f"SkillRouter conflict-group collision in phase {phase}."
                )
            if expected not in {s.name for s in selected}:
                raise PermissionError(
                    f"Required skill {expected} did not route for {phase}."
                )
            compiled[phase] = [s.name for s in selected]
        return compiled

    # -- event helpers ------------------------------------------------------------

    @staticmethod
    def _step(run: RedesignRun, stage: RedesignStage, detail: str = "") -> None:
        run.stage = stage
        run.events.append(
            StepStartedEvent(
                run_id=run.run_id,
                payload=StepStartedPayload(stage=stage, detail=detail),
            )
        )

    @staticmethod
    def _tool(run: RedesignRun, tool_name: str, arguments: dict[str, Any]) -> None:
        run.events.append(
            ToolCallStartEvent(
                run_id=run.run_id,
                payload=ToolCallStartPayload(tool_name=tool_name, arguments=arguments),
            )
        )

    @staticmethod
    def _delta(run: RedesignRun, path: str, value: Any) -> None:
        run.events.append(
            StateDeltaEvent(
                run_id=run.run_id,
                payload=StateDeltaPayload(state_path=path, value=value),
            )
        )

    def _save(self, run: RedesignRun) -> RedesignRun:
        with self._lock:
            self._runs[run.run_id] = run
        return run.model_copy(deep=True)

    def _blocked(self, run: RedesignRun, reason: str) -> RedesignRun:
        run.status = RedesignRunStatus.BLOCKED
        run.failure_reason = reason[:500]
        self._delta(run, "status", run.status.value)
        return self._save(run)

    def _cleanup_handle(self, run_id: str) -> None:
        try:
            self.preview_manager.stop_preview(run_id)
        except Exception:
            logger.warning("Preview cleanup failed for run %s.", run_id, exc_info=True)
        handle = self._handles.pop(run_id, None)
        self._branches.pop(run_id, None)
        if handle is not None:
            try:
                self.worktree_manager.rollback_worktree(handle)
            except Exception:
                logger.warning(
                    "Live worktree cleanup failed for run %s.", run_id, exc_info=True
                )

    # -- execution -------------------------------------------------------------------

    # -- live local-model editing -------------------------------------------------

    def _edge_model_name(self) -> str:
        if self._edge_model:
            return str(self._edge_model)
        try:
            from core.llm.providers.ollama import (
                DEFAULT_EDGE_4B_MODEL,
                resolve_edge_4b_model,
            )

            return resolve_edge_4b_model() or DEFAULT_EDGE_4B_MODEL
        except Exception:
            from core.llm.providers.ollama import DEFAULT_EDGE_4B_MODEL

            return DEFAULT_EDGE_4B_MODEL

    @staticmethod
    def _resolve_model_profile(model_profile: ModelProfile) -> str:
        return "fast" if model_profile == "auto" else model_profile

    def _gateway_for_profile(self, profile: str) -> Any:
        gateway = self._llm_gateway
        if gateway is None:
            return _default_gateway_for_profile(profile)
        profile_factory = getattr(gateway, "for_profile", None)
        if callable(profile_factory):
            selected = profile_factory(profile)
        elif callable(gateway) and not callable(getattr(gateway, "generate", None)):
            selected = gateway(profile)
        else:
            selected = gateway
            configured_profile = getattr(selected, "profile", profile)
            if configured_profile != profile:
                raise ValueError(
                    f"Injected LLM gateway profile {configured_profile!r} does not match {profile!r}."
                )
        if not callable(getattr(selected, "generate", None)):
            raise TypeError("Injected LLM gateway must expose generate().")
        return selected

    def _resolve_gateway(self, profile: str) -> Any:
        """Resolve the gateway for a profile without touching ``gateway.py``.

        Injected seams win for every profile: an explicit ``llm_edit_fn``
        needs no gateway (``None``) and an explicit ``llm_gateway`` is
        honored via :meth:`_gateway_for_profile` (including its profile
        mismatch check). At runtime with no injected seam, ``deep`` uses
        the strict AirLLM ``UniversalLLMProvider`` while ``fast``/``auto``
        return ``None`` here, meaning the local Ollama edge seam in
        :meth:`_ollama_llm_edit` (``Priority.P2_MISSION`` via the governor).
        """
        resolved = (
            self._resolve_model_profile(profile)  # type: ignore[arg-type]
            if profile in {"auto", "fast", "deep"}
            else str(profile)
        )
        if self._llm_edit_fn is not None:
            return None
        if self._llm_gateway is not None:
            return self._gateway_for_profile(resolved)
        if resolved == "deep":
            return _default_gateway_for_profile("deep")
        return None

    @staticmethod
    def _gateway_model_name(gateway: Any) -> str | None:
        profile_provider = getattr(gateway, "llm", None)
        model_name = getattr(profile_provider, "model_name", None)
        if isinstance(model_name, str) and model_name.strip():
            return model_name.strip()
        configured_model = getattr(gateway, "model_name", None)
        return (
            configured_model.strip()
            if isinstance(configured_model, str) and configured_model.strip()
            else None
        )

    def _ollama_llm_edit(self, prompt_payload: dict[str, Any]) -> Any:
        """Call the configured local Ollama edge model directly (offline seam)."""
        import contextlib
        import urllib.request

        from core.llm.providers.ollama import (
            build_ollama_edge_options,
            normalize_ollama_host,
            strip_think_blocks,
        )

        model = self._edge_model_name()
        base = normalize_ollama_host(self._ollama_base_url)
        options = build_ollama_edge_options(
            model, structured_json=True, num_ctx=8192, temperature=0.1
        )
        options["num_predict"] = max(int(options.get("num_predict") or 0), 1536)
        body = {
            "model": model,
            "prompt": str(prompt_payload.get("prompt") or ""),
            "stream": False,
            "format": "json",
            "think": False,
            "options": options,
        }
        governor_ctx: Any = contextlib.nullcontext()
        try:
            from core.llm.gpu_arbiter import Priority, get_gpu_governor

            governor_ctx = get_gpu_governor().sync_acquire(
                Priority.P2_MISSION,
                caller_id="redesign-live-editor",
                backend_kind="ollama",
                timeout_s=30.0,
            )
        except Exception:
            governor_ctx = contextlib.nullcontext()
        request = urllib.request.Request(
            f"{base}/api/generate",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with governor_ctx, urllib.request.urlopen(request, timeout=120) as response:
            raw = json.loads(response.read().decode("utf-8", errors="replace"))
        text = str(raw.get("response") or "") if isinstance(raw, dict) else ""
        cleaned = strip_think_blocks(text)
        if not cleaned:
            done_reason = raw.get("done_reason") if isinstance(raw, dict) else None
            eval_count = raw.get("eval_count") if isinstance(raw, dict) else None
            raise ValueError(
                f"Ollama returned empty JSON response (done_reason={done_reason}, eval_count={eval_count})."
            )
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as exc:
            done_reason = raw.get("done_reason") if isinstance(raw, dict) else None
            eval_count = raw.get("eval_count") if isinstance(raw, dict) else None
            if done_reason == "length":
                raise ValueError(
                    f"Ollama JSON truncated at num_predict limit (eval_count={eval_count})."
                ) from exc
            raise

    def _default_llm_edit(
        self,
        prompt_payload: dict[str, Any],
        gateway: Any = None,
        loop_runner: Any = None,
    ) -> Any:
        """Route edits by profile: injected gateway, Ollama (fast/auto), or AirLLM (deep).

        ``loop_runner`` is the single run-wide loop created by
        :meth:`_apply_live_edits`; direct callers without one get a
        one-off persistent loop for that single call, never a fresh
        per-retry event loop.
        """
        profile = str(
            prompt_payload.get("resolved_model_profile")
            or prompt_payload.get("model_profile")
            or "fast"
        )
        if gateway is None:
            gateway = self._resolve_gateway(profile)
        if gateway is None:
            # Runtime fast/auto (or an injected edit seam handled by
            # _call_llm_edit): local Ollama edge model, P2_MISSION.
            return self._ollama_llm_edit(prompt_payload)

        from core.llm.gpu_arbiter import Priority

        options = {
            "temperature": 0.1,
            "max_input_tokens": 4096,
            "max_new_tokens": 1024,
            "enable_thinking": False,
        }
        model_name = self._gateway_model_name(gateway)
        if model_name:
            options["model"] = model_name
        result = gateway.generate(
            prompt=str(prompt_payload.get("prompt") or ""),
            system_prompt=(
                "Return strict JSON only with summary and edits. "
                "Never edit outside the specified frontend slice."
            ),
            options=options,
            gpu_priority=Priority.P2_MISSION,
        )
        if inspect.isawaitable(result):
            result = _run_awaitable_on_loop(result, loop_runner)
        text = result if isinstance(result, str) else str(result)
        text = re.sub(r"</?think\b[^>]*>", "", text, flags=re.IGNORECASE).strip()
        return json.loads(text)

    def _call_llm_edit(
        self, prompt_payload: dict[str, Any], loop_runner: Any = None
    ) -> Any:
        if self._llm_edit_fn is not None:
            result = self._llm_edit_fn(prompt_payload)
            if inspect.isawaitable(result):
                result = _run_awaitable_on_loop(result, loop_runner)
            return result
        return self._default_llm_edit(prompt_payload, loop_runner=loop_runner)

    @staticmethod
    def _parse_llm_edits(raw: Any) -> tuple[str, list[dict[str, Any]]]:
        data: Any = raw
        if isinstance(data, str):
            text = re.sub(r"</?think\b[^>]*>", "", data, flags=re.IGNORECASE).strip()
            data = json.loads(text)
        if (
            isinstance(data, dict)
            and "edits" not in data
            and isinstance(data.get("response"), str)
        ):
            return LiveWorktreeRedesignAdapter._parse_llm_edits(data["response"])
        if not isinstance(data, dict):
            raise ValueError("Local-model response is not a JSON object.")
        edits_raw = data.get("edits")
        if not isinstance(edits_raw, list):
            raise ValueError("Local-model response has no edits list.")
        edits: list[dict[str, Any]] = []
        for item in edits_raw:
            if not isinstance(item, dict):
                raise ValueError("Local-model edit entry is not an object.")
            path = str(item.get("path") or "").strip()
            search = item.get("search")
            replace = item.get("replace")
            if not path:
                raise ValueError("Local-model edit has an empty path.")
            if not isinstance(search, str) or not search:
                raise ValueError("Local-model edit has an empty search snippet.")
            if not isinstance(replace, str):
                raise ValueError("Local-model edit replace value must be a string.")
            edits.append(
                {
                    "path": path,
                    "search": search,
                    "replace": replace,
                    "rationale": str(item.get("rationale") or ""),
                }
            )
        return str(data.get("summary") or ""), edits

    @staticmethod
    def _logic_from_props(props: dict[str, str]) -> dict[str, str]:
        logic: dict[str, str] = {}
        for name, signature in props.items():
            leaf = name.rsplit(":", 1)[-1]
            if re.fullmatch(r"use[A-Z]\w*", leaf):
                logic[name] = signature
        return logic

    def _validate_edit_target(
        self, raw_path: str, *, slice_rel: str, frontend_root: Path
    ) -> Path:
        normalized = str(raw_path or "").strip().replace("\\", "/")
        windows = PureWindowsPath(normalized)
        posix = PurePosixPath(normalized)
        if (
            not normalized
            or windows.is_absolute()
            or windows.drive
            or posix.is_absolute()
            or normalized.startswith(("\\\\", "//", "~"))
        ):
            raise LiveAdapterSliceNotFound(
                f"Edit path escapes the target slice: {raw_path!r}"
            )
        parts = [part for part in normalized.split("/") if part]
        if any(part in {".", ".."} for part in parts):
            raise LiveAdapterSliceNotFound(
                f"Edit path escapes the target slice: {raw_path!r}"
            )
        if normalized != slice_rel and not normalized.startswith(slice_rel + "/"):
            raise LiveAdapterSliceNotFound(
                f"Edit path is outside the target slice: {raw_path!r}"
            )
        if any(part in {"api", "bff", "auth"} for part in parts):
            raise LiveAdapterSliceNotFound(
                f"Edit path targets a protected auth/BFF area: {raw_path!r}"
            )
        suffix = Path(normalized).suffix.lower()
        if suffix not in {".ts", ".tsx", ".css"}:
            raise ValueError(f"Edit path has an unsupported file type: {raw_path!r}")
        target = (frontend_root / normalized).resolve()
        slice_root = (frontend_root / slice_rel).resolve()
        if not target.is_relative_to(slice_root):
            raise LiveAdapterSliceNotFound(
                f"Edit path escapes the target slice: {raw_path!r}"
            )
        if not target.is_file():
            raise ValueError(
                f"Edit target does not exist inside the slice: {raw_path!r}"
            )
        return target

    def _capture_git_diff(
        self, worktree_path: Path
    ) -> tuple[str, list[str], dict[str, int]]:
        diff_result = _run_git(
            ["-C", str(worktree_path), "diff", "--no-color"], timeout=60
        )
        diff_text = diff_result.stdout or ""
        names_result = _run_git(
            ["-C", str(worktree_path), "diff", "--name-only"], timeout=60
        )
        changed = [
            line.strip()
            for line in (names_result.stdout or "").splitlines()
            if line.strip()
        ]
        stats_result = _run_git(
            ["-C", str(worktree_path), "diff", "--numstat"], timeout=60
        )
        insertions = 0
        deletions = 0
        for line in (stats_result.stdout or "").splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            if parts[0].isdigit():
                insertions += int(parts[0])
            if parts[1].isdigit():
                deletions += int(parts[1])
        return (
            diff_text,
            changed,
            {
                "files": len(changed),
                "insertions": insertions,
                "deletions": deletions,
            },
        )

    def _capture_screenshots(
        self, handle: WorktreeHandle, slice_dir: Path
    ) -> tuple[str | None, str | None, str]:
        if self._screenshot_capture_fn is None:
            return None, None, "static_diff_only"
        if (os.getenv("AZARK_REDESIGN_CAPTURE_SCREENSHOTS") or "").strip() != "1":
            return None, None, "static_diff_only"
        try:
            result = self._screenshot_capture_fn(handle.worktree_path, slice_dir)
        except Exception as exc:
            logger.warning("Screenshot capture failed (%s); static diff only.", exc)
            return None, None, "static_diff_only"
        before_url: Any = None
        after_url: Any = None
        if isinstance(result, dict):
            before_url = (
                result.get("before_image_url")
                or result.get("before_url")
                or result.get("before")
            )
            after_url = (
                result.get("after_image_url")
                or result.get("after_url")
                or result.get("after")
            )
        elif isinstance(result, (tuple, list)) and len(result) >= 2:
            before_url, after_url = result[0], result[1]
        before_text = str(before_url) if before_url else None
        after_text = str(after_url) if after_url else None
        if before_text or after_text:
            return before_text, after_text, "screenshot"
        return None, None, "static_diff_only"

    def _apply_live_edits(
        self,
        *,
        run: RedesignRun,
        task: RedesignTaskSpec,
        handle: WorktreeHandle,
        frontend_root: Path,
        slice_dir: Path,
        slice_rel: str,
        inventory: list[str],
        props_snapshot: dict[str, str],
        logic_snapshot: dict[str, str],
        design_text: str,
    ) -> tuple[bool, str]:
        """Apply edits on ONE persistent gateway loop spanning all retries."""
        with _PersistentGatewayLoop() as loop_runner:
            return self._apply_live_edits_inner(
                run=run,
                task=task,
                handle=handle,
                frontend_root=frontend_root,
                slice_dir=slice_dir,
                slice_rel=slice_rel,
                inventory=inventory,
                props_snapshot=props_snapshot,
                logic_snapshot=logic_snapshot,
                design_text=design_text,
                loop_runner=loop_runner,
            )

    def _apply_live_edits_inner(
        self,
        *,
        run: RedesignRun,
        task: RedesignTaskSpec,
        handle: WorktreeHandle,
        frontend_root: Path,
        slice_dir: Path,
        slice_rel: str,
        inventory: list[str],
        props_snapshot: dict[str, str],
        logic_snapshot: dict[str, str],
        design_text: str,
        loop_runner: Any = None,
    ) -> tuple[bool, str]:
        """Apply bounded local-model edits with contract verification (max 3 tries)."""
        requested_profile = str(
            run.discovery.get("requested_model_profile")
            or run.discovery.get("model_profile")
            or self._default_model_profile
            or "auto"
        )
        if requested_profile not in {"auto", "fast", "deep"}:
            requested_profile = "fast"
        model_profile = self._resolve_model_profile(requested_profile)  # type: ignore[arg-type]
        run.discovery["requested_model_profile"] = requested_profile
        run.discovery["resolved_model_profile"] = model_profile
        run.discovery["model_profile"] = model_profile
        if self._llm_edit_fn is not None:
            gateway = None
            model_name = self._edge_model_name()
        elif self._llm_gateway is not None:
            # Injected gateway is honored for every profile (tests), and
            # its profile-mismatch check still fails closed before retries.
            gateway = self._gateway_for_profile(model_profile)
            model_name = self._gateway_model_name(gateway) or self._edge_model_name()
        elif model_profile == "deep":
            gateway = self._resolve_gateway(model_profile)
            model_name = self._gateway_model_name(gateway) or "qwen3.8-27b"
        else:
            # Runtime fast/auto: local Ollama edge seam, not AirLLM gateway.
            gateway = None
            model_name = self._edge_model_name()
        # Compact design-token context (frontmatter + token-bearing lines).
        token_lines = [
            line
            for line in design_text.splitlines()
            if any(
                key in line.lower()
                for key in ("oklch", "contrast", "wcag", "spacing", "font", "rtl")
            )
        ][:30]
        design_tokens = "\n".join(token_lines)[:3000]
        file_payloads: list[dict[str, Any]] = []
        # 4 GB VRAM-safe total; per-file cap raised from 4000 to 9000 so a
        # real JSX return block is not truncated to imports/basic lines.
        budget = 24000
        per_file_budget = 9000
        for rel in inventory:
            if not rel.endswith((".tsx", ".ts", ".css")):
                continue
            file_path = frontend_root / rel
            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if budget <= 0:
                break
            piece = _goal_aware_excerpt(
                content, task.proposal, min(per_file_budget, budget)
            )
            budget -= len(piece)
            file_payloads.append({"path": rel, "content": piece})

        originals: dict[Path, str] = {}

        def _revert() -> None:
            for path, text in originals.items():
                try:
                    _write_text_preserving_newlines(path, text)
                except OSError:
                    pass
            if originals:
                rel_paths = [
                    str(p.relative_to(handle.worktree_path)) for p in originals
                ]
                _run_git(
                    ["-C", str(handle.worktree_path), "checkout", "--", *rel_paths],
                    timeout=60,
                )

        feedback = ""
        for attempt in range(1, 4):
            logger.info(
                "Redesign live-edit attempt run_id=%s attempt=%s profile=%s target=%s",
                run.run_id,
                attempt,
                model_profile,
                slice_rel,
            )
            self._tool(
                run,
                "slice.llm_edit",
                {
                    "model": model_name or f"gateway-profile:{model_profile}",
                    "model_profile": model_profile,
                    "requested_model_profile": requested_profile,
                    "resolved_model_profile": model_profile,
                    "attempt": attempt,
                    "target_slice": slice_rel,
                },
            )
            prompt = (
                "You are editing one frontend slice inside an isolated git worktree. "
                f"Goal: {task.proposal}\n"
                "Design tokens (OKLCH/WCAG/RTL):\n"
                f"{design_tokens}\n"
                "Compiled phase skills (max 3 active): "
                f"{json.dumps(run.compiled_skills, sort_keys=True)}\n"
                f"Slice files (paths are relative to the frontend root):\n"
                f"{json.dumps(file_payloads, ensure_ascii=False)}\n"
                + (f"Previous attempt failed: {feedback}\n" if feedback else "")
                + "Return strict JSON only: "
                '{"summary": "...", "edits": [{"path": "components/overview/File.tsx", '
                '"search": "exact old snippet", "replace": "new snippet", "rationale": "..."}]}. '
                "Paths MUST stay inside the target slice. Preserve every Props interface and hook signature exactly."
            )
            payload = {
                "prompt": prompt,
                "goal": task.proposal,
                "target_slice": slice_rel,
                "model": model_name,
                "model_profile": model_profile,
                "requested_model_profile": requested_profile,
                "resolved_model_profile": model_profile,
                "design_tokens": design_tokens,
                "skills": run.compiled_skills,
                "files": file_payloads,
                "attempt": attempt,
                "previous_failure_reason": feedback or None,
            }
            try:
                raw_response = (
                    self._default_llm_edit(
                        {**payload, "prompt": prompt}, gateway, loop_runner
                    )
                    if gateway is not None
                    else self._call_llm_edit({**payload, "prompt": prompt}, loop_runner)
                )
                summary, edits = self._parse_llm_edits(raw_response)
            except Exception as exc:
                feedback = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "Redesign live-edit failed run_id=%s attempt=%s failure_reason=%s",
                    run.run_id,
                    attempt,
                    feedback[:240],
                )
                if attempt >= 3:
                    run.discovery["props_contracts_preserved"] = False
                    return (
                        False,
                        f"Local-model edit call failed after 3 attempts: {feedback}",
                    )
                continue

            if not edits:
                feedback = (
                    "Local model returned no edits. Provide at least one "
                    "exact search/replace edit inside the target slice."
                )
                logger.warning(
                    "Redesign live-edit failed run_id=%s attempt=%s failure_reason=%s",
                    run.run_id,
                    attempt,
                    feedback,
                )
                if attempt >= 3:
                    run.discovery["props_contracts_preserved"] = False
                    return False, feedback
                continue

            # Fail-closed pre-validation: confinement first (immediate block on escape).
            validated: list[tuple[Path, str, str, str]] = []
            failure: str | None = None
            escape = False
            for edit in edits:
                try:
                    target = self._validate_edit_target(
                        edit["path"], slice_rel=slice_rel, frontend_root=frontend_root
                    )
                except LiveAdapterSliceNotFound as exc:
                    escape = True
                    failure = str(exc)
                    break
                except ValueError as exc:
                    failure = str(exc)
                    break
                validated.append(
                    (target, edit["search"], edit["replace"], edit["path"])
                )
            if escape:
                run.discovery["props_contracts_preserved"] = False
                logger.warning(
                    "Redesign live-edit failed run_id=%s attempt=%s failure_reason=%s",
                    run.run_id,
                    attempt,
                    str(failure or "Edit escaped target slice.")[:240],
                )
                return False, failure or "Edit escaped the target slice."
            if failure:
                feedback = failure
                logger.warning(
                    "Redesign live-edit failed run_id=%s attempt=%s failure_reason=%s",
                    run.run_id,
                    attempt,
                    feedback[:240],
                )
                if attempt >= 3:
                    run.discovery["props_contracts_preserved"] = False
                    return False, failure
                continue

            # No-op edits are rejected immediately (after confinement, so
            # slice escapes still block with their escape reason first).
            if any(search == replace for _t, search, replace, _r in validated):
                feedback = (
                    "replace is identical to search; provide a real "
                    "visual/className change."
                )
                logger.warning(
                    "Redesign live-edit failed run_id=%s attempt=%s failure_reason=%s",
                    run.run_id,
                    attempt,
                    feedback,
                )
                if attempt >= 3:
                    run.discovery["props_contracts_preserved"] = False
                    return False, feedback
                continue

            # Apply with exact-match verification (guarded normalized
            # fallback inside helper); revert the attempt on any mismatch.
            applied: list[Path] = []
            attempt_failure: str | None = None
            for target, search, replace, _rel in validated:
                content = _read_text_preserving_newlines(target)
                if target not in originals:
                    originals[target] = content
                new_content, match_failure = _apply_search_replace(
                    content, search, replace, _rel
                )
                if match_failure is not None or new_content is None:
                    attempt_failure = match_failure or (
                        "Search snippet not found verbatim (0 matches) "
                        f"in {_rel}. Copy exact lines from the provided excerpt."
                    )
                    break
                _write_text_preserving_newlines(target, new_content)
                applied.append(target)
            if attempt_failure:
                _revert()
                feedback = attempt_failure
                logger.warning(
                    "Redesign live-edit failed run_id=%s attempt=%s failure_reason=%s",
                    run.run_id,
                    attempt,
                    feedback[:240],
                )
                if attempt >= 3:
                    run.discovery["props_contracts_preserved"] = False
                    return False, attempt_failure
                continue

            new_props = _extract_props_snapshot(slice_dir, slice_rel)
            new_logic = self._logic_from_props(new_props)
            preserved = _contract_hash(new_props, new_logic) == run.locked_props_sha256
            persian_regression = False
            if slice_rel.startswith("components/chat"):
                for target in applied:
                    before_text = originals.get(target, "")
                    after_text = target.read_text(encoding="utf-8", errors="ignore")
                    if not _PERSIAN_RE.search(before_text) and _PERSIAN_RE.search(
                        after_text
                    ):
                        persian_regression = True
                        break
            if not preserved or persian_regression:
                _revert()
                feedback = (
                    "Locked Props/Hook contract changed after edits."
                    if not preserved
                    else "Persian-script regression introduced into a chat slice."
                )
                logger.warning(
                    "Redesign live-edit failed run_id=%s attempt=%s failure_reason=%s",
                    run.run_id,
                    attempt,
                    feedback[:240],
                )
                run.discovery["props_contracts_preserved"] = False
                run.discovery["llm_summary"] = summary
                if attempt >= 3:
                    return False, feedback
                continue

            # Verified success: capture the real diff + honest preview metadata.
            run.discovery["props_contracts_preserved"] = True
            run.discovery["llm_summary"] = summary
            diff_text, changed_files, diff_stats = self._capture_git_diff(
                handle.worktree_path
            )
            if not diff_text.strip():
                _revert()
                feedback = "Local-model edits produced an empty diff."
                logger.warning(
                    "Redesign live-edit failed run_id=%s attempt=%s failure_reason=%s",
                    run.run_id,
                    attempt,
                    feedback,
                )
                if attempt >= 3:
                    run.discovery["props_contracts_preserved"] = False
                    return False, feedback
                continue
            run.diff_sha256 = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
            preview = diff_text[:24000]
            if len(diff_text) > 24000:
                preview += "\n... [diff truncated]"
            before_url, after_url, capture_mode = self._capture_screenshots(
                handle, slice_dir
            )
            run.discovery.update(
                {
                    "mode": "live_edit",
                    "model_used": model_name,
                    "model_profile": model_profile,
                    "requested_model_profile": requested_profile,
                    "resolved_model_profile": model_profile,
                    "changed_files": changed_files,
                    "diff_preview": preview,
                    "diff_stats": diff_stats,
                    "before_image_url": before_url,
                    "after_image_url": after_url,
                    "capture_mode": capture_mode,
                    "iterations_used_attempts": attempt,
                }
            )
            logger.info(
                "Redesign live-edit verified run_id=%s attempt=%s changed_files=%s model=%s",
                run.run_id,
                attempt,
                len(changed_files),
                model_name or "injected-edit-function",
            )
            self._delta(run, "diff_hash", run.diff_sha256)
            return True, ""
        run.discovery["props_contracts_preserved"] = False
        logger.warning(
            "Redesign live-edit failed run_id=%s failure_reason=%s",
            run.run_id,
            (feedback or "Live edits failed verification.")[:240],
        )
        return False, feedback or "Live edits failed verification."

    def run(
        self,
        task: RedesignTaskSpec,
        *,
        dry_run: bool | None = None,
        model_profile: ModelProfile | None = None,
    ) -> RedesignRun:
        from uuid import uuid4

        requested_model_profile: ModelProfile = (
            self._default_model_profile if model_profile is None else model_profile
        )
        if requested_model_profile not in {"auto", "fast", "deep"}:
            raise ValueError("model_profile must be auto, fast, or deep.")
        resolved_model_profile = self._resolve_model_profile(requested_model_profile)
        effective_dry_run = self._default_dry_run if dry_run is None else bool(dry_run)
        run = RedesignRun(run_id=uuid4().hex, task=task)
        run.discovery["requested_model_profile"] = requested_model_profile
        run.discovery["resolved_model_profile"] = resolved_model_profile
        run.discovery["model_profile"] = resolved_model_profile
        self._save(run)
        handle: WorktreeHandle | None = None
        branch = f"redesign/{run.run_id}"
        try:
            self._step(
                run,
                RedesignStage.ISOLATE,
                "Create isolated worktree on a dedicated redesign branch.",
            )
            self._tool(
                run, "worktree.create", {"branch": branch, "base_ref": task.base_ref}
            )
            handle = self.worktree_manager.create_worktree_for_run(
                run_id=run.run_id, base_ref=task.base_ref
            )
            with self._lock:
                self._handles[run.run_id] = handle
                self._branches[run.run_id] = branch
            run.worktree_id = handle.worktree_id
            run.worktree_path = str(handle.worktree_path)
            run.discovery["worktree_branch"] = branch
            self._delta(run, "worktree_id", handle.worktree_id)
            self._delta(run, "worktree_branch", branch)

            # Target slice confinement inside the worktree frontend root.
            slice_rel = _validate_slice_relative(task.domain_slice)
            frontend_root = (
                handle.worktree_path / "frontend" / "azark_frontend"
            ).resolve()
            slice_dir = (frontend_root / slice_rel).resolve()
            if not slice_dir.is_relative_to(frontend_root):
                raise LiveAdapterSliceNotFound(
                    "Target slice escapes the frontend root."
                )
            if not slice_dir.is_dir():
                raise LiveAdapterSliceNotFound(
                    f"Target slice does not exist inside the worktree frontend: {slice_rel}"
                )

            self._step(
                run,
                RedesignStage.DISCOVERY,
                "Inspect real slice files, props, and governance docs.",
            )
            self._tool(
                run,
                "discovery.inspect_slice",
                {"read_only": True, "target_slice": slice_rel},
            )
            inventory: list[str] = []
            tsx_files: list[str] = []
            ts_files: list[str] = []
            css_files: list[str] = []
            for path in sorted(slice_dir.rglob("*")):
                if not path.is_file():
                    continue
                rel_parts = path.relative_to(slice_dir).parts
                if any(part in _EXCLUDED_DIRS for part in rel_parts):
                    continue
                rel = path.relative_to(frontend_root).as_posix()
                inventory.append(rel)
                if path.suffix == ".tsx":
                    tsx_files.append(rel)
                elif path.suffix == ".ts":
                    ts_files.append(rel)
                elif path.suffix == ".css":
                    css_files.append(rel)
            props_snapshot = _extract_props_snapshot(slice_dir, slice_rel)
            logic_snapshot = self._logic_from_props(props_snapshot)
            design_present = self.design_document.is_file()
            agents_present = (
                handle.worktree_path / "frontend" / "azark_frontend" / "AGENTS.md"
            ).is_file()
            run.discovery.update(
                {
                    "target_slice": slice_rel,
                    "file_count": len(inventory),
                    "files": inventory,
                    "tsx_files": tsx_files,
                    "ts_files": ts_files,
                    "css_files": css_files,
                    "props_contracts": props_snapshot,
                    "logic_contracts": logic_snapshot,
                    "design_md_present": design_present,
                    "agents_md_present": agents_present,
                }
            )
            if not design_present:
                return self._blocked(
                    run, "DESIGN.md is missing at the repository root."
                )
            if not agents_present:
                return self._blocked(
                    run, "frontend AGENTS.md guidance is missing in the worktree."
                )

            self._step(
                run,
                RedesignStage.OPENSPEC_DESIGN,
                "Validate OpenSpec delta and DESIGN.md tokens.",
            )
            lint_problems = lint_design_document(
                self.design_document.read_text(encoding="utf-8", errors="ignore")
            )
            if lint_problems:
                return self._blocked(
                    run, "DESIGN.md lint failed: " + "; ".join(lint_problems)
                )

            self._step(
                run,
                RedesignStage.SKILL_COMPILATION,
                "Compile phase-scoped skills under max_active=3.",
            )
            try:
                run.compiled_skills = self._compile_phase_skills()
            except (ValueError, PermissionError) as exc:
                return self._blocked(run, str(exc))

            self._step(
                run,
                RedesignStage.CONTRACT_LOCK,
                "Snapshot deterministic props contracts for the slice.",
            )
            run.locked_props_sha256 = _contract_hash(props_snapshot, logic_snapshot)
            self._delta(run, "locked_props_sha256", run.locked_props_sha256)
            run.discovery["raw_tool_params"] = {
                "target_slice": slice_rel,
                "goal": task.proposal,
                "dry_run": effective_dry_run,
                "compiled_skills": run.compiled_skills,
                "props_contract_hash": run.locked_props_sha256,
            }
            run.discovery["mode"] = "dry_run" if effective_dry_run else "live_edit"
            if effective_dry_run:
                run.discovery["props_contracts_preserved"] = True

            blueprint = ""
            diff_text = ""
            if not effective_dry_run:
                self._step(
                    run,
                    RedesignStage.SLICE_REDESIGN,
                    "Apply bounded local-model edits inside the isolated worktree.",
                )
                design_text_for_prompt = ""
                try:
                    design_text_for_prompt = self.design_document.read_text(
                        encoding="utf-8", errors="ignore"
                    )
                except OSError:
                    design_text_for_prompt = ""
                live_ok, live_reason = self._apply_live_edits(
                    run=run,
                    task=task,
                    handle=handle,
                    frontend_root=frontend_root,
                    slice_dir=slice_dir,
                    slice_rel=slice_rel,
                    inventory=inventory,
                    props_snapshot=props_snapshot,
                    logic_snapshot=logic_snapshot,
                    design_text=design_text_for_prompt,
                )
                if not live_ok:
                    return self._blocked(run, live_reason)
                blueprint = str(run.discovery.get("diff_preview") or "")
            else:
                self._step(
                    run,
                    RedesignStage.SLICE_REDESIGN,
                    "Write the deterministic dry-run redesign blueprint.",
                )
                self._tool(
                    run, "slice.blueprint", {"target_slice": slice_rel, "dry_run": True}
                )
                blueprint_lines = [
                    "# Frontend Redesign Blueprint (dry-run)",
                    "",
                    f"Target slice: {slice_rel}",
                    f"Goal: {task.proposal}",
                    "",
                    "## Discovery inventory",
                    f"- Files inspected: {len(inventory)} (TSX {len(tsx_files)}, TS {len(ts_files)}, CSS {len(css_files)})",
                    *[f"- {rel}" for rel in inventory],
                    "",
                    "## Compiled phase skills (max 3 active)",
                    *[
                        f"- {phase}: {', '.join(names)}"
                        for phase, names in sorted(run.compiled_skills.items())
                    ],
                    "",
                    "## Locked contracts (deterministic snapshot)",
                    f"- Props contracts: {len(props_snapshot)}",
                    f"- Logic hooks: {len(logic_snapshot)}",
                    f"- Locked props SHA-256: {run.locked_props_sha256}",
                    "",
                    "## Plan",
                    "- Apply presentation-only changes inside the isolated worktree.",
                    "- Preserve public props and hook contracts exactly.",
                    "- Verify with the bounded static checks before owner review.",
                ]
                blueprint = "\n".join(blueprint_lines) + "\n"
                blueprint_rel = f"{slice_rel}/.azark-redesign-blueprint.md"
                (slice_dir / ".azark-redesign-blueprint.md").write_text(
                    blueprint, encoding="utf-8"
                )
                diff_text = (
                    f"diff --git a/frontend/azark_frontend/{blueprint_rel} "
                    f"b/frontend/azark_frontend/{blueprint_rel}\n"
                    "--- /dev/null\n"
                    f"+++ b/frontend/azark_frontend/{blueprint_rel}\n"
                    + "".join(f"+{line}\n" for line in blueprint.splitlines())
                    + "\n"
                )
                run.diff_sha256 = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
                run.single_writer_trace.append(blueprint_rel)
                self._delta(run, "diff_hash", run.diff_sha256)
                run.discovery.update(
                    {
                        "model_used": None,
                        "changed_files": [f"frontend/azark_frontend/{blueprint_rel}"],
                        "diff_preview": diff_text[:24000],
                        "diff_stats": {
                            "files": 1,
                            "insertions": len(blueprint.splitlines()),
                            "deletions": 0,
                        },
                        "before_image_url": None,
                        "after_image_url": None,
                        "capture_mode": "static_diff_only",
                    }
                )

            self._step(
                run,
                RedesignStage.VERIFICATION,
                "Run bounded static verification (offline-safe).",
            )
            self._tool(run, "verify.static", {"target_slice": slice_rel})
            static_violations: list[WcagViolation] = []
            for rel in (*tsx_files, *ts_files):
                file_path = frontend_root / rel
                try:
                    file_text = file_path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for _ in _IMG_NO_ALT_RE.finditer(file_text):
                    static_violations.append(
                        WcagViolation(
                            rule_id="static-img-alt",
                            impact="serious",
                            description="Image element without an alt attribute.",
                            target=[rel],
                        )
                    )
                for _ in _BUTTON_NO_TYPE_RE.finditer(file_text):
                    static_violations.append(
                        WcagViolation(
                            rule_id="static-button-type",
                            impact="moderate",
                            description="Button element without an explicit type attribute.",
                            target=[rel],
                        )
                    )
            persian_in_blueprint = len(_PERSIAN_RE.findall(blueprint))
            tsc_passed = False
            tsc_detail = "tsc skipped (static verification mode)"
            if (os.getenv("AZARK_REDESIGN_RUN_TSC") or "").strip() == "1":
                self._tool(run, "verify.tsc", {"timeout_seconds": 120})
                worktree_tsc = (
                    frontend_root
                    / "node_modules"
                    / ".bin"
                    / ("tsc.cmd" if os.name == "nt" else "tsc")
                )
                tsc_bin = (
                    str(worktree_tsc)
                    if worktree_tsc.exists()
                    else (shutil.which("tsc") or "")
                )
                if tsc_bin:
                    try:
                        tsc_result = subprocess.run(
                            [tsc_bin, "--noEmit"],
                            cwd=str(frontend_root),
                            capture_output=True,
                            text=True,
                            timeout=120,
                            check=False,
                        )
                        tsc_passed = tsc_result.returncode == 0
                        tsc_detail = f"tsc exit {tsc_result.returncode}"
                    except Exception as exc:
                        tsc_detail = f"tsc failed to run: {exc}"
                else:
                    tsc_detail = "tsc binary unavailable in worktree"
            verification = VerificationResult(
                tsc_passed=tsc_passed,
                axe_core_ran=False,
                axe_violations=static_violations,
                vlm_critique_ran=False,
                iteration=1,
            )
            run.verification_results.append(verification)
            run.discovery["verification"] = {
                "tsc_detail": tsc_detail,
                "static_wcag_violations": len(static_violations),
                "persian_chars_in_blueprint": persian_in_blueprint,
                "props_preserved": _contract_hash(props_snapshot, logic_snapshot)
                == run.locked_props_sha256,
            }

            self._step(
                run, RedesignStage.HITL_GATE, "Pause for explicit Level-2 owner review."
            )
            packet = HITLReviewPacket(
                task_id=task.task_id,
                status="PENDING_OWNER_APPROVAL",
                before_screenshot=ScreenshotMetadata(),
                after_screenshot=ScreenshotMetadata(),
                raw_code_diff_sha256=run.diff_sha256,
                wcag_delta=WCAGDelta(
                    baseline_violations=task.baseline_wcag_violations,
                    after_violations=len(static_violations),
                    delta=len(static_violations) - task.baseline_wcag_violations,
                ),
                vlm_critique_findings=[],
                atomic_rollback_handle=handle.worktree_id,
            )
            run.review_packet = packet
            run.status = RedesignRunStatus.PENDING_OWNER_APPROVAL
            run.events.append(
                HITLReviewReadyEvent(
                    run_id=run.run_id,
                    payload=HITLReadyPayload(
                        packet_id=packet.packet_id, status="PENDING_OWNER_APPROVAL"
                    ),
                )
            )
            self._delta(run, "status", run.status.value)
            return self._save(run)
        except LiveAdapterSliceNotFound:
            if handle is not None:
                self._cleanup_handle(run.run_id)
            with self._lock:
                self._runs.pop(run.run_id, None)
            raise
        except Exception as exc:
            logger.exception("Live redesign run %s failed closed.", run.run_id)
            return self._blocked(run, f"{type(exc).__name__}: {str(exc)[:500]}")

    # -- HITL actions -----------------------------------------------------------------

    def _authorize_owner(self, owner_id: str) -> None:
        if (
            not isinstance(owner_id, str)
            or not owner_id.strip()
            or self._owner_authorizer(owner_id) is not True
        ):
            raise PermissionError("Authenticated owner approval is required.")

    def get_run(self, run_id: str) -> RedesignRun:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            raise KeyError(f"Redesign run {run_id!r} does not exist.")
        return run.model_copy(deep=True)

    def stream_events(self, run_id: str) -> Any:
        yield from self.get_run(run_id).events

    def approve(self, run_id: str, *, owner_id: str, reason: str = "") -> RedesignRun:
        run = self.get_run(run_id)
        if (
            run.status is not RedesignRunStatus.PENDING_OWNER_APPROVAL
            or not run.review_packet
        ):
            raise PermissionError("Only a pending HITL review can be approved.")
        self._authorize_owner(owner_id)
        approved_at = datetime.now(UTC).isoformat()
        run.status = RedesignRunStatus.APPROVED
        run.review_packet = run.review_packet.model_copy(update={"status": "APPROVED"})
        run.discovery["approval"] = {
            "owner_id": owner_id,
            "approved_at": approved_at,
            "reason": reason,
            "worktree_branch": self._branches.get(run_id),
            "next_step": "explicit owner review/merge (never auto-merged)",
        }
        self._delta(run, "status", run.status.value)
        self._delta(run, "approved_at", approved_at)
        return self._save(run)

    def reject_and_rollback(self, run_id: str, *, owner_id: str) -> RedesignRun:
        run = self.get_run(run_id)
        if (
            run.status is not RedesignRunStatus.PENDING_OWNER_APPROVAL
            or not run.review_packet
        ):
            raise PermissionError("Only a pending HITL review can be rejected.")
        self._authorize_owner(owner_id)
        self._cleanup_handle(run_id)
        run.status = RedesignRunStatus.ROLLED_BACK
        run.review_packet = run.review_packet.model_copy(
            update={"status": "ROLLED_BACK"}
        )
        self._delta(run, "status", run.status.value)
        return self._save(run)

    def abort_and_rollback(self, run_id: str, *, owner_id: str) -> RedesignRun:
        run = self.get_run(run_id)
        self._authorize_owner(owner_id)
        if run.status in {RedesignRunStatus.ABORTED, RedesignRunStatus.ROLLED_BACK}:
            raise PermissionError("This redesign run is already terminal.")
        self._cleanup_handle(run_id)
        run.status = RedesignRunStatus.ABORTED
        if run.review_packet is not None:
            run.review_packet = run.review_packet.model_copy(
                update={"status": "REJECTED"}
            )
        self._delta(run, "status", run.status.value)
        return self._save(run)

    def _require_active_handle(
        self, run_id: str
    ) -> tuple[RedesignRun, WorktreeHandle, str]:
        run = self.get_run(run_id)
        handle = self._handles.get(run_id)
        branch = self._branches.get(run_id)
        if handle is None or branch is None or handle.state != "ACTIVE":
            raise PermissionError("This run has no active isolated worktree.")
        marker_path = handle.worktree_path / _MARKER_NAME
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PermissionError("Worktree marker is missing or invalid.") from exc
        if marker.get("worktree_id") != handle.worktree_id or marker.get(
            "repo_root"
        ) != str(self.repo_root):
            raise PermissionError(
                "Worktree marker does not match the registered handle."
            )
        return run, handle, branch

    def start_preview(self, run_id: str) -> RedesignRun:
        run, handle, _branch = self._require_active_handle(run_id)
        if run.status not in {
            RedesignRunStatus.PENDING_OWNER_APPROVAL,
            RedesignRunStatus.APPROVED,
        }:
            raise PermissionError(
                "Preview is available only for pending or approved redesigns."
            )
        snapshot = self.preview_manager.start_preview(run.run_id, handle.worktree_path)
        run.discovery["preview_server"] = snapshot
        run.discovery["preview_started_at"] = datetime.now(UTC).isoformat()
        self._delta(run, "preview_server", snapshot)
        return self._save(run)

    def stop_preview(self, run_id: str) -> RedesignRun:
        run = self.get_run(run_id)
        snapshot = self.preview_manager.stop_preview(run_id)
        run.discovery["preview_server"] = snapshot
        self._delta(run, "preview_server", snapshot)
        return self._save(run)

    def _fail_apply(self, run: RedesignRun, run_id: str, detail: str) -> RedesignRun:
        self.preview_manager.stop_preview(run_id)
        self._cleanup_handle(run_id)
        run.status = RedesignRunStatus.ROLLED_BACK
        run.failure_reason = detail[:500]
        run.discovery["apply_result"] = {
            "applied": False,
            "merged": False,
            "mergeCommit": None,
            "rebuilt": False,
            "restarted": False,
            "detail": run.failure_reason,
        }
        run.discovery["preview_server"] = self.preview_manager.snapshot(run_id)
        self._delta(run, "status", run.status.value)
        self._delta(run, "apply_result", run.discovery["apply_result"])
        return self._save(run)

    def apply_approved_run(
        self,
        run_id: str,
        *,
        owner_id: str,
        reason: str = "",
    ) -> RedesignRun:
        run, handle, branch = self._require_active_handle(run_id)
        if run.status is not RedesignRunStatus.APPROVED:
            raise PermissionError("Only an approved redesign can be applied.")
        self._authorize_owner(owner_id)
        diff_text, _changed, _stats = self._capture_git_diff(handle.worktree_path)
        if not diff_text.strip():
            raise PermissionError("Approved worktree has no diff to apply.")
        if hashlib.sha256(diff_text.encode("utf-8")).hexdigest() != run.diff_sha256:
            raise PermissionError(
                "Approved diff no longer matches the worktree; re-run review."
            )
        if (
            run.review_packet is not None
            and run.review_packet.raw_code_diff_sha256 != run.diff_sha256
        ):
            raise PermissionError("Review packet diff does not match the worktree.")
        add_result = _run_git(
            ["-C", str(handle.worktree_path), "add", "-A"], timeout=60
        )
        if add_result.returncode != 0:
            return self._fail_apply(
                run, run_id, "Could not stage approved worktree changes."
            )
        commit_result = _run_git(
            [
                "-C",
                str(handle.worktree_path),
                "commit",
                "-m",
                f"redesign: {run.task.proposal[:120]}",
            ],
            timeout=60,
        )
        if commit_result.returncode != 0:
            return self._fail_apply(
                run, run_id, "Could not commit approved worktree changes."
            )
        merge_result = _run_git(
            ["-C", str(self.repo_root), "merge", "--ff-only", "--no-edit", branch],
            timeout=120,
        )
        if merge_result.returncode != 0:
            failure = (
                merge_result.stderr or merge_result.stdout or "unknown merge error"
            )[:500]
            return self._fail_apply(run, run_id, failure)
        commit_result = _run_git(
            ["-C", str(self.repo_root), "rev-parse", "HEAD"], timeout=30
        )
        merge_commit = (commit_result.stdout or "").strip() or None
        self.preview_manager.stop_preview(run_id)
        self._cleanup_handle(run_id)
        run.failure_reason = ""
        run.discovery["apply_result"] = {
            "applied": True,
            "merged": True,
            "mergeCommit": merge_commit,
            "rebuilt": False,
            "restarted": False,
            "detail": f"Applied {branch} to the main checkout at {merge_commit or 'unknown commit'}.",
        }
        run.discovery["preview_server"] = self.preview_manager.snapshot(run_id)
        self._delta(run, "apply_result", run.discovery["apply_result"])
        return self._save(run)


__all__ = [
    "LiveAdapterSliceNotFound",
    "LiveAdapterUnavailableError",
    "LiveWorktreeRedesignAdapter",
    "resolve_repo_root",
    "resolve_worktree_root",
]
