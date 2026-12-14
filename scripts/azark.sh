#!/usr/bin/env bash
# AZARK POSIX entrypoint (Fedora/Linux, macOS).
# Locates the repo venv interpreter, puts backend/azark_backend on
# PYTHONPATH, and forwards every argument to: python -m core.cli.azark_ctl
# `exec` preserves the Python exit code.
set -euo pipefail

SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -P "$SCRIPT_DIR/.." && pwd)"
BACKEND_ROOT="$REPO_ROOT/backend/azark_backend"
VENV_PY="$BACKEND_ROOT/.venv/bin/python"

if [ -x "$VENV_PY" ]; then
    PY="$VENV_PY"
elif command -v python3 >/dev/null 2>&1; then
    PY="$(command -v python3)"
else
    PY="$(command -v python)"
fi

export PYTHONPATH="$BACKEND_ROOT${PYTHONPATH:+:$PYTHONPATH}"
exec "$PY" -m core.cli.azark_ctl "$@"
