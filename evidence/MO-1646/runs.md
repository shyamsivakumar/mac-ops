# Request ID grammar

## Red on origin/main

Base commit `e219ad588ba92d01f94b307ead1c0159e241e2b3`.

`python3 -m unittest tests.test_request_id_grammar`

```text
ModuleNotFoundError: No module named 'tests.test_request_id_grammar'
FAILED (errors=1)
```

With only the new test copied into the detached baseline, the old hold lookup accepted a repo reference that the journal grammar rejects.

`python3 -m unittest tests.test_request_id_grammar.RequestIdGrammarTest.test_rejects_malformed_gate_receipts`

```text
FAIL: test_rejects_malformed_gate_receipts
AssertionError: ('o:r#5', 'prompt hold') is not None
FAILED (failures=1)
```

## Green on the branch

`python3 -m unittest -v tests.test_request_id_grammar`

```text
test_hold_is_pinned_to_the_current_head_and_thread ... ok
test_parse_keeps_other_journal_id_kinds ... ok
test_parser_and_hold_lookup_share_gate_grammar ... ok
test_rejects_malformed_gate_receipts ... ok
Ran 4 tests
OK
```
