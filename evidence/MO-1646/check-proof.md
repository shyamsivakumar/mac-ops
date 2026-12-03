# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `45f9a0b3c0d86591c34740d8c50dfcb42c7f6d7c`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 174

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 12550 -> 13193; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1788 tests ran (unittest exited 0, selftest exited 0) | 173.7 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.2 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 41.1 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 70 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.1 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-hwk7vfsz -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-hwk7vfsz/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.9 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: coordinator/bin/request_id.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/request_id.py` | passed |  | 0.0 |
| python syntax: scripts/design_matrix.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' scripts/design_matrix.py` | passed |  | 0.0 |
| python syntax: tests/test_request_id_grammar.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_request_id_grammar.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## Scope refusal reproduction

In a detached checkout of `bf92d7b8564c3de18788cda3be851e715ddfc0d3`, restore each registration file individually from `977294e1744c5de0d6f3885b4cc7e5ce223be837` with `git show <base>:<path>`. Restore the candidate file after each run.

- Restore `scripts/design_matrix.py` and run `python3 -m unittest tests.test_design_matrix.DesignMatrixTests.test_baseline_can_only_shrink`. Exit 1 with `import coordinator/bin/coordq -> coordinator/bin/request_id.py`.
- Restore `policy/fr_dp.json` and run `python3 scripts/part_map_check.py`. Exit 1 with `part map: no part owns: coordinator/bin/request_id.py`.
- Restore `coordinator/PARTS.md` and run `python3 scripts/part_map_check.py`. Exit 1 with `part map: coordinator/PARTS.md differs from source; regenerate with --print`.

With all three registrations present, `python3 -m unittest tests.test_request_id_grammar tests.test_design_matrix tests.test_part_map` exits 0 with `Ran 8 tests`, `OK`, and `part map: 15 parts, 77 files, 0 unowned, callers match the graph`.
