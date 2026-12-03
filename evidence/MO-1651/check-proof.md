# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `6099c9bf3b295bb6c7f6ebc0c9a379bd4539dbae`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 163

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 1994 -> 2401; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1763 tests ran (unittest exited 0, selftest exited 0) | 162.5 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 42.6 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.5 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.8 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.2 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-k31psahh -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-k31psahh/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.3 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/bin/orb_dispatch.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/orb_dispatch.py` | passed |  | 0.1 |
| python syntax: evidence/MO-1651/runner_launch_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' evidence/MO-1651/runner_launch_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_coordq_runner_launch.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_coordq_runner_launch.py` | passed |  | 0.1 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Acceptance evidence

- `python3 -m unittest tests.test_coordq_runner_launch` on origin/main `9caa6531` exited 1 with `ModuleNotFoundError`. With the same test entry point and fixture copied into a detached checkout at that commit, it exited 1 with `AttributeError: type object 'LiveRunner' has no attribute 'start'`. The final fixture also exited 1 on the first PR head `7be9685e` with a reservation `KeyError`. On the checked commit it reported `Ran 4 tests`, `OK` and `Identical launch and send payloads. 2 expected launch job_ended rows, 2 recorded, 0 lost, 0 duplicates.`
- The fixture compares serialized payloads for two launches and a follow-up in the same queue item with the flag off and on. It turns the flag off between steps, retires a later reservation while the queue lock is released, fails the first completion writes, and verifies that each launch completion is recorded once. Missing, invalid JSON and a string flag use legacy dispatch.
- The refusal and timeout fixtures preserve the follow-up request through rollback to legacy dispatch. A standalone follow-up with two HTTP 429 replies before success produced `failed, failed, finished` on the first PR head and no independent job rows on the checked commit. Three lost replies left one orphan on the first PR head and zero on the checked commit. An exhausted send retains the existing queue failure receipt.
- `python3 scripts/design_matrix.py --frdp <ref>` reported 24 above-diagonal cells at the base and repaired source `40c7434e`. Gate to Dispatch runs from `coordq:4088` to `coordq:4105`, Dispatch to Intake from `coordq:2266` to `coordq:2283`, and Dispatch to Journal stays at `coordq:30`.
- `git grep -noIE` over `coordinator/bin` and `coordinator/overnight`, excluding `t3_runner.py`, `amp_runner.py`, `cli_runner.py` and `orb_dispatch.py`, counted matches for `t3_thread_|t3mcp|threadId|ORB_DISPATCH|['"]T-|codex exec|claude -p|pi -p`. The base and repaired source have 21 core files and 468 to 466 matches. Historical `40f59c51` has 21 files and 451 matches with this pattern. The original pattern behind 453 is UNVERIFIED.
- `python3 scripts/locality.py --squash-only --seam call,t3_call,_drain_loop,t3_runner.py,runner.py,cli_runner.py,orb_dispatch.py 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..<ref>` reported 18 of 30 PRs touching multiple FRs (60%) at the base and repaired source `40c7434e`. The next 20 merged seam PRs and live cutover are UNVERIFIED.

- `git diff --exit-code 40c7434e 6099c9b -- coordinator/bin/coordq coordinator/bin/orb_dispatch.py evidence/MO-1651/runner_launch_proof.py tests/test_coordq_runner_launch.py` exited 0. The measured source and fixture match the checked commit.
