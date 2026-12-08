# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Python: `/usr/bin/python3`
Checked commit: `1385601abb78faff63221d452f46fbfeeb6fd682`
Working tree clean when the checks ran: yes
Run result: passed

Wall seconds: 76

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest, no live gh call or log row | `python3 -m unittest` | passed | gh-usage rows for mac-ops-test 0, skips.log lines 0, unchanged after the run; gh-usage lines in total 1454 -> 1503; unittest installed the fake `gh` and `t3mcp` itself; no call the fake `gh` refused; the isolation tests passed; 208 tests ran (unittest exited 0) | 72.8 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed v2 smoke | `installed_v2_smoke(ROOT)` | passed | exit 0, 5 v2 smoke checks PASS | 2.1 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/tools/ticket` | passed | 24 findings, all in the baseline | 0.3 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py coordinator/tools/core_gh.py coordinator/tools/core_gh_cli.py coordinator/tools/core_policy.py coordinator/tools/core_runner.py coordinator/tools/core_scheduler.py coordinator/tools/core_store.py` | passed | 7 modules, no issues | 0.7 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 2.7 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-AUVm5K/mac-ops-test/heavy-queue-tlc-vpzzh4a3 -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /Users/shyamsivakumar/.t3/userdata/antigravity-tmp/ac0a3dfd6ddd/run-AUVm5K/mac-ops-test/heavy-queue-tlc-vpzzh4a3/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 1.0 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.2 |
| python syntax: coordinator/evals/hillclimb/daily3.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/evals/hillclimb/daily3.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/alarms.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/alarms.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/answer_format.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/answer_format.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/claims.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/claims.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/close_check.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/close_check.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/coord_logs.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/coord_logs.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/core_gh.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/core_gh.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/core_gh_cli.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/core_gh_cli.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/core_policy.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/core_policy.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/core_runner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/core_runner.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/core_scheduler.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/core_scheduler.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/core_store.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/core_store.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/decision_queue.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/decision_queue.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/gate_bar.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/gate_bar.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/gate_policy.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/gate_policy.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/gate_reply.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/gate_reply.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/gh_gateway.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/gh_gateway.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/gh_isolation.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/gh_isolation.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/inbox.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/inbox.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/journal.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/journal.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/models.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/models.py` | passed |  | 0.1 |
| python syntax: coordinator/tools/orb_bridge.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/orb_bridge.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/orb_dispatch.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/orb_dispatch.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/pr_refs.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/pr_refs.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/prompt_paths.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/prompt_paths.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/proof_file.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/proof_file.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/proof_run.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/proof_run.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/queue_file.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/queue_file.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/quota.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/quota.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/route.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/route.py` | passed |  | 0.0 |
| python syntax: coordinator/tools/ticket | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/ticket` | passed |  | 0.1 |
| python syntax: coordinator/tools/tickets_config.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/tools/tickets_config.py` | passed |  | 0.0 |
| python syntax: coordinator/v2/start.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' coordinator/v2/start.py` | passed |  | 0.1 |
| python syntax: install_coordinator.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' install_coordinator.py` | passed |  | 0.1 |
| python syntax: scripts/gh-usage-report.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' scripts/gh-usage-report.py` | passed |  | 0.0 |
| python syntax: scripts/mac_ops_fast_check.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' scripts/mac_ops_fast_check.py` | passed |  | 0.1 |
| python syntax: scripts/worktree-cleaner/cleaner.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' scripts/worktree-cleaner/cleaner.py` | passed |  | 0.1 |
| python syntax: tests/__init__.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/__init__.py` | passed |  | 0.1 |
| python syntax: tests/case_alarm_heal_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/case_alarm_heal_proof.py` | passed |  | 0.1 |
| python syntax: tests/case_gh_read_helper_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/case_gh_read_helper_proof.py` | passed |  | 0.0 |
| python syntax: tests/case_journal.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/case_journal.py` | passed |  | 0.1 |
| python syntax: tests/case_journal_no_silent_drop.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/case_journal_no_silent_drop.py` | passed |  | 0.1 |
| python syntax: tests/case_ticket_preflight.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/case_ticket_preflight.py` | passed |  | 0.0 |
| python syntax: tests/case_ticket_section_headings.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/case_ticket_section_headings.py` | passed |  | 0.0 |
| python syntax: tests/case_tickets_config_loader_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/case_tickets_config_loader_proof.py` | passed |  | 0.0 |
| python syntax: tests/case_tickets_config_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/case_tickets_config_proof.py` | passed |  | 0.0 |
| python syntax: tests/history_store_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/history_store_proof.py` | passed |  | 0.1 |
| python syntax: tests/test_close_check_registry_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_close_check_registry_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_coordinator_cards_routing_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_coordinator_cards_routing_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_fast_check_quick.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_fast_check_quick.py` | passed |  | 0.0 |
| python syntax: tests/test_heavy_host_headroom.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_heavy_host_headroom.py` | passed |  | 0.1 |
| python syntax: tests/test_install_deny_rules.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_install_deny_rules.py` | passed |  | 0.1 |
| python syntax: tests/test_runner_stale_thread_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_runner_stale_thread_proof.py` | passed |  | 0.0 |
| python syntax: tests/test_session_traces.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_session_traces.py` | passed |  | 0.0 |
| python syntax: tests/test_tick_external_call_bounds.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_tick_external_call_bounds.py` | passed |  | 0.0 |
| python syntax: tests/test_ticket_text_blockers.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_ticket_text_blockers.py` | passed |  | 0.0 |
| python syntax: tests/test_v2_cutover_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_v2_cutover_proof.py` | passed |  | 0.1 |
| python syntax: tests/test_v2_fix_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_v2_fix_proof.py` | passed |  | 0.1 |
| python syntax: tests/test_v2_start_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_v2_start_proof.py` | passed |  | 0.1 |
| python syntax: tests/ticket_start_proof.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/ticket_start_proof.py` | passed |  | 0.1 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.
