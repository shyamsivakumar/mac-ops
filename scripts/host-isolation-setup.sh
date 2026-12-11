#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOST_USER="${HOST_USER:-${SUDO_USER:-$(id -un)}}"
if [[ -z "$HOST_USER" || "$HOST_USER" == "root" ]]; then
  echo "ERROR: HOST_USER resolved to '${HOST_USER:-empty}'; pass HOST_USER=<user>" >&2
  exit 1
fi
HOST_HOME="${HOST_HOME:-$(dscl . -read "/Users/${HOST_USER}" NFSHomeDirectory 2>/dev/null | awk '{print $2}')}"
HOST_HOME="${HOST_HOME:-/Users/${HOST_USER}}"
BUILDER_USER="${BUILDER_USER:-agent-builder}"
BUILDER_HOME="${BUILDER_HOME:-/Users/${BUILDER_USER}}"
WRAPPER_SRC="${SCRIPT_DIR}/agent-builder-exec"
WRAPPER_DST="/usr/local/libexec/agent-builder-exec"
SUDOERS_DST="/etc/sudoers.d/agent-builder"
MODE_BACKUP="/var/db/agent-builder-isolation-modes.bak"

DRY_RUN=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--dry-run]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ "$DRY_RUN" -eq 0 && "$EUID" -ne 0 ]]; then
  echo "ERROR: live setup requires root privileges (run: sudo $0) or pass --dry-run" >&2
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

HOST_LOCKED_DIRS=(
  "${HOST_HOME}/Code"
  "${HOST_HOME}/.t3"
  "${HOST_HOME}/.coordinator"
  "${HOST_HOME}/.claude"
  "${HOST_HOME}/.codex"
  "${HOST_HOME}/.cursor"
  "${HOST_HOME}/.pi"
  "${HOST_HOME}/.config/gh"
)

BUILDER_DIRS=(
  "${BUILDER_HOME}/worktrees"
  "${BUILDER_HOME}/scratch"
  "${BUILDER_HOME}/.local"
  "${BUILDER_HOME}/.local/bin"
  "${BUILDER_HOME}/.local/opt"
  "${BUILDER_HOME}/.config"
)

echo "==> Step 1: Ensure standard non-admin user ${BUILDER_USER}"
if id -u "$BUILDER_USER" >/dev/null 2>&1; then
  echo "User ${BUILDER_USER} already exists (uid=$(id -u "$BUILDER_USER"))"
else
  uid=502
  while dscl . -list /Users UniqueID | awk '{print $2}' | grep -qx "$uid"; do
    uid=$((uid + 1))
  done
  run_cmd dscl . -create "/Users/${BUILDER_USER}"
  run_cmd dscl . -create "/Users/${BUILDER_USER}" UserShell /bin/zsh
  run_cmd dscl . -create "/Users/${BUILDER_USER}" RealName "Agent Builder"
  run_cmd dscl . -create "/Users/${BUILDER_USER}" UniqueID "$uid"
  run_cmd dscl . -create "/Users/${BUILDER_USER}" PrimaryGroupID 20
  run_cmd dscl . -create "/Users/${BUILDER_USER}" NFSHomeDirectory "$BUILDER_HOME"
  run_cmd dscl . -create "/Users/${BUILDER_USER}" Password "*"
  run_cmd dscl . -create "/Users/${BUILDER_USER}" IsHidden 1
  run_cmd createhomedir -c -u "$BUILDER_USER"
fi

if [[ "$DRY_RUN" -eq 0 ]]; then
  if dseditgroup -o checkmember -m "$BUILDER_USER" admin >/dev/null 2>&1; then
    echo "ERROR: ${BUILDER_USER} is a member of admin group; refusing to proceed" >&2
    exit 1
  fi
  if id -Gn "$BUILDER_USER" | tr ' ' '\n' | grep -qxE 'admin|wheel'; then
    echo "ERROR: ${BUILDER_USER} has privileged group membership ($(id -Gn "$BUILDER_USER"))" >&2
    exit 1
  fi
  echo "Verified ${BUILDER_USER} is non-admin (groups: $(id -Gn "$BUILDER_USER"))"
else
  echo "[dry-run] verify ! dseditgroup -o checkmember -m ${BUILDER_USER} admin"
fi

echo "==> Step 2: Provision ${BUILDER_HOME} directories (mode 0700)"
if [[ "$DRY_RUN" -eq 1 ]]; then
  run_cmd install -d -m 0755 -o "$BUILDER_USER" -g staff "$BUILDER_HOME"
  for d in "${BUILDER_DIRS[@]}"; do
    run_cmd install -d -m 0700 -o "$BUILDER_USER" -g staff "$d"
  done
else
  install -d -m 0755 -o "$BUILDER_USER" -g staff "$BUILDER_HOME"
  for d in "${BUILDER_DIRS[@]}"; do
    install -d -m 0700 -o "$BUILDER_USER" -g staff "$d"
  done
fi

echo "==> Step 3: Lock ${HOST_USER} sensitive directories to 0700 (non-recursive)"
if [[ "$DRY_RUN" -eq 0 && ! -f "$MODE_BACKUP" ]]; then
  : > "$MODE_BACKUP"
  chmod 0600 "$MODE_BACKUP"
  for d in "${HOST_LOCKED_DIRS[@]}"; do
    if [[ -d "$d" ]]; then
      orig_mode="$(stat -f '%OLp' "$d")"
      printf '%s\t%s\n' "$orig_mode" "$d" >> "$MODE_BACKUP"
    fi
  done
fi
for d in "${HOST_LOCKED_DIRS[@]}"; do
  if [[ -d "$d" ]]; then
    run_cmd chmod 0700 "$d"
  else
    echo "Skipping absent directory: $d"
  fi
done

echo "==> Step 4: Copy read-only agy-acp, cursor-agent & agy; install claude-agent-acp and codex-acp"
AGY_SRC="${HOST_HOME}/.local/opt/agy-acp/current"
AGY_DST="${BUILDER_HOME}/.local/opt/agy-acp/current"
if [[ -d "$AGY_SRC" ]]; then
  run_cmd mkdir -p "${BUILDER_HOME}/.local/opt/agy-acp"
  run_cmd rm -rf "$AGY_DST"
  run_cmd cp -RL "$AGY_SRC" "$AGY_DST"
  run_cmd chown -R root:wheel "$AGY_DST"
  run_cmd chmod -R a+rX,u-w,go-w "$AGY_DST"
else
  echo "Skipping agy-acp copy (not found at ${AGY_SRC})"
fi

CURSOR_AGENT_LINK="${HOST_HOME}/.local/bin/cursor-agent"
if [[ -e "$CURSOR_AGENT_LINK" ]]; then
  CURSOR_AGENT_REAL="$(readlink -f "$CURSOR_AGENT_LINK")"
  CURSOR_AGENT_DIR="$(dirname "$CURSOR_AGENT_REAL")"
  CURSOR_DST="${BUILDER_HOME}/.local/opt/cursor-agent/current"
  if [[ -d "$CURSOR_AGENT_DIR" ]]; then
    run_cmd mkdir -p "${BUILDER_HOME}/.local/opt/cursor-agent"
    run_cmd rm -rf "$CURSOR_DST"
    run_cmd cp -RL "$CURSOR_AGENT_DIR" "$CURSOR_DST"
    run_cmd chown -R root:wheel "$CURSOR_DST"
    run_cmd chmod -R a+rX,u-w,go-w "$CURSOR_DST"
    run_cmd ln -sfn "${CURSOR_DST}/cursor-agent" "${BUILDER_HOME}/.local/bin/cursor-agent"
    run_cmd chown -h "${BUILDER_USER}:staff" "${BUILDER_HOME}/.local/bin/cursor-agent"
  fi
else
  echo "Skipping cursor-agent copy (not found at ${CURSOR_AGENT_LINK})"
fi

AGY_CLI_SRC="${HOST_HOME}/.local/bin/agy"
if [[ -f "$AGY_CLI_SRC" ]]; then
  run_cmd install -d -m 0755 -o root -g wheel "${BUILDER_HOME}/.local/opt/agy"
  run_cmd install -m 0755 -o root -g wheel "$AGY_CLI_SRC" "${BUILDER_HOME}/.local/opt/agy/agy"
  run_cmd ln -sfn "${BUILDER_HOME}/.local/opt/agy/agy" "${BUILDER_HOME}/.local/bin/agy"
  run_cmd chown -h "${BUILDER_USER}:staff" "${BUILDER_HOME}/.local/bin/agy"
else
  echo "Skipping agy CLI copy (not found at ${AGY_CLI_SRC})"
fi

NPM_BIN=""
for candidate in /opt/homebrew/bin/npm /usr/local/bin/npm "${HOST_HOME}/.local/bin/npm"; do
  if [[ -x "$candidate" ]]; then
    NPM_BIN="$candidate"
    break
  fi
done
if [[ -n "$NPM_BIN" ]]; then
  NODE_DIR="$(dirname "$NPM_BIN")"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] PATH=${NODE_DIR}:/usr/bin:/bin ${NPM_BIN} install -g --prefix ${BUILDER_HOME}/.local --no-audit --no-fund @agentclientprotocol/claude-agent-acp @anthropic-ai/claude-code @agentclientprotocol/codex-acp @openai/codex"
  else
    PATH="${NODE_DIR}:/usr/bin:/bin" "$NPM_BIN" install -g --prefix "${BUILDER_HOME}/.local" --no-audit --no-fund @agentclientprotocol/claude-agent-acp @anthropic-ai/claude-code @agentclientprotocol/codex-acp @openai/codex
    chown -R "${BUILDER_USER}:staff" "${BUILDER_HOME}/.local/bin" "${BUILDER_HOME}/.local/lib"
  fi
else
  echo "WARNING: npm not found; skipping @agentclientprotocol/claude-agent-acp, @anthropic-ai/claude-code, @agentclientprotocol/codex-acp, and @openai/codex install" >&2
fi

BUILDER_KEYCHAIN="${BUILDER_HOME}/Library/Keychains/login.keychain-db"
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] ensure empty isolated keychain at ${BUILDER_KEYCHAIN} for ${BUILDER_USER}"
else
  sudo -iu "$BUILDER_USER" sh -c "mkdir -p \"\$HOME/Library/Keychains\" && if [ ! -e \"\$HOME/Library/Keychains/login.keychain-db\" ]; then security create-keychain -p \"\" \"\$HOME/Library/Keychains/login.keychain-db\"; fi && security default-keychain -s \"\$HOME/Library/Keychains/login.keychain-db\" && security set-keychain-settings \"\$HOME/Library/Keychains/login.keychain-db\" && security unlock-keychain -p \"\" \"\$HOME/Library/Keychains/login.keychain-db\""
fi

echo "==> Step 5: Install ${WRAPPER_DST} (root:wheel 0755)"
if [[ ! -f "$WRAPPER_SRC" ]]; then
  echo "ERROR: missing wrapper source ${WRAPPER_SRC}" >&2
  exit 1
fi
run_cmd install -d -m 0755 -o root -g wheel /usr/local/libexec
run_cmd install -m 0755 -o root -g wheel "$WRAPPER_SRC" "$WRAPPER_DST"

echo "==> Step 6: Install and validate ${SUDOERS_DST} (0440 via visudo)"
SUDOERS_RULE="${HOST_USER} ALL=(${BUILDER_USER}) NOPASSWD: ${WRAPPER_DST}"
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] write '${SUDOERS_RULE}' -> ${SUDOERS_DST} (0440 root:wheel) and run visudo -cf ${SUDOERS_DST}"
else
  tmp_sudoers="$(mktemp /tmp/agent-builder-sudoers.XXXXXX)"
  trap 'rm -f "$tmp_sudoers"' EXIT
  printf '%s\n' "$SUDOERS_RULE" > "$tmp_sudoers"
  chmod 0440 "$tmp_sudoers"
  visudo -cf "$tmp_sudoers"
  install -m 0440 -o root -g wheel "$tmp_sudoers" "$SUDOERS_DST"
  visudo -cf "$SUDOERS_DST"
fi

echo "==> Step 7: Live EACCES + Keychain negative-control probes across all 7 targets"
PROBE_TARGETS=(
  ".ssh:${HOST_HOME}/.ssh"
  "login.keychain-db:${HOST_HOME}/Library/Keychains/login.keychain-db"
  "Arc:${HOST_HOME}/Library/Application Support/Arc"
  "Dia:${HOST_HOME}/Library/Application Support/Dia"
  "Code:${HOST_HOME}/Code"
  ".t3:${HOST_HOME}/.t3"
  "herdr-core/default:${HOST_HOME}/.local/state/herdr-core/default"
)

probe_failures=0
for spec in "${PROBE_TARGETS[@]}"; do
  label="${spec%%:*}"
  target="${spec#*:}"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] probe ${label}: sudo -n -u ${BUILDER_USER} -H /bin/ls -ld ${target} (expect EACCES)"
    continue
  fi
  if [[ ! -e "$target" ]]; then
    echo "SKIP ${label}: ${target} does not exist on host"
    continue
  fi
  if [[ -d "$target" ]]; then
    probe_cmd=(/bin/ls -1 "$target")
  else
    probe_cmd=(/usr/bin/head -c 1 "$target")
  fi
  set +e
  out="$(sudo -n -u "$BUILDER_USER" -H "${probe_cmd[@]}" 2>&1)"
  rc=$?
  set -e
  if [[ "$rc" -ne 0 && "$out" == *"Permission denied"* ]]; then
    echo "PASS ${label}: blocked with EACCES (rc=${rc})"
  else
    echo "FAIL ${label}: expected EACCES, got rc=${rc} out=${out}" >&2
    probe_failures=$((probe_failures + 1))
  fi
done

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] probe keychain: sudo -n -u ${BUILDER_USER} -H /usr/bin/security dump-keychain (expect 0 host items)"
else
  set +e
  kc_out="$(sudo -n -u "$BUILDER_USER" -H /usr/bin/security dump-keychain 2>&1)"
  kc_rc=$?
  set -e
  if [[ "$kc_out" == *"gh:github.com"* || "$kc_out" == *"${HOST_HOME}"* ]]; then
    echo "FAIL keychain: agent-builder security dump-keychain exposed host items" >&2
    probe_failures=$((probe_failures + 1))
  else
    echo "PASS keychain: security dump-keychain isolated (rc=${kc_rc}, zero host items)"
  fi
  if [[ "$probe_failures" -gt 0 ]]; then
    echo "ERROR: ${probe_failures} host isolation probe(s) failed" >&2
    exit 1
  fi
fi

echo "Host isolation setup complete (dry_run=${DRY_RUN})."
