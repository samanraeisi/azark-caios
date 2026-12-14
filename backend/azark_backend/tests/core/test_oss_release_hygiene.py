"""Offline Phase 4D OSS release-hygiene audit tests (Agent 03).

Independent, CPU-only verification of the MIT release artifacts:
LICENSE / NOTICE / SECURITY.md / CONTRIBUTING.md, the backend
``.env.example``, the Linux/Windows installers, the cross-platform CI
workflow, and ``scripts/check_oss_hygiene.py --strict``.

Forbidden-pattern strings are built dynamically at runtime so this
test file itself never contains a literal secret-shaped token or a
hardcoded POSIX user-home path (which the hygiene scanner would
otherwise flag in the real repository).

No live service (backend, voice, Ollama, Docker) is contacted.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[4]

LICENSE_PATH = REPO_ROOT / "LICENSE"
NOTICE_PATH = REPO_ROOT / "NOTICE"
SECURITY_PATH = REPO_ROOT / "SECURITY.md"
CONTRIBUTING_PATH = REPO_ROOT / "CONTRIBUTING.md"
BACKEND_ENV_EXAMPLE = BACKEND_ROOT / ".env.example"
INSTALL_SH = REPO_ROOT / "scripts" / "install.sh"
INSTALL_PS1 = REPO_ROOT / "scripts" / "install.ps1"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
HYGIENE_SCRIPT = REPO_ROOT / "scripts" / "check_oss_hygiene.py"

# Runtime-constructed forbidden patterns (see module docstring: the
# source of this file must not itself trip the hygiene scanner).
_SECRET_PATTERNS = [
    "sk-" + "live-",
    "gh" + "p_",
    "BEGIN PRIVATE " + "KEY",
]
_HARDCODED_USER_PATH = "/" + "ho" + "me" + "/" + "azar" + "ksama"
_FAKE_TOKEN = "gh" + "p_" + "FAKE1234567890abcdef"


def _read(path: Path) -> str:
    assert path.is_file(), f"missing release artifact: {path.relative_to(REPO_ROOT)}"
    return path.read_text(encoding="utf-8", errors="replace")


def _snapshot(path: Path):
    if not path.exists() and not path.is_symlink():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return ("unreadable", path.lstat().st_mtime_ns)
    return (hashlib.sha256(data).hexdigest(), path.lstat().st_mtime_ns)


# ---------------------------------------------------------------------------
# Legal / release documents
# ---------------------------------------------------------------------------


def test_root_license_contains_mit_terms() -> None:
    text = _read(LICENSE_PATH)
    assert text.strip(), "LICENSE is empty"
    assert "MIT License" in text
    assert "Permission is hereby granted" in text
    assert "Copyright (c)" in text
    assert 'THE SOFTWARE IS PROVIDED "AS IS"' in text


@pytest.mark.parametrize(
    "rel_path",
    [
        "NOTICE",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "backend/azark_backend/.env.example",
    ],
)
def test_release_artifacts_exist_and_nonempty(rel_path: str) -> None:
    path = REPO_ROOT / rel_path
    assert path.is_file(), f"missing release artifact: {rel_path}"
    assert path.read_text(encoding="utf-8", errors="replace").strip(), (
        f"release artifact is empty: {rel_path}"
    )


# ---------------------------------------------------------------------------
# Backend .env.example: zero real secrets, covers core keys
# ---------------------------------------------------------------------------


def test_backend_env_example_has_zero_real_secret_values() -> None:
    text = _read(BACKEND_ENV_EXAMPLE)
    for pattern in _SECRET_PATTERNS:
        assert pattern not in text, (
            "backend .env.example contains a real-secret-shaped pattern"
        )


def test_backend_env_example_covers_core_keys() -> None:
    text = _read(BACKEND_ENV_EXAMPLE)
    assert (
        "AZARK_API_KEY=" in text or "AZARK_ADMIN_KEY=" in text
    ), "backend .env.example must cover AZARK_API_KEY or AZARK_ADMIN_KEY"
    assert "POSTGRES_PASSWORD=" in text, (
        "backend .env.example must cover POSTGRES_PASSWORD"
    )
    assert "AZARK_SPEACHES_URL=" in text, (
        "backend .env.example must cover AZARK_SPEACHES_URL"
    )


# ---------------------------------------------------------------------------
# Installers
# ---------------------------------------------------------------------------


def test_install_sh_syntax_and_dry_run_preserves_env() -> None:
    text = _read(INSTALL_SH)
    assert "set -euo pipefail" in text
    assert "--skip-frontend" in text
    assert "--with-voice" in text
    assert "--dry-run" in text
    assert _HARDCODED_USER_PATH not in text

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not available on this host")
    syntax = subprocess.run(
        [bash, "-n", str(INSTALL_SH)], capture_output=True, text=True, check=False
    )
    assert syntax.returncode == 0, f"bash -n failed:\n{syntax.stderr}"

    env_paths = [REPO_ROOT / ".env", BACKEND_ROOT / ".env"]
    before = {p: _snapshot(p) for p in env_paths}
    dry = subprocess.run(
        [bash, str(INSTALL_SH), "--dry-run"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert dry.returncode == 0, (
        f"install.sh --dry-run exited {dry.returncode}:\n{dry.stdout}\n{dry.stderr}"
    )
    after = {p: _snapshot(p) for p in env_paths}
    assert before == after, "install.sh --dry-run created or modified a .env file"


def test_install_ps1_portable_and_clean() -> None:
    text = _read(INSTALL_PS1)
    assert text.strip(), "install.ps1 is empty"
    assert "$PSScriptRoot" in text
    assert "$SkipFrontend" in text
    assert "$WithVoice" in text
    assert "$DryRun" in text
    assert "azark.ps1" in text
    assert "doctor" in text
    assert "--no-network" in text
    assert _HARDCODED_USER_PATH not in text
    # Portable path joins, not a hardcoded drive/user root.
    assert "Join-Path" in text


# ---------------------------------------------------------------------------
# CI workflow
# ---------------------------------------------------------------------------


def test_ci_workflow_text_covers_matrix_permissions_and_commands() -> None:
    text = _read(CI_WORKFLOW)
    assert "contents: read" in text
    assert "ubuntu-latest" in text
    assert "windows-latest" in text
    assert "cancel-in-progress: true" in text
    assert "python-version" in text and "3.12" in text
    assert "pytest" in text
    assert "azark_ctl doctor --no-network" in text
    assert _HARDCODED_USER_PATH not in text
    for required_test in (
        "test_azark_cli_cross_platform.py",
        "test_azark_doctor.py",
        "test_redaction_and_dns_rebinding.py",
        "test_operator_fast_path.py",
        "test_operator_english_native.py",
        "test_p1_hardening_r11_r15.py",
        "test_skills_catalog_integrity.py",
        "test_voice_daemon.py",
        "test_mcp_windows_portability.py",
    ):
        assert required_test in text, f"ci.yml does not run {required_test}"


def test_ci_workflow_parses_as_yaml() -> None:
    yaml = pytest.importorskip("yaml")
    data = yaml.safe_load(_read(CI_WORKFLOW))
    assert isinstance(data, dict)
    # PyYAML (YAML 1.1) parses the ``on:`` key as boolean True.
    triggers = data.get("on") or data.get(True) or {}
    assert isinstance(triggers, dict), f"ci.yml triggers are not a map: {triggers!r}"
    assert "push" in triggers, "ci.yml must trigger on push"
    assert "pull_request" in triggers, "ci.yml must trigger on pull_request"
    permissions = data.get("permissions") or {}
    assert permissions.get("contents") == "read", permissions

    jobs = data.get("jobs") or {}
    assert "backend-cross-platform" in jobs, f"jobs present: {sorted(jobs)}"
    backend = jobs["backend-cross-platform"]
    matrix_os = (
        (backend.get("strategy") or {}).get("matrix") or {}
    ).get("os") or []
    assert "ubuntu-latest" in matrix_os, matrix_os
    assert "windows-latest" in matrix_os, matrix_os
    assert "frontend-check" in jobs, f"jobs present: {sorted(jobs)}"
    assert jobs["frontend-check"].get("runs-on") == "ubuntu-latest"


# ---------------------------------------------------------------------------
# OSS hygiene script: clean on real repo, strict on synthetic fixtures
# ---------------------------------------------------------------------------


def _run_hygiene(script: Path, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script), "--strict"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _make_fixture(tmp_path: Path, name: str, files: dict[str, str]) -> Path:
    # Copy the hygiene script into the same scripts/ layout it occupies
    # in the real repo, so both cwd-based and script-relative scanners
    # resolve the fixture root correctly.
    fixture = tmp_path / name
    (fixture / "scripts").mkdir(parents=True)
    shutil.copyfile(HYGIENE_SCRIPT, fixture / "scripts" / HYGIENE_SCRIPT.name)
    for rel, content in files.items():
        target = fixture / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return fixture


def test_check_oss_hygiene_strict_passes_on_real_repo() -> None:
    assert HYGIENE_SCRIPT.is_file(), "missing scripts/check_oss_hygiene.py"
    result = _run_hygiene(HYGIENE_SCRIPT, REPO_ROOT)
    assert result.returncode == 0, (
        f"check_oss_hygiene --strict exited {result.returncode} on real repo:\n"
        f"{result.stdout}\n{result.stderr}"
    )


@pytest.mark.parametrize(
    "fixture_name,files",
    [
        (
            "secret",
            {
                "leak.py": f"TOKEN = '{_FAKE_TOKEN}'\n",
                "config.txt": f"token={_FAKE_TOKEN}\n",
                ".env.example": f"EXAMPLE_TOKEN={_FAKE_TOKEN}\n",
            },
        ),
        (
            "hardcoded-path",
            {
                "leak.py": f"ROOT = '{_HARDCODED_USER_PATH}/repo'\n",
                "notes.md": f"see {_HARDCODED_USER_PATH}/repo for details\n",
            },
        ),
    ],
)
def test_check_oss_hygiene_strict_fails_on_synthetic_fixture(
    tmp_path: Path, fixture_name: str, files: dict[str, str]
) -> None:
    assert HYGIENE_SCRIPT.is_file(), "missing scripts/check_oss_hygiene.py"
    fixture = _make_fixture(tmp_path, fixture_name, files)
    result = _run_hygiene(fixture / "scripts" / HYGIENE_SCRIPT.name, fixture)
    assert result.returncode == 1, (
        f"hygiene --strict on {fixture_name} fixture exited "
        f"{result.returncode}, expected 1:\n{result.stdout}\n{result.stderr}"
    )


def test_check_oss_hygiene_strict_passes_on_clean_fixture(tmp_path: Path) -> None:
    assert HYGIENE_SCRIPT.is_file(), "missing scripts/check_oss_hygiene.py"
    fixture = _make_fixture(
        tmp_path,
        "clean",
        {"README.md": "# clean fixture\nNothing sensitive here.\n"},
    )
    result = _run_hygiene(fixture / "scripts" / HYGIENE_SCRIPT.name, fixture)
    assert result.returncode == 0, (
        f"hygiene --strict on clean fixture exited {result.returncode}:\n"
        f"{result.stdout}\n{result.stderr}"
    )
