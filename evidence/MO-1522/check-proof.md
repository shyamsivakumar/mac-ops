# MO-1522 check proof

| Run | Command | Result |
|---|---|---|
| origin/main 794ec92a | `python3 -m unittest tests.test_claims_per_function_proof` | FAILED (3 of 4): a `file::fn` claim never conflicts |
| this branch | same | OK (4 tests) |
| this branch | `/usr/bin/python3 -m unittest` | OK, Ran 1319 |
