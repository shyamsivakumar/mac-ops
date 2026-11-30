import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import gate_bar
import gate_policy


def load_ticket():
    loader = importlib.machinery.SourceFileLoader("ticket_del_only", str(ROOT / "coordinator/bin/ticket"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class DeletionOnlyExceptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ticket = load_ticket()

    def test_deletion_only_summary_qualifies_and_rejects_boundaries(self):
        # 20 deleted runtime files + deleted tests/fixtures/proofs + 150 kept unwiring lines + added evidence proof
        files = [
            *[{"filename": f"old/mod_{i}.py", "status": "removed", "additions": 0, "deletions": 500} for i in range(20)],
            {"filename": "tests/test_old_mod.py", "status": "removed", "additions": 0, "deletions": 200},
            {"filename": "fixtures/old.json", "status": "removed", "additions": 0, "deletions": 80},
            {"filename": "bot1/scripts/old_proof.cjs", "status": "removed", "additions": 0, "deletions": 40},
            {"filename": "src/routes.ts", "status": "modified", "additions": 50, "deletions": 100},
            {"filename": "evidence/AT-113/check-proof.md", "status": "added", "additions": 60, "deletions": 0},
        ]
        summary = gate_policy.deletion_only_summary(files)
        self.assertEqual(summary, {"deleted_files": 23, "deleted_lines": 10320, "kept_files": 1, "kept_lines": 150})
        self.assertTrue(gate_policy.is_deletion_only(files))
        self.assertEqual(gate_policy.edited_proof_or_test(files), [])
        text = gate_policy.size_text(files, 150, 3)
        self.assertIn("Deletion-only exception applies", text)
        self.assertIn("150 changed lines in 1 kept files", text)

        # 151 kept unwiring lines -> rejected
        over_unwire = [*files[:-2], {"filename": "src/routes.ts", "status": "modified", "additions": 51, "deletions": 100}]
        self.assertIsNone(gate_policy.deletion_only_summary(over_unwire))
        self.assertFalse(gate_policy.is_deletion_only(over_unwire))
        self.assertIn("tests/test_old_mod.py", gate_policy.edited_proof_or_test(over_unwire))

        # Adding a non-evidence file -> rejected
        with_added = [*files, {"filename": "src/new_helper.ts", "status": "added", "additions": 5, "deletions": 0}]
        self.assertIsNone(gate_policy.deletion_only_summary(with_added))

        # Deleting only evidence/ -> rejected
        evidence_only = [{"filename": "evidence/old.md", "status": "removed", "additions": 0, "deletions": 10}]
        self.assertIsNone(gate_policy.deletion_only_summary(evidence_only))

        # Modified kept test file -> still flagged by edited_proof_or_test even under deletion-only
        with_edited_kept_test = [*files, {"filename": "tests/test_kept.py", "status": "modified", "additions": 0, "deletions": 0}]
        self.assertTrue(gate_policy.is_deletion_only(with_edited_kept_test))
        self.assertEqual(gate_policy.edited_proof_or_test(with_edited_kept_test), ["tests/test_kept.py"])

    def test_diff_files_preserves_removed_status_in_real_git_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = lambda *a: subprocess.run(["git", "-C", tmp, *a], check=True, capture_output=True, text=True)
            git("init", "-b", "main")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test")
            for rel, content in (("old/a.py", "x = 1\n" * 200), ("tests/test_a.py", "def test_a(): pass\n"),
                                 ("kept/app.py", "import old.a\nprint('ok')\n")):
                p = Path(tmp) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            git("add", ".")
            git("commit", "-m", "base")
            git("checkout", "-b", "cleanup")
            (Path(tmp) / "old/a.py").unlink()
            (Path(tmp) / "tests/test_a.py").unlink()
            (Path(tmp) / "kept/app.py").write_text("print('ok')\n")
            ev = Path(tmp) / "evidence/AT-1/check-proof.md"
            ev.parent.mkdir(parents=True, exist_ok=True)
            ev.write_text("CHECK: PASS\n")
            git("add", "-A")
            git("commit", "-m", "delete old")
            files = gate_policy.diff_files("main", cwd=tmp)
            by_name = {f["filename"]: f for f in files}
            self.assertEqual(by_name["old/a.py"]["status"], "removed")
            self.assertEqual(by_name["tests/test_a.py"]["status"], "removed")
            self.assertEqual(by_name["kept/app.py"]["status"], "modified")
            self.assertEqual(by_name["evidence/AT-1/check-proof.md"]["status"], "added")
            self.assertTrue(gate_policy.is_deletion_only(files))
            self.assertEqual(gate_policy.edited_proof_or_test(files), [])

    def test_gate_bar_and_brief_include_deletion_only_rule(self):
        self.assertIn("Deletion-only exception (Shyam, 2026-12-01)", gate_bar.GATE_BAR)
        self.assertIn("git grep / import walk", gate_bar.GATE_BAR)
        self.assertIn("Bot 1 and parity proofs", gate_bar.GATE_BAR)
        brief = gate_policy.build_gate_brief(
            {"key": "AT"}, "shyamsivakumar/alpha-agent", 500, 501, "a" * 40, False)
        self.assertIn("Exception (deletion-only PRs)", brief)
        self.assertIn("deleting any test that covers kept code is still a major finding", brief)

    def test_ticket_open_and_size_handle_deletion_only(self):
        cfg = {"limits": {"maxCodeLines": 150, "maxCodeFiles": 3}, "repos": {"shyamsivakumar/alpha-agent": {"key": "AT"}}}
        body_ok = (
            "Deletion-only: yes\n"
            "Size: 20,000 deleted lines, 40 unwiring lines (deletion-only)\n"
            "## Scope\nIn:\n- `a.py`\n- `b.py`\n- `c.py`\n- `d.py`\n- `e.py`\n"
            "Proof command: `timeout 900 bash scripts/check.sh`\n"
        )
        with patch.object(self.ticket, "template_status", return_value={}):
            self.assertIsNone(self.ticket.check_body(cfg, body_ok, []))
            body_over_unwire = body_ok.replace("40 unwiring lines", "180 unwiring lines")
            self.assertIn("kept/unwiring lines", self.ticket.check_body(cfg, body_over_unwire, []))
            body_regular = body_ok.replace("Deletion-only: yes\n", "").replace("(deletion-only)", "")
            self.assertIn("cap is 3", self.ticket.check_body(cfg, body_regular, []))

        files = [
            *[{"filename": f"old/f{i}.py", "status": "removed", "additions": 0, "deletions": 200} for i in range(5)],
            {"filename": "tests/test_f0.py", "status": "removed", "additions": 0, "deletions": 50},
            {"filename": "kept/router.py", "status": "modified", "additions": 5, "deletions": 10},
        ]
        args = SimpleNamespace(base="origin/main", repo="shyamsivakumar/alpha-agent", issue=500)
        buf = io.StringIO()
        with patch.object(self.ticket, "load_config", return_value=cfg), \
             patch.object(self.ticket, "diff_files", return_value=files), \
             redirect_stdout(buf):
            self.ticket.cmd_size(args)
        self.assertIn("deletion-only exception: 6 deleted files", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
