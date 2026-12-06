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

## 2. Green run on branch `mo2110-v2-launch` (after Astra self-review fixes)

Command:
```sh
python3 -m unittest -v tests.test_v2_launch_proof
```

Output (exit 0):
```
test_pure_stdlib_no_io_and_size_constraints (tests.test_v2_launch_proof.V2LaunchConstraintsTests) ... ok
test_failure_path_bad_input_and_unknown_event_shapes (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_failure_path_mid_wait_state_changes_and_retry_after_launch_failed (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_failure_path_multi_value_batch_caps_priority_and_overflow (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_failure_path_partial_failure (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_model_selection_learned_blocks_and_reviewer_independence (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_workspace_placement_coercion_and_gate_trust (tests.test_v2_launch_proof.V2LaunchPolicyTests) ... ok
test_replay_2026_12_05_reproduces_old_harness_launches (tests.test_v2_launch_proof.V2LaunchReplay20261205Tests) ... ok

----------------------------------------------------------------------
Ran 8 tests in 1.589s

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

Source: `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`36,440` rows across `2026-12-01..2026-12-05`; `4,071` rows on UTC `2026-12-05`; `176` real `launched` events).

Methodology (strictly zero-leakage, non-circular):
- Every `want` is reconstructed strictly from pre-attempt journal rows (`< att_idx`: `gate_queued`, `prereview_queued`, `ticket_started`, `enqueued`). Zero fields (`tool`, `title`, `thread`, `model`, `repo`, `pr`, `head`) are read from `attempt_started` or `launched`.
- All `16` launches whose pre-attempt inputs are absent from the journal are explicitly reported as unverifiable (`8x unverifiable_send_missing_prelaunch_thread`, `8x unverifiable_no_prelaunch_want`).
- All `124` verifiable gate/prereview wants omit `reviewer`/`modelSelection`; `launch.plan` computes the reviewer purely from state (learned `provider_probe_failed` blocks + builder vendor independence).
- Every difference classification is verified against independent journal facts (prior `dropped` row on the exact attempt key, dispatch-window `placement` between `attempt_started` and `launched` within 5s, and independent `astra_blocked`/`recent_astra_fail`/`pr_has_openai_builder` checks).

Summary (`160` verifiable launches out of `176` total; `16` explicitly unverifiable):
- **Unknown event shapes across all `36,440` Dec 1–5 rows**: **`0`**
- **Verifiable launches**: **`160`** (`157` planned by `launch.plan`, `3` skipped after independently verified prior `dropped`)
- **Model & provider agreement**: **`153 / 157` (`97.5%`)** of planned (`153 / 160` = **`95.6%`** of all verifiable)
- **Workspace agreement (journal-only, no host OS loadavg)**: **`154 / 157` (`98.1%`)** of planned (`154 / 160` = **`96.2%`** of all verifiable)
- **Workspace agreement (with dispatch-window host OS loadavg supplied in `state["load"]`)**: **`157 / 157` (`100.0%`)** of planned
- **Exact all-3 (model + provider + workspace)**: **`150 / 157` (`95.5%`)** journal-only, **`153 / 157` (`97.5%`)** with dispatch-window host OS loadavg

### Classified Differences (all 10 / 160 verifiable)

| Item | Attempt | Old harness | `launch.plan` (v2) | Class | Independent journal evidence |
| --- | --- | --- | --- | --- | --- |
| `21157` | `gate:shyamsivakumar/alpha-agent#756:da7aaea7...` | `codex / gpt-6.2-astra / amp` | `codex / gpt-6.2-astra / local (load unread)` | `external_host_load_overflow` | Dispatch-window `placement` (`att_idx..launch_idx`, `<=5s`) logged `where=amp, load 10.8 >= 10.5`; passing `load=10.8` reproduces `amp`. |
| `21158` | `check:shyamsivakumar/alpha-agent#756:da7aaea7...:conflict` | `codex / gpt-6.2-sol / amp` | `codex / gpt-6.2-sol / local (load unread)` | `external_host_load_overflow` | Dispatch-window `placement` logged `where=amp, load 10.6 >= 10.5`; passing `load=10.6` reproduces `amp`. |
| `21193` | `fix:shyamsivakumar/alpha-agent#761:43ad4408...` | `antigravity / gemini-4-neon / amp` | `antigravity / gemini-4-neon / local (load unread)` | `external_host_load_overflow` | Dispatch-window `placement` logged `where=amp, load 13.2 >= 10.5`; passing `load=13.2` reproduces `amp`. |
| `21204` | `gate:shyamsivakumar/alpha-agent#761:c59a9687...` | `codex / gpt-6.2-astra / local` | `SKIPPED (max_attempts)` | `old_bug_retry_loop_after_drop` | Prior `dropped` row on the exact attempt key (`items 21199, 21202`) exists before `att_idx`. |
| `21233` | `gate:shyamsivakumar/alpha-agent#761:111422bb...` | `claudeAgent / claude-opus-5-5 / local` | `SKIPPED (max_attempts)` | `old_bug_retry_loop_after_drop` | Prior `dropped` rows on the exact attempt key (`items 21213..21227`) exist before `att_idx`. |
| `21280` | `gate:shyamsivakumar/alpha-agent#731:6ab5d881...` | `codex / gpt-6.2-astra / local` | `SKIPPED (max_attempts)` | `old_bug_retry_loop_after_drop` | Prior `dropped` row on the exact attempt key (`item 21259`) exists before `att_idx`. |
| `21206` | `gate:shyamsivakumar/mac-ops#1904:34c023c9...` | `claudeAgent / claude-opus-5-5 / local` | `codex / gpt-6.2-astra / local` | `old_route_astra_flip` | `codex:gpt-6.2-astra` unblocked, no OpenAI builder on PR, recent `launch_failed` on `gpt-6.2-astra` (`alpha-agent#761`) within 30m flipped old `route.py` score. |
| `21220` | `gate:shyamsivakumar/mac-ops#1906:839169f3...` | `claudeAgent / claude-opus-5-5 / local` | `codex / gpt-6.2-astra / local` | `old_route_astra_flip` | Same independently verified Astra/Opus route flip window. |
| `21223` | `prereview:shyamsivakumar/mac-ops#1907:4d07c26a...` | `claudeAgent / claude-opus-5-5 / local` | `codex / gpt-6.2-astra / local` | `old_route_astra_flip` | Same independently verified Astra/Opus route flip window. |
| `21232` | `gate:shyamsivakumar/mac-ops#1907:c5f756bb...` | `claudeAgent / claude-opus-5-5 / local` | `codex / gpt-6.2-astra / local` | `old_route_astra_flip` | Same independently verified Astra/Opus route flip window. |
