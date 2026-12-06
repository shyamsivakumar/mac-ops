# MO-2110 (MO-2102) Empirical Proof Runs

## 1. Red baseline on `origin/main` (`0304adf145de7dcb7ae675873d29810e46fa4eaf`)

Command:
```sh
python3 -m unittest tests.test_v2_launch_proof
```

Output (exit 1):
```
E
======================================================================
ERROR: test_v2_launch_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_launch_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
ModuleNotFoundError: No module named 'tests.test_v2_launch_proof'


----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green run on branch `mo2110-v2-launch`

Command:
```sh
python3 -m unittest -v tests.test_v2_launch_proof
```

Output (exit 0):
```
test_pure_stdlib_no_io_and_size_constraints (tests.test_v2_launch_proof.V2LaunchConstraintsTests) ... ok
test_failure_path_bad_input_and_unknown_event_shapes (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_failure_path_mid_wait_state_changes (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_failure_path_multi_value_batch_caps_priority_and_overflow (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_failure_path_partial_failure (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_model_selection_learned_blocks_and_reviewer_independence (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_workspace_placement_coercion_and_gate_trust (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_replay_2026_12_05_reproduces_old_harness_launches (tests.test_v2_launch_proof.V2LaunchReplay20261205Tests) ... ok

----------------------------------------------------------------------
Ran 8 tests in 1.760s

OK
```

Scoped static checks:
```sh
$ uvx mypy@1.18.2 --strict --follow-imports=silent --ignore-missing-imports --python-version 3.9 coordinator/v2/launch.py
Success: no issues found in 1 source file

$ uvx ruff@0.14.0 check --select F,B coordinator/v2/launch.py tests/test_v2_launch_proof.py
All checks passed!
```

## 3. 2026-12-05 Journal Replay Agreement & Difference List

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`36,440` rows across `2026-12-01..2026-12-05`; `4,071` rows on UTC `2026-12-05`; `176` real `launched` events: `168` `t3_thread_launch` + `8` `t3_thread_send`).

Methodology (strictly non-circular):
- For each `launched` row on `2026-12-05`, `launch.plan(prior_events, want)` receives ONLY events strictly before that launch's `attempt_started` row (never the launch itself or later events).
- All `126` gate/prereview wants omit `model`/`reviewer`/`modelSelection` completely; `launch.plan` computes the reviewer purely from state (learned `provider_probe_failed` blocks + builder vendor independence). All `16` ticket builds pass only `ticket_started` metadata (`builder` label + `taskType`, no `modelSelection`).
- Single-tick latency over all `36,440` `2026-12-01..2026-12-05` rows: `~254 ms`, `0` unknown shapes.

Summary:
- **Unknown event shapes across all `36,440` Dec 1–5 rows**: **`0`**
- **Total launches replayed**: **`176`** (`171` planned by `launch.plan`, `5` intentionally skipped as old-harness duplicates/retry loops)
- **Model & provider agreement**: **`167 / 171` (`97.7%`)** of non-skipped launches (`167 / 176` = **`94.9%`** overall)
- **Workspace agreement (journal-only, no host OS loadavg)**: **`168 / 171` (`98.2%`)** of non-skipped launches (`168 / 176` = **`95.5%`** overall)
- **Workspace agreement (with pre-launch host OS loadavg supplied in `state["load"]`)**: **`171 / 171` (`100.0%`)** of non-skipped launches
- **Exact all-3 (model + provider + workspace)**: **`164 / 171` (`95.9%`)** journal-only, **`167 / 171` (`97.7%`)** with host OS loadavg

### Classified Differences (all 12 / 176)

| Item | Attempt | Old harness | `launch.plan` (v2) | Class | Explanation |
| --- | --- | --- | --- | --- | --- |
| `21157` | `gate:shyamsivakumar/alpha-agent#756:da7aaea7...` | `codex / gpt-6.2-astra / amp` | `codex / gpt-6.2-astra / local (load unread)` | `external_host_load_overflow` | Transient host `load 10.8 >= 0.75 * 14 = 10.5` overflowed to `amp`; pure journal replay has no pre-launch OS loadavg. Passing `load=10.8` reproduces `amp`. |
| `21158` | `check:shyamsivakumar/alpha-agent#756:da7aaea7...:conflict` | `codex / gpt-6.2-sol / amp` | `codex / gpt-6.2-sol / local (load unread)` | `external_host_load_overflow` | Transient host `load 10.6 >= 10.5`; passing `load=10.6` reproduces `amp`. |
| `21193` | `fix:shyamsivakumar/alpha-agent#761:43ad4408...` | `antigravity / gemini-4-neon / amp` | `antigravity / gemini-4-neon / local (load unread)` | `external_host_load_overflow` | Transient host `load 13.2 >= 10.5`; passing `load=13.2` reproduces `amp`. |
| `21204` | `gate:shyamsivakumar/alpha-agent#761:c59a9687...` | `codex / gpt-6.2-astra / local` | `SKIPPED (max_attempts)` | `old_bug_retry_loop_after_drop` | Same `attempt` key already failed >= 3 times and was `dropped` (`items 21199, 21202`); old harness kept re-queuing on fresh item IDs. |
| `21233` | `gate:shyamsivakumar/alpha-agent#761:111422bb...` | `claudeAgent / claude-opus-5-5 / local` | `SKIPPED (max_attempts)` | `old_bug_retry_loop_after_drop` | Same `attempt` key already failed >= 3 times and was `dropped` across 6 earlier items (`21213..21227`). |
| `21280` | `gate:shyamsivakumar/alpha-agent#731:6ab5d881...` | `codex / gpt-6.2-astra / local` | `SKIPPED (max_attempts)` | `old_bug_retry_loop_after_drop` | Same `attempt` key already failed and was `dropped` on item `21259`. |
| `21292` | `gate:shyamsivakumar/alpha-agent#731:6ab5d881...` | `codex / gpt-6.2-astra / local` | `SKIPPED (already_launched)` | `old_bug_duplicate_launch` | Already launched earlier on `mcp:launch:dc196883...`; old harness redundantly re-dispatched and received the same thread back in 3.4s. |
| `21293` | `gate:shyamsivakumar/alpha-agent#756:2defa9ad...` | `codex / gpt-6.2-astra / local` | `SKIPPED (already_launched)` | `old_bug_duplicate_launch` | Already launched & completed earlier on `mcp:launch:de13c352...` (item `21252`, `gate_verdict: FAIL`); old harness redundantly re-dispatched and got the same thread in 3.8s. |
| `21206` | `gate:shyamsivakumar/mac-ops#1904:34c023c9...` | `claudeAgent / claude-opus-5-5 / local` | `codex / gpt-6.2-astra / local` | `old_route_astra_flip` | Unrelated Amp runner failure on `alpha-agent#761` briefly dipped Astra's old `route.py` score below Opus; v2 stays on Astra per Astra-first rule (Opus only on Astra quota/block or OpenAI builder). |
| `21220` | `gate:shyamsivakumar/mac-ops#1906:839169f3...` | `claudeAgent / claude-opus-5-5 / local` | `codex / gpt-6.2-astra / local` | `old_route_astra_flip` | Same 25-minute Astra/Opus oscillation window caused by `alpha-agent#761` runner failures. |
| `21223` | `prereview:shyamsivakumar/mac-ops#1907:4d07c26a...` | `claudeAgent / claude-opus-5-5 / local` | `codex / gpt-6.2-astra / local` | `old_route_astra_flip` | Same 25-minute Astra/Opus oscillation window. |
| `21232` | `gate:shyamsivakumar/mac-ops#1907:c5f756bb...` | `claudeAgent / claude-opus-5-5 / local` | `codex / gpt-6.2-astra / local` | `old_route_astra_flip` | Same 25-minute Astra/Opus oscillation window. |
