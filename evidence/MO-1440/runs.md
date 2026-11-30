# MO-1440 (#1320) Empirical Proof — Self-Gate Before PR + Minimal-Diff Fixer Rule

## Before (`origin/main` `716e7a5a`)
- `ticket gate` required an open PR (`unrecognized arguments: --pre-pr`).
- Builder briefs and `lane_driver.py` fixer prompts did not instruct self-gating before opening a PR or `Fixers change only the lines a finding names.`.

## After (branch `mo-self-gate`)
- `coordinator/bin/ticket`: adds `SELF_GATE_RULE` to `brief_prefix()` and `--pre-pr` mode to `ticket gate <owner/repo>#<issue> --pre-pr --print-brief` (uses local `git rev-parse HEAD`, refuses cleanly without `--print-brief`).
- `coordinator/config/AGENT-RULES.md` and `coordinator/overnight/lane_driver.py`: add self-gate and `Fixers change only the lines a finding names.`.
- `tests/test_answer_format.py`: tests builder brief self-gate rule, `--pre-pr --print-brief` gate brief output on real git HEAD, and refusal without `--print-brief`.

### Unit test run (`python3 -m unittest tests.test_answer_format`)
Exit code: `0`
```
........
----------------------------------------------------------------------
Ran 8 tests in 0.751s

OK
```
