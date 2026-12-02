# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `c226d14e3b5be6487e4136b1c919b76c81b5afee`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 157

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 21011 -> 21188; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1473 tests ran (unittest exited 0, selftest exited 0) | 156.3 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 40.0 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 71 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.9 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.4 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-wq8afp67 -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-wq8afp67/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.7 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.2 |
| python syntax: coordinator/bin/proof_run.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/proof_run.py` | passed |  | 0.1 |
| python syntax: tests/test_revert_to_red_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_revert_to_red_proof.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Revert-to-red proof

The test file was copied over the detached origin/main checkout at `a518f2eebae55fdf513824a629e2509b44cdf94e`.
Only the new test file was copied. The command exited 1 after running eight
tests. The assertions caught the missing rejection, missing revert evidence
and missing builder instructions.

```sh
python3 -m unittest tests.test_revert_to_red_proof
```

```text
FAIL: test_builder_brief_requests_failure_paths_and_named_tests (tests.test_revert_to_red_proof.RevertToRedProof)
FAIL: test_legacy_proof_still_checks_a_changed_test (tests.test_revert_to_red_proof.RevertToRedProof)
FAIL: test_passes_when_one_changed_test_goes_red_at_the_merge_base (tests.test_revert_to_red_proof.RevertToRedProof)
FAIL: test_refuses_when_every_changed_test_still_passes (tests.test_revert_to_red_proof.RevertToRedProof)
FAIL: test_test_collection_error_counts_a_skip (tests.test_revert_to_red_proof.RevertToRedProof)
Ran 8 tests in 2.568s
FAILED (failures=5)
```

The same command exited 0 at `c226d14e3b5be6487e4136b1c919b76c81b5afee`.

```text
fixture PR with a regression test: green
revert_to_red 792cd142d7e2403007a37d4496e03be33b344db9: {"red": ["tests/test_regression.py"], "green": ["tests/test_control.py"], "skipped": []}
fixture PR with independent tests: unresolved
revert_to_red e245e9058a5d784a3133628b4230b46383dcd043: {"red": [], "green": ["tests/test_control.py", "tests/test_regression.py"], "skipped": []}
All changed tests passed with the code reverted.
Ran 8 tests in 5.169s
OK
```

Both fixture runs used real Git commits and a local PR ref. The passing case
verified that the source checkout still held the fixed value, stayed clean,
and had no extra registered worktree after the run.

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

## Preflight

`python3 coordinator/bin/ticket preflight shyamsivakumar/mac-ops#1561`
reported scope PASS, proof PASS and merge PASS on the checked commit.
