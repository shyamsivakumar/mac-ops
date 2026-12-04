# Test-only PR proof

On baseline `047e5f52`, adding only the new cases and running
`python3 -m unittest tests.test_revert_to_red_overlay` gave
`AssertionError: Expected 'revert_to_red' to not have been called. Called 1 times.`
The new case changed two test modules and their data after the last runtime commit.

On the fix, running
`python3 -m unittest tests.test_revert_to_red_overlay tests.test_revert_to_red_proof`
gave `Ran 18 tests` and `OK`. A runtime deletion still made its test red
on the base. A failing test on a test-only head still appeared in `skipped`
with `head_not_green`.

The existing gate fixture also accepts a passing test-only head, with
`state: green`, no proof-fetch failure, and the test listed in `head_only`:

```bash
python3 - <<'GATE'
import hashlib
from tests.test_revert_to_red_proof import REPO, TEST, RevertToRedProof

case = RevertToRedProof()
try:
    case.setUp()
    (case.repo / "value").write_text("broken")
    command = 'test "$(cat value)" = broken'
    case.issue["body"] = f"Proof command: {command}"
    case.coordq.journal.emit("proof_rescoped", "ticket", repo=REPO, ticket=1561,
                            proofSha=hashlib.sha256(command.encode()).hexdigest())
    case.write_test(TEST, "self.assertEqual(Path('value').read_text(), 'broken')")
    proof, record, fetch = case.gate(TEST)
    print("gate proof state:", record.get("state"), "| fetch failures:", fetch)
    print(record.get("tail", "").splitlines()[-1])
    assert record["state"] == "green" and not fetch
    assert '"head_only": ["tests/test_regression.py"]' in proof
finally:
    case.doCleanups()
GATE
```
