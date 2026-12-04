import os
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from coordinator.bin import proof_run

REGRESSION = "tests/test_regression.py"
CONTROL = "tests/test_control.py"
FAILS_ON_HEAD = "tests/test_fails_on_head.py"


class RevertToRedOverlay(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        self.repo = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.git("init", "-q")
        (self.repo / "tests").mkdir()
        (self.repo / "evidence").mkdir()
        (self.repo / "value").write_text("broken")
        (self.repo / "evidence/old").touch()
        self.base = self.commit("base")
        (self.repo / "value").write_text("fixed")
        (self.repo / "evidence/old").unlink()
        (self.repo / "evidence/check.py").write_text(
            "from pathlib import Path\n"
            "def check(test):\n"
            "    test.assertEqual(Path('value').read_text(), 'fixed')\n"
        )
        self.write_test(REGRESSION, "check(self)", "import runpy\ncheck = runpy.run_path('evidence/check.py')['check']\n")
        self.write_test(CONTROL, "self.assertFalse(Path('evidence/old').exists())")
        self.write_test(FAILS_ON_HEAD, "self.fail('broken on head')")
        self.head = self.commit("head")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.com", *args],
            cwd=self.repo, text=True, timeout=15,
        ).strip()

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def write_test(self, path, assertion, setup=""):
        (self.repo / path).write_text(
            "import unittest\nfrom pathlib import Path\n"
            f"{setup}\nclass Fixture(unittest.TestCase):\n"
            f"    def test_value(self):\n        {assertion}\n"
        )

    def replay(self, *tests):
        return proof_run.revert_to_red(str(self.repo), self.base, self.head, tests)

    def test_evidence_helper_and_removal_keep_the_runtime_base(self):
        self.assertEqual(self.replay(REGRESSION, CONTROL, FAILS_ON_HEAD), {
            "red": [REGRESSION],
            "green": [CONTROL],
            "skipped": [FAILS_ON_HEAD],
            "skip_reasons": {FAILS_ON_HEAD: "head_not_green"},
        })

    def test_overlay_restore_failure_skips_every_test(self):
        with patch.object(proof_run, "_git", side_effect=[
            f"{REGRESSION}\0{CONTROL}\0".encode(), subprocess.CalledProcessError(1, ["git", "restore"]),
        ]), patch.object(proof_run, "_execute") as execute:
            result = self.replay(REGRESSION, CONTROL)
        execute.assert_not_called()
        self.assertEqual(result["skipped"], [REGRESSION, CONTROL])
        self.assertEqual(result["skip_reasons"], dict.fromkeys((REGRESSION, CONTROL), "overlay_failed"))
        self.assertEqual(self.git("worktree", "list", "--porcelain").count("worktree "), 1)

    def test_timeout_and_base_crash_report_the_side_that_failed(self):
        ok = (0, "Ran 1 test in 0.000s\nOK\n", False)
        timeout = (124, "", True)
        crash = (1, "no test summary", False)
        with patch.object(proof_run, "_execute", side_effect=[ok, crash, timeout, ok, timeout]):
            result = self.replay(REGRESSION, CONTROL, FAILS_ON_HEAD)
        self.assertEqual(result["skip_reasons"], {
            REGRESSION: "base_crash", CONTROL: "head_timeout", FAILS_ON_HEAD: "base_timeout",
        })

    def test_completed_base_run_without_executed_tests_names_why(self):
        for count, summary, reason in [(0, "OK", "base_no_tests"), (1, "OK (skipped=1)", "base_all_skipped")]:
            with patch.object(proof_run, "_execute", return_value=(0, f"Ran {count} tests in 0.000s\n{summary}", False)):
                self.assertEqual(proof_run._test_exit(REGRESSION, "", "", {}, reverted=True), reason)

    def test_test_only_changes_run_all_selected_tests_on_head(self):
        (self.repo / "evidence/fixture").write_text("updated")
        self.write_test(CONTROL, "self.assertEqual(Path('evidence/fixture').read_text(), 'updated')")
        self.write_test(FAILS_ON_HEAD, "self.fail('test-only failure')")
        tip = self.commit("tighten tests and update test data")
        with patch.object(proof_run, "revert_to_red", wraps=proof_run.revert_to_red) as replay:
            base, result = proof_run.revert_changed_tests(str(self.repo), self.head, tip)
        self.assertEqual(base, self.head)
        replay.assert_not_called()
        self.assertEqual(result["head_only"], [CONTROL])
        self.assertEqual(result["skipped"], [FAILS_ON_HEAD])
        self.assertEqual(result["skip_reasons"], {FAILS_ON_HEAD: "head_not_green"})

    def test_runtime_deletion_still_requires_a_regression(self):
        (self.repo / "value").unlink()
        self.write_test(CONTROL, "self.assertFalse(Path('value').exists())")
        tip = self.commit("delete runtime file")
        base, result = proof_run.revert_changed_tests(str(self.repo), self.head, tip)
        self.assertEqual(base, self.head)
        self.assertEqual(result, {"red": [CONTROL], "green": [], "skipped": []})
