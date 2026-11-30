# MO-1296 runs

The one probe, run against two checkouts. `evidence/MO-1296/proof.py` takes a
repository root, so the same file answers for `origin/main` (before) and for
the branch (after).

## Before: `origin/main` at `dd8f2336`

```
$ timeout 120 python3 evidence/MO-1296/proof.py /tmp/mo1296-base.NQ7kp4/base
root: /private/tmp/mo1296-base.NQ7kp4/base
prompt change, dry run: DRY hold #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
loop code, dry run: DRY hold #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
mixed skill + loop code scans as: hold
mixed skill + loop code, dry run: DRY hold #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
loop code, no release label: skip #544: gate PASS, loop code change, Shyam merges
  board item: prompt-merge-MO-544
  journal: merge_held {'reason': 'loop code hold'}
loop code, merge:human-ok label: DRY merge #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
prompt gate brief heading: MO-543 review only · #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
prompt gate brief orders the merge: False
prompt gate brief says never auto-merges: True
```

## After: this branch

```
$ timeout 120 python3 evidence/MO-1296/proof.py .
root: /Users/shyamsivakumar/.t3/worktrees/mac-ops/t3-06835dcd-b6cad739f90219d3
prompt change, dry run: DRY merge #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
loop code, dry run: DRY hold #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
mixed skill + loop code scans as: loop_hold
mixed skill + loop code, dry run: DRY hold #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
loop code, no release label: skip #544: gate PASS, loop code change, Shyam merges
  board item: prompt-merge-MO-544
  journal: merge_held {'reason': 'loop code hold'}
loop code, merge:human-ok label: DRY merge #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
prompt merge journal: [('merged', {'thread': 'gate', 'base': 'main', 'landed_base': 'main', 'prompt': True})]
prompt gate brief heading: MO-543 review and merge This pull request's task is prompt, skill or playbook text. · #544 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
prompt gate brief orders the merge: True
prompt gate brief says never auto-merges: False
```

The lines that change are the prompt change's: a hold becomes a merge, and
the brief's "review only ... never auto-merges" becomes "review and merge"
with the ordinary merge order. The mixed list scans as `hold` before and
`loop_hold` after, because before the change a patch that carried loop code
alongside a skill edit read as prompt text and would now merge, which is the
one direction the hold exists to stop. Every loop-code line is the same on
both sides.

## The red signature is gone

```
$ grep -rn "prompt change, Shyam merges" --include=*.py --include=*.md .
(no output outside evidence/MO-849/runs.md, a past run log)
```

## `python3 coordinator/overnight/selftest.py` fails on `no-parking`, before and after

The eval `no-parking` patches `builtins.open` to raise, so it fails on this
host where the mac-ops coordinator is installed: `lane.act_on_pr` reaches
`prereview_findings`, which reads the live
`~/Code/coordinator/queue/dispatch-receipts.json`, and then `journal.emit`,
which reads the installation receipt. Neither file is in the checkout, so the
eval is host-dependent, not branch-dependent:

```
$ git worktree add --detach /tmp/mo1296-base.NQ7kp4/base origin/main
$ cd /tmp/mo1296-base.NQ7kp4/base && timeout 300 python3 coordinator/overnight/selftest.py | grep '^FAIL'
FAIL no-parking: live filesystem forbidden
```

It fails the same way at this branch's base commit `289e1600` and on the
branch. The registered runner, `python3 coordinator/overnight/overnight
selftest`, passes in all three: it is what the fast check runs, and it
isolates the live state.
