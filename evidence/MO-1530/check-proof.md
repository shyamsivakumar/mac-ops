# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Checked commit: `17f3c008e8ec322e2940a96cf7e4b5e365dc30e5`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 133

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 2556 -> 2682; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1385 tests ran (unittest exited 0, selftest exited 0) | 132.2 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 38.4 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 72 findings, all in the baseline | 0.3 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 0.9 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.7 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-vqsuwl2j -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-vqsuwl2j/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.1 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.4 |
| python syntax: coordinator/bin/route.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/route.py` | passed |  | 0.0 |
| python syntax: tests/test_capacity_15_agents.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_capacity_15_agents.py` | passed |  | 0.0 |
| python syntax: tests/test_coordinator_picks_model_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_coordinator_picks_model_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_coordq_dynamic_load_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_coordq_dynamic_load_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_coordq_rate_limit.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_coordq_rate_limit.py` | passed |  | 0.0 |
| python syntax: tests/test_gate_reviewer_astra.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_gate_reviewer_astra.py` | passed |  | 0.0 |
| python syntax: tests/test_gate_reviewer_quota.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_gate_reviewer_quota.py` | passed |  | 0.0 |
| python syntax: tests/test_models_block_provider.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_models_block_provider.py` | passed |  | 0.0 |
| python syntax: tests/test_orb_amp_model_resolution_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_orb_amp_model_resolution_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_reviewer_vendor_split.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_reviewer_vendor_split.py` | passed |  | 0.0 |
| python syntax: tests/test_route_never_breaks_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_route_never_breaks_proof.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
