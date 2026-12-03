# Gate failing test replay

Five of five historical Major findings received a runnable attachment. Each attached file produced `FAILED (failures=1)` on the journal's FAIL head and `OK` on the fixed pull request head with the same command.

The FAIL heads came from the mac-ops `gate_verdict` journal. The fixed heads came from the merged GitHub pull requests. The attachments were reconstructed for this replay from the findings and their fixes. The supervisor and lease cases reuse the regression assertions from those fixes.

The replay imported `proof_run` with `PYTHONPATH=coordinator/bin` and called `finding_test_red('.', head, attachment)` once per SHA and attachment. The command, path and file content below are sufficient to reconstruct each call.

## PR #1458

CRLF prevented a Fault line from matching.

FAIL head `4a7adfe674bb42b92babe71893dd3652bc42b30f` and fixed PR head `5f2798f08cb4252ce3c1ad59b556c568db6990c4`.

Command `python3 -m unittest tests.test_gate_replay_1458` and path `tests/test_gate_replay_1458.py`.

```text
FAIL head: AssertionError: unexpectedly None
FAIL head: Ran 1 test in 0.000s
FAIL head: FAILED (failures=1)
Fixed head: Ran 1 test in 0.000s
Fixed head: OK
```

```python
import sys
import unittest
sys.path[:0] = ["coordinator/bin", "coordinator/overnight"]
from lane_driver import VERIFY_FAULT_RE

class Replay(unittest.TestCase):
    def test_fault_line_from_crlf_ticket(self):
        self.assertIsNotNone(VERIFY_FAULT_RE.search("Fault: no result\r\n"))
```

## PR #1544

The dispatcher rechecked a ticket it already knew was closed.

FAIL head `5db4e99690de6fb7640648b81dacb7ff2407b26f` and fixed PR head `f9ec72f03f896a7bd467cdae88f41488f5340a46`.

Command `python3 -m unittest tests.test_gate_replay_1544` and path `tests/test_gate_replay_1544.py`.

```text
FAIL head: AssertionError: Expected 'gh_json' to be called once. Called 2 times.
FAIL head: Ran 1 test in 0.068s
FAIL head: FAILED (failures=1)
Fixed head: Ran 1 test in 0.070s
Fixed head: OK
```

```python
import unittest
from tests import test_supervisor_acts_proof as original
import json, plistlib
from pathlib import Path
from unittest.mock import patch
at, REPO = original.at, original.REPO
class Replay(unittest.TestCase):
    def test_dispatch_remembers_closed_ticket_attempt(self):
        case = original.SupervisorActsProof()
        self.addCleanup(case.doCleanups)
        case.setUp()
        def replay_test_dispatch_remembers_closed_ticket_attempt(self):
            self.append("11:10:00", "ticket_started", ticket=1499, attempt=1, kind="build")
            q = self.make_dispatcher()
            service = Path(original.__file__).resolve().parents[1] / "coordinator/launchd/dev.coordinator.dispatch.plist"
            entrypoint, *argv = plistlib.loads(service.read_bytes())["ProgramArguments"]

            def dispatch():
                if Path(entrypoint).name == "coordq":
                    with patch.object(q.sys, "argv", [entrypoint, *argv]):
                        q.main()
                else:
                    self.sup.dispatch(q)

            endpoint = f"repos/{REPO}/issues/1499"
            closed = [{"state": "closed", "labels": [{"name": "stage:started"}]}]
            with patch.object(q, "gh_json", return_value=closed) as github:
                dispatch()
                self.now = at("12:28:05")
                self.append("12:28:00", "dropped", ticket=1499, attempt=1, kind="build")
                dispatch()
            github.assert_called_once_with(endpoint)
            self.assertEqual(q.load()["items"], [])
            receipts = [row for line in self.journal.read_text().splitlines()
                        if (row := json.loads(line))["actor"] == "supervisor"]
            self.assertEqual([(row["event"], row["data"]["key"]) for row in receipts],
                             [("issue_already_closed", f"ticket:{REPO}#1499:a1")])

            self.now = at("12:28:35")
            self.append("12:28:10", "ticket_started", ticket=1499, attempt=2, kind="build")
            self.receipts[f"ticket:{REPO}#1499:a2"] = "builder-1499"
            (self.root / "dispatch-receipts.json").write_text(json.dumps(self.receipts))
            with patch.object(q, "gh_json", wraps=q.gh_json) as github:
                dispatch()
            self.assertEqual(github.call_args_list[0].args, (endpoint,))
            self.assertEqual([item["title"] for item in q.load()["items"]], [f"resend ticket:{REPO}#1499:a2"])
        replay_test_dispatch_remembers_closed_ticket_attempt(case)
```

## PR #1557

A ticket start bypassed the selected lease duration.

FAIL head `c448a8f99325c3b9e09c3089f00703835c870039` and fixed PR head `b9aae060ad54da6c0a7e9b5a914559866759b6c7`.

Command `python3 -m unittest tests.test_gate_replay_1557` and path `tests/test_gate_replay_1557.py`.

```text
FAIL head: AssertionError: 14400.0 != 259
FAIL head: Ran 1 test in 0.074s
FAIL head: FAILED (failures=1)
Fixed head: Ran 1 test in 0.065s
Fixed head: OK
```

```python
import unittest
from tests import test_supervisor_claim_holds_proof as original
board_proof = original.board_proof
class Replay(unittest.TestCase):
    def test_ascend_ticket_start_uses_learned_lease(self):
        case = original.SupervisorClaimHoldsProof()
        self.addCleanup(case.doCleanups)
        case.setUp()
        def replay_test_ascend_ticket_start_uses_learned_lease(self):
            fixture = board_proof.TicketClaimsProof()
            self.addCleanup(fixture.doCleanups)
            fixture.setUp()
            fixture.prepare_ticket_commands()
            board_proof.ticket.load_config()["repos"][board_proof.REPO]["ascend"] = True
            board_proof.journal.emit("claim_lease_learned", "supervisor", limits={"quick": 259, "": 600})

            fixture.start(board_proof.FIRST)

            held, = self.board.live()
            self.assertEqual(held["data"]["expires_at"] - held["ts"], 259)
            fixture.launch.assert_called_once()
        replay_test_ascend_ticket_start_uses_learned_lease(case)
```

## PR #1564

A branch mention triggered a repository tree lookup.

FAIL head `2a5e1a01decd9fc3e87dfb7aad0f48d18eb7c97f` and fixed PR head `a87a66de92a242880823f583d56ce31480305622`.

Command `python3 -m unittest tests.test_gate_replay_1564` and path `tests/test_gate_replay_1564.py`.

```text
FAIL head: AssertionError: Expected 'gh_json' to not have been called. Called 1 times.
FAIL head: Ran 1 test in 0.001s
FAIL head: FAILED (failures=1)
Fixed head: Ran 1 test in 0.000s
Fixed head: OK
```

```python
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, "coordinator/bin")
import close_check

class Replay(unittest.TestCase):
    def test_branch_mention_needs_no_tree_lookup(self):
        with patch.object(close_check, "gh_json", return_value={"tree": []}) as github:
            close_check._check_provided_files({"status": close_check.PASS}, "## Provides\nUses " + chr(96) + "origin/main" + chr(96) + ".",
                                              "fixture/repo", "a" * 40)
        github.assert_not_called()
```

## PR #1565

An import failure at the merge base was skipped after the test passed on head.

FAIL head `1eedbca61618ef16c248343caac761c2bad24a04` and fixed PR head `5e979259ea1ade4a635728b6ae7f6f8ecc64ae75`.

Command `python3 -m unittest tests.test_gate_replay_1565` and path `tests/test_gate_replay_1565.py`.

```text
FAIL head: AssertionError: Lists differ: [] != ['tests/test_regression.py']
FAIL head: Ran 1 test in 0.001s
FAIL head: FAILED (failures=1)
Fixed head: Ran 1 test in 0.001s
Fixed head: OK
```

```python
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, "coordinator/bin")
import proof_run

class Replay(unittest.TestCase):
    def test_merge_base_loader_error_after_head_pass(self):
        path = "tests/test_regression.py"
        with patch.object(proof_run, "_resolve", side_effect=lambda repo, ref: ref), \
             patch.object(proof_run, "_git", return_value=b""), \
             patch.object(proof_run, "_checkout", return_value=unittest.mock.MagicMock()) as checkout, \
             patch.object(proof_run, "_execute", side_effect=[
                 (0, "Ran 1 test in 0.0s\nOK", False),
                 (1, "ERROR: test_regression (unittest.loader._FailedTest)\nRan 1 test in 0.0s", False),
             ]):
            checkout.return_value.__enter__.return_value = ("checkout", {})
            outcomes = proof_run.revert_to_red(".", "old", "fixed", [path])
        self.assertEqual(outcomes["red"], [path])
```
