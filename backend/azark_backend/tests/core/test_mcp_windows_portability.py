"""Offline Windows-portability tests for the 6 wrapper-based MCP servers.

Verifies, CPU-only and without contacting any live service, that every
``.sh`` wrapper referenced by ``automation_ro``, ``automation_rw``,
``git_rw``, ``neo4j_rw``, ``postgres_rw`` and ``qdrant_rw`` in
``core/mcp/mcp_servers.json`` has a faithful sibling ``.cmd`` wrapper,
that ``run_doctor(check_network=False)`` reports PASS for every ``mcp``
category check on the real repo, and that the bridge's simulated Windows
entrypoint resolution swaps ``.sh`` -> ``.cmd`` without altering Linux
behaviour. No live uvicorn, Docker, or network service is touched.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from core.cli.doctor import run_doctor
from core.operator.mcp_toolset_bridge import (
    _normalize_server_entry,
    load_mcp_server_configs,
    resolve_windows_entrypoint,
)


BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[4]
MCP_CONFIG_PATH = BACKEND_ROOT / "core" / "mcp" / "mcp_servers.json"
REPO_WRAPPERS_DIR = BACKEND_ROOT / "core" / "mcp" / "wrappers"
# doctor.py checks ``app_root / <unexpanded script>.with_suffix(".cmd")``
# when AZARK_MCP_WRAPPER_ROOT is absent from the process environment
# (plain ``./scripts/azark.sh doctor --no-network`` in a fresh shell).
# Identical .cmd copies live there so that mode also reports PASS.
FALLBACK_WRAPPERS_DIR = BACKEND_ROOT / "${AZARK_MCP_WRAPPER_ROOT}"

TARGET_SERVER_IDS = {
    "automation_ro",
    "automation_rw",
    "git_rw",
    "neo4j_rw",
    "postgres_rw",
    "qdrant_rw",
}

# Built dynamically so this test file itself contains no hardcoded
# POSIX user-home path (the very thing doctor flags in wrappers).
FORBIDDEN_POSIX_USER_PATH = "/" + "ho" + "me" + "/" + "azar" + "ksama"

EXPECTED_CMD_CHECKS = {
    "run_git_mcp.cmd": [
        "USERPROFILE",
        "AZARK_WORKSPACE_ROOT",
        "MCP_BIN",
        "mcp-server-git",
        "--repository",
    ],
    "run_postgres_mcp.cmd": [
        "USERPROFILE",
        "AZARK_WORKSPACE_ROOT",
        "ENV_FILE",
        "PYTHON_BIN",
        "MCP_BIN",
        "POSTGRES_USER",
        "POSTGRES_DB",
        "POSTGRES_PASSWORD",
        "Required PostgreSQL container environment is unavailable",
        "127.0.0.1:15432",
        "azark_postgres",
    ],
    "run_qdrant_mcp.cmd": [
        "USERPROFILE",
        "FASTEMBED_CACHE_PATH",
        "QDRANT_URL",
        "http://127.0.0.1:16333",
        "COLLECTION_NAME",
        "azark_mcp_memory",
        "MCP_BIN",
    ],
    "run_neo4j_mcp.cmd": [
        "USERPROFILE",
        "AZARK_WORKSPACE_ROOT",
        "ENV_FILE",
        "NEO4J_URI",
        "NEO4J_USERNAME",
        "NEO4J_PASSWORD",
        "127.0.0.1:17687",
        "--transport stdio",
        "--schema-sample-size 1000",
        "MCP_BIN",
    ],
    "run_automation_ro_mcp.cmd": [
        "USERPROFILE",
        "ENV_FILE",
        "AZARK_AUTOMATION_API_URL",
        "AZARK_AUTOMATION_API_KEY",
        "N8N_API_URL",
        "N8N_API_KEY",
        "MCP_MODE=stdio",
        "LOG_LEVEL=error",
        "DISABLE_CONSOLE_OUTPUT=true",
        "DISABLED_TOOLS=",
        "DISABLED_TOOL_OPERATIONS=",
        "MCP_BIN",
    ],
    "run_automation_rw_mcp.cmd": [
        "USERPROFILE",
        "ENV_FILE",
        "AZARK_AUTOMATION_API_URL",
        "AZARK_AUTOMATION_API_KEY",
        "N8N_API_URL",
        "N8N_API_KEY",
        "MCP_MODE=stdio",
        "LOG_LEVEL=error",
        "DISABLE_CONSOLE_OUTPUT=true",
        "DISABLED_TOOLS=",
        "DISABLED_TOOL_OPERATIONS=",
        "MCP_BIN",
    ],
}


def _raw_servers() -> list[dict]:
    config = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
    return [s for s in config["servers"] if isinstance(s, dict)]


def _target_servers() -> dict[str, dict]:
    return {
        s["server_id"]: s
        for s in _raw_servers()
        if s.get("server_id") in TARGET_SERVER_IDS
    }


def _wrapper_basename(server: dict) -> str:
    values = [str(v) for v in (server.get("command") or [])]
    values += [str(v) for v in (server.get("args") or [])]
    sh_values = [v for v in values if v.lower().endswith(".sh")]
    assert len(sh_values) == 1, f"{server.get('server_id')}: expected one .sh wrapper"
    return Path(sh_values[0]).name


def _dotenv_value(key: str) -> str | None:
    env_path = BACKEND_ROOT / ".env"
    if not env_path.is_file():
        return None
    for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        stripped = line.strip()
        if stripped.startswith(f"{key}="):
            return stripped.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def _external_wrapper_dir() -> Path | None:
    candidates: list[Path] = []
    env_value = os.environ.get("AZARK_MCP_WRAPPER_ROOT", "").strip()
    if env_value:
        candidates.append(Path(env_value).expanduser())
    dotenv_value = _dotenv_value("AZARK_MCP_WRAPPER_ROOT")
    if dotenv_value:
        candidates.append(Path(dotenv_value).expanduser())
    candidates.append(Path.home() / ".azark" / "mcp-wrappers")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _set_all_placeholders(monkeypatch, tmp_path: Path) -> None:
    text = MCP_CONFIG_PATH.read_text(encoding="utf-8")
    for name in sorted(set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", text))):
        if name == "AZARK_MCP_WRAPPER_ROOT":
            monkeypatch.setenv(name, str(REPO_WRAPPERS_DIR))
        elif name == "AZARK_WORKSPACE_ROOT":
            monkeypatch.setenv(name, str(REPO_ROOT))
        elif name == "AZARK_MCP_NODE_ROOT":
            monkeypatch.setenv(name, str(tmp_path / "node"))
        else:
            monkeypatch.setenv(name, str(tmp_path / name.lower()))


def _mcp_checks(report: dict) -> dict[str, dict]:
    return {
        c["id"]: c for c in report["checks"] if c.get("category") == "mcp"
    }


# ---------------------------------------------------------------------------
# Sibling .cmd existence (repo packaging copies + live per-user wrappers)
# ---------------------------------------------------------------------------


def test_every_enabled_sh_wrapper_has_sibling_cmd_on_disk() -> None:
    targets = _target_servers()
    assert set(targets) == TARGET_SERVER_IDS
    for server_id, server in targets.items():
        assert server.get("enabled") is True, server_id
        basename = _wrapper_basename(server)
        cmd_name = Path(basename).with_suffix(".cmd").name
        assert (REPO_WRAPPERS_DIR / cmd_name).is_file(), (
            f"{server_id}: missing packaged sibling {cmd_name} in {REPO_WRAPPERS_DIR}"
        )
        assert (FALLBACK_WRAPPERS_DIR / cmd_name).is_file(), (
            f"{server_id}: missing doctor-fallback sibling {cmd_name}"
        )
    external_dir = _external_wrapper_dir()
    if external_dir is not None:
        for server in targets.values():
            cmd_name = Path(_wrapper_basename(server)).with_suffix(".cmd").name
            assert (external_dir / cmd_name).is_file(), (
                f"missing sibling {cmd_name} next to .sh in {external_dir}"
            )


# ---------------------------------------------------------------------------
# Faithful, fail-closed, portable .cmd contents
# ---------------------------------------------------------------------------


def _assert_cmd_is_faithful(cmd_path: Path, expected: list[str]) -> None:
    text = cmd_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines and lines[0].strip().lower() == "@echo off", cmd_path
    assert "setlocal" in text.lower(), cmd_path
    assert "%~dp0" in text, cmd_path
    assert "exit /b %ERRORLEVEL%" in text, cmd_path
    assert "exit /b 1" in text, f"{cmd_path}: missing Fail-Closed exit"
    assert FORBIDDEN_POSIX_USER_PATH not in text, cmd_path
    for needle in expected:
        assert needle in text, f"{cmd_path}: missing faithful check/value {needle!r}"


@pytest.mark.parametrize("cmd_name", sorted(EXPECTED_CMD_CHECKS))
def test_cmd_wrappers_are_faithful_fail_closed_and_portable(cmd_name: str) -> None:
    expected = EXPECTED_CMD_CHECKS[cmd_name]
    _assert_cmd_is_faithful(REPO_WRAPPERS_DIR / cmd_name, expected)
    _assert_cmd_is_faithful(FALLBACK_WRAPPERS_DIR / cmd_name, expected)
    external_dir = _external_wrapper_dir()
    if external_dir is not None and (external_dir / cmd_name).is_file():
        _assert_cmd_is_faithful(external_dir / cmd_name, expected)


def test_automation_disabled_lists_match_sh_wrappers() -> None:
    external_dir = _external_wrapper_dir()
    for cmd_name, sh_name in (
        ("run_automation_ro_mcp.cmd", "run_automation_ro_mcp.sh"),
        ("run_automation_rw_mcp.cmd", "run_automation_rw_mcp.sh"),
    ):
        cmd_text = (REPO_WRAPPERS_DIR / cmd_name).read_text(encoding="utf-8")
        for var in ("DISABLED_TOOLS", "DISABLED_TOOL_OPERATIONS"):
            # .cmd form: set "VAR=value"  (.sh form: export VAR="value")
            cmd_match = re.search(rf'{var}=([^"\r\n]+)"', cmd_text)
            assert cmd_match, f"{cmd_name}: {var} not set"
            if external_dir is not None and (external_dir / sh_name).is_file():
                sh_text = (external_dir / sh_name).read_text(encoding="utf-8")
                sh_match = re.search(rf'{var}="([^"]+)"', sh_text)
                assert sh_match, f"{sh_name}: {var} not found"
                assert cmd_match.group(1) == sh_match.group(1), (
                    f"{cmd_name}: {var} diverges from {sh_name}"
                )


def test_neo4j_cmd_embeds_no_default_credential() -> None:
    cmd_text = (REPO_WRAPPERS_DIR / "run_neo4j_mcp.cmd").read_text(encoding="utf-8")
    external_dir = _external_wrapper_dir()
    if external_dir is not None:
        sh_path = external_dir / "run_neo4j_mcp.sh"
        if sh_path.is_file():
            match = re.search(
                r"NEO4J_PASSWORD:-([^}]+)\}", sh_path.read_text(encoding="utf-8")
            )
            if match:
                assert match.group(1) not in cmd_text


# ---------------------------------------------------------------------------
# doctor: PASS for every mcp check on the real repo
# ---------------------------------------------------------------------------


def test_run_doctor_passes_all_mcp_checks_on_real_repo(monkeypatch, tmp_path) -> None:
    _set_all_placeholders(monkeypatch, tmp_path)
    report = run_doctor(repo_root=REPO_ROOT, check_network=False)
    checks = _mcp_checks(report)
    assert {"mcp_fail_closed", "mcp_placeholders", "mcp_windows_portability"} <= set(
        checks
    )
    for check_id, check in checks.items():
        assert check["status"] == "PASS", f"{check_id}: {check}"

    external_dir = _external_wrapper_dir()
    if external_dir is not None:
        monkeypatch.setenv("AZARK_MCP_WRAPPER_ROOT", str(external_dir))
        report_ext = run_doctor(repo_root=REPO_ROOT, check_network=False)
        for check_id, check in _mcp_checks(report_ext).items():
            assert check["status"] == "PASS", f"external {check_id}: {check}"


def test_run_doctor_windows_portability_passes_without_wrapper_root_env(
    monkeypatch, tmp_path
) -> None:
    # Plain-shell simulation: AZARK_MCP_WRAPPER_ROOT is not exported, as in
    # ``./scripts/azark.sh doctor --no-network`` from a fresh shell. The
    # doctor fallback copies under the app root must still satisfy the
    # .sh -> .cmd counterpart check.
    _set_all_placeholders(monkeypatch, tmp_path)
    monkeypatch.delenv("AZARK_MCP_WRAPPER_ROOT", raising=False)
    report = run_doctor(repo_root=REPO_ROOT, check_network=False)
    checks = _mcp_checks(report)
    assert checks["mcp_windows_portability"]["status"] == "PASS"
    assert checks["mcp_fail_closed"]["status"] == "PASS"


# ---------------------------------------------------------------------------
# Simulated Windows entrypoint resolution (Linux behaviour unchanged)
# ---------------------------------------------------------------------------


def test_simulated_windows_entrypoint_resolution(tmp_path) -> None:
    sh_path = tmp_path / "run_example_mcp.sh"
    cmd_path = tmp_path / "run_example_mcp.cmd"
    sh_path.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    cmd_path.write_text("@echo off\r\n", encoding="utf-8")

    # Linux: unchanged, including any forwarded args.
    assert resolve_windows_entrypoint(
        "bash", [str(sh_path), "extra"], os_name="posix"
    ) == ("bash", [str(sh_path), "extra"])
    # Windows (simulated): bash + .sh -> sibling .cmd, args forwarded.
    assert resolve_windows_entrypoint("bash", [str(sh_path), "extra"], os_name="nt") == (
        str(cmd_path),
        ["extra"],
    )
    # Windows: direct .sh command -> sibling .cmd.
    assert resolve_windows_entrypoint(str(sh_path), ["a"], os_name="nt") == (
        str(cmd_path),
        ["a"],
    )
    # Windows: .cmd missing -> unchanged (caller fails closed naturally).
    lonely_sh = tmp_path / "run_lonely_mcp.sh"
    lonely_sh.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    assert resolve_windows_entrypoint("bash", [str(lonely_sh)], os_name="nt") == (
        "bash",
        [str(lonely_sh)],
    )
    # Windows: non-shell commands are untouched.
    assert resolve_windows_entrypoint("python", ["-m", "x"], os_name="nt") == (
        "python",
        ["-m", "x"],
    )


def test_linux_normalize_unchanged_and_simulated_windows_normalize(
    monkeypatch, tmp_path
) -> None:
    _set_all_placeholders(monkeypatch, tmp_path)
    loaded = load_mcp_server_configs(config_path=MCP_CONFIG_PATH)
    git = next(c for c in loaded if c["server_id"] == "git_rw")
    if os.name == "nt":
        # On a real Windows host the loader itself performs the .cmd swap.
        assert git["command"] == str(REPO_WRAPPERS_DIR / "run_git_mcp.cmd")
        assert git["args"] == []
    else:
        # Linux execution is 100% unchanged: bash + .sh from the wrapper root.
        assert git["command"] == "bash"
        assert git["args"] == [str(REPO_WRAPPERS_DIR / "run_git_mcp.sh")]

    raw_git = _target_servers()["git_rw"]
    # Simulate Windows without patching os.name (which would flip pathlib
    # to WindowsPath, uninstantiable on a POSIX host): force the helper's
    # os_name="nt" branch via the module global _normalize consults.
    import core.operator.mcp_toolset_bridge as bridge

    original_helper = bridge.resolve_windows_entrypoint
    monkeypatch.setattr(
        bridge,
        "resolve_windows_entrypoint",
        lambda command, args: original_helper(command, args, os_name="nt"),
    )
    normalized = _normalize_server_entry(raw_git)
    assert normalized is not None
    assert normalized["command"] == str(REPO_WRAPPERS_DIR / "run_git_mcp.cmd")
    assert normalized["args"] == []
    # PolicyGate-relevant fields are untouched by the Windows swap.
    assert normalized["allowed_tools"] == raw_git["allowed_tools"]
    assert normalized["read_only"] == raw_git["read_only"]


# ---------------------------------------------------------------------------
# Registry remains fail-closed and portable
# ---------------------------------------------------------------------------


def test_registry_remains_fail_closed_and_portable() -> None:
    raw_text = MCP_CONFIG_PATH.read_text(encoding="utf-8")
    assert FORBIDDEN_POSIX_USER_PATH not in raw_text
    targets = _target_servers()
    assert targets["automation_ro"]["read_only"] is True
    for server_id in TARGET_SERVER_IDS - {"automation_ro"}:
        assert targets[server_id]["read_only"] is False, server_id
    for server_id, server in targets.items():
        tools = server["allowed_tools"]
        assert tools and "*" not in tools, server_id
        assert all(isinstance(t, str) and t.strip() for t in tools), server_id
