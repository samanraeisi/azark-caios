#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: scripts/install.sh [--skip-frontend] [--with-voice] [--dry-run]

Install AZARK backend dependencies and optionally frontend/voice dependencies.
EOF
}

SKIP_FRONTEND=0
WITH_VOICE=0
DRY_RUN=0

while (($#)); do
    case "$1" in
        --skip-frontend) SKIP_FRONTEND=1 ;;
        --with-voice) WITH_VOICE=1 ;;
        --dry-run) DRY_RUN=1 ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            printf 'Unknown option: %s\n' "$1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -P "$SCRIPT_DIR/.." && pwd)"
BACKEND_DIR="$REPO_ROOT/backend/azark_backend"
VENV_DIR="$BACKEND_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python"
REQUIREMENTS="$BACKEND_DIR/requirements.txt"
ENV_EXAMPLE="$REPO_ROOT/.env.example"
ENV_FILE="$REPO_ROOT/.env"

PYTHON_BIN=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
        version="$("$candidate" -c 'import sys; print(".".join(map(str, sys.version_info[:3]))); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null)"; then
        PYTHON_BIN="$(command -v "$candidate")"
        printf 'Using Python %s (%s)\n' "$version" "$PYTHON_BIN"
        break
    fi
done
if [[ -z "$PYTHON_BIN" ]]; then
    printf 'Python 3.11 or newer is required.\n' >&2
    exit 1
fi

if [[ ! -f "$REQUIREMENTS" ]]; then
    printf 'Backend dependency file not found: %s\n' "$REQUIREMENTS" >&2
    exit 1
fi
if ((SKIP_FRONTEND == 0)) && ! command -v npm >/dev/null 2>&1; then
    printf 'npm is required unless --skip-frontend is specified.\n' >&2
    exit 1
fi
if ((WITH_VOICE == 1)) && [[ ! -f "$REPO_ROOT/clients/voice/requirements.txt" ]]; then
    printf 'Voice dependency file not found: %s\n' "$REPO_ROOT/clients/voice/requirements.txt" >&2
    exit 1
fi

run() {
    printf '+'
    printf ' %q' "$@"
    printf '\n'
    if ((DRY_RUN == 0)); then
        "$@"
    fi
}

if [[ -x "$VENV_PY" ]]; then
    if ! "$VENV_PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
        printf 'Existing virtual environment must use Python 3.11 or newer: %s\n' "$VENV_PY" >&2
        exit 1
    fi
elif [[ -e "$VENV_DIR" ]]; then
    printf 'Virtual environment exists but has no executable Python: %s\n' "$VENV_DIR" >&2
    exit 1
else
    run "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

run "$VENV_PY" -m pip install --upgrade pip
run "$VENV_PY" -m pip install -r "$REQUIREMENTS"

if [[ ! -e "$ENV_FILE" && ! -L "$ENV_FILE" ]]; then
    if [[ -f "$ENV_EXAMPLE" ]]; then
        printf '+ copy %q %q\n' "$ENV_EXAMPLE" "$ENV_FILE"
        if ((DRY_RUN == 0)); then
            cp -n "$ENV_EXAMPLE" "$ENV_FILE"
        fi
    else
        printf 'No .env.example found; skipping .env creation.\n'
    fi
else
    printf 'Keeping existing .env; it will not be overwritten.\n'
fi

if ((SKIP_FRONTEND == 0)); then
    FRONTEND_DIR="$REPO_ROOT/frontend/azark_frontend"
    if [[ -f "$FRONTEND_DIR/package-lock.json" ]]; then
        run npm --prefix "$FRONTEND_DIR" ci
    elif [[ -f "$FRONTEND_DIR/package.json" ]]; then
        run npm --prefix "$FRONTEND_DIR" install
    else
        printf 'Frontend package manifest not found; skipping frontend dependencies.\n'
    fi
fi

if ((WITH_VOICE == 1)); then
    run "$VENV_PY" -m pip install -r "$REPO_ROOT/clients/voice/requirements.txt"
fi

if ((DRY_RUN == 1)); then
    printf '+ %q doctor --no-network\n' "$REPO_ROOT/scripts/azark.sh"
else
    "$REPO_ROOT/scripts/azark.sh" doctor --no-network
fi
