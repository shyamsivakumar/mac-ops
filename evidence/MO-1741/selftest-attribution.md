# Historical selftest attribution

On `0cdb2c4e3679ab40fd8c9bc7dc3e14fbd47a42d3`, with the new test file
overlaid in a detached worktree:

```text
$ python3 -m unittest tests.test_tick_health
AttributeError: module 'tick_health' has no attribute 'attribute_selftest_failure'
FAILED (errors=3)
```

On the change:

```text
$ python3 -m unittest tests.test_tick_health tests.test_post_merge_heal
Ran 7 tests
OK
```

The regression fixture creates two real merges. It replays the named
failure on each revision in an isolated process and identifies the
older merge. A different failure for the same case and an unreadable
case leave attribution unset. The write-denial fixture verifies that
the replay cannot create a file outside its scratch directory.

The runtime reads up to four commits after the last known green
revision and walks them newest first. It accepts a target only when
the same observed failure reproduces up to a passing predecessor.
The caller must supply the installed revision and the exact observed
failure line. This slice implements the replay and attribution step.

`python3 evidence/MO-1741/replay_probe.py` uses the repo's actual
`overnight selftest` from the checked revision. The selected case
`journal-migration` reported PASS. The sandboxed suite also reported
`FAIL watchdog` and `FAIL close-evidence` with 36 passing cases.
Those results leave the full historical suite and attribution for
those cases unverified.

The scheduled tick caller, flag, and live revert are unverified.
