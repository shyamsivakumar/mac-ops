# GitHub floor priority proof

`python3 -m unittest tests.test_api_floor_priority` on the base returned
`ModuleNotFoundError: No module named 'tests.test_api_floor_priority'`.
The same command on the candidate returned `Ran 3 tests` and `OK`. The queue fixture also returned
`core=1400: gate items=1; retry count=1`.

`python3 evidence/MO-1751/prove_api_floor.py` used the two retained GitHub
usage logs, the merge journal, and both queue logs. December 3 at 21:00
in Istanbul was the start of the replay. The ranking used only calls and
merge records available by that time.

```text
Training through 2026-12-03T21:00:00+03:00: targeted PR score=5, board scan score=2
dispatch.log: historical below-floor skips=220; targeted read eligible=220
gatekeep.log: historical below-floor skips=2; targeted read eligible=2
Journal merge records in hour=2 (record timestamps)
```

The dispatch skips are attempts, including repeats. The dispatch recovery
path requires a gate receipt before calling gatekeep. The replay measures
whether those attempts pass the budget check. The logs do not preserve
their individual PR snapshots or outcomes. The fixture covers receipt
selection and fresh reads. The next exhausted hour on installed code
remains unverified.
