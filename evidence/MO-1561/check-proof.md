# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `8ab3e754488589cec38542d502ddbcbcd2116565`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 146

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 24761 -> 25015; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1477 tests ran (unittest exited 0, selftest exited 0) | 145.6 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 39.1 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 71 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 0.5 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-mtw_lv_y -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-mtw_lv_y/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.6 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.2 |
| python syntax: coordinator/bin/proof_run.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/proof_run.py` | passed |  | 0.1 |
| python syntax: tests/test_revert_to_red_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_revert_to_red_proof.py` | passed |  | 0.1 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Revert-to-red proof

The `tests.test_revert_to_red_proof` module was copied over the detached
PR merge base at `a518f2eebae55fdf513824a629e2509b44cdf94e`. It reached
the behavior assertions and exited 1.

```sh
python3 -m unittest tests.test_revert_to_red_proof
```

```text
Ran 12 tests in 3.558s
FAILED (failures=9)
```

The suite on the fixed code exited 0.

```text
fixture PR with changed test data: unresolved
revert_to_red bf60ae9213926d366294bf712339f9e00ebe2ca7: {"red": [], "green": ["tests/test_regression.py"], "skipped": []}
All changed tests passed with the code reverted.
new unittest module import: green
revert_to_red 43d2591718377682e3d431592b753dd93d26d79c: {"red": ["tests/test_regression.py"], "green": [], "skipped": []}
new overnight symbol import: green
revert_to_red c25f66543bcfa61c826124c8292aee1c2406c41c: {"red": ["coordinator/overnight/selftest.py"], "green": [], "skipped": []}
fixture PR with a regression test: green
revert_to_red c25f66543bcfa61c826124c8292aee1c2406c41c: {"red": ["tests/test_regression.py"], "green": ["tests/test_control.py"], "skipped": []}
fixture PR with independent tests: unresolved
revert_to_red d8b238a9ef54e64dbe9a89f9f45961ea20173450: {"red": [], "green": ["tests/test_control.py", "tests/test_regression.py"], "skipped": []}
All changed tests passed with the code reverted.
Ran 12 tests in 5.674s
OK
```

The fixtures used real Git commits and a local PR ref. The passing case
verified that the source checkout stayed clean and that Git registered no
extra worktree after the run.

## Gate finding on the reviewed head

Only the two new import cases were run against the reviewed implementation
`1eedbca61618ef16c248343caac761c2bad24a04`, with the new fixture tests in
place. Both assertions failed because the gate deferred an honest PR.

```sh
python3 -m unittest \
  tests.test_revert_to_red_proof.RevertToRedProof.test_new_module_import_is_red_only_on_the_merge_base \
  tests.test_revert_to_red_proof.RevertToRedProof.test_new_symbol_import_is_red_at_overnight_startup
```

```text
new unittest module import: deferred
revert_to_red 7e77c5681c139bc77097ed7222211786e22ea403: {"red": [], "green": [], "skipped": ["tests/test_regression.py"]}
new overnight symbol import: deferred
revert_to_red 7e77c5681c139bc77097ed7222211786e22ea403: {"red": [], "green": [], "skipped": ["coordinator/overnight/selftest.py"]}
Ran 2 tests in 1.108s
FAILED (failures=2)
```

The full test module still verifies that an import failure on the PR head
is skipped by `test_test_collection_error_counts_a_skip`.

## Independent review fixes

The reviewed commit `40097396a1d09ff97710fc6fbe27c55117583ed4`
let the independent fixture through when its test data was missing.

```text
fixture PR with changed test data: green
revert_to_red 228d3f9fccd04695b59b413a13a3893cbb755b59: {"red": ["tests/test_regression.py"], "green": [], "skipped": []}
```

The current receipt shows the same test staying green on the merge base
and Gatekeep refusing the fixture. The proof adds, modifies and removes
files under `tests/fixtures/`. The head and base overnight selftest
invocations each receive a 180-second budget. In the prior implementation,
a simulated 70 seconds for the head left 50 seconds for the base.

The builder brief test checks the checklist in the mac-ops context and
checks its absence in the digitized/Concerning context.

## Failure paths tested

- A PR head moves during fetch. `test_head_moved_during_fetch_counts_a_skip`
  records one retry without a proof result.
- The journal file is unreadable. `test_unreadable_journal_counts_a_skip`
  records one retry and captures the read error.
- A test module fails to load. `test_test_collection_error_counts_a_skip`
  records one retry and names the skipped test.
- Two changed test files return different outcomes.
  `test_passes_when_one_changed_test_goes_red_at_the_merge_base` names both
  outcomes. `test_refuses_when_every_changed_test_still_passes` confirms both
  names appear in the refusal.
- The builder thread read is deferred. An isolated `python3` fixture reused
  `GatekeepQueueTest.run_gatekeep` with `read_builder_thread` raising
  `BuilderReadDeferred`. It printed `fixture thread unreadable: skips=1 queued_gates=0`.
- `test_no_changed_test_keeps_existing_proof` verifies the existing green
  proof when the diff has no runnable tests. The builder brief assertion
  checks the exact section name and the instruction to name the test.
