#!/usr/bin/env bash
# AZARK OS — Branded Wrapper for Upstream runtime/llama.cpp/build-xcframework.sh
# Keeps upstream runtime/llama.cpp git tree completely clean while unifying Shell UI.
set -euo pipefail

SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -P "$SCRIPT_DIR/.." && pwd)"
UPSTREAM_SCRIPT="$REPO_ROOT/runtime/llama.cpp/build-xcframework.sh"

if [ -f "$SCRIPT_DIR/lib/azark_ui.sh" ]; then
  # shellcheck source=scripts/lib/azark_ui.sh
  source "$SCRIPT_DIR/lib/azark_ui.sh"
fi

if declare -F azark_banner >/dev/null 2>&1; then
  azark_banner "AZARK OS // LLAMA.CPP XCFRAMEWORK" "Apple Silicon / iOS / macOS Edge Runtime Builder" "SURFACE: BUILD SHELL"
else
  echo "=== AZARK OS // LLAMA.CPP XCFRAMEWORK BUILDER ==="
fi

if [ ! -f "$UPSTREAM_SCRIPT" ]; then
  if declare -F azark_err >/dev/null 2>&1; then
    azark_err "Upstream build script not found: $UPSTREAM_SCRIPT"
  else
    echo "ERROR: Upstream build script not found: $UPSTREAM_SCRIPT" >&2
  fi
  exit 1
fi

HOST_OS="$(uname -s 2>/dev/null || echo unknown)"
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then TARGETS="all (ios-sim, ios-device, macos, visionos, tvos)"; else TARGETS="${*:-all (ios-sim, ios-device, macos, visionos, tvos)}"; fi

if declare -F azark_kv >/dev/null 2>&1; then
  azark_kv "Upstream" "runtime/llama.cpp/build-xcframework.sh" "sub"
  azark_kv "Targets" "$TARGETS" "ok"
  azark_kv "Host OS" "$HOST_OS" "$( [ "$HOST_OS" = "Darwin" ] && echo ok || echo warn )"
fi

if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
  echo ""
  if declare -F azark_info >/dev/null 2>&1; then
    azark_info "Usage: scripts/azark-build-xcframework.sh [ios-sim|ios-device|macos|visionos|visionos-sim|tvos-sim|tvos-device ...]"
  else
    echo "Usage: scripts/azark-build-xcframework.sh [BUILD ...]"
  fi
  exit 0
fi

if [ "$HOST_OS" != "Darwin" ]; then
  echo ""
  if declare -F azark_err >/dev/null 2>&1; then
    azark_err "XCFramework builds require macOS (Xcode + Metal SDK). Current host: ${HOST_OS}."
  else
    echo "ERROR: XCFramework builds require macOS (Xcode + Metal SDK)." >&2
  fi
  exit 1
fi

echo ""
if declare -F azark_step >/dev/null 2>&1; then
  azark_step 1 1 "Delegating build to upstream llama.cpp/build-xcframework.sh"
fi

cd "$REPO_ROOT/runtime/llama.cpp"
exec bash ./build-xcframework.sh "$@"
