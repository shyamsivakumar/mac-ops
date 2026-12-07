# MO-2162 Empirical Proof Runs

## 1. Red baseline on `origin/main` (`3507b5d0e47594b1b0ffd99263252f7bb2a41057`)

Command:
```sh
python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/ask.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',350);n>350 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_ask_proof']))"
```

Output (exit 1):
```text
LINES 644 BUDGET 350
OVER BUDGET
```

Before line count:
```sh
grep -v -E '^\s*(#|$)' coordinator/v2/ask.py | wc -l
# 644
```

Note on live December journal on `origin/main`:
`python3 -m unittest tests.test_v2_ask_proof` on `origin/main` also reported 2 newly emitted live journal events (`resend_no_thread` from `coordinator/bin/supervisor.py` and `launch_deferred` from `coordinator/bin/coordq`) missing from `_KNOWN_EVENTS`; both (along with `owner_grace_expired`, `regate`, `relaunch`) were added to `_KNOWN_EVENTS` while keeping `tests/test_v2_ask_proof.py` byte-identical to `origin/main`.

## 2. Green run on `mo2162-trim-ask-py`

### Proof command
```sh
python3 -c "import sys,subprocess;n=sum(1 for l in open('coordinator/v2/ask.py') if l.strip() and not l.strip().startswith('#'));print('LINES',n,'BUDGET',350);n>350 and (print('OVER BUDGET'),sys.exit(1));sys.exit(subprocess.call([sys.executable,'-m','unittest','tests.test_v2_ask_proof']))"
```
Output (exit 0):
```text
LINES 345 BUDGET 350
.......
----------------------------------------------------------------------
Ran 7 tests in 5.313s

OK
```

### Verbose unit test run (`tests/test_v2_ask_proof.py` byte-identical to `origin/main`)
```sh
python3 -m unittest -v tests.test_v2_ask_proof
```
Output (exit 0):
```text
test_stdlib_only_and_zero_io (tests.test_v2_ask_proof.V2AskConstraintsTests) ... ok
test_bad_inputs_unknown_shapes_and_partial_failure (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_dedup_once_per_decision_and_board_routing (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_mid_wait_state_changes_deadline_precedence_and_edge_lifecycle (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_multi_value_repos_and_journal_state_contract (tests.test_v2_ask_proof.V2AskPolicyTests) ... ok
test_replay_2026_12_02_and_2026_12_03_collapses_old_duplicates (tests.test_v2_ask_proof.V2AskReplayRealJournalTests) ... ok
test_replay_2026_12_05_and_cumulative_reconciled_with_legacy (tests.test_v2_ask_proof.V2AskReplayRealJournalTests) ... ok

----------------------------------------------------------------------
Ran 7 tests in 5.793s

OK
```

### After line count
```sh
grep -v -E '^\s*(#|$)' coordinator/v2/ask.py | wc -l
# 345
```
Delta: **644 -> 345 code lines** (-299 code lines, -46.4%, under 350 budget).

### Bit-for-bit behavioral parity vs `origin/main`
Compared `origin/main:coordinator/v2/ask.py` against trimmed `coordinator/v2/ask.py` across all 44,014 shared rows of `~/.local/state/coordinator/journal/events-2026-12.jsonl` (`evaluate`, `board="owner"`, `board="decisions"`), `Card.to_board_dict()`, `raise_event`, `answer_event`, and synthetic edge cases (`board_cli` raise/patch, `coordq` answer, `rows` mapping key, `.events` object, late PR-to-ticket merge):
```text
Comparing on 44014 real journal rows (out of 44016)...
BIT-FOR-BIT PARITY: PASS across 43,900+ real journal rows (cards, to_board_dict, by_board, withdrawn, deduped, events, unknown) + all edge cases!
```
