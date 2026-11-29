# Proof runs for #1234 (MO-1409)

## Red run (base `origin/main` = `2963746c`)

The proof command, on a detached worktree at `origin/main`:

```sh
python3 -m unittest tests.test_ticket_preflight
```
Exit code: `1`
Output:
```
ModuleNotFoundError: No module named 'tests.test_ticket_preflight'
```

The refusal itself, on the pull request from the reproduction (PR #1231, head
`cdaa74607b931dd1185746c42580848d708714a8`), with the base version of
`coordinator/bin/ticket` in that worktree:

```sh
python3 coordinator/bin/ticket preflight shyamsivakumar/mac-ops#1231
```
Exit code: `1`
Output:
```
scope: FAIL - the ticket names no file in this repository, so the scope cannot be judged: the ticket has to name the files it changes
proof: FAIL - the ticket body carries no proof command
merge: PASS - clean merge with origin/main (2963746c)
```

`coordq gatekeep --pr shyamsivakumar/mac-ops#1231` queued a gate on the same
inputs, which is the disagreement the ticket reports.

## Green run (this branch)

Both commands again.

```sh
python3 -m unittest tests.test_ticket_preflight
```
Exit code: `0`, 7 tests, OK.

```sh
python3 coordinator/bin/ticket preflight shyamsivakumar/mac-ops#1231
```
Exit code: `0`
Output:
```
scope: PASS - every changed file is inside the ticket's stated scope
proof: PASS - exit 0
merge: PASS - clean merge with origin/main (2963746c)
```

That run was made in a detached worktree at PR #1231's own head, so the diff
the scope item judged is the pull request's real diff, not an empty one.

## Failure paths

- A pull request whose body carries no `Refs #n`:
  `scope: FAIL - ticket unreadable: pull request #31 names no ticket: its body
  has no `Refs #n` line`. Covered by
  `tests/test_ticket_preflight.py::RefTest::test_a_pull_request_that_names_no_ticket_says_so`
  and `PreflightTest::test_a_pull_request_that_names_no_ticket_names_that_cause`,
  which asserts the phrase `names no file` no longer appears.
- An unreadable ref or an unreadable ticket: the read error is named, not
  guessed. Covered by `RefTest::test_an_unreadable_input_is_named`.
- Several references in one pull request body (`Refs #30, #32`): the first is
  the ticket, the same order gatekeep reads. Covered by
  `RefTest::test_several_references_take_the_first_ticket`.
- A pull request based on another branch: its own base ref is used. Covered by
  `PreflightTest::test_the_pull_request_ref_checks_the_ticket_and_its_own_base`,
  which merges against `origin/release`.
- A ref that is a ticket, with no pull request: unchanged, covered by
  `RefTest::test_a_ticket_ref_is_the_ticket`.
