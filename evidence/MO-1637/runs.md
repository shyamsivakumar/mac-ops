# M17a GitHub read proof

The baseline was `0fcb3644185e860d2acc0c45dde19c9af6859e69`. The detached baseline checkout received only the new proof module. The test used the real quota guard and a fake `gh` subprocess with 1,499 core calls against a 1,500-call floor.

```text
$ python3 -m unittest tests.test_gh_read_helper_proof
FAIL: test_optional_close_check_obeys_the_shared_floor
AssertionError: RuntimeError not raised
Ran 8 tests
FAILED (failures=1, errors=8)
```

The same command on the candidate passed all eight tests. The optional read checked the quota without launching the target command. The required read launched the target command at the same floor and recorded one paid core call.

```text
$ python3 -m unittest tests.test_gh_read_helper_proof
........
Ran 8 tests
OK
```

The direct-call search found two matches at the baseline and zero on the candidate. The classifier has one definition in `gh_gateway.py`.

```sh
rg 'subprocess.run\(\["gh"' coordinator/bin/close_check.py
rg '^def classify\(stderr\)' coordinator/bin/{ticket,gh_gateway.py}
```

The format of the full check receipt comes from the repository checker. See [check-proof.md](check-proof.md).
