"""The coupled-cell rule refuses by shared functions when both tickets claim functions (MO cell rule, 2026-12-03);
a ticket with no function claim keeps the whole-cell refusal."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("ticket_cell_fn", str(ROOT / "coordinator/bin/ticket"))
spec = importlib.util.spec_from_loader("ticket_cell_fn", loader)
ticket = importlib.util.module_from_spec(spec)
loader.exec_module(ticket)
Q = "coordinator/bin/coordq"


class FunctionAwareCells(unittest.TestCase):
    def test_disjoint_functions_are_allowed(self):
        self.assertIs(ticket.function_overlap([f"{Q}::gate_args", "tests/t.py"], [f"{Q}::reviewer_model", "coordinator/bin/route.py::place"]), False)

    def test_shared_function_is_refused_and_named(self):
        self.assertEqual(ticket.function_overlap([f"{Q}::gate_args,cmd_gatekeep"], [f"{Q}::cmd_gatekeep"]), {f"{Q}::cmd_gatekeep"})

    def test_whole_file_of_a_shared_file_is_refused(self):
        self.assertEqual(ticket.function_overlap([f"{Q}::gate_args", "coordinator/bin/gate_policy.py"], ["coordinator/bin/gate_policy.py::bar"]),
                         {"coordinator/bin/gate_policy.py::bar"})

    def test_no_function_claim_keeps_the_whole_cell_refusal(self):
        self.assertIs(ticket.function_overlap(["coordinator/bin/runner.py"], [f"{Q}::gate_args"]), True)

    def test_unqualified_ticket_is_refused_and_journaled(self):
        repo = "owner/repo"
        request = f"ticket:{repo}#2:a1"
        issue = {"number": 1, "body": ""}
        for mode in ("shadow", "function"):
            settings = {"checkout": ".", "projectId": "test", "cellRule": mode}
            for own, other in ((["a.py::run"], ["a.py"]), (["a.py"], ["a.py::run"])):
                row = {"repo": repo, "ticket": 2, "attempt": 1, "event": "ticket_started", "data": {"scope": other}}
                with self.subTest(mode=mode, own=own), \
                        patch.object(ticket, "cell_scope", return_value=lambda files: {("job", "target")}), \
                        patch.object(ticket, "ticket_scope", return_value=own), \
                        patch.object(ticket, "active_builder_requests", return_value=[request]), \
                        patch.object(ticket.journal, "recent_rows", return_value=[row]), \
                        patch.object(ticket.journal, "emit") as emit:
                    hits = ticket.cell_overlaps(None, repo, issue, settings)
                    self.assertEqual(hits, [(2, "coupled cell job x target")])
                    emit.assert_called_once_with(
                        "cell_rule_shadow", "ticket", repo=repo, ticket=1,
                        data={"other": 2, "cells": [["job", "target"]], "old": "refuse",
                              "new": "refuse", "functions": []},
                    )

    def test_default_mode_is_the_old_job_rule(self):
        self.assertEqual(ticket.CONFIG_CELL_RULE.__doc__, None)
        src = (ROOT / "coordinator/bin/ticket").read_text()
        self.assertIn('load_config().get("cellRule", "job")', src)


if __name__ == "__main__":
    unittest.main()
