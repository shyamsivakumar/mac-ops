# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `e45a892ac9aff9ac1c356957ab7db6bab58ec805`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 115

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 7181 -> 7485; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1779 tests ran (unittest exited 0, selftest exited 0) | 114.3 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 40.9 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.2 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-5_cgnv3j -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-5_cgnv3j/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.9 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/overnight/lane_driver.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/overnight/lane_driver.py` | passed |  | 0.1 |
| python syntax: coordinator/overnight/overnight | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/overnight/overnight` | passed |  | 0.1 |
| python syntax: evidence/MO-1653/shift_runner_reads_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1653/shift_runner_reads_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_shift_runner_reads.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_shift_runner_reads.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Acceptance evidence

- `python3 -m unittest tests.test_shift_runner_reads` failed at base `b9f5988c` with `ModuleNotFoundError`. With the same proof laid down at that base, it failed with `AssertionError: 0 != 5` because five expected live runner reads never reached the port. On the checked runtime code it reported `Ran 5 tests`, `OK`, and `job_ended: 2 expected, 2 recorded, 0 lost, 0 duplicates`.
- The replay compares the transport payloads with the flag enabled, disabled, missing, and unreadable. It covers existing handles, the latest run, exact-head PASS, an archived Orb gate reply, and a prepared send. It simulates an unavailable read and one rejected completion write, then recovers both expected rows after the flag switches off.
- `python3 scripts/design_matrix.py --frdp <ref>` reported 24 above-diagonal cells at base and candidate. The first Drive to Dispatch witness stayed at `coordinator/overnight/lane_driver.py:33`. The first Schedule to Dispatch witness stayed at `coordinator/overnight/overnight:171`.
- `python3 scripts/locality.py --squash-only --seam read_live_threads,read_gate_report,t3,read_thread 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..<ref>` counted 9 merged PRs at both refs. 7 touched multiple FRs (77.78%), the median was 3 FRs, and 2 touched coordq. The next 20 merged seam PRs and live flag activation are UNVERIFIED.
