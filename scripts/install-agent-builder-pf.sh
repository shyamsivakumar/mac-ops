#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILDER_USER="agent-builder"
ANCHOR_NAME="agent-builder"
ANCHOR_SRC="${SCRIPT_DIR}/agent-builder-pf.conf"
ANCHOR_DST="/etc/pf.anchors/agent-builder"
PF_CONF="/etc/pf.conf"
PF_CONF_BACKUP="/var/db/agent-builder-pf.conf.bak"
PF_TOKEN_FILE="/var/db/agent-builder-pf.token"

ANCHOR_LINE='anchor "agent-builder"'
LOAD_LINE='load anchor "agent-builder" from "/etc/pf.anchors/agent-builder"'

DRY_RUN=0
VERIFY_ONLY=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --verify)
      VERIFY_ONLY=1
      shift
      ;;
    -h|--help)
      echo "Usage: $0 [--dry-run] [--verify]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ "$DRY_RUN" -eq 0 && "$EUID" -ne 0 ]]; then
  echo "ERROR: live pf install/verify requires root privileges (run: sudo $0) or pass --dry-run" >&2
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

validate_anchor_syntax() {
  if [[ ! -f "$ANCHOR_SRC" ]]; then
    echo "ERROR: missing pf anchor source ${ANCHOR_SRC}" >&2
    exit 1
  fi

  local pf_out=""
  local pf_rc=0
  if id -u "$BUILDER_USER" >/dev/null 2>&1; then
    set +e
    pf_out="$(pfctl -vnf "$ANCHOR_SRC" 2>&1)"
    pf_rc=$?
    set -e
  elif [[ "$DRY_RUN" -eq 1 ]]; then
    echo "WARNING: user ${BUILDER_USER} not present yet; validating pf syntax with user nobody" >&2
    set +e
    pf_out="$(sed "s/user ${BUILDER_USER}/user nobody/g" "$ANCHOR_SRC" | pfctl -vnf - 2>&1)"
    pf_rc=$?
    set -e
  else
    echo "ERROR: user ${BUILDER_USER} does not exist; run host-isolation-setup.sh first" >&2
    exit 1
  fi

  if [[ "$pf_rc" -ne 0 ]]; then
    echo "ERROR: pfctl -vnf validation failed for ${ANCHOR_SRC}:" >&2
    echo "$pf_out" >&2
    exit 1
  fi
  echo "Validated pf anchor syntax: ${ANCHOR_SRC}"
}

verify_pf_state() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] test -f ${ANCHOR_DST}"
    echo "[dry-run] grep -qxF '${ANCHOR_LINE}' ${PF_CONF}"
    echo "[dry-run] grep -qxF '${LOAD_LINE}' ${PF_CONF}"
    echo "[dry-run] grep -q 'com.apple/\\*' ${PF_CONF}"
    echo "[dry-run] pfctl -a ${ANCHOR_NAME} -sr (require non-empty rules)"
    return 0
  fi

  local failures=0

  if [[ -f "$ANCHOR_DST" ]]; then
    echo "PASS ${ANCHOR_DST} exists"
  else
    echo "FAIL ${ANCHOR_DST} is missing" >&2
    failures=$((failures + 1))
  fi

  if [[ -f "$PF_CONF" ]] && grep -qxF "$ANCHOR_LINE" "$PF_CONF" && grep -qxF "$LOAD_LINE" "$PF_CONF"; then
    echo "PASS ${PF_CONF} contains agent-builder anchor and load anchor lines"
  else
    echo "FAIL ${PF_CONF} is missing agent-builder anchor lines" >&2
    failures=$((failures + 1))
  fi

  if [[ -f "$PF_CONF" ]] && grep -q 'com\.apple/\*' "$PF_CONF"; then
    echo "PASS ${PF_CONF} preserves com.apple/* anchors"
  else
    echo "FAIL ${PF_CONF} missing com.apple/* anchors" >&2
    failures=$((failures + 1))
  fi

  local rules_out=""
  local rules_rc=0
  set +e
  rules_out="$(pfctl -a "$ANCHOR_NAME" -sr 2>&1)"
  rules_rc=$?
  set -e
  if [[ "$rules_rc" -eq 0 && -n "$rules_out" ]]; then
    local rule_count
    rule_count="$(printf '%s\n' "$rules_out" | wc -l | tr -d ' ')"
    echo "PASS pfctl -a ${ANCHOR_NAME} -sr loaded (${rule_count} rules)"
  else
    echo "FAIL pfctl -a ${ANCHOR_NAME} -sr empty or failed (rc=${rules_rc}): ${rules_out}" >&2
    failures=$((failures + 1))
  fi

  if [[ "$failures" -gt 0 ]]; then
    echo "ERROR: ${failures} pf verification check(s) failed" >&2
    exit 1
  fi
}

echo "==> Step 1: Validate ${ANCHOR_SRC} via pfctl -vnf"
validate_anchor_syntax

if [[ "$VERIFY_ONLY" -eq 1 ]]; then
  echo "==> Step 2: Verify live pf anchor state (--verify)"
  verify_pf_state
  exit 0
fi

echo "==> Step 2: Install ${ANCHOR_DST} (0644 root:wheel)"
if [[ ! -d /etc/pf.anchors || "$DRY_RUN" -eq 1 ]]; then
  run_cmd install -d -m 0755 -o root -g wheel /etc/pf.anchors
fi
run_cmd install -m 0644 -o root -g wheel "$ANCHOR_SRC" "$ANCHOR_DST"

echo "==> Step 3: Backup ${PF_CONF} and idempotently ensure ${ANCHOR_NAME} anchor lines"
if [[ ! -f "$PF_CONF" ]]; then
  echo "ERROR: ${PF_CONF} does not exist" >&2
  exit 1
fi

needs_anchor=0
needs_load=0
if ! grep -qxF "$ANCHOR_LINE" "$PF_CONF"; then
  needs_anchor=1
fi
if ! grep -qxF "$LOAD_LINE" "$PF_CONF"; then
  needs_load=1
fi

if [[ "$needs_anchor" -eq 0 && "$needs_load" -eq 0 ]]; then
  echo "${PF_CONF} already contains agent-builder anchor lines (preserving com.apple/*)"
elif [[ "$DRY_RUN" -eq 1 ]]; then
  if [[ ! -f "$PF_CONF_BACKUP" ]]; then
    run_cmd cp -p "$PF_CONF" "$PF_CONF_BACKUP"
  fi
  echo "[dry-run] append missing agent-builder anchor lines to ${PF_CONF} without flushing com.apple/*"
else
  if [[ ! -f "$PF_CONF_BACKUP" ]]; then
    cp -p "$PF_CONF" "$PF_CONF_BACKUP"
    chmod 0600 "$PF_CONF_BACKUP"
  fi

  tmp_pf_conf="$(mktemp /tmp/agent-builder-pf-conf.XXXXXX)"
  trap 'rm -f "$tmp_pf_conf"' EXIT
  cp "$PF_CONF" "$tmp_pf_conf"
  if [[ -s "$tmp_pf_conf" ]] && [[ -n "$(tail -c 1 "$tmp_pf_conf" 2>/dev/null || true)" ]]; then
    printf '\n' >> "$tmp_pf_conf"
  fi
  if [[ "$needs_anchor" -eq 1 ]]; then
    printf '%s\n' "$ANCHOR_LINE" >> "$tmp_pf_conf"
  fi
  if [[ "$needs_load" -eq 1 ]]; then
    printf '%s\n' "$LOAD_LINE" >> "$tmp_pf_conf"
  fi

  if ! grep -q 'com\.apple/\*' "$tmp_pf_conf"; then
    echo "ERROR: staged ${PF_CONF} would lose com.apple/*; aborting" >&2
    exit 1
  fi
  pfctl -vnf "$tmp_pf_conf" >/dev/null
  install -m 0644 -o root -g wheel "$tmp_pf_conf" "$PF_CONF"
fi

echo "==> Step 4: Load ${PF_CONF} and enable pf (preserving com.apple/*)"
run_cmd pfctl -f "$PF_CONF"

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[dry-run] pfctl -E (store enable reference token in ${PF_TOKEN_FILE} if untracked)"
else
  if [[ ! -f "$PF_TOKEN_FILE" ]] || ! pfctl -s info 2>/dev/null | grep -q "Status: Enabled"; then
    set +e
    pf_enable_out="$(pfctl -E 2>&1)"
    pf_enable_rc=$?
    set -e
    token="$(printf '%s\n' "$pf_enable_out" | awk -F':' '/Token[[:space:]]*:/ {gsub(/[[:space:]]/, "", $2); print $2; exit}')"
    if [[ -n "$token" ]]; then
      printf '%s\n' "$token" > "$PF_TOKEN_FILE"
      chmod 0600 "$PF_TOKEN_FILE"
    elif [[ "$pf_enable_rc" -ne 0 ]] && ! pfctl -s info 2>/dev/null | grep -q "Status: Enabled"; then
      echo "ERROR: failed to enable pf (rc=${pf_enable_rc}): ${pf_enable_out}" >&2
      exit 1
    fi
  fi
fi

echo "==> Step 5: Verify ${ANCHOR_NAME} anchor rules"
verify_pf_state

echo "Agent-builder pf egress anchor complete (dry_run=${DRY_RUN})."
