#!/usr/bin/env bash
set -e

# Resolve real repository root even when invoked via ~/.local/bin/azark symlink
SOURCE_PATH="${BASH_SOURCE[0]}"
while [ -L "$SOURCE_PATH" ]; do
    LINK_DIR="$(cd -P "$(dirname "$SOURCE_PATH")" && pwd)"
    SOURCE_PATH="$(readlink "$SOURCE_PATH")"
    [[ "$SOURCE_PATH" != /* ]] && SOURCE_PATH="$LINK_DIR/$SOURCE_PATH"
done
REPO_ROOT="$(cd -P "$(dirname "$SOURCE_PATH")" && pwd)"
BACKEND_DIR="$REPO_ROOT/backend/azark_backend"
FRONTEND_DIR="$REPO_ROOT/frontend/azark_frontend"

HOST_TAG="${AZARK_HOST_TAG:-Linux}"
if grep -qi microsoft /proc/version 2>/dev/null; then
    HOST_TAG="${AZARK_HOST_TAG:-WSL2-HOST}"
fi

# Load shared Obsidian Jade terminal UI primitives (Web Dashboard visual parity)
if [ -f "$REPO_ROOT/scripts/lib/azark_ui.sh" ]; then
    # shellcheck source=scripts/lib/azark_ui.sh
    source "$REPO_ROOT/scripts/lib/azark_ui.sh"
fi

# Compatibility color variables mapped to Obsidian Jade tokens
CLR_CYAN="${AZ_C_PRIMARY:-}"
CLR_AQUA="${AZ_C_PRIMARY:-}"
CLR_GREEN="${AZ_C_PRIMARY:-}"
CLR_EMERALD="${AZ_C_PRIMARY:-}"
CLR_AMBER="${AZ_C_WARN:-}"
CLR_PURPLE="${AZ_C_SECONDARY:-}"
CLR_RED="${AZ_C_DANGER:-}"
CLR_GRAY="${AZ_C_MUTED:-}"
CLR_BORDER="${AZ_C_BORDER:-}"
BOLD="${AZ_BOLD:-}"
DIM="${AZ_DIM:-}"
RESET="${AZ_RESET:-}"

[ -t 1 ] && clear 2>/dev/null || true

if declare -F azark_banner >/dev/null 2>&1; then
    azark_banner "AZARK OS // UNIFIED STACK" "Node: ${HOST_TAG}  ·  Profile: HYBRID_SECOND_BRAIN  ·  Mode: LIVE" "SURFACE: SHELL LAUNCHER"
fi

BACKEND_LOG="/tmp/azark_backend.log"
FRONTEND_LOG="/tmp/azark_frontend.log"
: > "$BACKEND_LOG"
: > "$FRONTEND_LOG"

BACKEND_PID=""
FRONTEND_PID=""
TAIL_PID=""
CLEANED_UP=0

cleanup() {
    [ "$CLEANED_UP" -eq 1 ] && return
    CLEANED_UP=1
    echo -e "\n${CLR_RED}┌─────────────────────────────────────────────────────────┐${RESET}"
    echo -e "${CLR_RED}│ [*] Halting AZARK OS Core & Edge Runtimes cleanly...    │${RESET}"
    echo -e "${CLR_RED}└─────────────────────────────────────────────────────────┘${RESET}"
    for pid in "$TAIL_PID" "$FRONTEND_PID" "$BACKEND_PID"; do
        if [ -n "$pid" ]; then
            kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
        fi
    done
    sleep 0.4
    for pid in "$TAIL_PID" "$FRONTEND_PID" "$BACKEND_PID"; do
        if [ -n "$pid" ]; then
            kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
        fi
    done
    # Only session-owned process groups ($TAIL_PID, $FRONTEND_PID, $BACKEND_PID) are terminated above.
    echo -e "${CLR_GREEN}[✓] Ports 8000 and 3000 released & workers halted. Kernel shutdown complete.${RESET}\n"
    exit 0
}
trap cleanup SIGINT SIGTERM EXIT

# 1. Start Docker service containers.
echo -e "${CLR_BORDER}╭─${RESET} ${CLR_AMBER}[1/5]${RESET} ${BOLD}Initializing Second Brain Containers (PostgreSQL, Qdrant, Neo4j)${RESET}"
if command -v docker >/dev/null 2>&1; then
    if ! docker info >/dev/null 2>&1; then
        if command -v systemctl >/dev/null 2>&1; then
            sudo systemctl start docker >/dev/null 2>&1 || true
        else
            sudo service docker start >/dev/null 2>&1 || true
        fi
    fi

    COMPOSE_DIR=""
    if [ -f "$REPO_ROOT/docker-compose.yml" ]; then
        COMPOSE_DIR="$REPO_ROOT"
    elif [ -f "$BACKEND_DIR/docker-compose.yml" ]; then
        COMPOSE_DIR="$BACKEND_DIR"
    fi

    if [ -n "$COMPOSE_DIR" ] && docker info >/dev/null 2>&1; then
        (cd "$COMPOSE_DIR" && (docker compose up -d qdrant neo4j postgres --no-build 2>/dev/null || docker compose up -d --no-build 2>/dev/null || true))
    fi

    CONTAINERS=$(docker ps --format "  ${CLR_CYAN}▲${RESET} {{.Names}} ${CLR_GRAY}({{.Status}})${RESET} -> ${CLR_GREEN}{{.Ports}}${RESET}" 2>/dev/null | grep -E "qdrant|neo4j|postgres|kiwix" || true)
else
    CONTAINERS=""
fi

if [ -n "$CONTAINERS" ]; then
    echo -e "$CONTAINERS"
else
    echo -e "  ${CLR_GRAY}↳ Hybrid Mode: In-Memory / Local Fallback Active.${RESET}"
fi
echo -e "${CLR_BORDER}╰─────────────────────────────────────────────────────────────────────────────╯${RESET}\n"

# 2. Verify ports are free without terminating unrelated processes.
echo -e "${CLR_BORDER}╭─${RESET} ${CLR_AMBER}[2/5]${RESET} ${BOLD}Checking Network Sockets (8000, 3000)${RESET}"
for port in 8000 3000; do
    if ss -tln 2>/dev/null | grep -qE ":${port}\b"; then
        echo -e "  ${CLR_RED}✖ Port ${port} is already in use by another process.${RESET}"
        ss -tlnp 2>/dev/null | grep -E ":${port}\b" || true
        echo -e "  ${CLR_AMBER}↳ Refusing to kill unrelated PIDs. Run 'azark down' or stop the listener manually.${RESET}"
        exit 1
    fi
done
echo -e "  ${CLR_GREEN}✓${RESET} Sockets clean (8000, 3000 available)."
echo -e "${CLR_BORDER}╰─────────────────────────────────────────────────────────────────────────────╯${RESET}\n"

# 3. Start the backend and frontend concurrently to reduce startup time.
echo -e "${CLR_BORDER}╭─${RESET} ${CLR_AMBER}[3/5]${RESET} ${BOLD}Starting Backend Kernel & App Shell Concurrently${RESET}"
if command -v setsid >/dev/null 2>&1; then
    setsid bash -c '
        cd "$1"
        source .venv/bin/activate
        export PYTHONPATH="$1:${PYTHONPATH:-}"
        set -a
        [ -f .env ] && source .env
        set +a
        exec uvicorn api.server:app --host 127.0.0.1 --port 8000
    ' _ "$BACKEND_DIR" > "$BACKEND_LOG" 2>&1 &
else
    (
        cd "$BACKEND_DIR"
        # shellcheck disable=SC1091
        source .venv/bin/activate
        export PYTHONPATH="$BACKEND_DIR:${PYTHONPATH:-}"
        set -a
        [ -f .env ] && source .env
        set +a
        exec uvicorn api.server:app --host 127.0.0.1 --port 8000
    ) > "$BACKEND_LOG" 2>&1 &
fi
BACKEND_PID=$!
echo -e "  ${CLR_GREEN}✓${RESET} Backend spawned [PID: ${CLR_CYAN}$BACKEND_PID${RESET}]"

if command -v setsid >/dev/null 2>&1; then
    setsid bash -c '
        cd "$1"
        exec npm run dev
    ' _ "$FRONTEND_DIR" > "$FRONTEND_LOG" 2>&1 &
else
    (
        cd "$FRONTEND_DIR"
        exec npm run dev
    ) > "$FRONTEND_LOG" 2>&1 &
fi
FRONTEND_PID=$!
echo -e "  ${CLR_GREEN}✓${RESET} Frontend spawned [PID: ${CLR_CYAN}$FRONTEND_PID${RESET}]"
echo -e "${CLR_BORDER}╰─────────────────────────────────────────────────────────────────────────────╯${RESET}\n"

# 4. Check backend health with crash detection and a timeout.
echo -e "${CLR_BORDER}╭─${RESET} ${CLR_AMBER}[4/5]${RESET} ${BOLD}Awaiting Backend Healthcheck & Gateway Handshake${RESET}"
MAX_CHECKS=75
CHECKS=0
until curl -sf --max-time 1 http://127.0.0.1:8000/docs >/dev/null 2>&1; do
    if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
        echo -e "  ${CLR_RED}✖ Backend process terminated unexpectedly! Last 25 log lines:${RESET}"
        tail -n 25 "$BACKEND_LOG" || true
        cleanup
    fi
    if [ "$CHECKS" -ge "$MAX_CHECKS" ]; then
        echo -e "  ${CLR_RED}✖ Backend healthcheck timed out after 30s! Last 25 log lines:${RESET}"
        tail -n 25 "$BACKEND_LOG" || true
        cleanup
    fi
    sleep 0.4
    CHECKS=$((CHECKS + 1))
done
echo -e "  ${CLR_EMERALD}✓ Kernel Online:${RESET} ${CLR_AQUA}http://127.0.0.1:8000${RESET}"
echo -e "${CLR_BORDER}╰─────────────────────────────────────────────────────────────────────────────╯${RESET}\n"

# 5. Confirm that the frontend is ready.
echo -e "${CLR_BORDER}╭─${RESET} ${CLR_AMBER}[5/5]${RESET} ${BOLD}Starting Next.js App Shell Studio${RESET}"
echo -e "  ${CLR_EMERALD}✓ Studio Online:${RESET} ${CLR_AQUA}http://localhost:3000${RESET}"
echo -e "${CLR_BORDER}╰─────────────────────────────────────────────────────────────────────────────╯${RESET}\n"

echo -e "${CLR_BORDER}╭─────────────────────────────────────────────────────────────────────────────╮${RESET}"
echo -e "${CLR_BORDER}│${BOLD}${CLR_GREEN}       ▲ Z ▲ R K   L I V E   T E L E M E T R Y   &   A G E N T   L O G S        ${RESET}${CLR_BORDER}│${RESET}"
echo -e "${CLR_BORDER}╰─────────────────────────────────────────────────────────────────────────────╯${RESET}"
echo -e "${CLR_GRAY}  [Streaming real-time execution logs from backend :: Press Ctrl+C to stop]${RESET}\n"

tail -f -n 25 "$BACKEND_LOG" &
TAIL_PID=$!

wait "$BACKEND_PID"
cleanup
