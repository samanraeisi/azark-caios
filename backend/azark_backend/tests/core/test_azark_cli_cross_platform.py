"""
Offline cross-platform tests for Agent 01's CLI foundation
(core/cli/platform_utils.py, core/cli/azark_ctl.py, scripts/azark.*).

Windows/macOS behaviour is simulated by stubbing the ``os``/``sys``
references inside ``core.cli.platform_utils`` (patching the global
``os.name`` would make ``pathlib`` try to instantiate ``WindowsPath`` on a
POSIX host, which CPython forbids — the branch logic is what is under test).
No live services are touched; subprocess CLI tests are read-only commands.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

import core.cli.platform_utils as pu
from core.cli import azark_ctl
from core.cli.platform_utils import FileLock, LockBusyError, is_lock_held

BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_ROOT.parents[1]


def _resolve_ci_bash() -> str | None:
    """Return a usable bash executable, never the WSL launcher.

    On Windows runners ``shutil.which("bash")`` resolves to
    ``C:\\Windows\\System32\\bash.exe`` (the WSL launcher), which cannot
    open Windows paths like ``D:/.../azark.sh`` and may have no distro
    installed. Git for Windows ships a real bash; prefer it explicitly.
    """
    if os.name != "nt":
        return shutil.which("bash")
    candidates: list[Path] = []
    for env_var in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(env_var)
        if root:
            candidates.extend(
                [
                    Path(root) / "Git" / "bin" / "bash.exe",
                    Path(root) / "Git" / "usr" / "bin" / "bash.exe",
                ]
            )
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Git" / "bin" / "bash.exe")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("bash")
    if found and "system32" not in found.lower():
        return found
    return None


class _FakeOS:
    """Delegate to the real os module except name/environ (branch simulation)."""

    def __init__(self, name="posix", environ=None):
        self.name = name
        self.environ = environ if environ is not None else dict(os.environ)

    def __getattr__(self, item):
        return getattr(os, item)


# ---------------------------------------------------------------------------
# resolve_data_dir: Windows / Linux / macOS / override
# ---------------------------------------------------------------------------


def test_resolve_data_dir_azark_data_dir_override(monkeypatch):
    monkeypatch.setenv("AZARK_DATA_DIR", "/tmp/custom-azark-data")
    assert pu.resolve_data_dir() == Path("/tmp/custom-azark-data")


def test_resolve_data_dir_windows_localappdata(monkeypatch):
    fake_os = _FakeOS(
        name="nt",
        environ={"LOCALAPPDATA": "/fake/AppData/Local"},
    )
    monkeypatch.setattr(pu, "os", fake_os)
    assert pu.resolve_data_dir() == Path("/fake/AppData/Local") / "azark-core"


def test_resolve_data_dir_linux_xdg(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    fake_os = _FakeOS(name="posix", environ={"XDG_DATA_HOME": "/tmp/fake-xdg"})
    monkeypatch.setattr(pu, "os", fake_os)
    result = pu.resolve_data_dir()
    assert result == Path("/tmp/fake-xdg") / "azark-core"


def test_resolve_data_dir_linux_default_local_share(monkeypatch, tmp_path):
    fake_home = str(tmp_path / "home")
    monkeypatch.setenv("HOME", fake_home)
    monkeypatch.setenv("USERPROFILE", fake_home)
    monkeypatch.setattr(sys, "platform", "linux")
    fake_os = _FakeOS(name="posix", environ={"HOME": fake_home})
    monkeypatch.setattr(pu, "os", fake_os)
    result = pu.resolve_data_dir()
    assert result == Path(fake_home) / ".local" / "share" / "azark-core"


def test_resolve_data_dir_macos(monkeypatch, tmp_path):
    fake_home = str(tmp_path / "home")
    monkeypatch.setenv("HOME", fake_home)
    monkeypatch.setenv("USERPROFILE", fake_home)
    monkeypatch.setattr(sys, "platform", "darwin")
    fake_os = _FakeOS(name="posix", environ={"HOME": fake_home})
    monkeypatch.setattr(pu, "os", fake_os)
    result = pu.resolve_data_dir()
    assert result == Path(fake_home) / "Library" / "Application Support" / "azark-core"


# ---------------------------------------------------------------------------
# resolve_venv_python: Windows Scripts layout vs POSIX bin layout
# ---------------------------------------------------------------------------


def _make_venv_layouts(root: Path) -> None:
    scripts = root / "backend" / "azark_backend" / ".venv" / "Scripts"
    posix_bin = root / "backend" / "azark_backend" / ".venv" / "bin"
    scripts.mkdir(parents=True, exist_ok=True)
    posix_bin.mkdir(parents=True, exist_ok=True)
    (scripts / "python.exe").write_text("", encoding="utf-8")
    (posix_bin / "python").write_text("", encoding="utf-8")


def test_resolve_venv_python_windows_scripts_layout(monkeypatch, tmp_path):
    _make_venv_layouts(tmp_path)
    monkeypatch.setattr(pu, "os", _FakeOS(name="nt"))
    result = pu.resolve_venv_python(tmp_path)
    assert result.name == "python.exe"
    assert result == tmp_path / "backend" / "azark_backend" / ".venv" / "Scripts" / "python.exe"


def test_resolve_venv_python_posix_bin_layout(monkeypatch, tmp_path):
    _make_venv_layouts(tmp_path)
    monkeypatch.setattr(pu, "os", _FakeOS(name="posix"))
    result = pu.resolve_venv_python(tmp_path)
    assert result.name == "python"
    assert result == tmp_path / "backend" / "azark_backend" / ".venv" / "bin" / "python"


def test_resolve_venv_python_fallback_to_sys_executable(tmp_path):
    result = pu.resolve_venv_python(tmp_path)
    assert str(result) == sys.executable


# ---------------------------------------------------------------------------
# FileLock: real POSIX behaviour + simulated Windows msvcrt path
# ---------------------------------------------------------------------------


def test_file_lock_exclusive_and_clean_release(tmp_path):
    lock_path = tmp_path / "nested" / "test.lock"
    assert is_lock_held(lock_path) is False
    assert not lock_path.exists()  # probe must not create the file

    with FileLock(lock_path):
        assert lock_path.exists()
        assert is_lock_held(lock_path) is True
        with pytest.raises(LockBusyError):
            with FileLock(lock_path):
                pass  # pragma: no cover - must raise above

    assert is_lock_held(lock_path) is False
    with FileLock(lock_path):  # reacquire after clean release
        pass
    # Probe/release never deleted the lock file.
    assert lock_path.exists()


class _FakeMsvcrt:
    LK_NBLCK = 0x1111
    LK_UNLCK = 0x2222

    def __init__(self):
        self.calls: list[tuple[int, int, int]] = []
        self._locked_inodes: set[int] = set()

    def locking(self, fd, mode, length):
        self.calls.append((fd, mode, length))
        inode = os.fstat(fd).st_ino
        if mode == self.LK_NBLCK:
            if inode in self._locked_inodes:
                raise OSError(13, "Permission denied (simulated)")
            self._locked_inodes.add(inode)
        elif mode == self.LK_UNLCK:
            self._locked_inodes.discard(inode)


def test_file_lock_windows_msvcrt_code_path(monkeypatch, tmp_path):
    fake = _FakeMsvcrt()
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(pu, "os", _FakeOS(name="nt"))
    lock_path = tmp_path / "win-test.lock"

    with FileLock(lock_path):
        assert fake.calls and fake.calls[0][1] == _FakeMsvcrt.LK_NBLCK
        with pytest.raises(LockBusyError):
            with FileLock(lock_path):
                pass  # pragma: no cover - must raise above

    assert any(mode == _FakeMsvcrt.LK_UNLCK for _fd, mode, _n in fake.calls)


# ---------------------------------------------------------------------------
# normalize_command_for_platform + probe basics
# ---------------------------------------------------------------------------


def test_normalize_command_for_platform():
    assert pu.normalize_command_for_platform("") == ""
    unknown = pu.normalize_command_for_platform("definitely-not-a-cmd-xyz --flag")
    assert unknown == "definitely-not-a-cmd-xyz --flag"
    resolved = pu.normalize_command_for_platform("python -V")
    # Either the resolved interpreter path or the bare name, args preserved.
    assert resolved.endswith("python -V") or resolved.endswith("python.exe -V") or "python" in resolved
    assert "-V" in resolved


def test_probe_tcp_port_closed_port_is_false():
    assert pu.probe_tcp_port("127.0.0.1", 59999, timeout=0.3) is False
    assert pu.probe_tcp_port("127.0.0.1", 99999, timeout=0.3) is False


# ---------------------------------------------------------------------------
# Subprocess CLI: paths / status / doctor (read-only, offline)
# ---------------------------------------------------------------------------


def _run_ctl(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BACKEND_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-m", "core.cli.azark_ctl", *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_cli_paths_json_subprocess():
    proc = _run_ctl("paths", "--json")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    for key in (
        "repo_root",
        "backend_root",
        "data_dir",
        "logs_dir",
        "mcp_config",
        "env_file",
        "voice_client",
    ):
        assert key in data, key
        assert data[key]
    assert Path(data["repo_root"]).resolve() == REPO_ROOT.resolve()
    assert Path(data["backend_root"]).resolve() == BACKEND_ROOT.resolve()


def test_cli_status_no_network_json_subprocess():
    proc = _run_ctl("status", "--no-network", "--json")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["network_checked"] is False
    assert data["ports"] == {}
    assert data["python"]["executable"]
    assert "contract" not in data["python"]["executable"]


def test_cli_status_no_network_makes_no_socket_calls(monkeypatch, capsys):
    def _boom(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("network call attempted during --no-network status")

    monkeypatch.setattr("socket.create_connection", _boom)
    rc = azark_ctl.main(["status", "--no-network", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["network_checked"] is False
    assert data["ports"] == {}


def test_cli_doctor_no_network_json_matches_frozen_contract():
    proc = _run_ctl("doctor", "--no-network", "--json")
    data = json.loads(proc.stdout)
    for key in ("overall_status", "exit_code", "platform", "hardware", "checks"):
        assert key in data, key
    assert data["overall_status"] in {"PASS", "WARN", "FAIL"}
    assert data["exit_code"] in {0, 1}
    assert int(data["exit_code"]) == proc.returncode
    assert isinstance(data["platform"], dict)
    assert isinstance(data["hardware"], dict)
    assert isinstance(data["checks"], list) and data["checks"]
    skipped = [c for c in data["checks"] if c.get("status") == "SKIP"]
    assert skipped, "expected a SKIP services entry under --no-network"


# ---------------------------------------------------------------------------
# Static wrapper verification (no live Windows host required)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(_resolve_ci_bash() is None, reason="bash not available")
def test_azark_sh_syntax_valid():
    proc = subprocess.run(
        [_resolve_ci_bash(), "-n", "scripts/azark.sh"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr


def test_wrapper_scripts_exist_and_forward_to_ctl():
    ps1 = REPO_ROOT / "scripts" / "azark.ps1"
    cmd = REPO_ROOT / "scripts" / "azark.cmd"
    sh = REPO_ROOT / "scripts" / "azark.sh"
    for path in (ps1, cmd, sh):
        assert path.is_file(), path
        text = path.read_text(encoding="utf-8")
        assert "core.cli.azark_ctl" in text, path

    ps1_text = ps1.read_text(encoding="utf-8")
    assert "Scripts\\python.exe" in ps1_text or "Scripts/python.exe" in ps1_text
    assert "PYTHONPATH" in ps1_text
    assert "$PSScriptRoot" in ps1_text

    cmd_text = cmd.read_text(encoding="utf-8")
    assert "PYTHONPATH" in cmd_text
    assert "%*" in cmd_text

    sh_text = sh.read_text(encoding="utf-8")
    assert ".venv/bin/python" in sh_text
    assert "python3" in sh_text
    assert '"$@"' in sh_text


def test_no_hardcoded_user_paths_in_cli_files_and_scripts():
    files = [
        BACKEND_ROOT / "core" / "cli" / "__init__.py",
        BACKEND_ROOT / "core" / "cli" / "platform_utils.py",
        BACKEND_ROOT / "core" / "cli" / "azark_ctl.py",
        BACKEND_ROOT / "core" / "cli" / "doctor.py",
        REPO_ROOT / "scripts" / "azark.ps1",
        REPO_ROOT / "scripts" / "azark.cmd",
        REPO_ROOT / "scripts" / "azark.sh",
        REPO_ROOT / "docs" / "WINDOWS_NATIVE.md",
    ]
    for path in files:
        assert path.is_file(), path
        assert ("/home/" + "azarksama") not in path.read_text(encoding="utf-8"), path


def test_fake_os_stub_sanity():
    # Guard against accidental global os.name mutation leaking between tests.
    assert os.name in {"posix", "nt"}
    assert not isinstance(os, types.SimpleNamespace)
