"""The coupled-cell rule refuses by shared functions when both tickets claim functions (MO cell rule, 2026-12-03);
a ticket with no function claim keeps the whole-cell refusal."""
import importlib.machinery, importlib.util, unittest
from pathlib import Path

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

    def test_default_mode_is_the_old_job_rule(self):
        self.assertEqual(ticket.CONFIG_CELL_RULE.__doc__, None)
        src = (ROOT / "coordinator/bin/ticket").read_text()
        self.assertIn('load_config().get("cellRule", "job")', src)


if __name__ == "__main__":
    unittest.main()
