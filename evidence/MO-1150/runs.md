# MO-1370 (`#1150`) Proof Runs

## Red run (on `origin/main` `d98eaa82`)

Command: exact proof command from `#1150`.

```text
close path still sends to a builder or the gate brief lacks the removed-test rule
exit=1
```

Matches expected red signature `close path still sends to a builder or the gate brief lacks the removed-test rule`.

New selftest evals (`close_check_card`, `gate_removed_tests`) against `origin/main`:

```text
EXPECTED RED close_check_card on origin/main: AssertionError: expected (1, 0, 2), got (0, 0, 2)
EXPECTED RED gate_removed_tests on origin/main: AssertionError: expected (True, True), got (False, False)
```

## Green run (on branch)

Command: exact proof command from `#1150`.

```text
exit=0
```

New selftest evals (`close_check_card`, `gate_removed_tests`) on branch:

```text
PASS close_check_card on branch
PASS gate_removed_tests on branch
```
