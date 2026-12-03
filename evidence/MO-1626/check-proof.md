# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `e74847b6279b56dd042c3bb2a0950d5a66258d65`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 98

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 5434 -> 5576; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1689 tests ran (unittest exited 0, selftest exited 0) | 97.8 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 39.1 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.1 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.1 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-cgum60h6 -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-cgum60h6/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.6 |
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

- The base is `826d99f779810474a4f87278fa640d428471caf2`. M0 (#1667) and M13 (#1671) are ancestors. The part-map test requires the two new modules to have default owners. The one-line Dispatch ownership update and regenerated map are the companion changes authorized when this attempt resumed. The generated Route row also gains Recover, an existing source edge.
- A shadow job accepts one prompt at an immutable head. The port supports follow-up when an adapter implements it. The adapter uses the existing detached worktree helper and an isolated journal stores completion records. The journal's inbox hook must be off.
- The trusted caller must attest that the supplied isolated login can use its included subscription alone. Codex CLI usage reported a nonzero credit balance. Claude reported a Max subscription but the usage probes did not attest that paid usage credits are disabled. No model request was made to determine eligibility.
- The pinned npm adapter is `pi-acp@0.0.35`. It answered ACP initialization with version 1 and returned `-32603` for session creation without credentials. The probe submitted no prompt. An authenticated pi session remains UNVERIFIED.
- The M0 meter's frozen gate seam has 85 merged changes, 72 touching two or more functional requirements (84.71%). The 20 changes required to evaluate the post-merge threshold have yet to land, so the kill criteria are UNVERIFIED.

### Proof

- `python3 -m unittest tests.test_runner_port_shadow_gate` on base `826d99f7` exited 1 with `ModuleNotFoundError: No module named 'tests.test_runner_port_shadow_gate'`. The same proof on the source commit exited 0 with `Ran 1 test` and `OK`.
- `python3 -m unittest tests.test_runner_port_shadow_gate tests.test_part_map` reported `Ran 4 tests`, `OK`, and `part map: 15 parts, 73 files, 0 unowned, callers match the graph`.
- `rg -ni 't3_thread_|t3mcp|threadId|ORB_DISPATCH|\b(codex|claude|pi|amp)\b' coordinator/bin/runner.py` exited 1 with zero matches. The file is absent on the base. The existing live launch sites are outside M19.
- `python3 scripts/design_matrix.py --frdp HEAD` in clean base and code checkouts produced identical reported cells and sites. The Dispatch to Journal cell is already present at `coordinator/bin/coordq:30`. This slice adds a shadow writer within Dispatch and does not remove a live caller.
- `python3 scripts/locality.py --squash-only --seam cmd_gatekeep,gate_candidates,build_gate_brief,gate_request,drain,gate_policy.py 9f6f73a1ec12969d0feec29287ad4edd633d8ce2..826d99f7` reported `code_prs=85`, `multi_fr_prs=72`, `multi_fr_pct=84.71`. The selector `runner.py,cli_runner.py` has zero merged matches before this change. The same 20-merge measurement is UNVERIFIED until it can be taken.
- `env PYTHONPATH=. python3 -u /private/tmp/mo1626.GUL74KsP/probe.py` exercised the port with 20 isolated processes. The harness selected 12 PASS and 8 FAIL heads from the journal, checked out each recorded SHA, and verified a tracked Python file's Git blob digest in the child. The test populated dummy credential variables on the host and asserted they were absent from each child. Each child printed a timestamp immediately before exit. The harness checked the matching journal row and then replayed intake to check for duplicates.

```text
Offline process starts: {'codex': 10, 'claude': 10}
Offline job_ended: rows=20 lost=0 duplicates=0
Max exit marker to journal: 1.120 s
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
| #1676 | `eea68b2b82b095cac3818392f95059efede03284` | codex stub | PASS | 0.713 |
| #1675 | `ead352dc9f3c679e7b49c92821283d103729ca8d` | claude stub | PASS | 0.200 |
| #1674 | `37315c81a2379146a9e561f0e8f81b7820443383` | codex stub | PASS | 1.120 |
| #1671 | `f9adca7af7890798cbd8d8a1dc1c72b3c2ccc961` | claude stub | PASS | 0.502 |
| #1667 | `c2120323d14c19a3c835f9615676325b2735bfdb` | codex stub | PASS | 0.627 |
| #1615 | `e8a4f2abf1af9d875ffffdac82047393f6d76067` | claude stub | PASS | 0.737 |
| #1610 | `8fc8c95edb346360af16a71d02959bbd4a389919` | codex stub | PASS | 0.667 |
| #1609 | `869b2ee41a171bf005793d530f457f77689722dc` | claude stub | PASS | 0.806 |
| #1608 | `302503b586882fd8202d56320a9777a1bc2e5013` | codex stub | PASS | 0.742 |
| #1606 | `513dc8e32cf644e94e51b07d4d3acb85f05097ed` | claude stub | PASS | 0.701 |
| #1600 | `110ca930a2f798730962daef24ca5ce843acd4b0` | codex stub | PASS | 0.806 |
| #1598 | `a7072ee6ea5f5ccd9b237b1da23b745cacec1345` | claude stub | PASS | 0.741 |
| #1572 | `1cde42f519a413fc91c35f596d9affd8293cc1cb` | codex stub | FAIL | 0.653 |
| #1565 | `1eedbca61618ef16c248343caac761c2bad24a04` | claude stub | FAIL | 0.795 |
| #1564 | `2a5e1a01decd9fc3e87dfb7aad0f48d18eb7c97f` | codex stub | FAIL | 0.729 |
| #1557 | `c448a8f99325c3b9e09c3089f00703835c870039` | claude stub | FAIL | 0.624 |
| #1544 | `5db4e99690de6fb7640648b81dacb7ff2407b26f` | codex stub | FAIL | 0.769 |
| #1531 | `27ef552e368d4a6ed699a0120570cfda3567d15c` | claude stub | FAIL | 0.705 |
| #1529 | `b11296bde3d7e11c34ebbb39f0155962c1d9e2aa` | codex stub | FAIL | 0.393 |
| #1538 | `0e2e2df646ee72ebb45d8b204c09622a8223b285` | claude stub | FAIL | 0.274 |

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

The source commit adds the two runner modules, the new requested test and the ownership repair. The repair adds default owners in `policy/fr_dp.json` and regenerates `coordinator/PARTS.md`. The strict issue-body preflight reports both companion files as outside the original four paths. The installed size tool also counts the test and ownership policy as code files. The scope and size results are separate from the fast-check result.
