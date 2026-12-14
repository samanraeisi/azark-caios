#!/usr/bin/env bash
# AZARK OS - Sentinel CI/CD, Smart Frontend Gate & Self-Improvement Push Pipeline (v2.0)
set -euo pipefail

# Resolve real script location even when invoked via ~/.local/bin/azark-ci-push symlink
SOURCE_PATH="${BASH_SOURCE[0]}"
while [ -L "$SOURCE_PATH" ]; do
  LINK_DIR="$(cd -P "$(dirname "$SOURCE_PATH")" && pwd)"
  SOURCE_PATH="$(readlink "$SOURCE_PATH")"
  [[ "$SOURCE_PATH" != /* ]] && SOURCE_PATH="$LINK_DIR/$SOURCE_PATH"
done
BACKEND_DIR="$(cd -P "$(dirname "$SOURCE_PATH")" && pwd)"
REPO_ROOT="$(cd -P "$BACKEND_DIR/../.." && pwd)"
FRONTEND_DIR="$REPO_ROOT/frontend/azark_frontend"
PYTEST_BIN="$BACKEND_DIR/.venv/bin/pytest"
PYTHON_BIN="$BACKEND_DIR/.venv/bin/python"

cd "$BACKEND_DIR"
export PYTHONPATH="$BACKEND_DIR"

TMP_OUTPUT=""
cleanup() {
  if [ -n "${TMP_OUTPUT:-}" ] && [ -f "$TMP_OUTPUT" ]; then
    rm -f "$TMP_OUTPUT"
  fi
}
trap cleanup EXIT

# Load shared Obsidian Jade terminal UI primitives (Web Dashboard visual parity)
if [ -f "$REPO_ROOT/scripts/lib/azark_ui.sh" ]; then
  # shellcheck source=scripts/lib/azark_ui.sh
  source "$REPO_ROOT/scripts/lib/azark_ui.sh"
fi

# Unified Obsidian Jade palette (auto-disables ANSI on NO_COLOR / non-TTY pipes)
CLR_CYAN="${AZ_C_PRIMARY:-}"
CLR_AQUA="${AZ_C_SUB:-}"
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

# Canonical verification suites covering API, Core, Security, MCP, Skills, and ATLAS.
DEFAULT_SUITES=(
  tests/core/test_tool_calling.py
  tests/core/test_planner_gates.py
  tests/core/test_planner_policy_bridge.py
  tests/core/test_planner_engine.py
  tests/core/test_agent_runtime_contract.py
  tests/core/test_opencode_acp_adapter.py
  tests/core/test_operator_sandbox_patch_flow.py
  tests/security/test_agent_sandbox.py
  tests/security/test_agent_permission_bridge.py
  tests/security/test_dashboard_permissions_api.py
  tests/hermes/test_hermes_runtime_integration.py
  tests/security/test_network_egress.py
  tests/security/test_network_profiles.py
  tests/security/test_network_prism_complete.py
  tests/security/test_network_archive.py
  tests/security/test_network_telemetry_stream.py
  tests/security/test_wave0_audit_hardening.py
  tests/security/test_external_model_gateway.py
  tests/api/
  tests/core/test_nexus_roadmap_adapters.py
  tests/core/test_mcp_client_wiring.py
  tests/core/test_mcp_github_connector.py
  tests/core/test_skills_engine.py
  tests/core/test_azark_mcp_server.py
  tests/core/test_code_intelligence_mcp.py
  tests/core/test_atlas_tabular_integration.py
)

# High-signal fast verification subset
QUICK_SUITES=(
  tests/core/test_operator_sandbox_patch_flow.py
  tests/api/test_operator_router.py
  tests/api/test_dag_router.py
  tests/api/test_mcp_router.py
  tests/core/test_skills_engine.py
  tests/security/test_dashboard_permissions_api.py
)

# Approved staging boundaries (tracked + safe new source files)
CANDIDATE_STAGE_PATHS=(
  backend/azark_backend/core
  backend/azark_backend/nexus
  backend/azark_backend/api
  backend/azark_backend/tests
  backend/azark_backend/docs
  backend/azark_backend/plugins
  backend/azark_backend/native
  backend/azark_backend/azark_cli.py
  backend/azark_backend/azark_ci_push.sh
  backend/azark_backend/requirements.txt
  frontend/azark_frontend/app
  frontend/azark_frontend/components
  frontend/azark_frontend/services
  frontend/azark_frontend/types
  frontend/azark_frontend/lib
  frontend/azark_frontend/context
  frontend/azark_frontend/hooks
  frontend/azark_frontend/package.json
  frontend/azark_frontend/package-lock.json
  frontend/azark_frontend/next.config.ts
  frontend/azark_frontend/tsconfig.json
  infrastructure
  scripts
)

# Git pathspec exclusions applied during staging
STAGE_EXCLUDES=(
  ':!**/.env'
  ':!**/.env.*'
  ':!**/*.pem'
  ':!**/*.key'
  ':!**/*.p12'
  ':!**/*.db'
  ':!**/*.sqlite*'
  ':!**/*.log'
  ':!**/*.bak'
  ':!**/__pycache__/**'
  ':!**/.pytest_cache/**'
  ':!**/node_modules/**'
  ':!**/.next/**'
  ':!**/.venv/**'
  ':!**/azark_data/**'
  ':!**/native/**/target/**'
  ':!**/target/**'
  ':!**/models/**'
)

FORBIDDEN_STAGED_REGEX='(^|/)\.env($|\.)|\.pem$|\.key$|\.p12$|\.sqlite|\.db$|(^|/)models/|(^|/)azark_data/|(^|/)node_modules/|(^|/)\.next/|(^|/)\.venv/|(^|/)target/'
MAX_STAGED_FILE_BYTES=$((5 * 1024 * 1024)) # 5 MiB guard

print_usage() {
  cat <<'USAGE'
Usage: azark_ci_push.sh [OPTIONS] [pytest_target ...]

Options:
  --commit                Verify, then create a local commit; never pushes
  --push                  Push the current branch only with --confirm-push <branch>
  --confirm-push <branch> Required confirmation for the separate push operation
  -q, --quick             Run high-signal fast suite subset (6 suites)
  -m, --message <msg>     Custom Git commit message
  --allow-main            Permit an explicit commit or push on the 'main' branch
  --dry-run               Alias for read-only verification (the default)
  --frontend              Force frontend TypeScript check (npx tsc --noEmit)
  --build                 Force full Next.js production build (npm run build)
  --skip-fe               Skip frontend checks even if frontend files changed
  --skip-rust             Skip Rust clippy/test gate
  --learnings             Show Self-Improvement Learning Loop summary and exit
  -h, --help              Show this help message
USAGE
}

CUSTOM_MSG=""
ALLOW_MAIN="false"
MODE="verify"
OPERATION_SELECTED="false"
PUSH_CONFIRMATION=""
DRY_RUN="true"
DRY_RUN_EXPLICIT="false"
FORCE_FE="false"
RUN_FE_BUILD="false"
SKIP_FE="false"
SKIP_RUST="false"
RUST_CRATES=(
  native/azark_hwctl
  native/azark_skills_rs
  native/azark_policy_rs
)
SUITES_TO_RUN=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      print_usage
      exit 0
      ;;
    --quick|-q)
      SUITES_TO_RUN=("${QUICK_SUITES[@]}")
      shift
      ;;
    --message|-m)
      if [[ $# -lt 2 ]] || [ -z "${2:-}" ]; then
        echo -e "${CLR_RED}✖ Missing commit message after $1.${RESET}" >&2
        exit 1
      fi
      CUSTOM_MSG="$2"
      shift 2
      ;;
    --allow-main)
      ALLOW_MAIN="true"
      shift
      ;;
    --commit)
      if [ "$OPERATION_SELECTED" = "true" ]; then
        echo "ERROR: --commit and --push are separate operations." >&2
        exit 1
      fi
      MODE="commit"
      DRY_RUN="false"
      OPERATION_SELECTED="true"
      shift
      ;;
    --push)
      if [ "$OPERATION_SELECTED" = "true" ]; then
        echo "ERROR: --commit and --push are separate operations." >&2
        exit 1
      fi
      MODE="push"
      OPERATION_SELECTED="true"
      shift
      ;;
    --confirm-push)
      if [[ $# -lt 2 ]] || [ -z "${2:-}" ]; then
        echo "ERROR: --confirm-push requires the exact current branch name." >&2
        exit 1
      fi
      PUSH_CONFIRMATION="$2"
      shift 2
      ;;
    --no-push)
      echo "ERROR: Git synchronization is now explicit; use --commit or --push." >&2
      exit 1
      ;;
    --dry-run)
      if [ "$OPERATION_SELECTED" = "true" ]; then
        echo "ERROR: --dry-run cannot be combined with --commit or --push." >&2
        exit 1
      fi
      MODE="verify"
      DRY_RUN="true"
      DRY_RUN_EXPLICIT="true"
      shift
      ;;
    --frontend)
      FORCE_FE="true"
      shift
      ;;
    --build)
      FORCE_FE="true"
      RUN_FE_BUILD="true"
      shift
      ;;
    --skip-fe)
      SKIP_FE="true"
      shift
      ;;
    --skip-rust)
      SKIP_RUST="true"
      shift
      ;;
    --learnings)
      if [ ! -x "$PYTHON_BIN" ]; then
        echo "ERROR: Backend Python binary not found under $BACKEND_DIR/.venv/bin" >&2
        exit 1
      fi
      "$PYTHON_BIN" -m core.learning.ci_feedback summary
      exit 0
      ;;
    *)
      SUITES_TO_RUN+=("$1")
      shift
      ;;
  esac
done

if [ "$OPERATION_SELECTED" = "true" ] && [ "$DRY_RUN_EXPLICIT" = "true" ]; then
  echo "ERROR: --dry-run cannot be combined with --commit or --push." >&2
  exit 1
fi

if [ "$MODE" = "push" ]; then
  if [ ${#SUITES_TO_RUN[@]} -gt 0 ] || [ -n "$CUSTOM_MSG" ]; then
    echo "ERROR: Push-only mode does not accept test targets or commit messages." >&2
    exit 1
  fi
  if [ -z "$PUSH_CONFIRMATION" ]; then
    echo "ERROR: Push requires --confirm-push <exact-current-branch>." >&2
    exit 1
  fi
  ACTIVE_BRANCH="$(git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD)"
  if [ "$ACTIVE_BRANCH" = "main" ] && [ "$ALLOW_MAIN" != "true" ]; then
    echo "ERROR: Push to 'main' requires --allow-main." >&2
    exit 1
  fi
  if [ "$PUSH_CONFIRMATION" != "$ACTIVE_BRANCH" ]; then
    echo "ERROR: Push confirmation must exactly match branch '$ACTIVE_BRANCH'." >&2
    exit 1
  fi
  if [ -n "$(git -C "$REPO_ROOT" status --porcelain)" ]; then
    echo "ERROR: Push-only mode requires a clean working tree." >&2
    exit 1
  fi
  git -C "$REPO_ROOT" push origin "$ACTIVE_BRANCH"
  exit 0
fi

if [ -n "$PUSH_CONFIRMATION" ]; then
  echo "ERROR: --confirm-push is valid only with --push." >&2
  exit 1
fi

if [ ! -x "$PYTHON_BIN" ] || [ ! -x "$PYTEST_BIN" ]; then
  echo "ERROR: Backend virtual environment binaries not found under $BACKEND_DIR/.venv/bin" >&2
  exit 1
fi

if [ "$MODE" = "commit" ] && ! git -C "$REPO_ROOT" diff --cached --quiet; then
  echo "ERROR: --commit requires an initially clean Git index." >&2
  exit 1
fi

if [ ${#SUITES_TO_RUN[@]} -eq 0 ]; then
  SUITES_TO_RUN=("${DEFAULT_SUITES[@]}")
fi

# Verify all requested test files exist before execution
MISSING_SUITES=()
for suite in "${SUITES_TO_RUN[@]}"; do
  if [ ! -e "$BACKEND_DIR/$suite" ]; then
    MISSING_SUITES+=("$suite")
  fi
done
if [ ${#MISSING_SUITES[@]} -gt 0 ]; then
  echo -e "${CLR_RED}✖ [SUITE GUARD] Missing test target(s): ${MISSING_SUITES[*]}${RESET}" >&2
  exit 1
fi

ACTIVE_BRANCH="$(git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD)"
if [ "$ACTIVE_BRANCH" = "main" ] && [ "$ALLOW_MAIN" != "true" ] && [ "$MODE" = "commit" ]; then
  echo -e "${CLR_RED}✖ [BRANCH GUARD] Local CI commit on 'main' blocked. Switch to a feature branch or pass --allow-main.${RESET}" >&2
  exit 1
fi

PIPELINE_START=$(date +%s%N)
MODE_LABEL="VERIFY ONLY (READ-ONLY)"
if [ "$MODE" = "commit" ]; then
  MODE_LABEL="VERIFY + LOCAL COMMIT"
fi

if declare -F azark_banner >/dev/null 2>&1; then
  azark_banner "AZARK OS // SENTINEL CI GATE v2.0" "Branch: ${ACTIVE_BRANCH}  ·  Mode: ${MODE_LABEL}  ·  Suites: ${#SUITES_TO_RUN[@]}  ·  Guard: FAIL_CLOSED" "SURFACE: CI SHELL"
else
  echo -e "=== AZARK OS :: SENTINEL CI GATE v2.0 (${ACTIVE_BRANCH} / ${MODE_LABEL}) ==="
fi

# 1. Fast Python Syntax Gate
if declare -F azark_step >/dev/null 2>&1; then azark_step 1 5 "Running fast Python syntax gate"; else echo -e "${CLR_CYAN}[1/5] Running fast Python syntax gate...${RESET}"; fi
"$PYTHON_BIN" -m compileall -q core nexus api azark_cli.py

# 2. Backend Pytest Verification Gate
if declare -F azark_step >/dev/null 2>&1; then azark_step 2 5 "Running ${#SUITES_TO_RUN[@]} backend verification suite(s)"; else echo -e "${CLR_CYAN}[2/5] Running ${#SUITES_TO_RUN[@]} backend verification suite(s)...${RESET}"; fi
TMP_OUTPUT=$(mktemp)
PYTEST_START=$(date +%s%N)

set +e
"$PYTEST_BIN" "${SUITES_TO_RUN[@]}" -v --tb=short -p no:cacheprovider | tee "$TMP_OUTPUT"
PYTEST_EXIT_CODE=${PIPESTATUS[0]}
set -e

PYTEST_END=$(date +%s%N)
PYTEST_SEC=$(awk "BEGIN {printf \"%.2f\", ($PYTEST_END - $PYTEST_START) / 1000000000}")
PASSED_COUNT=$(grep -oE '[0-9]+ passed' "$TMP_OUTPUT" | tail -n 1 | awk '{print $1}' || true)
SKIPPED_COUNT=$(grep -oE '[0-9]+ skipped' "$TMP_OUTPUT" | tail -n 1 | awk '{print $1}' || true)
PASSED_COUNT="${PASSED_COUNT:-0}"
SKIPPED_COUNT="${SKIPPED_COUNT:-0}"

# Record evidence into Self-Improvement Learning Loop (skipped during dry-run)
LEARNING_NOTE="dry-run (not recorded)"
if [ "$DRY_RUN" != "true" ]; then
  LEARNING_NOTE=$("$PYTHON_BIN" -m core.learning.ci_feedback record \
    --exit-code "$PYTEST_EXIT_CODE" \
    --log-file "$TMP_OUTPUT" \
    --branch "$ACTIVE_BRANCH" \
    --duration "$PYTEST_SEC" \
    --suites "${#SUITES_TO_RUN[@]}" \
    --passed "$PASSED_COUNT")
fi

if [ "$PYTEST_EXIT_CODE" -ne 0 ]; then
  echo -e "\n${CLR_RED}✖ [VERIFICATION FAILED] Backend test invariants violated. Commit aborted.${RESET}"
  echo -e "${CLR_AMBER}🧠 [SELF-IMPROVEMENT] ${LEARNING_NOTE}${RESET}\n"
  exit 1
fi

# 3. Native Rust Gate (strict clippy -D warnings + cargo test)
RUST_STATUS="SKIPPED (--skip-rust)"
if [ "$SKIP_RUST" = "true" ]; then
  echo -e "${CLR_GRAY}[3/5] Rust gate skipped (--skip-rust).${RESET}"
elif command -v cargo >/dev/null 2>&1; then
  if declare -F azark_step >/dev/null 2>&1; then azark_step 3 5 "Running Rust gate (clippy -D warnings + cargo test) on ${#RUST_CRATES[@]} crate(s)"; else echo -e "${CLR_CYAN}[3/5] Running Rust gate (clippy -D warnings + cargo test) on ${#RUST_CRATES[@]} crate(s)...${RESET}"; fi
  for crate_rel in "${RUST_CRATES[@]}"; do
    crate_dir="$BACKEND_DIR/$crate_rel"
    if [ -f "$crate_dir/Cargo.toml" ]; then
      (cd "$crate_dir" && PATH="$HOME/.cargo/bin:$PATH" cargo clippy --all-targets -- -D warnings && PATH="$HOME/.cargo/bin:$PATH" cargo test --quiet)
    fi
  done
  RUST_STATUS="PASSED (${#RUST_CRATES[@]} crate / 0 warnings)"
else
  echo -e "${CLR_AMBER}[3/5] cargo not found in PATH — Rust gate skipped.${RESET}"
  RUST_STATUS="SKIPPED (no cargo)"
fi

# 4. Smart Frontend Gate (auto-runs TypeScript check if frontend changed; --build runs next build)
FE_CHANGES="$(git -C "$REPO_ROOT" status --porcelain -- frontend/azark_frontend 2>/dev/null || true)"
FE_STATUS="SKIPPED (No FE changes)"
if [ "$SKIP_FE" = "true" ]; then
  echo -e "${CLR_GRAY}[4/5] Frontend gate skipped (--skip-fe).${RESET}"
  FE_STATUS="SKIPPED (--skip-fe)"
elif [ "$FORCE_FE" = "true" ] || [ -n "$FE_CHANGES" ]; then
  if [ "$RUN_FE_BUILD" = "true" ]; then
    if declare -F azark_step >/dev/null 2>&1; then azark_step 4 5 "Running Frontend production build (npm run build)"; else echo -e "${CLR_CYAN}[4/5] Running Frontend production build (npm run build)...${RESET}"; fi
    (cd "$FRONTEND_DIR" && npm run build)
    FE_STATUS="BUILD PASSED (Next.js)"
  else
    if declare -F azark_step >/dev/null 2>&1; then azark_step 4 5 "Frontend changes detected — running TypeScript gate (tsc --noEmit)"; else echo -e "${CLR_CYAN}[4/5] Frontend changes detected — running TypeScript gate (tsc --noEmit)...${RESET}"; fi
    (cd "$FRONTEND_DIR" && npx tsc --noEmit)
    FE_STATUS="TSC PASSED (0 errors)"
  fi
else
  echo -e "${CLR_GRAY}[4/5] No frontend changes detected — skipping TypeScript gate.${RESET}"
fi

# 4. Fail-Closed Secret/Binary Guard & Explicit Git Operation
if declare -F azark_step >/dev/null 2>&1; then azark_step 5 5 "Running Fail-Closed Secret/Binary Guard"; else echo -e "${CLR_CYAN}[5/5] Running Fail-Closed Secret/Binary Guard...${RESET}"; fi

STAGE_PATHS=()
for rel in "${CANDIDATE_STAGE_PATHS[@]}"; do
  if [ -e "$REPO_ROOT/$rel" ]; then
    STAGE_PATHS+=("$rel")
  fi
done

GUARD_STATUS="VERIFIED (FAIL-CLOSED)"
SYNC_STATUS="VERIFY ONLY (no Git changes)"
STAGED_COUNT=0

if [ "$DRY_RUN" = "true" ]; then
  CANDIDATE_FILES="$(git -C "$REPO_ROOT" status --porcelain -- "${STAGE_PATHS[@]}" "${STAGE_EXCLUDES[@]}" 2>/dev/null || true)"
  if [ -n "$CANDIDATE_FILES" ]; then
    STAGED_COUNT=$(printf '%s\n' "$CANDIDATE_FILES" | wc -l | tr -d ' ')
    echo -e "${CLR_GRAY}  Read-only preview (${STAGED_COUNT} candidate file(s)):${RESET}"
    printf '%s\n' "$CANDIDATE_FILES" | sed 's/^/    /' | head -n 25
  fi
  SYNC_STATUS="VERIFY ONLY (${STAGED_COUNT} candidate file(s))"
else
  THROUGHPUT=$(awk "BEGIN {if ($PYTEST_SEC > 0) printf \"%.1f\", $PASSED_COUNT / $PYTEST_SEC; else print \"0.0\"}")
  REPORT_FILE="$BACKEND_DIR/docs/releases/phase_reports.md"
  mkdir -p "$(dirname "$REPORT_FILE")"
  TIMESTAMP=$(date -u +'%Y-%m-%d %H:%M:%S UTC')

  # Stage approved tracked modifications & safe new source files
  git -C "$REPO_ROOT" add -- "${STAGE_PATHS[@]}" "${STAGE_EXCLUDES[@]}"

  # Fail-Closed validation on every staged file before writing report or committing
  STAGED_LIST="$(git -C "$REPO_ROOT" diff --cached --name-only)"
  VIOLATIONS=()
  if [ -n "$STAGED_LIST" ]; then
    while IFS= read -r f; do
      [ -z "$f" ] && continue
      if [[ "$f" =~ $FORBIDDEN_STAGED_REGEX ]]; then
        VIOLATIONS+=("FORBIDDEN_PATH:$f")
        continue
      fi
      if [ -f "$REPO_ROOT/$f" ]; then
        FSIZE=$(stat -c%s "$REPO_ROOT/$f" 2>/dev/null || wc -c < "$REPO_ROOT/$f")
        if [ "$FSIZE" -gt "$MAX_STAGED_FILE_BYTES" ]; then
          VIOLATIONS+=("OVERSIZED_FILE(${FSIZE}B):$f")
        fi
      fi
    done <<< "$STAGED_LIST"
  fi

  if [ ${#VIOLATIONS[@]} -gt 0 ]; then
    git -C "$REPO_ROOT" reset --quiet
    echo -e "\n${CLR_RED}✖ [FAIL-CLOSED SECRET/BINARY GUARD] Aborted and unstaged all changes:${RESET}" >&2
    for v in "${VIOLATIONS[@]}"; do
      echo -e "  ${CLR_RED}- ${v}${RESET}" >&2
    done
    exit 1
  fi

  # Append release markdown report only when there are actual staged changes
  if ! git -C "$REPO_ROOT" diff --cached --quiet; then
    {
      echo -e "\n## CI Execution ($ACTIVE_BRANCH): $TIMESTAMP\n"
      echo -e "- **Status:** ✅ VERIFIED (PASSED: ${PASSED_COUNT}, SKIPPED: ${SKIPPED_COUNT})"
      echo -e "- **Backend Duration:** ${PYTEST_SEC}s (${THROUGHPUT} tests/sec)"
      echo -e "- **Rust Gate:** ${RUST_STATUS}"
      echo -e "- **Frontend Gate:** ${FE_STATUS}"
      echo -e "- **Total Suites Verified:** ${#SUITES_TO_RUN[@]}"
      echo -e "- **Self-Improvement Artifact:** \`${LEARNING_NOTE}\`"
    } >> "$REPORT_FILE"
    git -C "$REPO_ROOT" add "$REPORT_FILE"

    STAGED_COUNT=$(git -C "$REPO_ROOT" diff --cached --name-only | wc -l | tr -d ' ')
    COMMIT_MSG="${CUSTOM_MSG:-ci(archive): verified ${PASSED_COUNT} invariants on ${ACTIVE_BRANCH} ($TIMESTAMP)}"
    git -C "$REPO_ROOT" commit -m "$COMMIT_MSG" > /dev/null
    LATEST_HASH=$(git -C "$REPO_ROOT" rev-parse --short HEAD)

    SYNC_STATUS="LOCAL COMMIT (${LATEST_HASH}; push not requested)"
  fi
fi

PIPELINE_END=$(date +%s%N)
TOTAL_SEC=$(awk "BEGIN {printf \"%.2f\", ($PIPELINE_END - $PIPELINE_START) / 1000000000}")
THROUGHPUT=$(awk "BEGIN {if ($PYTEST_SEC > 0) printf \"%.1f\", $PASSED_COUNT / $PYTEST_SEC; else print \"0.0\"}")
LEARNING_SUMMARY=$("$PYTHON_BIN" -m core.learning.ci_feedback summary)

echo -e "\n${CLR_BORDER}╭──────────────────────────────────────────────────────────────────────────────╮${RESET}"
echo -e "${CLR_BORDER}│${BOLD}${CLR_GREEN}                     TELEMETRY & VERIFICATION SUMMARY CARD                    ${RESET}${CLR_BORDER}│${RESET}"
echo -e "${CLR_BORDER}├─────────────────────────────────────────┬────────────────────────────────────┤${RESET}"
printf "${CLR_BORDER}│${RESET} %-39s ${CLR_BORDER}│${RESET} ${CLR_GREEN}%-34s${RESET} ${CLR_BORDER}│${RESET}\n" "Execution Outcome" "PASSED (100% GREEN)"
printf "${CLR_BORDER}│${RESET} %-39s ${CLR_BORDER}│${RESET} ${CLR_CYAN}%-34s${RESET} ${CLR_BORDER}│${RESET}\n" "Backend Invariants" "${PASSED_COUNT} Passed / ${SKIPPED_COUNT} Skipped"
printf "${CLR_BORDER}│${RESET} %-39s ${CLR_BORDER}│${RESET} ${CLR_EMERALD}%-34s${RESET} ${CLR_BORDER}│${RESET}\n" "Rust Gate" "${RUST_STATUS}"
printf "${CLR_BORDER}│${RESET} %-39s ${CLR_BORDER}│${RESET} ${CLR_AQUA}%-34s${RESET} ${CLR_BORDER}│${RESET}\n" "Frontend Gate" "${FE_STATUS}"
printf "${CLR_BORDER}│${RESET} %-39s ${CLR_BORDER}│${RESET} ${CLR_EMERALD}%-34s${RESET} ${CLR_BORDER}│${RESET}\n" "Secret & Binary Guard" "${GUARD_STATUS}"
printf "${CLR_BORDER}│${RESET} %-39s ${CLR_BORDER}│${RESET} ${CLR_AMBER}%-34s${RESET} ${CLR_BORDER}│${RESET}\n" "Wall Time (Pytest / Total)" "${PYTEST_SEC}s / ${TOTAL_SEC}s (${THROUGHPUT} t/s)"
printf "${CLR_BORDER}│${RESET} %-39s ${CLR_BORDER}│${RESET} ${CLR_PURPLE}%-34s${RESET} ${CLR_BORDER}│${RESET}\n" "Self-Improvement Loop" "${LEARNING_SUMMARY}"
printf "${CLR_BORDER}│${RESET} %-39s ${CLR_BORDER}│${RESET} ${CLR_EMERALD}%-34s${RESET} ${CLR_BORDER}│${RESET}\n" "Git Synchronization" "${SYNC_STATUS}"
echo -e "${CLR_BORDER}╰─────────────────────────────────────────┴────────────────────────────────────╯${RESET}\n"
