# Check profile

Full check, same base commit `734900d284809c931faac1e97321ed67df00d6a2` on the same machine. The after run includes the uncommitted pinning changes; neither run includes a spawn-loop optimization. `/usr/bin/time -lp` reports child CPU.

| Run | Wall seconds | System seconds |
| --- | ---: | ---: |
| Before | 83.94 | 22.04 |
| After | 78.92 | 25.80 |

These were the initial measurements before the spawn-loop change; a later full-check measurement is recorded below.

The following timings were collected in an instrumented full check using a temporary `sitecustomize` wrapper around `unittest.TestCase.run` and `subprocess.Popen`. Spawn counts are direct children created during each test, not descendants. Instrumentation adds overhead.

## Slowest tests

| Test | Seconds | Direct spawns |
| --- | ---: | ---: |
| `tests.test_install_deny_rules.HookTest.test_pushes_are_decided_from_the_command_destinations` | 10.1560 | 105 |
| `tests.test_policy_gym_proof.PolicyGymProofTest.test_prototype_replay_reproduces_numbers_and_rejects_silence_only` | 7.5627 | 0 |
| `tests.test_install_deny_rules.HookTest.test_every_merge_command_asks_for_every_role` | 6.3118 | 57 |
| `tests.test_tick_external_call_bounds.ModelCheckBoundTests.test_a_hanging_model_check_is_skipped_and_named` | 6.0128 | 1 |
| `tests.test_tick_external_call_bounds.CallBoundTests.test_a_call_that_ignores_the_first_signal_still_ends` | 6.0092 | 1 |
| `tests.test_install_deny_rules.HookTest.test_hard_denies_win_and_cloud_secret_reads_ask` | 3.8111 | 38 |
| `tests.test_orb_dispatch.OrbDispatch.test_transcript_reads_only_a_finished_assistant_message` | 3.1661 | 19 |
| `tests.test_fast_check_quick.Quick.test_quick_writes_no_proof_file` | 3.0598 | 2 |
| `tests.test_install_deny_rules.HookTest.test_git_stash_is_denied_except_list_and_show` | 2.5483 | 26 |
| `tests.test_answer_format.StandbyWatcherTests.test_opened_pr_and_negated_merge_propose_nothing` | 2.3274 | 56 |

## Most direct spawns

| Test | Seconds | Direct spawns |
| --- | ---: | ---: |
| `tests.test_install_deny_rules.HookTest.test_pushes_are_decided_from_the_command_destinations` | 10.1560 | 105 |
| `tests.test_install_deny_rules.HookTest.test_every_merge_command_asks_for_every_role` | 6.3118 | 57 |
| `tests.test_answer_format.StandbyWatcherTests.test_opened_pr_and_negated_merge_propose_nothing` | 2.3274 | 56 |
| `tests.test_install_deny_rules.HookTest.test_hard_denies_win_and_cloud_secret_reads_ask` | 3.8111 | 38 |
| `tests.test_install_deny_rules.HookTest.test_git_stash_is_denied_except_list_and_show` | 2.5483 | 26 |
| `tests.test_install_deny_rules.HookTest.test_removal_patterns_are_expanded_and_their_directories_protected` | 2.1134 | 22 |
| `tests.test_install_deny_rules.HookTest.test_file_tools_ask_for_the_ascend_tree_by_realpath_and_skip_it_in_an_ascend_session` | 1.8623 | 19 |
| `tests.test_orb_dispatch.OrbDispatch.test_transcript_reads_only_a_finished_assistant_message` | 3.1661 | 19 |
| `tests.test_ticket_preflight.PreflightTest.test_the_pull_request_ref_checks_the_ticket_and_its_own_base` | 0.3846 | 18 |
| `tests.test_install_coordinator.TestPiCoordinatorFiles.test_install_is_idempotent_for_the_pi_files` | 1.4109 | 17 |

## Repeated targeted comparison

Using the same machine and the two named test methods, the previous version was loaded from commit `7feca1e7` and the changed version from the working tree. Each run retained every assertion. The wrapper counted direct `subprocess.Popen` calls and used `resource.getrusage` for parent and child system CPU. The process-level parity test separately compares representative allow, ask and deny results for each role.

Command: `python3 /private/tmp/mo1482-compare.py` (temporary timing wrapper; results below).

```
before run 1: wall=6.09s sys=1.86s spawns=162 tests=2 ok=True
before run 2: wall=6.65s sys=2.02s spawns=162 tests=2 ok=True
before run 3: wall=5.75s sys=1.74s spawns=162 tests=2 ok=True
after run 1: wall=1.30s sys=0.51s spawns=80 tests=2 ok=True
after run 2: wall=1.57s sys=0.63s spawns=80 tests=2 ok=True
after run 3: wall=1.32s sys=0.51s spawns=80 tests=2 ok=True
```

## Full check after the spawn-loop change

On commit `8eb07b048afa24bbc0eba04951bda9bfb785f0e6`, `/usr/bin/time -lp python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1482/check-proof.md` passed with wall 98.84 seconds, user 88.88 seconds and system 34.75 seconds. The initial full-check baseline was wall 83.94 seconds and system 22.04 seconds. Both full-check numbers are single observations; the targeted comparison above has three runs. The full-check performance acceptance remains unproven and the recorded after measurement is slower.
