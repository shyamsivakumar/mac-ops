# MO-1481 progress recheck

The lane merged #1534 while the builder's Astra review was in flight. The review found that a shared checkout could lack a worktree path, a file or CPU change could land during the final T3 read, and an idle PID could count as new progress in the first sample.

Run `PYTHONPATH=. python3 evidence/MO-1481/progress_recheck_proof.py`. Against merged main at `2e7c4d500f9873b810263c73537167c3c98e8793`, the proof exited 1. The idle PID delayed the cut, the file and CPU race cases failed, and both shared workspace cases interrupted at 121 seconds. The repair reports `Ran 3 tests` and `OK`. The shared checkout case uses the real project-listing, thread-listing, and interrupt entry points with a fixture transport. The case with no workspace root also checks that the incumbent can still interrupt a silent command after 3,000 seconds.

`python3 -m unittest tests.test_learned_limits_proof` reports `Ran 13 tests` and `OK`. The original replay and acceptance row are in [replay.md](replay.md). Gatekeep requires the repair receipt at [check-proof.md](check-proof.md). The original receipt remains in the #1534 merge commit, `2e7c4d500f9873b810263c73537167c3c98e8793`.

A benign command in a live T3 worktree flushed a synthetic line, but the read of its running activity still omitted it after four seconds. The monitor uses the output it receives and also samples the workspace's file metadata and process CPU time. The replay tests the recorded activity timestamps. It cannot measure output that a provider buffers or distinguish two processes doing work in the same shared workspace.
