# Open-Source Release Checklist

## Secret-history verdict

- The read-only all-ref Gitleaks scan examined 231 commits and reported 29 historical findings. Twenty-eight are generic API-key detections in test fixtures or an earlier environment template; current test fixtures are explicitly marked `DUMMY/TEST`, and current environment-template values are placeholders. The current no-git scan reports zero findings after narrowly scoped fixture allowlists.
- One `curl-auth-header` finding was introduced in commit `dbc86b72c6e3` at `docs/security/AZK-AG10-02-A-APPROVAL-BACKEND-01_REPORT_2026-11-10.md:118`. Its historical value is redacted, has no DUMMY/TEST/placeholder marker, and cannot be verified from the checked-out tree. Treat it as a potentially real credential: the owner must revoke or rotate it and confirm its provenance before release.
- Publishing the existing history is not acceptable while that finding is unresolved. A clean `--orphan` public branch is mandatory if the historical finding cannot be removed through an owner-approved history scrub. It is optional only after all historical candidates are verified as synthetic or the sensitive history is scrubbed and rescanned.

## Pre-public verification

Run from the repository root after review and before creating the public release:

```sh
git diff --check
docker run --rm -v "$PWD:/repo:ro" zricethezav/gitleaks:latest detect --source /repo --no-git --config /repo/.gitleaks.toml --redact
(cd backend/azark_backend && .venv/bin/python -m pytest -q)
export PYO3_PYTHON="$PWD/backend/azark_backend/.venv/bin/python"
for crate in azark_skills_rs azark_hwctl azark_policy_rs; do
  (cd "backend/azark_backend/native/$crate" && cargo clippy --all-targets -- -D warnings && cargo test --all-targets)
done
(cd frontend/azark_frontend && npm ci && npx tsc --noEmit -p tsconfig.json)
bash -n run_azark.sh
systemd-analyze verify deploy/systemd/azark-nightly@.service
```

| Area | Required result |
| --- | --- |
| Gitleaks worktree scan | Exit 0; zero unallowlisted findings |
| Backend | Full pytest suite passes |
| Rust | Clippy and tests pass in all three crates |
| Frontend | TypeScript check passes |
| Launcher | `bash -n` passes |
| Nightly service | `systemd-analyze verify` passes |
| Patch hygiene | `git diff --check` passes |

## Owner-only public release commands

Resolve the historical credential finding before publishing. If retaining the existing history, first complete an approved history scrub, rotate any real credential, and repeat the all-ref scan. Otherwise create a history-free public branch:

```sh
cd ~/AZARK-oss-prep
export PUBLIC_REPO='OWNER/azark-os'
git switch --orphan public-release
git add -A
git diff --cached --check
git status --short
git commit -m "Initial sanitized public release"
gh repo create "$PUBLIC_REPO" --public --source=. --remote=public --push
```

Review the staged tree and destination repository name before running the final two commands. Do not publish until the pre-public verification matrix passes and the historical credential has been resolved.
