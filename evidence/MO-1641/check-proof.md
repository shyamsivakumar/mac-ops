# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `364d48d26fb8e7cc35285e7341952de52ccae382`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 119

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 6148 -> 6463; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1781 tests ran (unittest exited 0, selftest exited 0) | 119.2 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 40.7 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.4 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-ndr8texe -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-ndr8texe/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.8 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/bin/queue_file.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/queue_file.py` | passed |  | 0.0 |
| python syntax: scripts/design_matrix.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' scripts/design_matrix.py` | passed |  | 0.0 |
| python syntax: tests/test_queue_file_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_queue_file_proof.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Gate finding 1

Issue #1641's Provides and acceptance text now match the recorded module-only recut. #1733 owns the ticket and lane_fix migration. #1642 owns the coordq, overnight, and supervisor migration.

- `python3 -m unittest tests.test_queue_file_proof tests.test_design_matrix tests.test_part_map` returned `Ran 11 tests` and `OK`.
- `python3 coordinator/bin/ticket preflight shyamsivakumar/mac-ops#1641 --pr 1725` reported scope, proof, and merge PASS after the issue update.
- `python3 scripts/mac_ops_fast_check.py --quick` passed. `python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1641/check-proof.md` passed again on `431a7384e78a7565b8a36c8616f58335d007118e` with 1781 unit tests and the overnight and installed selftests.
- The queue reference count was 26 on the merge base and 26 on the recut. `python3 scripts/design_matrix.py --frdp HEAD` reported 24 coupled cells above the diagonal.
