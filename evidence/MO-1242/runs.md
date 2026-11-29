# MO-1415 · Kimi token bucket: proof

Proof command (ticket): `python3 -m unittest tests.test_orb_dispatch -k bucket`

## Red, before the change — origin/main `7ec40a73`

Run in a detached worktree at `origin/main`:

```
$ python3 -m unittest tests.test_orb_dispatch -k bucket
----------------------------------------------------------------------
Ran 0 tests in 0.000s

OK
$ echo $?
0
```

The test module exists on main, so the ticket's expected `No module named` does not
apply: `-k bucket` matched no test and the run proves nothing about the bucket. The
feature itself is absent, which is the real red:

```
$ python3 -c 'import importlib.util; s=importlib.util.spec_from_file_location("orb_dispatch","coordinator/bin/orb_dispatch.py"); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); print(m.Bucket)'
AttributeError: module 'orb_dispatch' has no attribute 'Bucket'
```

## Green, on the change — `f8775e65`

```
$ python3 -m unittest tests.test_orb_dispatch -k bucket -v
test_bucket_fails_closed_on_a_state_file_it_cannot_parse ... ok
test_bucket_is_not_charged_again_for_a_refusal ... ok
test_bucket_is_one_state_file_per_account ... ok
test_bucket_raises_when_its_state_cannot_be_written ... ok
test_bucket_starts_full_refills_by_the_clock_and_never_waits ... ok

----------------------------------------------------------------------
Ran 5 tests in 0.057s

OK
$ echo $?
0
```

The whole module, unchanged behaviour elsewhere:

```
$ python3 -m unittest tests.test_orb_dispatch
Ran 10 tests in 2.806s

OK
```

## Failure behaviour, each case proven

| Ticket case | Proof |
| --- | --- |
| State file does not exist yet: starts full, first run never delayed | `test_bucket_starts_full_refills_by_the_clock_and_never_waits`: `take(100, now=0.0)` is True with no state file; `take(50, now=30.0)` is True and `take(51, now=30.0)` is False for a half minute; `take(101, now=90.0)` is False after a full idle minute; the default rate is asserted at 24,290 tokens a minute |
| State file cannot be parsed: fail closed, grant nothing, one log line, no crash | `test_bucket_fails_closed_on_a_state_file_it_cannot_parse`: six unparsable bodies (bad JSON, `{}`, `[]`, a non-numeric token count, `NaN`, a negative token count) and an unreadable file patched with `PermissionError` each return False, write exactly one stderr line, and leave any file untouched |
| State file cannot be written: `OrbError`, never a silent spend | `test_bucket_raises_when_its_state_cannot_be_written`: a write failure raises `OrbError: the token bucket cannot be written`, so the caller decides and nothing is spent silently |
| A 429 that already happened: `RateLimited` from `transcript()`, bucket not charged twice | `test_bucket_is_not_charged_again_for_a_refusal`: a 429 transcript raises `RateLimited`, `Bucket.take` is never called, and the state file is byte-identical before and after |
| Tokens not there: no wait | `test_bucket_starts_full_refills_by_the_clock_and_never_waits`: `take(1, now=0.0)` returns False at once |

## Repo check

`python3 scripts/mac_ops_fast_check.py --proof evidence/MO-1242/check-proof.md`
through `heavy`: passed at `f8775e65`, 793 tests, full table in `check-proof.md`.
