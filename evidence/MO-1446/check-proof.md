# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Checked commit: `f8e977c47de7f31d2422412614b2f0d3a0856a97`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 111

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 17651 -> 17815; both entry points installed the fake `gh` and `t3mcp` themselves; no call the fake `gh` refused; the isolation tests passed; 1098 tests ran (unittest exited 0, selftest exited 0) | 110.7 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 100.3 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 72 findings, all in the baseline | 0.8 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 1.2 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.4 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-0pqySg/mac-ops-test/heavy-queue-tlc-_p95uxmn -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-0pqySg/mac-ops-test/heavy-queue-tlc-_p95uxmn/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.1 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.2 |
| python syntax: coordinator/bin/orb_bridge.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/orb_bridge.py` | passed |  | 0.0 |
| python syntax: coordinator/bin/orb_dispatch.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/bin/orb_dispatch.py` | passed |  | 0.0 |
| python syntax: coordinator/overnight/selftest.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/overnight/selftest.py` | passed |  | 0.1 |
| python syntax: tests/test_gate_reviewer_astra.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_gate_reviewer_astra.py` | passed |  | 0.0 |
| python syntax: tests/test_gate_reviewer_quota.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_gate_reviewer_quota.py` | passed |  | 0.0 |
| python syntax: tests/test_gatekeep_retry_limit.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_gatekeep_retry_limit.py` | passed |  | 0.0 |
| python syntax: tests/test_models_block_provider.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_models_block_provider.py` | passed |  | 0.0 |
| python syntax: tests/test_orb_amp_model_resolution_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_orb_amp_model_resolution_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_orb_bridge.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_orb_bridge.py` | passed |  | 0.0 |
| python syntax: tests/test_reviewer_vendor_split.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_reviewer_vendor_split.py` | passed |  | 0.0 |
| python syntax: tests/test_router_failfast_recovery_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_router_failfast_recovery_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_sol_gates_neon_chain_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_sol_gates_neon_chain_proof.py` | passed |  | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
