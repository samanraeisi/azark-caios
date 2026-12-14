#!/usr/bin/env bash
# AZARK OS — Shared Shell & Terminal UI Primitives
# Visual parity with Web Dashboard (Obsidian Jade #34D399), safe under `set -euo pipefail`,
# degrades cleanly on NO_COLOR, non-TTY pipes/CI, and legacy ASCII/CMD terminals.

if [ -n "${_AZARK_UI_SH_LOADED:-}" ]; then
  return 0 2>/dev/null || true
fi
_AZARK_UI_SH_LOADED=1

# ── Terminal capability detection ────────────────────────────────────────────
_azark_ui_init() {
  AZARK_UI_IS_TTY=0
  if [ -t 1 ]; then
    AZARK_UI_IS_TTY=1
  fi

  AZARK_UI_COLOR=0
  if [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != "dumb" ]; then
    if [ "$AZARK_UI_IS_TTY" -eq 1 ] || [ "${AZARK_FORCE_COLOR:-0}" = "1" ]; then
      AZARK_UI_COLOR=1
    fi
  fi

  AZARK_UI_TRUECOLOR=0
  if [ "$AZARK_UI_COLOR" -eq 1 ]; then
    case "${COLORTERM:-}" in
      *truecolor*|*24bit*) AZARK_UI_TRUECOLOR=1 ;;
    esac
    if [ -n "${WT_SESSION:-}" ] || [ "${TERM:-}" = "xterm-256color" ]; then
      # Modern Linux/macOS/Windows Terminal emulators support 24-bit ANSI
      [ -n "${WT_SESSION:-}" ] && AZARK_UI_TRUECOLOR=1
    fi
  fi

  AZARK_UI_UTF8=0
  case "${LC_ALL:-${LC_CTYPE:-${LANG:-}}}" in
    *UTF-8*|*utf8*|*UTF8*) AZARK_UI_UTF8=1 ;;
  esac
  if [ "${AZARK_ASCII_UI:-0}" = "1" ]; then
    AZARK_UI_UTF8=0
  fi

  AZARK_UI_HAS_GUM=0
  if [ "$AZARK_UI_IS_TTY" -eq 1 ] && command -v gum >/dev/null 2>&1; then
    AZARK_UI_HAS_GUM=1
  fi

  # Adaptive box width (58..76 cols)
  local cols="${COLUMNS:-}"
  if [ -z "$cols" ] && command -v tput >/dev/null 2>&1 && [ "$AZARK_UI_IS_TTY" -eq 1 ]; then
    cols="$(tput cols 2>/dev/null || echo 72)"
  fi
  cols="${cols:-72}"
  if [ "$cols" -gt 76 ] 2>/dev/null; then cols=76; fi
  if [ "$cols" -lt 58 ] 2>/dev/null; then cols=58; fi
  AZARK_UI_WIDTH="$cols"

  # Glyphs (UTF-8 vs ASCII fallback for legacy CMD/pipes)
  if [ "$AZARK_UI_UTF8" -eq 1 ]; then
    AZ_TL="╭"; AZ_TR="╮"; AZ_BL="╰"; AZ_BR="╯"; AZ_H="─"; AZ_V="│"
    AZ_OK_ICON="✓"; AZ_WARN_ICON="▲"; AZ_ERR_ICON="✗"; AZ_INFO_ICON="◆"; AZ_ARROW="→"; AZ_DOT="·"
  else
    AZ_TL="+"; AZ_TR="+"; AZ_BL="+"; AZ_BR="+"; AZ_H="-"; AZ_V="|"
    AZ_OK_ICON="[OK]"; AZ_WARN_ICON="[!]"; AZ_ERR_ICON="[X]"; AZ_INFO_ICON="*"; AZ_ARROW="->"; AZ_DOT="."
  fi

  # Palette aligned with globals.css (--accent-primary #34D399, warning #F59E0B, danger #F87171, secondary #A78BFA)
  if [ "$AZARK_UI_COLOR" -eq 0 ]; then
    AZ_C_PRIMARY=""; AZ_C_WARN=""; AZ_C_DANGER=""; AZ_C_SECONDARY=""
    AZ_C_TEXT=""; AZ_C_SUB=""; AZ_C_MUTED=""; AZ_C_BORDER=""
    AZ_BOLD=""; AZ_DIM=""; AZ_RESET=""
  elif [ "$AZARK_UI_TRUECOLOR" -eq 1 ]; then
    AZ_C_PRIMARY=$'\033[38;2;52;211;153m'
    AZ_C_WARN=$'\033[38;2;245;158;11m'
    AZ_C_DANGER=$'\033[38;2;248;113;113m'
    AZ_C_SECONDARY=$'\033[38;2;167;139;250m'
    AZ_C_TEXT=$'\033[38;2;237;237;239m'
    AZ_C_SUB=$'\033[38;2;161;161;170m'
    AZ_C_MUTED=$'\033[38;2;113;113;122m'
    AZ_C_BORDER=$'\033[38;2;63;63;70m'
    AZ_BOLD=$'\033[1m'
    AZ_DIM=$'\033[2m'
    AZ_RESET=$'\033[0m'
  else
    AZ_C_PRIMARY=$'\033[38;5;79m'
    AZ_C_WARN=$'\033[38;5;214m'
    AZ_C_DANGER=$'\033[38;5;203m'
    AZ_C_SECONDARY=$'\033[38;5;141m'
    AZ_C_TEXT=$'\033[38;5;255m'
    AZ_C_SUB=$'\033[38;5;248m'
    AZ_C_MUTED=$'\033[38;5;242m'
    AZ_C_BORDER=$'\033[38;5;239m'
    AZ_BOLD=$'\033[1m'
    AZ_DIM=$'\033[2m'
    AZ_RESET=$'\033[0m'
  fi
}

_azark_ui_init

_azark_repeat() {
  local ch="$1"
  local count="$2"
  local out=""
  while [ "${#out}" -lt "$count" ]; do
    out="${out}${ch}"
  done
  printf '%s' "${out:0:$count}"
}

azark_hr() {
  local line
  line="$(_azark_repeat "$AZ_H" "$AZARK_UI_WIDTH")"
  printf '%b%s%b\n' "$AZ_C_BORDER" "$line" "$AZ_RESET"
}

# azark_banner "TITLE" "SUBTITLE" "SURFACE_BADGE"
azark_banner() {
  local title="${1:-AZARK OS}"
  local subtitle="${2:-Local Cognitive Runtime}"
  local badge="${3:-SURFACE: SHELL}"
  local inner=$((AZARK_UI_WIDTH - 2))
  local rule
  rule="$(_azark_repeat "$AZ_H" "$inner")"

  printf '\n%b%s%s%s%b\n' "$AZ_C_BORDER" "$AZ_TL" "$rule" "$AZ_TR" "$AZ_RESET"
  printf '%b%s%b  %b%s %s%b  %b%s%b  %b[%s]%b\n' \
    "$AZ_C_BORDER" "$AZ_V" "$AZ_RESET" \
    "${AZ_C_PRIMARY}${AZ_BOLD}" "$AZ_INFO_ICON" "$title" "$AZ_RESET" \
    "$AZ_C_MUTED" "$AZ_DOT" "$AZ_RESET" \
    "$AZ_C_SECONDARY" "$badge" "$AZ_RESET"
  printf '%b%s%b  %b%s%b\n' \
    "$AZ_C_BORDER" "$AZ_V" "$AZ_RESET" \
    "$AZ_C_SUB" "$subtitle" "$AZ_RESET"
  printf '%b%s%s%s%b\n\n' "$AZ_C_BORDER" "$AZ_BL" "$rule" "$AZ_BR" "$AZ_RESET"
}

# azark_step 1 4 "Checking containers"
azark_step() {
  local cur="$1"
  local total="$2"
  local title="$3"
  printf '%b[%s/%s]%b %b%s%b\n' \
    "${AZ_C_PRIMARY}${AZ_BOLD}" "$cur" "$total" "$AZ_RESET" \
    "${AZ_C_TEXT}${AZ_BOLD}" "$title" "$AZ_RESET"
}

azark_ok() {
  printf '  %b%s%b %b%s%b\n' "$AZ_C_PRIMARY" "$AZ_OK_ICON" "$AZ_RESET" "$AZ_C_TEXT" "$1" "$AZ_RESET"
}

azark_warn() {
  printf '  %b%s%b %b%s%b\n' "$AZ_C_WARN" "$AZ_WARN_ICON" "$AZ_RESET" "$AZ_C_WARN" "$1" "$AZ_RESET"
}

azark_err() {
  printf '  %b%s%b %b%s%b\n' "$AZ_C_DANGER" "$AZ_ERR_ICON" "$AZ_RESET" "$AZ_C_DANGER" "$1" "$AZ_RESET" >&2
}

azark_info() {
  printf '  %b%s%b %b%s%b\n' "$AZ_C_MUTED" "$AZ_DOT" "$AZ_RESET" "$AZ_C_SUB" "$1" "$AZ_RESET"
}

# azark_kv "Dashboard" "http://127.0.0.1:3000" "ok|warn|err|info"
azark_kv() {
  local key="$1"
  local val="$2"
  local tone="${3:-info}"
  local val_color="$AZ_C_TEXT"
  case "$tone" in
    ok)   val_color="$AZ_C_PRIMARY" ;;
    warn) val_color="$AZ_C_WARN" ;;
    err)  val_color="$AZ_C_DANGER" ;;
    sub)  val_color="$AZ_C_SUB" ;;
  esac
  printf '  %b%-14s%b %b%s%b %b%s%b\n' \
    "$AZ_C_MUTED" "$key" "$AZ_RESET" \
    "$AZ_C_BORDER" "$AZ_ARROW" "$AZ_RESET" \
    "$val_color" "$val" "$AZ_RESET"
}

# azark_box "READY" "line1" "line2" ...
azark_box() {
  local heading="${1:-STATUS}"
  shift || true
  local inner=$((AZARK_UI_WIDTH - 2))
  local title_seg="${AZ_H} ${heading} "
  local rem=$((inner - ${#heading} - 3))
  [ "$rem" -lt 2 ] && rem=2
  local top_fill bot_fill
  top_fill="$(_azark_repeat "$AZ_H" "$rem")"
  bot_fill="$(_azark_repeat "$AZ_H" "$inner")"

  printf '\n%b%s%s%b%b%s%b%b%s%s%b\n' \
    "$AZ_C_BORDER" "$AZ_TL" "$AZ_H" "$AZ_RESET" \
    "${AZ_C_PRIMARY}${AZ_BOLD}" " ${heading} " "$AZ_RESET" \
    "$AZ_C_BORDER" "$top_fill" "$AZ_TR" "$AZ_RESET"
  for line in "$@"; do
    printf '%b%s%b  %b%s%b\n' "$AZ_C_BORDER" "$AZ_V" "$AZ_RESET" "$AZ_C_TEXT" "$line" "$AZ_RESET"
  done
  printf '%b%s%s%s%b\n\n' "$AZ_C_BORDER" "$AZ_BL" "$bot_fill" "$AZ_BR" "$AZ_RESET"
}

# azark_spin "Label" -- cmd arg1 arg2
azark_spin() {
  local label="$1"
  shift
  [ "${1:-}" = "--" ] && shift

  if [ "$AZARK_UI_HAS_GUM" -eq 1 ]; then
    gum spin --spinner dot --spinner.foreground "#34D399" --title " $label" -- "$@"
    return $?
  fi

  if [ "$AZARK_UI_IS_TTY" -eq 0 ]; then
    azark_info "$label"
    "$@"
    return $?
  fi

  local tmp_log
  tmp_log="$(mktemp)"
  "$@" >"$tmp_log" 2>&1 &
  local cmd_pid=$!
  local frames=('|' '/' '-' '\')
  [ "$AZARK_UI_UTF8" -eq 1 ] && frames=('⠋' '⠙' '⠹' '⠸' '⠼' '⠴' '⠦' '⠧' '⠇' '⠏')
  local i=0

  printf '\033[?25l'
  while kill -0 "$cmd_pid" 2>/dev/null; do
    printf '\r  %b%s%b %b%s%b' "$AZ_C_PRIMARY" "${frames[$i]}" "$AZ_RESET" "$AZ_C_SUB" "$label" "$AZ_RESET"
    i=$(( (i + 1) % ${#frames[@]} ))
    sleep 0.1
  done
  wait "$cmd_pid"
  local rc=$?
  printf '\r\033[2K\033[?25h'

  if [ "$rc" -eq 0 ]; then
    azark_ok "$label"
  else
    azark_err "$label (exit $rc)"
    sed 's/^/    /' "$tmp_log" >&2
  fi
  rm -f "$tmp_log"
  return "$rc"
}

azark_ui_demo() {
  azark_banner "AZARK OS // SHELL SURFACE" "Unified Terminal Theme · Obsidian Jade (#34D399)" "MODE: CLI / PTY"
  azark_step 1 2 "Environment & Runtime Palette"
  azark_kv "Surface" "Terminal / Shell (distinct from Web Dashboard)" "ok"
  azark_kv "TrueColor" "$( [ "$AZARK_UI_TRUECOLOR" -eq 1 ] && echo "Enabled (24-bit)" || echo "256/ANSI Fallback" )" "sub"
  azark_kv "Gum Engine" "$( [ "$AZARK_UI_HAS_GUM" -eq 1 ] && echo "Detected (Active)" || echo "Pure-Bash Fallback" )" "sub"
  azark_box "READY" "Dashboard  ${AZ_ARROW}  http://127.0.0.1:3000" "Shell UI   ${AZ_ARROW}  scripts/lib/azark_ui.sh loaded cleanly"
}
