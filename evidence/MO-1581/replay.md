# Gym replay for MO-1581

## December journal backfill

Copied `~/.local/state/coordinator/journal/events-2026-12.jsonl` into a temporary directory. The snapshot was 6,320,245 bytes with SHA-256 `3391542c93accd2a5cec359c3c0a2018aef005c215f6a8cff58af8eddd3f425d`. Set `COORD_JOURNAL_DIR` to the copy and `COORD_INBOX_HOOK=off`. Backfill ran before the build and read the recorded gate replies.

| Snapshot | Gate verdicts | FAIL | PASS | Findings | Repeats | Canary mismatches |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Before backfill | 562 | 402 | 160 | 9 | 0 | 1 |
| After backfill | 562 | 402 | 160 | 269 | 0 | 1 |

Counted verdicts and findings from the copied JSONL. Ran the ledger `repeats` command before and after. The backfill command selects one UTC day. The second call used the same backfill function with its UTC clock set to December 1.

```text
$ python3 coordinator/bin/fail_ledger.py repeats --since 2026-12-01
repeats=0
$ python3 coordinator/bin/fail_ledger.py backfill
verdicts=202 added=179 skipped=121
$ PYTHONPATH=coordinator/bin python3 -c 'from datetime import datetime, timezone; import fail_ledger; clock=type("Clock", (), {"now": staticmethod(lambda tz: datetime(2026,12,1,tzinfo=timezone.utc))}); fail_ledger.datetime=clock; fail_ledger.backfill()'
verdicts=200 added=81 skipped=153
$ python3 coordinator/bin/fail_ledger.py repeats --since 2026-12-01
repeats=0
```

The backfilled snapshot was 6,674,201 bytes with SHA-256 `8d732d3c32795e520a6a069f317ec8adc7582861909c2ab6f285693799e5aaf6`.

## Shadow replay

Set `COORD_JOURNAL_DIR` to a copy of the backfilled snapshot and `COORD_INBOX_HOOK=off`. Under `PYTHONPATH=coordinator/bin:coordinator/overnight python3 -`, patched `gym.Path.home()` to a temporary home with `{"mode":"shadow"}` in `.coordinator/gym.json`. Used the existing local gateway cache and patched `gym.gh_gateway.run()` to fail if called.

```python
with patch.object(gym.Path, "home", return_value=temporary_home), \
        patch.object(gym.gh_gateway, "run", side_effect=AssertionError("unexpected GitHub call")):
    gym.run("2026-12-02")
    before = output.read_bytes()
    gym.run("2026-12-02")
    assert output.read_bytes() == before
```

```text
GYM 2026-12-02 proposals=1 duplicates=0 capped=0
GYM 2026-12-02 proposals=0 duplicates=1 capped=0
output_lines=1 stable_on_rerun=True journal_receipts=1
source=canary_verdict fp=603054188a5eb0f6366d5fa63df0f46f7c4ee0e2fe6d36debc7e3b1fa0637d20 type=standard refs=1
```

The replay found no recurring fingerprint and hit no cap. `test_repeat_requires_different_shas_and_emits_once` and `test_daily_budget_persists_across_runs` cover both paths with seeded events.

## Regression proof

Ran `python3 -m unittest tests.test_gym_proof` on `origin/main` at `372364aff3e210605a84bd676334f89f267c88b0` with the new test module copied into a detached checkout. The test reached the missing runtime import.

```text
ModuleNotFoundError: No module named 'gym'
FAILED (errors=1)
```

Ran the same command with the runtime module on the branch.

```text
Ran 10 tests
OK
```
