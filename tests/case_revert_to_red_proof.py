import contextlib
import hashlib
import io
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = "shyamsivakumar/mac-ops"
PROOF = 'test "$(cat value)" = fixed'
TEST = "tests/test_regression.py"
CONTROL = "tests/test_control.py"
OVERNIGHT = "coordinator/overnight"
SELFTEST = f"{OVERNIGHT}/selftest.py"


GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.com",
           "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.com"}


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, timeout=15, env=GIT_ENV,
    ).stdout.strip()


def write_test(repo, path, assertions):
    (repo / path).write_text(
        "import unittest\nfrom pathlib import Path\n\n"
        "class Fixture(unittest.TestCase):\n"
        f"    def test_value(self):\n        {assertions}\n"
    )


def commit(repo, message):
    git(repo, "add", ".")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


class RevertToRedProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template_root = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.template_root.cleanup)
        cls.template = Path(cls.template_root.name) / "repo"
        cls.template.mkdir()
        repo = cls.template
        git(repo, "init", "-qb", "main")
        (repo / "value").write_text("broken")
        (repo / "tests").mkdir()
        (repo / "tests/__init__.py").touch()
        (repo / "tests/fixtures").mkdir()
        (repo / "tests/fixtures/removed").touch()
        (repo / "tests/fixtures/changed").write_text("original")
        write_test(repo, CONTROL, "self.assertEqual(1 + 1, 2)")
        overnight = repo / OVERNIGHT
        overnight.mkdir(parents=True)
        (overnight / "overnight").write_text("import selftest\nselftest.run()\n")
        (overnight / "selftest.py").write_text("def run():\n    print('PASS fixture')\n")
        (overnight / "fixture_impl.py").write_text("original = True\n")
        cls.base = commit(repo, "base")
        (repo / "base-only").touch()
        cls.target = commit(repo, "target advanced after branch")
        git(repo, "switch", "-qc", "build", cls.base)

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.repo = root / "repo"
        shutil.copytree(self.template, self.repo, symlinks=True)
        self.journal = root / "journal"
        self.bin = Path(__file__).resolve().parents[1] / "coordinator/bin"
        stack.enter_context(patch.object(sys, "path", [str(self.bin), *sys.path]))
        import orb_bridge

        self.coordq = orb_bridge._coordq()
        self.settings = {"key": "MO", "checkout": str(self.repo), "proofRequired": True}
        self.issue = {"body": f"Proof command: {PROOF}", "user": {"login": "fixture"}}
        for patcher in (
            patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.journal),
                                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}),
            patch.object(self.coordq, "DIR", str(root / "queue")),
            patch.object(self.coordq, "REPLAY_DIR", str(root / "replay")),
            patch.object(self.coordq, "proofs_per_run", return_value=1),
            patch.object(self.coordq, "load_receipts", return_value={}),
            patch.object(self.coordq.journal, "installation_receipt", return_value={}),
            patch.object(self.coordq.journal, "assigned_arm", return_value=None),
            patch.object(self.coordq.alarms, "route_update", return_value="wrote"),
        ):
            stack.enter_context(patcher)
        (root / "queue").mkdir()
        self.base, self.target = self.__class__.base, self.__class__.target
        self.git("remote", "add", "origin", str(self.repo))
        (self.repo / "value").write_text("fixed")
        self.coordq.journal.emit("ticket_opened", "ticket", repo=REPO, ticket=1561,
                                 proof="red", proofSha=hashlib.sha256(PROOF.encode()).hexdigest())

    def git(self, *args):
        return git(self.repo, *args)

    def commit(self, message):
        return commit(self.repo, message)

    def write_test(self, path, assertions):
        write_test(self.repo, path, assertions)

    def gate(self, *paths, fetched_head=None):
        head = self.commit("fixture PR")
        self.git("update-ref", "refs/pull/7/head", fetched_head or head)
        key = f"gate:{REPO}#7:{head}"
        event = {"pr": f"{REPO}#7", "head": head, "scopeIssue": "1561",
                 "login": "fixture", "prAuthor": "fixture", "paths": ["value", *paths]}
        pull = {"head": {"sha": head}, "base": {"sha": self.target}}
        responses = {f"repos/{REPO}/issues/1561": [self.issue], f"repos/{REPO}/pulls/7": [pull]}
        with patch.object(self.coordq, "gh_json", side_effect=lambda key, **_: responses[key]), \
             contextlib.redirect_stdout(io.StringIO()):
            proof = self.coordq.proof_gate(self.settings, REPO, "7", event, key, False, set())
        rows = self.coordq.load()
        record = rows.get("proofHeads", {}).get(key, {})
        return proof, record, rows.get("proofFetch", {}).get(key, {})

    def test_refuses_when_every_changed_test_still_passes(self):
        self.write_test(TEST, "self.assertTrue(Path('value').is_file())")
        self.write_test(CONTROL, "self.assertEqual(2 + 2, 4)")
        proof, record, _ = self.gate(TEST, CONTROL)
        print(f"fixture PR with independent tests: {record.get('state')}\n{record.get('tail')}", flush=True)
        self.assertIsNone(proof, "revert_to_red should refuse the fixture PR")
        self.assertIn(TEST, record["tail"])
        self.assertIn(CONTROL, record["tail"])

    def test_passes_when_one_changed_test_goes_red_at_the_merge_base(self):
        self.write_test(TEST, "self.assertFalse(Path('base-only').exists())\n"
                             "        self.assertEqual(Path('value').read_text(), 'fixed')")
        self.write_test(CONTROL, "self.assertEqual(2 + 2, 4)")
        proof, record, _ = self.gate(TEST, CONTROL)
        print(f"fixture PR with a regression test: {record.get('state')}\n{record.get('tail')}", flush=True)
        self.assertIn("revert_to_red", proof)
        self.assertIn(self.base, record["tail"])
        self.assertIn(f'"red": ["{TEST}"]', record["tail"])
        self.assertIn(f'"green": ["{CONTROL}"]', record["tail"])
        self.assertEqual((self.repo / "value").read_text(), "fixed")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("worktree", "list", "--porcelain").count("worktree "), 1)

    def test_new_module_import_is_red_only_on_the_merge_base(self):
        (self.repo / "fixture_impl.py").write_text("implemented = True\n")
        (self.repo / TEST).write_text(
            "import unittest\nfrom fixture_impl import implemented\n"
            "class Fixture(unittest.TestCase):\n"
            "    def test_implementation(self):\n        self.assertTrue(implemented)\n"
        )
        proof, record, fetch = self.gate(TEST, "fixture_impl.py")
        summary = record.get("tail", fetch.get("error", "")).splitlines()[-1]
        print(f"new unittest module import: {record.get('state', 'deferred')}\n{summary}", flush=True)
        self.assertEqual(fetch, {}, summary)
        self.assertEqual(record["state"], "green")
        self.assertIn(f'"red": ["{TEST}"]', proof)

    def test_new_symbol_import_is_red_at_overnight_startup(self):
        (self.repo / OVERNIGHT / "fixture_impl.py").write_text("original = True\nimplemented = True\n")
        (self.repo / SELFTEST).write_text(
            "from fixture_impl import implemented\n"
            "def run():\n    assert implemented\n    print('PASS fixture')\n"
        )
        proof, record, fetch = self.gate(SELFTEST, f"{OVERNIGHT}/fixture_impl.py")
        summary = record.get("tail", fetch.get("error", "")).splitlines()[-1]
        print(f"new overnight symbol import: {record.get('state', 'deferred')}\n{summary}", flush=True)
        self.assertEqual(fetch, {}, summary)
        self.assertEqual(record["state"], "green")
        self.assertIn(f'"red": ["{SELFTEST}"]', proof)

    def test_fixtures_from_head_cannot_create_a_false_red(self):
        (self.repo / "tests/fixtures/added").write_text("control")
        (self.repo / "tests/fixtures/changed").write_text("updated")
        (self.repo / "tests/fixtures/removed").unlink()
        self.write_test(TEST, "self.assertEqual(Path('tests/fixtures/added').read_text(), 'control')\n"
                             "        self.assertEqual(Path('tests/fixtures/changed').read_text(), 'updated')\n"
                             "        self.assertFalse(Path('tests/fixtures/removed').exists())")
        proof, record, _ = self.gate(TEST, "tests/fixtures/added", "tests/fixtures/changed", "tests/fixtures/removed")
        print(f"fixture PR with changed test data: {record.get('state')}\n{record.get('tail')}", flush=True)
        self.assertIsNone(proof, "head test data must not turn an independent test red")
        self.assertIn(f'"green": ["{TEST}"]', record["tail"])

    def test_legacy_proof_still_checks_a_changed_test(self):
        next(self.journal.iterdir()).unlink()
        self.write_test(TEST, "self.assertTrue(Path('value').is_file())")
        proof, record, _ = self.gate(TEST)
        self.assertIsNone(proof, "revert_to_red should still refuse a legacy fixture PR")
        self.assertIn(TEST, record["tail"])

    def test_builder_brief_requests_failure_paths_and_named_tests(self):
        prefix = runpy.run_path(str(self.bin / "ticket"))["brief_prefix"]
        mac_ops = prefix({"repo": REPO})
        self.assertIn("'Failure paths tested' section", mac_ops)
        self.assertIn("name the test, selftest case or fixture", mac_ops)
        self.assertNotIn("Failure paths tested", prefix({"repo": "digitized/Concerning"}))

    def test_each_overnight_selftest_gets_its_full_budget(self):
        import proof_run

        self.assertTrue(hasattr(proof_run, "test_command"), "revert_to_red must run an overnight selftest")
        for path in ("coordinator/overnight/selftest.py", "tests/overnight_selftest_proof.py"):
            command = proof_run.test_command(path)
            self.assertIsNotNone(command, f"missing command for {path}")
            with patch.object(proof_run, "_execute", side_effect=[(0, "PASS fixture", False),
                                                                  (1, "FAIL fixture", False)]) as execute:
                head = proof_run._test_exit(path, command, "head", {})
                base = proof_run._test_exit(path, command, "base", {})
            self.assertEqual((head, base), (0, 1))
            self.assertEqual([call.kwargs["timeout"] for call in execute.call_args_list], [180, 180])

    def test_no_changed_test_keeps_existing_proof(self):
        proof, record, _ = self.gate()
        self.assertIn("this head (green)", proof)
        self.assertNotIn("revert_to_red", record["tail"])

    def test_unreadable_journal_counts_a_skip(self):
        (self.journal / "events-9999-12.jsonl").mkdir()
        proof, record, fetch = self.gate()
        self.assertEqual((proof, record, fetch.get("attempts")), (None, {}, 1))
        self.assertIn("Is a directory", fetch["error"])

    def test_head_moved_during_fetch_counts_a_skip(self):
        self.write_test(TEST, "self.assertEqual(Path('value').read_text(), 'fixed')")
        proof, record, fetch = self.gate(TEST, fetched_head=self.base)
        self.assertEqual((proof, record, fetch.get("attempts")), (None, {}, 1))
        self.assertIn("pull request head moved", fetch["error"])

    def test_test_collection_error_counts_a_skip(self):
        (self.repo / TEST).write_text("raise ImportError('test did not load')\n")
        proof, record, fetch = self.gate(TEST)
        self.assertEqual((proof, record, fetch.get("attempts")), (None, {}, 1))
        self.assertIn(f'"skipped": ["{TEST}"]', fetch["error"])
