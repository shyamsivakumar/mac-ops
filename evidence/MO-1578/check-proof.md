# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `729ca0dc54ece952b85bcbe235c3291e508d03fc`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 139

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 21832 -> 22003; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1544 tests ran (unittest exited 0, selftest exited 0) | 139.2 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 39.9 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 71 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 0.7 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-kz93_seq -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-kz93_seq/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.9 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.4 |
| python syntax: install_coordinator.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' install_coordinator.py` | passed |  | 0.1 |
| python syntax: tests/test_install_coordinator.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_install_coordinator.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Installer regression

Run \`python3 -m unittest tests.test_install_coordinator.FastForwardBehindMain\`
with the new tests overlaid onto the unmodified installer from \`origin/main\`
(\`256b44563c11d3e8cb742c174423ef3d3030c80a\`). The test runner exited 1.
The two installation expectations failed with the original refusal text.
The edit during fetch also reported that text instead of the clean-checkout
refusal.

\`\`\`text
FAIL: test_install_fast_forwards_and_installs_from_the_fetched_commit (tests.test_install_coordinator.FastForwardBehindMain)
AssertionError: 1 != 0 : mac-ops: Installation requires HEAD matching fetched origin/main
Ran 8 tests in 2.612s
FAILED (failures=3)
\`\`\`

At \`f568f50e2bd4a8d4099d89aebd600a300c3bfbbe\`,
\`python3 -m unittest tests.test_install_coordinator.FastForwardBehindMain tests.test_frdp_baseline -v\`
exited 0 with \`Ran 12 tests in 8.050s\` and \`OK\`. That includes eight
installer cases and four FR/DP cases.

The fixture invokes \`install()\` against real temporary Git repositories and maps
its result to the CLI exit status. It writes one file and the installation receipt
into a temporary home. It supplies test versions of the file plan, launchd and
home checks. A fixture invocation before and after the change printed:

\`\`\`text
mac-ops: Installation requires HEAD matching fetched origin/main
HEAD before: 2b10377294654298ab438d9d85f9a4dca20106bd
HEAD after: 2b10377294654298ab438d9d85f9a4dca20106bd
origin/main: f305611c862014aff8978eafe22785fef55b445d
Installed payload: absent
Installer exit: 1
\`\`\`

\`\`\`text
HEAD before: 2b10377294654298ab438d9d85f9a4dca20106bd
Fast-forwarded main to f305611c862014aff8978eafe22785fef55b445d.
HEAD after: f305611c862014aff8978eafe22785fef55b445d
origin/main: f305611c862014aff8978eafe22785fef55b445d
Installed payload: after
Installer exit: 0
\`\`\`

The dry-run test asserts one notice on stderr, JSON on stdout, the original
HEAD, and an empty installation home. The refusal cases assert the existing
diagnostics. Both lock subcases assert that HEAD, checkout status, file
contents, and the installation home are preserved. The branch ref lock is
the case where Git checks out the target tree before it fails to update HEAD.

## Installer handoff regression

PR #1583 merged during the builder review. To reproduce the review finding,
we ran the new CLI test against the unchanged merged installer in
\`origin/main\` at \`02e9328d661c0950fec7d6ca6522d0865059ba55\`.

\`\`\`sh
python3 -m unittest tests.test_install_coordinator.FastForwardBehindMain.test_cli_uses_the_fetched_installer_when_its_source_changes
\`\`\`

\`\`\`text
FAIL: test_cli_uses_the_fetched_installer_when_its_source_changes (tests.test_install_coordinator.FastForwardBehindMain)
    self.assertFalse((self.home / ".coordinator/old-plan").exists())
AssertionError: True is not false
FAILED (failures=1)
\`\`\`

The command exited 1. Git had advanced, but the running process installed the
old plan. The test runs the real CLI against a temporary Git remote and
replaces only the install plan and live dependencies with fixtures.

On \`729ca0dc54ece952b85bcbe235c3291e508d03fc\`,
\`python3 -m unittest tests.test_install_coordinator.FastForwardBehindMain tests.test_frdp_baseline\`
exited 0 and printed \`Ran 13 tests in 9.004s\` and \`OK\`. The first run
exited 0, printed one fast-forward note, preserved \`--overwrite-local-mods\`,
installed only the fetched plan and recorded the fetched commit in the receipt.
