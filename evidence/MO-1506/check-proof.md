# Check proof

Command: `python3 scripts/mac_ops_fast_check.py`
Host: Shyams-M4.local
Checked commit: `1cf36d02844daf5f0ddc646f1c150564022455d5`
Working tree clean when the checks ran: yes
Run result: failed

Wall seconds: 75

| Check | Command | Result | Detail | Seconds |
| --- | --- | --- | --- | --- |
| test isolation: unittest + overnight selftest, no live gh call or log row | `python3 -m unittest; python3 coordinator/overnight/overnight selftest` | failed | the unittest suite is red (exited 1): ERROR: test_orb_bridge_router_chain_skips_cooled_exhausts_cleanly_and_uses_fix_list (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_amp_and_t3_launch_kinds (tests.test_attempt_every_launch_proof.AttemptEveryLaunchProof) | FAIL: test_cooling_all_amp_models_still_queues_at_enqueue_and_defers_at_drain (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_handle_build_launch_failure_picks_amp_model_on_orb_repo (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_orb_fix_rebalance_skips_cursor_and_carbon (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_orb_risky_rebalance_skips_neon_and_cursor (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_orb_standard_with_model_and_rebalance_skip_non_amp_and_reroute_explicit_cursor (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_renamed_repo_uses_live_project_identity_and_lookup_failure_defers (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_running_orb_threads_count_toward_model_capacity_across_drains (tests.test_orb_amp_model_resolution_proof.OrbAmpModelResolutionTests) | FAIL: test_orb_repository_does_not_consult_local_live_threads (tests.test_orb_parallel_dispatch.OrbParallelDispatchTests) | 75.3 |
| lane selection | `python3 scripts/mac_ops_fast_check.py --lane-selection` | passed |  | 0.1 |
| installed selftest | `installed_selftest(ROOT)` | passed | exit 0, 38 PASS | 37.2 |
| ruff F,B | `uvx ruff@0.14.0 check --select F,B --output-format json --extend-exclude 'evals/harbor/tasks/*/tests/files' . coordinator/overnight/overnight coordinator/bin/coord-watch coordinator/bin/scorecard coordinator/pi/bin/coord-tick` | passed | 72 findings, all in the baseline | 0.2 |
| mypy | `uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 board_resources.py` | passed | 1 modules, no issues | 0.6 |
| finding rules | `check_finding_rules(changed files)` | passed |  | 0.1 |
| TLC heavy queue model | `/opt/homebrew/opt/openjdk@17/bin/java -Xmx128m -Djava.io.tmpdir=/private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-fj7g05xp -cp /Users/shyamsivakumar/Code/llmwiki/runtime/tla/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE -metadir /private/var/folders/d3/kwh8z2bj1rlgy6ld9fcpnpk00000gn/T/mac-ops-test/heavy-queue-tlc-fj7g05xp/states -config HeavyQueue.cfg HeavyQueue.tla` | passed |  | 0.7 |
| heavy help | `python3 heavy.py --help` | passed |  | 0.3 |
| python syntax: scripts/design_matrix.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' scripts/design_matrix.py` | not run | an earlier check failed | 0.0 |
| python syntax: tests/test_design_matrix.py | `python3 -c 'import ast,sys;[ast.parse(open(f,'"'"'rb'"'"').read(),f) for f in sys.argv[1:]]' tests/test_design_matrix.py` | not run | an earlier check failed | 0.0 |

A result is `passed`, `failed` or `not run`. The checks run at once, so a
failed check does not stop the others. A tool that is not on this machine
is recorded as `not run` too, and leaves the run incomplete: the run is
then not a pass.

## MO-1506 focused proof

`python3 -m unittest tests.test_design_matrix` exited 1 on `origin/main` at
`39bd25309aaf7b5e75ab4502ae3ec87988ff89db` with
`ModuleNotFoundError: No module named 'tests.test_design_matrix'`. It ran 1
test and exited 0 on the branch. The scan of the same main commit matched all
36 baseline entries, including 9 decisions board writers and 5 T3 launch paths.

I ran the same command in a disposable checkout after adding an import and a
subprocess call to `lane_driver` in `journal.py`, plus a new module that wrote
`decisions.json` with `Path.write_text` and `queue.json` with `open(mode="w")`.
It exited 1 with these new violations:

```text
import coordinator/bin/journal.py -> coordinator/overnight/lane_driver.py
subprocess coordinator/bin/journal.py -> coordinator/overnight/lane_driver.py
writer coordinator/bin/matrix_probe.py -> decisions.json
writer coordinator/bin/matrix_probe.py -> queue.json
```

The same command also exited 1 for `SyntaxError` in
`coordinator/bin/matrix_probe.py`, for `Baseline grew` when the new edge and its
exception were both added, and for a stale exception after its edge disappeared.
It exited 0 after the stale exception was removed.

## Full check failure on main

`python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1506/check-proof.md`
exited 1. Every failure was in the Amp tests covered by the placement fixture
fix in PR #1512. The full check on `origin/main` reproduced the launch and model
resolution failures. Running the branch's unittest shard on `origin/main`
with the new matrix test omitted reproduced the remaining failure,
`test_orb_repository_does_not_consult_local_live_threads`. PR #1512 is open.
