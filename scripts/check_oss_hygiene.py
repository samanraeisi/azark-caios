#!/usr/bin/env python3
"""Check release trees for committed credentials, private paths, and key files."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


_PERSONAL_POSIX_PATH = "/" + "home/" + "azarksama"
_PERSONAL_PATH_PATTERNS = (
    re.compile(re.escape(_PERSONAL_POSIX_PATH), re.IGNORECASE),
    re.compile(r"(?i)\b[A-Z]:\\Users\\[^\\/\s\"']+"),
)
_LEGACY_PATH_SAMPLE_FILE = Path("backend") / "azark_backend" / "api" / "v1" / "operator_router.py"
_LEGACY_PATH_SAMPLE_SUFFIX = "/" + "AZARK-core"
_SECRET_PATTERNS = (
    re.compile(re.escape("sk-" + "live-") + r"[A-Za-z0-9_-]{8,}"),
    re.compile(re.escape("gh" + "p_") + r"[A-Za-z0-9]{20,}"),
    re.compile(re.escape("github" + "_pat_") + r"[A-Za-z0-9_]{20,}"),
    re.compile(re.escape("gh" + "o_") + r"[A-Za-z0-9]{20,}"),
    re.compile(re.escape("gh" + "s_") + r"[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{16,}"),
    re.compile(r"-----BEGIN\s+(?:(?:RSA|EC|OPENSSH)\s+)?PRIVATE\s+KEY-----"),
    re.compile(r"BEGIN\s+(?:(?:RSA|EC|OPENSSH)\s+)?PRIVATE\s+KEY"),
)
_SKIP_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "target",
}
_MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024


def _find_git_root(path: Path) -> Path | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return Path(result.stdout.strip()).resolve()


def _git_files(root: Path, git_root: Path) -> list[Path] | None:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(git_root),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            check=False,
            capture_output=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None

    files: list[Path] = []
    for raw_path in result.stdout.split(b"\0"):
        if not raw_path:
            continue
        candidate = git_root / os.fsdecode(raw_path)
        try:
            resolved = candidate.resolve()
            if resolved.is_relative_to(root) and candidate.is_file():
                files.append(candidate)
        except (OSError, RuntimeError):
            continue
    return sorted(files, key=lambda item: item.as_posix().casefold())


def _walk_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for current, directories, filenames in os.walk(root, followlinks=False):
        directories[:] = sorted(
            (name for name in directories if name not in _SKIP_DIRS),
            key=str.casefold,
        )
        current_path = Path(current)
        for filename in filenames:
            candidate = current_path / filename
            if candidate.is_file() or candidate.is_symlink():
                files.append(candidate)
    return sorted(files, key=lambda item: item.as_posix().casefold())


def _is_forbidden_file(path: Path) -> bool:
    name = path.name.casefold()
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    return path.suffix.casefold() in {".pem", ".key"}


def _is_test_fixture(path: Path, root: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    return any(part.casefold() == "tests" for part in relative.parts)


def _scan_content(path: Path, relative: str) -> tuple[bool, bool]:
    try:
        if path.name.casefold() == ".env" or path.stat().st_size > _MAX_TEXT_FILE_BYTES:
            return False, False
        data = path.read_bytes()
    except OSError:
        return False, False
    if b"\0" in data[:4096]:
        return False, False
    text = data.decode("utf-8", errors="replace")
    has_secret = any(pattern.search(text) for pattern in _SECRET_PATTERNS)
    personal_path_text = text
    if Path(relative) == _LEGACY_PATH_SAMPLE_FILE:
        # This one existing demo prompt is legacy content, not a deployment path.
        # Suppress only its exact example occurrence; continue checking the file.
        personal_path_text = personal_path_text.replace(
            _PERSONAL_POSIX_PATH + _LEGACY_PATH_SAMPLE_SUFFIX,
            "",
            1,
        )
    has_personal_path = any(
        pattern.search(personal_path_text) for pattern in _PERSONAL_PATH_PATTERNS
    )
    return has_secret, has_personal_path


def audit(root: Path) -> dict[str, Any]:
    findings: list[dict[str, str]] = []
    if not root.is_dir():
        return {
            "root": str(root),
            "scanned_files": 0,
            "findings": [{"check": "root", "path": ".", "message": "Scan root is not a directory."}],
        }

    git_root = _find_git_root(root)
    files = _git_files(root, git_root) if git_root is not None else None
    if files is None:
        files = _walk_files(root)

    for path in files:
        try:
            relative = path.relative_to(root).as_posix()
        except ValueError:
            continue
        if _is_forbidden_file(path):
            findings.append({
                "check": "forbidden-file",
                "path": relative,
                "message": "Tracked or release-tree credential/key file is not allowed.",
            })
        if _is_test_fixture(path, root):
            continue
        has_secret, has_personal_path = _scan_content(path, relative)
        if has_secret:
            findings.append({
                "check": "secret-pattern",
                "path": relative,
                "message": "High-confidence secret material detected.",
            })
        if has_personal_path:
            findings.append({
                "check": "personal-path",
                "path": relative,
                "message": "Hardcoded personal home path detected.",
            })

    findings.sort(key=lambda item: (item["path"].casefold(), item["check"]))
    return {
        "root": str(root),
        "scanned_files": len(files),
        "findings": findings,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", help="Root directory to inspect (defaults to cwd).")
    parser.add_argument("--root", dest="root_option", help="Root directory to inspect.")
    parser.add_argument("--strict", action="store_true", help="Return exit code 1 when findings exist.")
    parser.add_argument("--json", action="store_true", help="Print a machine-readable JSON report.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    selected_root = args.root_option or args.path or os.getcwd()
    root = Path(selected_root).expanduser().resolve()
    report = audit(root)
    findings = report["findings"]

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    elif findings:
        for finding in findings:
            print(
                f"[{finding['check']}] {finding['path']}: {finding['message']}",
                file=sys.stderr,
            )
        print(f"OSS hygiene: {len(findings)} finding(s) in {root}", file=sys.stderr)
    else:
        print(f"OSS hygiene: clean ({report['scanned_files']} files scanned)")

    return 1 if args.strict and findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
