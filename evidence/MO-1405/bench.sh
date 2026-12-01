#!/bin/sh
# Old vs new fast-check on the same real commits: wall seconds and pass/fail.
# usage: bench.sh <new-script> <new-test_check_proof.py> <commit>...
set -u
NEW=$1; NEWTEST=$2; shift 2
for c in "$@"; do
  wt=$(mktemp -d "${TMPDIR:-/tmp}/fcbench-XXXX"); rmdir "$wt"
  git -C "$HOME/Code/mac-ops" worktree add -q --detach "$wt" "$c"
  for mode in old new; do
    if [ "$mode" = new ]; then cp "$NEW" "$wt/scripts/mac_ops_fast_check.py"; cp "$NEWTEST" "$wt/tests/test_check_proof.py"; fi
    start=$(date +%s)
    (cd "$wt" && /usr/bin/python3 scripts/mac_ops_fast_check.py --proof "evidence/bench-$mode.md" >/dev/null 2>&1)
    rc=$?; end=$(date +%s)
    result=$(grep -m1 'Run result' "$wt/evidence/bench-$mode.md" 2>/dev/null | sed 's/Run result: //')
    echo "$c $mode rc=$rc result=$result seconds=$((end-start)) load=$(sysctl -n vm.loadavg | awk '{print $2}')"
  done
  git -C "$HOME/Code/mac-ops" worktree remove --force "$wt"
done
