# ELLIS trial on the inbox liveness selftest

Both arms passed the same fixture before and after their edits. Plain Codex finished sooner and used fewer input and output tokens in this pair of runs.

| Arm | Selftest before | Selftest after | Measured attempts | Total run wall | Input tokens | Output tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Plain Codex | 1.934746 s | 0.916522 s | 1 | 57.206 s | 229,660 (191,872 cached) | 957 |
| ELLIS | 1.966022 s | 0.997004 s | 1 | 85.848 s | 251,194 (214,400 cached) | 1,178 |

The comparison uses one observation per arm at mac-ops base `1c63970bd7880ba3ba3e2835639054cc73ee7960`, Python 3.12.16, and Codex CLI 0.172.0 with `gpt-6.1-sol` at medium effort. CLI usage reported 0 cache-write tokens in both arms and 110 reasoning output tokens for plain Codex and 196 for ELLIS. The CLI used the existing ChatGPT login and reported no dollar amount. The fixture measures elapsed time inside `selftest.main()` with only `liveness_cases` selected. The outer wall time includes snapshot creation, the agent, and both measurements.

## Commands and result

ELLIS commit `6b2bd22cea31b8fba112f86e9be634b48b0acd52` ran from its own clone with `python -I -m ellis.cli`. The trial registered each selected backend with the runner port using a temporary versioned config. The ELLIS process used a restricted macOS sandbox and sent one request through a local socket to Codex. Codex used its own filesystem profile with writes allowed in the temporary working copy and reads denied in the real checkout and account home.

```sh
/opt/homebrew/bin/python3.12 scripts/ellis_trial.py --no-ellis
/opt/homebrew/bin/python3.12 scripts/ellis_trial.py --ellis-root /private/tmp/mo-1713-ellis.BJFFar
```

For the measured runs, both runner responses reported `state=ended`, `outcome=completed`, and `selftest=true` for both scores. The plain command exited 0. The ELLIS command printed its completed result and exited 1 during scratch cleanup. An earlier ELLIS attempt had a broader prompt and ended with `codex exited 124` at 95 seconds. Its token count and after score are unavailable. The table uses the two runs with the same narrow prompt and 160-second agent limit.

The cleanup fix keeps the temporary directory until `asyncio.run` has joined the runner's journal writes. The live measured source is in `ae85ac48decd0d6137093f0a5a18c9a52e506944`.

## Refusal and fixture proof

- `python3 -m unittest tests.test_ellis_trial` on `origin/main` printed `ModuleNotFoundError: No module named 'tests.test_ellis_trial'` and `FAILED (errors=1)`. On the branch it printed `Ran 1 test` and `OK`. The test covers snapshot refusal at the real checkout and separately rejects both bypass flags.
- The Codex profile probe created a file in its scratch directory and printed `Real checkout read and write denied` after attempts to access the live checkout failed.
- A local fixture replaced Codex with a stub that printed one `turn.completed` event. Both CLI modes printed `state=ended` and `outcome=completed` and exited 0 after the cleanup fix. The stub made no model request.
- `/opt/homebrew/bin/python3.12 scripts/ellis_trial.py --ellis-root /private/tmp/mo1713-missing` exited 1 and printed `ELLIS trial stopped (CalledProcessError)` before launching an agent.

## Setup

Create a dedicated directory directly under `/private/tmp`. Clone ELLIS into its empty `upstream` child, check out the pinned revision, and create a Python 3.12 virtual environment in its `venv` child. Install PyYAML 6.0.3 into that virtual environment and link `upstream/ellis` at `venv/lib/python3.12/site-packages/ellis`. Pass the dedicated directory as `--ellis-root`. With `--no-ellis`, the trial selects the plain Codex backend and needs only Python and the existing Codex login.
