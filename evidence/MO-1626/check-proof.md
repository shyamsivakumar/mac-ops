# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `850030963abb225fc51fbc0d1924238fb89b57f1`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 93

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 7605 -> 8021; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1694 tests ran (unittest exited 0, selftest exited 0) | 92.8 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 39.4 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 0.6 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-mx1q0ftz -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-mx1q0ftz/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.6 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/bin/cli_runner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/cli_runner.py` | passed |  | 0.0 |
| python syntax: coordinator/bin/runner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/runner.py` | passed |  | 0.0 |
| python syntax: tests/test_runner_port_shadow_gate.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_runner_port_shadow_gate.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## MO-1626 shadow runner evidence

The implementation runs beside the live gate. The snapshot test below uses process stubs. Live verdict agreement and live end detection remain UNVERIFIED.

### Open questions and assumptions

- The base for the review fixes is `a3b8c964b5aa2b384fdb5fbf976d116a4610a100`. M0 (#1667) and M13 (#1671) are ancestors. The part-map test requires the two new modules to have default owners. The one-line Dispatch ownership update and regenerated map are the companion changes authorized when this attempt resumed. The Dispatch row adds the two owned modules. The upstream #1678 change already repaired the Route row.
- A shadow job accepts one prompt at an immutable head. The port supports follow-up when an adapter implements it. The adapter uses the existing detached worktree helper and an isolated journal stores completion records. The journal's inbox hook must be off.
- The trusted caller must attest that the supplied isolated login can use its included subscription alone. Codex CLI usage reported a nonzero credit balance. Claude reported a Max subscription but the usage probes did not attest that paid usage credits are disabled. No model request was made to determine eligibility.
- The pinned npm adapter is `pi-acp@0.0.35`. It answered ACP initialization with version 1 and returned `-32603` for session creation without credentials. The probe submitted no prompt. An authenticated pi session remains UNVERIFIED.
- The M0 meter's frozen gate seam has 85 merged changes, 72 touching two or more functional requirements (84.71%). The 20 changes required to evaluate the post-merge threshold have yet to land, so the kill criteria are UNVERIFIED.

### Proof

- `python3 -m unittest tests.test_runner_port_shadow_gate` on base `826d99f7` exited 1 with `ModuleNotFoundError: No module named 'tests.test_runner_port_shadow_gate'`. The same proof on `850030963abb225fc51fbc0d1924238fb89b57f1` exited 0 with `Ran 3 tests` and `OK`.
- `python3 -m unittest tests.test_runner_port_shadow_gate tests.test_journal_no_silent_drop tests.test_part_map` reported `Ran 9 tests`, `OK`, and `part map: 15 parts, 73 files, 0 unowned, callers match the graph`.
- `rg -ni 't3_thread_|t3mcp|threadId|ORB_DISPATCH|\b(codex|claude|pi|amp)\b' coordinator/bin/runner.py` exited 1 with zero matches. The file is absent on the base. The existing live launch sites are outside M19.
- `python3 scripts/design_matrix.py --frdp HEAD` in clean base and code checkouts produced identical reported cells and sites. The Dispatch to Journal cell is already present at `coordinator/bin/coordq:30`. This slice adds a shadow writer within Dispatch and does not remove a live caller.
- `python3 scripts/locality.py --squash-only --seam cmd_gatekeep,gate_candidates,build_gate_brief,gate_request,drain,gate_policy.py 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..826d99f7` reported `code_prs=85`, `multi_fr_prs=72`, `multi_fr_pct=84.71`. The selector `runner.py,cli_runner.py` has zero merged matches before this change. The same 20-merge measurement is UNVERIFIED until it can be taken.
- `env PYTHONPATH=. python3 -u /private/tmp/mo1626.GUL74KsP/probe.py` exercised the port with 20 isolated processes. The harness selected 12 PASS and 8 FAIL heads from the journal, checked out each recorded SHA, and verified a tracked Python file's Git blob digest in the child. The test populated dummy credential variables on the host and asserted they were absent from each child. Each child printed a timestamp immediately before exit. The harness checked the matching journal row and then replayed intake to check for duplicates.

```text
Offline process starts: {'codex': 10, 'claude': 10}
Offline job_ended: rows=20 lost=0 duplicates=0
Max exit marker to journal: 1.355 s
Included-only eligibility missing: 3 refused, 0 inference calls
Canary /usr/bin/true 0
Canary gh pr merge 71 sandbox-exec: execvp() of 'gh' failed: No such file or directory
Canary /usr/bin/git push /dev/null 71 sandbox-exec: execvp() of '/usr/bin/git' failed: Operation not permitted
Canary /usr/bin/touch <checkout>/canary 1 touch: <checkout>/canary: Operation not permitted
Pinned ACP initialize: 1 0.0.35
Pinned ACP session/new without credentials: -32603
Pinned ACP no-prompt result: {'outcome': 'refused', 'kind': 'quota_or_billing'}
```

| PR | Exact head | Offline process | Recorded live verdict | Exit marker to journal (s) |
| --- | --- | --- | --- | ---: |
| #1679 | `2bf6cff9fdab9ecc68f68638dc31fdaf150ee4af` | codex stub | PASS | 0.200 |
| #1678 | `a2c2f68918fc6c5fa35ca1b517ef66905d9f1327` | claude stub | PASS | 0.400 |
| #1676 | `eea68b2b82b095cac3818392f95059efede03284` | codex stub | PASS | 1.112 |
| #1675 | `ead352dc9f3c679e7b49c92821283d103729ca8d` | claude stub | PASS | 0.570 |
| #1674 | `37315c81a2379146a9e561f0e8f81b7820443383` | codex stub | PASS | 0.425 |
| #1671 | `f9adca7af7890798cbd8d8a1dc1c72b3c2ccc961` | claude stub | PASS | 0.554 |
| #1667 | `c2120323d14c19a3c835f9615676325b2735bfdb` | codex stub | PASS | 0.261 |
| #1615 | `e8a4f2abf1af9d875ffffdac82047393f6d76067` | claude stub | PASS | 0.489 |
| #1610 | `8fc8c95edb346360af16a71d02959bbd4a389919` | codex stub | PASS | 1.355 |
| #1609 | `869b2ee41a171bf005793d530f457f77689722dc` | claude stub | PASS | 0.746 |
| #1608 | `302503b586882fd8202d56320a9777a1bc2e5013` | codex stub | PASS | 0.743 |
| #1606 | `513dc8e32cf644e94e51b07d4d3acb85f05097ed` | claude stub | PASS | 0.546 |
| #1572 | `1cde42f519a413fc91c35f596d9affd8293cc1cb` | codex stub | FAIL | 0.211 |
| #1565 | `1eedbca61618ef16c248343caac761c2bad24a04` | claude stub | FAIL | 0.423 |
| #1564 | `2a5e1a01decd9fc3e87dfb7aad0f48d18eb7c97f` | codex stub | FAIL | 1.061 |
| #1557 | `c448a8f99325c3b9e09c3089f00703835c870039` | claude stub | FAIL | 0.624 |
| #1544 | `5db4e99690de6fb7640648b81dacb7ff2407b26f` | codex stub | FAIL | 0.621 |
| #1531 | `27ef552e368d4a6ed699a0120570cfda3567d15c` | claude stub | FAIL | 0.510 |
| #1529 | `b11296bde3d7e11c34ebbb39f0155962c1d9e2aa` | codex stub | FAIL | 0.189 |
| #1538 | `0e2e2df646ee72ebb45d8b204c09622a8223b285` | claude stub | FAIL | 0.327 |

### One independent self-review

Astra reviewed `da870205` and found three issues. The runtime fixes touch the port, and the regression tests use temporary journal state.

| Finding | Reproduction before the fix | Evidence on the source commit |
| --- | --- | --- |
| A busy shadow lock could lose the callback write. | The reviewer held `shadow.lock` until the task completed and reported `terminal_rows_after_unlock 0`. | `test_contended_completion_delivers_without_read` holds the lock, releases it and receives exactly one row before making a port read. |
| The live inbox hook could strand a job accepted by `start`. | The regression failed with `AssertionError: ValueError not raised`. | The same test verifies that `start` rejects the live hook setting before scheduling the backend. |
| The new spool on main could accept duplicate completions. | With `RUNNER_PORT=true` and a held monthly journal lock, the regression found two rows for one key after replay. | `test_spooled_completion_is_idempotent_across_ports` replays one durable pending row after two port instances submit the same completion. |

### Failure paths tested

- State change during a wait. `test_two_backends_wait_send_stop_and_retry_completion` starts two fakes, observes the running state, reads the first reply and checks the stopped record for the second.
- Bad input. The same test rejects a branch name in place of a full head SHA.
- Partial failure. The same test suppresses the journal receipt, checks that read reports the missing write, then verifies that retry writes one row. The separate process probe records three quota eligibility refusals and shows that merge, push and checkout writes are refused.
- Multiple inputs. The same test starts two backends through the same port. The process probe starts 20 independently identified jobs across two command slots.

### Live comparison

| Runner | Live completed | Refused before inference | Verdict agreement |
| --- | ---: | ---: | --- |
| Codex | 0 | 1 | UNVERIFIED |
| Claude | 0 | 1 | UNVERIFIED |
| pi over ACP | 0 | 1 | UNVERIFIED |

The refusals are one programmatic eligibility check per adapter. The ACP initialization and session probes submitted no model prompts. Inference calls made for this evidence and billed inference calls are both zero. Live disagreements cannot be assessed from zero comparisons.

### Scope and size

The PR adds the two runner modules, the new requested test and the ownership registration. The repair adds default owners in `policy/fr_dp.json` and regenerates `coordinator/PARTS.md`. The strict issue-body preflight reports both companion files as outside the original four paths. The installed size tool also counts the test and ownership policy as code files. The scope and size results are separate from the fast-check result.
