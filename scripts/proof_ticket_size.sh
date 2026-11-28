#!/bin/sh
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
git init -q -b main .
git config user.email proof@example.com
git config user.name proof
mkdir -p coordinator scripts tests evidence/MO-1
echo base > coordinator/a.py
echo base > tests/test_a.py
echo "old proof" > evidence/MO-1/check-proof.md
seq 1 180 > coordinator/move_me.py
git add -A
git commit -qm base
git update-ref refs/remotes/origin/main HEAD

size() { python3 "$root/coordinator/bin/ticket" size --issue 7 2>&1; }
branch() { git checkout -q main; git checkout -q -b "$1"; }
commit() { git add -A; git commit -qm "$1"; }
fail() { echo "FAIL: $1"; exit 1; }

branch small
seq 1 40 > coordinator/b.py
mkdir -p evidence/MO-7
echo "new proof" > evidence/MO-7/check-proof.md
commit small
out=$(size) || fail "small change refused: $out"
echo "$out"
echo "$out" | grep -q "runtime lines: 40 (cap 150)" || fail "runtime count: $out"
echo "$out" | grep -q "code files: 1 (cap 3)" || fail "file count: $out"
echo "$out" | grep -q "evidence/MO-7/check-proof.md present" || fail "proof file state: $out"

branch proofonly
seq 1 400 > scripts/proof_b.sh
commit proofonly
out=$(size) || fail "400-line proof-only change refused: $out"
echo "$out" | grep -q "runtime lines: 0 (cap 150)" || fail "proof-only runtime count: $out"
echo "$out" | grep -q "proof lines: 400" || fail "proof-only proof count: $out"
echo "$out" | grep -q "evidence/MO-7/check-proof.md missing" || fail "proof-only missing state: $out"

branch big
seq 1 160 > coordinator/c.py
commit big
out=$(size) && fail "160 runtime lines passed"
echo "$out" | grep -q "over the cap: 160 runtime lines" || fail "cap message: $out"

branch edit
echo more >> tests/test_a.py
commit edit
out=$(size) && fail "edit of an existing test passed"
echo "$out" | grep -q "edited an existing proof or test: tests/test_a.py" || fail "edit message: $out"

branch editev
echo more >> evidence/MO-1/check-proof.md
commit editev
out=$(size) && fail "edit of an existing evidence proof passed"
echo "$out" | grep -q "edited an existing proof or test: evidence/MO-1/check-proof.md" || fail "evidence edit message: $out"

branch move
git mv coordinator/move_me.py coordinator/moved_me.py
commit move
out=$(size) || fail "pure rename refused: $out"
echo "$out" | grep -q "runtime lines: 0 (cap 150)" || fail "rename runtime count: $out"

branch nobase
git update-ref -d refs/remotes/origin/main
out=$(size) && fail "missing base ref passed"
echo "missing base ref exits non-zero: $out"
echo "ticket size proof: ok"
