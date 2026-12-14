import subprocess
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[4]


def test_private_build_and_backup_artifacts_are_ignored():
    candidates = (
        "debug.keystore",
        "sample.bak_20261206",
        "haven_mobile/android/app/debug.keystore",
        "backend/azark_backend/core/mcp/mcp_servers.json.bak_20261206_211229",
        "backend/azark_backend/core/mcp/local.bak-copy",
    )
    for candidate in candidates:
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "--quiet", candidate],
            cwd=REPOSITORY_ROOT,
            check=False,
        )
        assert result.returncode == 0, f"{candidate} is not ignored"


def test_nightly_systemd_unit_is_a_portable_isolated_worktree_template():
    unit_path = REPOSITORY_ROOT / "deploy/systemd/azark-nightly@.service"
    unit = unit_path.read_text(encoding="utf-8")
    timer_path = REPOSITORY_ROOT / "deploy/systemd/azark-nightly@.timer"
    timer = timer_path.read_text(encoding="utf-8")

    assert "User=%i" in unit
    assert "WorkingDirectory=%h/AZARK" in unit
    assert "worktree add --detach" in unit
    assert "git checkout" not in unit
    assert "/home/" not in unit
    assert "Unit=azark-nightly@%i.service" in timer
