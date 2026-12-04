"""ticket size lets a ticket edit the existing tests, selftest and receipt its own Scope In names; any other existing
proof or test stays refused (R4c #1661, 2026-12-04: attempts 4-6 stopped on this)."""
import importlib.machinery, importlib.util, io, unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("ticket_size_scoped", str(ROOT / "coordinator/bin/ticket"))
spec = importlib.util.spec_from_loader("ticket_size_scoped", loader)
ticket = importlib.util.module_from_spec(spec)
loader.exec_module(ticket)
BODY = "## Scope and non-goals\nIn:\n- `coordinator/overnight/selftest.py`\n- `tests/test_core_names_no_backend.py`\n\nOut:\n- t56\n"


def f(name):
    return {"filename": name, "status": "modified", "additions": 1, "deletions": 0, "patch": "+# x"}


class ScopedEdits(unittest.TestCase):
    def run_size(self, files):
        cfg = {"repos": {"shyamsivakumar/mac-ops": {"key": "MO"}}}
        with mock.patch.object(ticket, "load_config", return_value=cfg), \
             mock.patch.object(ticket, "diff_files", return_value=files), \
             mock.patch.object(ticket, "gh_json", return_value={"body": BODY}), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            try:
                ticket.cmd_size(SimpleNamespace(repo="shyamsivakumar/mac-ops", issue=1661, base="origin/main"))
                return 0, ""
            except SystemExit as e:
                return e.code, err.getvalue()

    def test_scoped_test_selftest_and_receipt_pass(self):
        code, _ = self.run_size([f("coordinator/overnight/selftest.py"), f("tests/test_core_names_no_backend.py"),
                                 f("evidence/MO-1661/check-proof.md")])
        self.assertEqual(code, 0)

    def test_unscoped_existing_test_is_still_refused(self):
        code, err = self.run_size([f("tests/test_design_matrix.py")])
        self.assertEqual(code, 1)
        self.assertIn("edited an existing proof or test: tests/test_design_matrix.py", err)


if __name__ == "__main__":
    unittest.main()
