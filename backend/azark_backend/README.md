# AZARK Backend

The backend is the Python API and local runtime for AZARK. It integrates local services and optional model providers while enforcing authentication, approval, and policy checks for protected operations. It is an actively developed software project, not a production-certified or industrial control platform.

## Requirements

- Python 3.12 or newer
- A virtual environment for project dependencies
- Optional services (for example PostgreSQL, Redis, Qdrant, or a local model server) only for features that use them

## Install and run

From the repository root:

```sh
python3 -m venv backend/azark_backend/.venv
backend/azark_backend/.venv/bin/python -m pip install -r backend/azark_backend/requirements.txt
cd backend/azark_backend
.venv/bin/python -m uvicorn api.server:app --host 127.0.0.1 --port 8000
```

Keep local credentials in an untracked environment file or a supported secret store. Do not expose the API on a public interface unless a deployment has been deliberately configured and reviewed for that environment.

## Validation

Run tests from the backend directory:

```sh
.venv/bin/python -m pytest -q
ruff check .
```

The test suite includes API, policy, and integration coverage. Use real local dependencies where a test requires them; do not weaken authorization or error handling to make a test pass.

## Security boundaries

Protected routes require valid authentication and authorization. Approval-gated operations must fail closed when approval evidence is absent or invalid. Review [SECURITY.md](../../SECURITY.md) before reporting a vulnerability, and follow the repository contribution policy when changing security-sensitive code.

For system context, see [AZARK current architecture](../../docs/architecture/AZARK_CURRENT_ARCHITECTURE.md).
