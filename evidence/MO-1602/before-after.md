# Builder early ends before and after installation

The issue records this baseline from the T3 thread list at 2026-12-02 22:35 UTC. An early end in that snapshot was a run under three minutes with a status-only reply.

| Model | Early ends | Runs |
| --- | ---: | ---: |
| gpt-6.1-terra | 6 | 6 |
| gpt-6.2-sol | 7 | 23 |

Source for the snapshot: [issue #1602](https://github.com/shyamsivakumar/mac-ops/issues/1602).

A read-only replay joined the #677 attempt journal rows to their T3 runs and checked the Git parents of the initial and final checkpoints.

| Run | Duration (seconds) | Checkpoint parents | Existing completions | Completions with change | Early ends with change |
| --- | ---: | --- | ---: | ---: | ---: |
| [#677 · terra (parity)](t3-thread://v2/7434ce78-72dc-40e9-b6ff-3c147c2d610a/mcp:launch:71181257b10f2358a1ac4a25975739c42a701b911ce42ba8fcaf471fb09bded5) | 30.064 | Equal | 1 | 0 | 1 |
| #677 Sol parity | 1707.964 | Different | 1 | 1 | 0 |
| #677 Sol continuous | 1878.947 | Different | 1 | 1 | 0 |

On origin/main at `fae13b2aac9e7fe82d1de8a3f99453342aeab14c`, the rule assertion fails with `AssertionError: turn-time target still in rules`. The ranking test run with the base router fails with `AssertionError: 'early' != 'steady'`. With the change, the rule assertion exits 0 and `python3 -m unittest tests.test_early_end_signal_proof` reports `Ran 11 tests` and `OK`.

## After installation

UNVERIFIED at merge. Take the first 10 builder runs started after installation, in start order. For each model, record the run count and the number of completed runs under 180 seconds with equal initial and final checkpoint parents. Record runs with unavailable timing or commit evidence separately. Include the installed SHA and the sample window with the counts.
