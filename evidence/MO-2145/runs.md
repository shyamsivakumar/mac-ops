# MO-2145 / #2214 Slice 3 (ACP Session Supervisor + Empirical Neon Proof)

## 1. Red on `origin/main` (`0f27ad997d827690740d798352e1b6a24eb9632f`)

```text
$ python3 -m unittest tests.test_v2_acp_runner_proof -v
test_v2_acp_runner_proof (unittest.loader._FailedTest) ... ERROR

======================================================================
ERROR: test_v2_acp_runner_proof (unittest.loader._FailedTest)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_v2_acp_runner_proof
Traceback (most recent call last):
  File "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/lib/python3.9/unittest/loader.py", line 154, in loadTestsFromName
    module = __import__(module_name)
  File ".../tests/test_v2_acp_runner_proof.py", line 15, in <module>
    from coordinator.v2.runners import acp, acp_supervisor
ImportError: cannot import name 'acp_supervisor' from 'coordinator.v2.runners' (unknown location)

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
```

## 2. Green on branch (`mo2214-acp-supervisor`, `3c9edcf95bfb1c1e1271e7f99fa1b9d6fbd353c9`)

```text
$ /usr/bin/python3 -m unittest tests.test_v2_acp_runner_proof tests.test_v2_cutover_proof -v
test_agent_crash_maps_to_failed (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_child_env_strips_secrets_and_sets_gate_role (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_config_file_loading_and_validation (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_ios_job_ssh_m1_command_construction_no_injection (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_session_load_reattach_and_unsupported_rejection (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_start_streams_updates_allows_permissions_and_ends_finished (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_stop_cancels_session_and_leaves_no_orphan_processes (tests.test_v2_acp_runner_proof.V2ACPRunnerProofTests) ... ok
test_completion_writes_job_ended_to_journal_and_streams_log (tests.test_v2_acp_runner_proof.V2ACPSupervisorProofTests) ... ok
test_restart_reattaches_live_session_via_session_load (tests.test_v2_acp_runner_proof.V2ACPSupervisorProofTests) ... ok
test_restart_settles_dead_and_unreattachable_sessions_as_failed (tests.test_v2_acp_runner_proof.V2ACPSupervisorProofTests) ... ok
test_stop_leaves_zero_orphan_child_processes_and_cli_serve_exits_cleanly (tests.test_v2_acp_runner_proof.V2ACPSupervisorProofTests) ... ok
test_exact_drive_path_matching_rejects_unrelated_scripts (tests.test_v2_cutover_proof.V2CutoverArchitectureTests) ... ok
test_no_io_in_v2_modules_other_than_tick (tests.test_v2_cutover_proof.V2CutoverArchitectureTests) ... ok
test_render_v2_plists_only_emits_v2_tick_and_escapes_home (tests.test_v2_cutover_proof.V2CutoverArchitectureTests) ... ok
test_runtime_tree_line_count_is_measured (tests.test_v2_cutover_proof.V2CutoverArchitectureTests) ... ok
test_v2_plan_excludes_old_harness_and_includes_all_v2_modules (tests.test_v2_cutover_proof.V2CutoverArchitectureTests) ... ok
test_installed_v2_tick_cli_merges_and_closes_scripted_ticket_via_stateful_adapters (tests.test_v2_cutover_proof.V2CutoverEndToEndAndReplayTests)
Exercise the installed v2 tick.py CLI subprocess with isolated stateful gh/t3mcp shims. ... ok
test_installed_v2_tick_replays_real_journal_days_non_circularly (tests.test_v2_cutover_proof.V2CutoverEndToEndAndReplayTests) ... ok
test_bad_inputs_and_unsupported_cli_flags_are_refused (tests.test_v2_cutover_proof.V2CutoverFailurePathTests) ... ok
test_mid_wait_state_change_live_tickets_untouched_and_launchd_release (tests.test_v2_cutover_proof.V2CutoverFailurePathTests) ... ok
test_multi_value_retirement_and_unknown_journal_shapes (tests.test_v2_cutover_proof.V2CutoverFailurePathTests) ... ok
test_partial_failure_bootout_or_stubborn_drive_preserves_plist_and_rolls_back (tests.test_v2_cutover_proof.V2CutoverFailurePathTests) ... ok
test_dry_run_writes_nothing_and_touches_no_jobs_or_drive (tests.test_v2_cutover_proof.V2CutoverInstallAndVerifyTests) ... ok
test_full_cutover_loads_only_v2_tick_retires_all_old_jobs_and_stops_drive (tests.test_v2_cutover_proof.V2CutoverInstallAndVerifyTests) ... ok
test_preflight_and_bootstrap_failure_preserve_working_legacy_harness (tests.test_v2_cutover_proof.V2CutoverInstallAndVerifyTests) ... ok
test_verify_v2_rejects_held_unloaded_v2_leftover_plist_old_job_and_drive (tests.test_v2_cutover_proof.V2CutoverInstallAndVerifyTests) ... ok
test_f1_external_v2_tick_excludes_legacy_dispatcher_on_rollback (tests.test_v2_cutover_proof.V2CutoverRollbackRegressionTests) ... ok
test_f1_failed_reinstall_preserves_existing_v2_tick_across_smoke_reload_and_receipt_errors (tests.test_v2_cutover_proof.V2CutoverRollbackRegressionTests) ... ok
test_f1_rollback_before_job_changes_preserves_running_v2_tick (tests.test_v2_cutover_proof.V2CutoverRollbackRegressionTests) ... ok
test_f2_later_plist_read_error_or_unexpected_error_preserves_earlier_retirement_records (tests.test_v2_cutover_proof.V2CutoverRollbackRegressionTests) ... ok
test_f2_unlink_failure_keeps_bootout_record_and_restores_job (tests.test_v2_cutover_proof.V2CutoverRollbackRegressionTests) ... ok
test_selfreview_timeout_missing_plist_external_v2_release_wait_and_revive_rollback (tests.test_v2_cutover_proof.V2CutoverRollbackRegressionTests) ... ok
test_replay_gate_fails_closed_on_unlisted_diff_and_must_not_in_temp_scenario (tests.test_v2_cutover_proof.V2ReplayGateTests) ... ok
test_replay_gate_passes_and_catches_mutation_and_repeatability (tests.test_v2_cutover_proof.V2ReplayGateTests) ... ok
test_status_line_json_text_invalid_args_and_tools_plan (tests.test_v2_cutover_proof.V2StatusLineTests) ... ok
test_install_v2_retires_old_bin_links_keeps_tools_and_gh_unbroken_and_rolls_back (tests.test_v2_cutover_proof.V2ToolsAndRetiredLinksTests) ... ok
test_migration_preserves_retired_links_until_second_install_and_missing_tool_fails_smoke (tests.test_v2_cutover_proof.V2ToolsAndRetiredLinksTests) ... ok

----------------------------------------------------------------------
Ran 37 tests in 44.139s

OK
```

## 3. Empirical Neon Session over ACP Antigravity (`agy_acp_server.par`)

- Binary: `~/.local/opt/agy-acp/current/agy_acp_server.par` with `ANTIGRAVITY_HARNESS_PATH=/Users/shyamsivakumar/.local/opt/agy-acp/current/localharness_external`
- Child env check (`*API_KEY*`, `*TOKEN*`, `*SECRET*`): `[]` (stripped by `acp._clean_env`)
- Scratch worktree: `/tmp/acp-empirical-scratch` (cleaned up after run)
- Session ID: `a4f4aa22-a580-46bb-9b4e-568a1cbae2c6` (`14.19s`, `coordinator.v2.journal.read(...)`: `1` event, `unreadable: 0`, `unknown: ()`)

### Redacted Session Log Excerpt (`a4f4aa22-a580-46bb-9b4e-568a1cbae2c6.log`, 7 lines)

```json
{"sessionId":"a4f4aa22-a580-46bb-9b4e-568a1cbae2c6","update":{"toolCallId":"a4f4aa22-a580-46bb-9b4e-568a1cbae2c6:1","title":"ls -la","kind":"execute","status":"in_progress","rawInput":{"command_line":"ls -la","working_dir":"/private/tmp/acp-empirical-scratch"},"sessionUpdate":"tool_call"}}
{"sessionId":"a4f4aa22-a580-46bb-9b4e-568a1cbae2c6","update":{"used":13203,"size":1048576,"sessionUpdate":"usage_update"}}
{"sessionId":"a4f4aa22-a580-46bb-9b4e-568a1cbae2c6","update":{"toolCallId":"a4f4aa22-a580-46bb-9b4e-568a1cbae2c6:1","status":"completed","rawOutput":{"commandLine":"ls -la","workingDir":"/private/tmp/acp-empirical-scratch","exitCode":0},"sessionUpdate":"tool_call_update"}}
{"sessionId":"a4f4aa22-a580-46bb-9b4e-568a1cbae2c6","update":{"content":{"text":"EMPIR","type":"text"},"sessionUpdate":"agent_message_chunk"}}
{"sessionId":"a4f4aa22-a580-46bb-9b4e-568a1cbae2c6","update":{"content":{"text":"ICAL_OK: [probe_target.txt](file:///private/tmp/acp-empirical-scratch/probe","type":"text"},"sessionUpdate":"agent_message_chunk"}}
{"sessionId":"a4f4aa22-a580-46bb-9b4e-568a1cbae2c6","update":{"content":{"text":"_target.txt), `.git/`, `skills/`","type":"text"},"sessionUpdate":"agent_message_chunk"}}
{"sessionId":"a4f4aa22-a580-46bb-9b4e-568a1cbae2c6","update":{"used":13726,"size":1048576,"sessionUpdate":"usage_update"}}
```

### Appended `job_ended` Journal Row

```json
{
  "repo": "shyamsivakumar/mac-ops",
  "ticket": 2214,
  "pr": null,
  "head": "260ac0b28c9bb5d56451224912893c6ee7962e42",
  "thread": "a4f4aa22-a580-46bb-9b4e-568a1cbae2c6",
  "item": null,
  "attempt": "ticket:shyamsivakumar/mac-ops#2214:empirical",
  "kind": "build",
  "model": "gemini-4-neon-high",
  "arm": null,
  "event": "job_ended",
  "actor": "tick",
  "data": {
    "session": "a4f4aa22-a580-46bb-9b4e-568a1cbae2c6",
    "outcome": "finished",
    "head": "260ac0b28c9bb5d56451224912893c6ee7962e42",
    "final": "EMPIRICAL_OK: [probe_target.txt](file:///private/tmp/acp-empirical-scratch/probe_target.txt), `.git/`, `skills/`",
    "runner": "antigravity"
  },
  "v": 1,
  "ts": 1796811549.824192
}
```
