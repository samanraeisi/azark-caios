#!/usr/bin/env bash
# AZARK Code — Branded AZARK OS terminal wired directly to the local /v1 API.
# The underlying CLI binary is invoked unchanged; only user-facing branding
# (window title, launcher banner, TUI splash logo) says AZARK Code.
set -euo pipefail

PROJECT_DIR="${1:-$(pwd)}"
MODEL_ID="${2:-azark-fast}"
if [ $# -ge 2 ]; then
  shift 2
else
  shift $#
fi

SCRIPT_DIR="$(cd -P "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
AZARK_ROOT="$HOME/AZARK"
SHELL_ASSETS="$AZARK_ROOT/infrastructure/opencode-shell"
AZARK_BASE_URL="${AZARK_API_URL:-http://127.0.0.1:8000/v1}"
AZARK_MCP_URL="${AZARK_BASE_URL%/v1}/api/v1/mcp"

if [ -z "${AZARK_API_KEY:-}" ] && [ -f "$AZARK_ROOT/backend/azark_backend/.env" ]; then
  AZARK_API_KEY="$(grep -E '^AZARK_API_KEY=' "$AZARK_ROOT/backend/azark_backend/.env" | head -n1 | cut -d= -f2- | tr -d '"'\''\r')"
fi

if [ -z "${AZARK_API_KEY:-}" ]; then
  echo "ERROR: AZARK_API_KEY is not set in environment or backend/azark_backend/.env" >&2
  exit 1
fi

# Auto-start local AZARK backend if port 8000 is offline
if ! curl -sf -H "Authorization: Bearer ${AZARK_API_KEY}" "${AZARK_BASE_URL}/models" >/dev/null 2>&1; then
  if [[ "${AZARK_BASE_URL}" == http://127.0.0.1:8000/* || "${AZARK_BASE_URL}" == http://localhost:8000/* ]]; then
    echo ">>> AZARK backend offline; starting uvicorn in background (/tmp/azark-backend.log)..."
    (
      cd "$AZARK_ROOT/backend/azark_backend"
      nohup .venv/bin/uvicorn api.server:app --host 127.0.0.1 --port 8000 >/tmp/azark-backend.log 2>&1 &
    )
    READY=0
    for _ in $(seq 1 30); do
      if curl -sf -H "Authorization: Bearer ${AZARK_API_KEY}" "${AZARK_BASE_URL}/models" >/dev/null 2>&1; then
        READY=1
        echo ">>> AZARK backend online."
        break
      fi
      sleep 1
    done
    if [ "$READY" -ne 1 ]; then
      echo "ERROR: AZARK backend failed to start. Inspect /tmp/azark-backend.log" >&2
      exit 1
    fi
  else
    echo "ERROR: Cannot reach AZARK API at ${AZARK_BASE_URL}" >&2
    exit 1
  fi
fi

ABS_PROJECT="$(realpath "$PROJECT_DIR")"
PROJECT_KEY="$(printf '%s' "$ABS_PROJECT" | sha256sum | cut -c1-12)"
PERSIST_ROOT="${AZARK_SHELL_PERSIST_ROOT:-$SCRIPT_DIR/../backend/azark_backend/azark_data/shell_home}"
TMP_DIR="${PERSIST_ROOT}/${PROJECT_KEY}"

# Build/reuse a persistent project-scoped HOME so opencode.db survives across sessions & restarts
mkdir -p \
  "$TMP_DIR/home/.config/opencode/themes" \
  "$TMP_DIR/home/.config/opencode/agents" \
  "$TMP_DIR/home/.config/opencode/commands" \
  "$TMP_DIR/home/.local/share" \
  "$TMP_DIR/home/.local/state" \
  "$TMP_DIR/home/.cache"

cp -f "$SHELL_ASSETS/tui.json" "$TMP_DIR/home/.config/opencode/tui.json"
cp -f "$SHELL_ASSETS/themes/"* "$TMP_DIR/home/.config/opencode/themes/" 2>/dev/null || true
cp -f "$SHELL_ASSETS/agents/"* "$TMP_DIR/home/.config/opencode/agents/" 2>/dev/null || true
cp -f "$SHELL_ASSETS/commands/"* "$TMP_DIR/home/.config/opencode/commands/" 2>/dev/null || true

cat > "$TMP_DIR/home/.gitconfig" <<'GITCFG'
[safe]
	directory = /workspace
	directory = *
GITCFG

cat > "$TMP_DIR/home/.config/opencode/opencode.json" <<JSON
{
  "\$schema": "https://opencode.ai/config.json",
  "provider": {
    "azark": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "AZARK OS Local Gateway",
      "options": {
        "baseURL": "${AZARK_BASE_URL}",
        "apiKey": "${AZARK_API_KEY}",
        "timeout": 1800000
      },
      "models": {
        "azark-fast": {
          "name": "AZARK Fast (Qwen3-1.7B AirLLM)",
          "tool_call": true,
          "limit": { "context": 8192, "output": 2048 }
        },
        "azark-auto": {
          "name": "AZARK Auto (RAHC 1.7B -> 27B Guarded)",
          "tool_call": true,
          "limit": { "context": 8192, "output": 2048 }
        },
        "azark-deep": {
          "name": "AZARK Deep (Qwen3.8-27B AirLLM)",
          "tool_call": true,
          "limit": { "context": 16384, "output": 2048 }
        }
      }
    }
  },
  "mcp": {
    "azark": {
      "type": "remote",
      "url": "${AZARK_MCP_URL}",
      "enabled": true,
      "headers": {
        "Authorization": "Bearer ${AZARK_API_KEY}"
      },
      "oauth": false,
      "codemode": false,
      "timeout": 15000
    }
  },
  "model": "azark/${MODEL_ID}",
  "small_model": "azark/azark-fast"
}
JSON

if [ -t 1 ]; then
  printf '\033]0;AZARK Code (%s)\007' "$(basename "$ABS_PROJECT")"
fi
printf 'AZARK Code — AZARK OS local terminal (model: %s, workspace: %s)\n' "$MODEL_ID" "$(basename "$ABS_PROJECT")"

if command -v opencode >/dev/null 2>&1; then
  cd "$ABS_PROJECT"
  XDG_CONFIG_HOME="$TMP_DIR/home/.config" \
  OPENCODE_CONFIG="$TMP_DIR/home/.config/opencode/opencode.json" \
  OPENCODE_TUI_CONFIG="$TMP_DIR/home/.config/opencode/tui.json" \
  exec opencode "$@"
else
  SELINUX_OPT=""
  [ -f /sys/fs/selinux/enforce ] && SELINUX_OPT=",z"

  HOST_UID="$(id -u)"
  HOST_GID="$(id -g)"

  if docker image inspect azark-shell-tui:v1 >/dev/null 2>&1; then
    AZARK_TUI_IMAGE="azark-shell-tui:v1"
  else
    AZARK_TUI_IMAGE="azark-opencode-sandbox:v2.2.6"
  fi

  OC_BIN="$(docker image inspect "$AZARK_TUI_IMAGE" --format '{{if .Config.Entrypoint}}{{index .Config.Entrypoint 0}}{{else}}opencode{{end}}' 2>/dev/null || echo opencode)"
  case "$OC_BIN" in
    ""|sh|/bin/sh|bash|/bin/bash|env|/usr/bin/env) OC_BIN="opencode" ;;
  esac

  DOCKER_TTY_FLAGS=(-i)
  if [ -t 0 ] && [ -t 1 ]; then
    DOCKER_TTY_FLAGS=(-it)
  fi

  if [ $# -eq 0 ]; then
    set -- /workspace
  fi

  exec docker run --rm "${DOCKER_TTY_FLAGS[@]}" \
    --network host \
    --user "${HOST_UID}:${HOST_GID}" \
    --cap-drop=ALL \
    --security-opt=no-new-privileges:true \
    --entrypoint "$OC_BIN" \
    --tmpfs "/tmp:rw,exec,nosuid,nodev,size=256m,uid=${HOST_UID},gid=${HOST_GID},mode=1777" \
    -v "${ABS_PROJECT}:/workspace:rw${SELINUX_OPT}" \
    -v "${TMP_DIR}/home:/home/agent:rw${SELINUX_OPT}" \
    -e HOME=/home/agent \
    -e TERM="${TERM:-xterm-256color}" \
    -e COLORTERM="${COLORTERM:-truecolor}" \
    -e OPENCODE_CONFIG=/home/agent/.config/opencode/opencode.json \
    -e OPENCODE_TUI_CONFIG=/home/agent/.config/opencode/tui.json \
    -e XDG_CONFIG_HOME=/home/agent/.config \
    -e XDG_DATA_HOME=/home/agent/.local/share \
    -e XDG_STATE_HOME=/home/agent/.local/state \
    -e XDG_CACHE_HOME=/home/agent/.cache \
    -w /workspace \
    "$AZARK_TUI_IMAGE" "$@"
fi
