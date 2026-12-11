#!/usr/bin/env bash
set -euo pipefail

HOST_USER="${HOST_USER:-${SUDO_USER:-$(id -un)}}"
if [[ -z "$HOST_USER" || "$HOST_USER" == "root" ]]; then
  echo "ERROR: HOST_USER resolved to '${HOST_USER:-empty}'; pass HOST_USER=<user>" >&2
  exit 1
fi
HOST_HOME="${HOST_HOME:-$(dscl . -read "/Users/${HOST_USER}" NFSHomeDirectory 2>/dev/null | awk '{print $2}')}"
HOST_HOME="${HOST_HOME:-/Users/${HOST_USER}}"
BUILDER_USER="${BUILDER_USER:-agent-builder}"
BUILDER_HOME="${BUILDER_HOME:-/Users/${BUILDER_USER}}"
WRAPPER_DST="/usr/local/libexec/agent-builder-exec"
SUDOERS_DST="/etc/sudoers.d/agent-builder"
MODE_BACKUP="/var/db/agent-builder-isolation-modes.bak"
PF_ANCHOR_NAME="agent-builder"
PF_ANCHOR_DST="/etc/pf.anchors/agent-builder"
PF_CONF="/etc/pf.conf"
PF_CONF_BACKUP="/var/db/agent-builder-pf.conf.bak"
PF_TOKEN_FILE="/var/db/agent-builder-pf.token"
PF_ANCHOR_LINE='anchor "agent-builder"'
PF_LOAD_LINE='load anchor "agent-builder" from "/etc/pf.anchors/agent-builder"'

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

echo "==> Step 2: Flush and remove ${PF_ANCHOR_NAME} pf egress anchor"
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] pfctl -a ${PF_ANCHOR_NAME} -F all 2>/dev/null || true"
else
  pfctl -a "$PF_ANCHOR_NAME" -F all 2>/dev/null || true
fi

if [[ -e "$PF_ANCHOR_DST" || "$DRY_RUN" -eq 1 ]]; then
  run_cmd rm -f "$PF_ANCHOR_DST"
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  if [[ -f "$PF_CONF" ]] && (grep -qxF "$PF_ANCHOR_LINE" "$PF_CONF" || grep -qxF "$PF_LOAD_LINE" "$PF_CONF"); then
    echo "[dry-run] strip '${PF_ANCHOR_LINE}' and '${PF_LOAD_LINE}' from ${PF_CONF} and run pfctl -f ${PF_CONF}"
  else
    echo "[dry-run] if present in ${PF_CONF}, strip '${PF_ANCHOR_LINE}' and '${PF_LOAD_LINE}' and run pfctl -f ${PF_CONF}"
  fi
  if [[ -f "$PF_TOKEN_FILE" ]]; then
    echo "[dry-run] pfctl -X <token> (from ${PF_TOKEN_FILE}) and rm -f ${PF_TOKEN_FILE}"
  fi
  if [[ -f "$PF_CONF_BACKUP" ]]; then
    run_cmd rm -f "$PF_CONF_BACKUP"
  fi
elif [[ -f "$PF_CONF" ]] && (grep -qxF "$PF_ANCHOR_LINE" "$PF_CONF" || grep -qxF "$PF_LOAD_LINE" "$PF_CONF"); then
  tmp_pf_conf="$(mktemp /tmp/agent-builder-pf-rollback.XXXXXX)"
  trap 'rm -f "$tmp_pf_conf"' EXIT
  grep -vxF -e "$PF_ANCHOR_LINE" -e "$PF_LOAD_LINE" "$PF_CONF" > "$tmp_pf_conf" || true
  pfctl -vnf "$tmp_pf_conf" >/dev/null
  install -m 0644 -o root -g wheel "$tmp_pf_conf" "$PF_CONF"
  pfctl -f "$PF_CONF"
fi

if [[ "$DRY_RUN" -eq 0 ]]; then
  if [[ -f "$PF_TOKEN_FILE" ]]; then
    pf_token="$(tr -d '[:space:]' < "$PF_TOKEN_FILE" || true)"
    if [[ -n "$pf_token" ]]; then
      pfctl -X "$pf_token" 2>/dev/null || true
    fi
    rm -f "$PF_TOKEN_FILE"
  fi
  rm -f "$PF_CONF_BACKUP"
fi

echo "==> Step 3: Restore ${HOST_USER} directory modes (non-recursive)"
DEFAULT_RESTORE_DIRS=(
  "0755:${HOST_HOME}/Code"
  "0755:${HOST_HOME}/.t3"
  "0755:${HOST_HOME}/.coordinator"
  "0755:${HOST_HOME}/.claude"
  "0755:${HOST_HOME}/.codex"
  "0755:${HOST_HOME}/.cursor"
  "0755:${HOST_HOME}/.pi"
  "0750:${HOST_HOME}/.config/gh"
)

if [[ -f "$MODE_BACKUP" && -r "$MODE_BACKUP" ]]; then
  while IFS=$'\t' read -r orig_mode dir_path; do
    [[ -n "${orig_mode:-}" && -n "${dir_path:-}" ]] || continue
    if [[ -d "$dir_path" ]]; then
      run_cmd chmod "$orig_mode" "$dir_path"
    fi
  done < "$MODE_BACKUP"
  run_cmd rm -f "$MODE_BACKUP"
elif [[ -f "$MODE_BACKUP" && "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] restore directory modes from ${MODE_BACKUP} (root-readable)"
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

echo "==> Step 4: Remove ${BUILDER_USER} user and ${BUILDER_HOME}"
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
