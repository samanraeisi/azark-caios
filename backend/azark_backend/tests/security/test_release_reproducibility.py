from pathlib import Path
import re
import subprocess


REPOSITORY_ROOT = Path(__file__).resolve().parents[4]


def test_container_images_are_pinned_to_digests() -> None:
    dockerfiles = [
        REPOSITORY_ROOT / "backend/azark_backend/Dockerfile",
        *REPOSITORY_ROOT.joinpath("infrastructure").rglob("Dockerfile*"),
    ]
    image_lines = [
        line.strip()
        for dockerfile in dockerfiles
        for line in dockerfile.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("FROM ")
    ]
    compose_images = [
        line.strip()
        for line in (REPOSITORY_ROOT / "backend/azark_backend/docker-compose.yml")
        .read_text(encoding="utf-8-sig")
        .splitlines()
        if re.match(r"\s*image:\s", line)
    ]

    assert image_lines
    assert all("@sha256:" in line for line in image_lines)
    assert compose_images
    assert all("@sha256:" in line for line in compose_images)
    bun_dockerfile = (
        REPOSITORY_ROOT / "infrastructure/opencode-shell/Dockerfile.tui"
    ).read_text(encoding="utf-8")
    assert "bun install --frozen-lockfile" in bun_dockerfile
    assert "|| bun install" not in bun_dockerfile


def test_backend_lock_contains_exact_versions() -> None:
    backend = REPOSITORY_ROOT / "backend/azark_backend"
    lock_text = (backend / "requirements.lock").read_text(encoding="utf-8")
    dockerfile = (backend / "Dockerfile").read_text(encoding="utf-8")
    requirements = [
        line.strip()
        for line in lock_text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    package_requirements = [line for line in requirements if not line.startswith("--")]

    assert len(package_requirements) > 10
    assert all("==" in line for line in package_requirements)
    assert "--hash=sha256:" in lock_text
    assert "COPY requirements.lock ." in dockerfile
    assert "-r requirements.lock" in dockerfile
    assert "--require-hashes" in dockerfile


def test_tabular_sandbox_uses_separate_locked_dependency_sets() -> None:
    sandbox = REPOSITORY_ROOT / "infrastructure/tabular-sandbox"
    dockerfile = (sandbox / "Dockerfile").read_text(encoding="utf-8")

    for lock_name in ("requirements.lock", "requirements-tabpfn.lock"):
        requirements = [
            line.strip()
            for line in (sandbox / lock_name).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        package_requirements = [line for line in requirements if not line.startswith("--")]
        assert len(package_requirements) > 10
        assert all("==" in line for line in package_requirements)
        assert "--hash=sha256:" in "\n".join(requirements)
    assert "COPY requirements.lock requirements-tabpfn.lock /tmp/" in dockerfile
    assert "-r /tmp/requirements.lock" in dockerfile
    assert "-r /tmp/requirements-tabpfn.lock" in dockerfile
    assert "--require-hashes" in dockerfile


def test_canonical_ci_entrypoint_is_read_only_and_uses_shared_suites() -> None:
    entrypoint = (REPOSITORY_ROOT / "scripts/ci.sh").read_text(encoding="utf-8")
    release_runner = (REPOSITORY_ROOT / "backend/azark_backend/azark_ci_push.sh").read_text(
        encoding="utf-8"
    )

    assert "azark_ci_push.sh" in entrypoint
    assert "--dry-run" in entrypoint
    assert "--frontend --build" in entrypoint
    assert "tests/api/" in release_runner

    for script in (
        REPOSITORY_ROOT / "scripts/ci.sh",
        REPOSITORY_ROOT / "backend/azark_backend/azark_ci_push.sh",
    ):
        result = subprocess.run(
            ["bash", "-n", str(script)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
