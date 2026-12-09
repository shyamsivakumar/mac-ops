#!/usr/bin/env bash
set -euo pipefail

SHYAM_USER="${SHYAM_USER:-shyamsivakumar}"
SHYAM_HOME="/Users/${SHYAM_USER}"
BUILDER_USER="agent-builder"
BUILDER_HOME="/Users/agent-builder"
WRAPPER_DST="/usr/local/libexec/agent-builder-exec"
SUDOERS_DST="/etc/sudoers.d/agent-builder"
MODE_BACKUP="/var/db/agent-builder-isolation-modes.bak"

DRY_RUN=0
KEEP_USER=0
FORCE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --keep-user)
      KEEP_USER=1
      shift
      ;;
    --force)
      FORCE=1
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--dry-run] [--keep-user] [--force]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ "$DRY_RUN" -eq 0 && "$EUID" -ne 0 ]]; then
  echo "ERROR: live rollback requires root privileges (run: sudo $0) or pass --dry-run" >&2
  exit 1
fi

run_cmd() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

echo "==> Step 1: Remove sudoers policy and wrapper"
if [[ -e "$SUDOERS_DST" || "$DRY_RUN" -eq 1 ]]; then
  run_cmd rm -f "$SUDOERS_DST"
fi
if [[ -e "$WRAPPER_DST" || "$DRY_RUN" -eq 1 ]]; then
  run_cmd rm -f "$WRAPPER_DST"
fi

echo "==> Step 2: Restore ${SHYAM_USER} directory modes (non-recursive)"
DEFAULT_RESTORE_DIRS=(
  "0755:${SHYAM_HOME}/Code"
  "0755:${SHYAM_HOME}/.t3"
  "0755:${SHYAM_HOME}/.coordinator"
  "0755:${SHYAM_HOME}/.claude"
  "0755:${SHYAM_HOME}/.codex"
  "0755:${SHYAM_HOME}/.cursor"
  "0755:${SHYAM_HOME}/.pi"
  "0750:${SHYAM_HOME}/.config/gh"
)

if [[ -f "$MODE_BACKUP" ]]; then
  while IFS=$'\t' read -r orig_mode dir_path; do
    [[ -n "${orig_mode:-}" && -n "${dir_path:-}" ]] || continue
    if [[ -d "$dir_path" ]]; then
      run_cmd chmod "$orig_mode" "$dir_path"
    fi
  done < "$MODE_BACKUP"
  run_cmd rm -f "$MODE_BACKUP"
else
  for spec in "${DEFAULT_RESTORE_DIRS[@]}"; do
    mode="${spec%%:*}"
    dir_path="${spec#*:}"
    if [[ -d "$dir_path" ]]; then
      run_cmd chmod "$mode" "$dir_path"
    fi
  done
fi

echo "==> Step 3: Remove ${BUILDER_USER} user and ${BUILDER_HOME}"
if [[ "$KEEP_USER" -eq 1 ]]; then
  echo "Keeping user ${BUILDER_USER} (--keep-user set)"
else
  if id -u "$BUILDER_USER" >/dev/null 2>&1; then
    if [[ "$DRY_RUN" -eq 0 ]]; then
      if pgrep -u "$BUILDER_USER" >/dev/null 2>&1; then
        if [[ "$FORCE" -eq 1 ]]; then
          pkill -TERM -u "$BUILDER_USER" || true
          sleep 1
          pkill -KILL -u "$BUILDER_USER" || true
        else
          echo "ERROR: processes still running as ${BUILDER_USER}; re-run with --force or stop them first" >&2
          exit 1
        fi
      fi
    fi
    run_cmd dscl . -delete "/Users/${BUILDER_USER}"
  fi
  if [[ "$BUILDER_HOME" == "/Users/agent-builder" && ( -d "$BUILDER_HOME" || "$DRY_RUN" -eq 1 ) ]]; then
    run_cmd rm -rf "$BUILDER_HOME"
  fi
fi

echo "Host isolation rollback complete (dry_run=${DRY_RUN})."
