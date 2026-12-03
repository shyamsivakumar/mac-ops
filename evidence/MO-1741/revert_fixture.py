import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    import gh_gateway
    import merge_watch
    import tick_health

REPO = "shyamsivakumar/mac-ops"


class RevertMerge(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.checkout = self.root / "seed"
        self.checkout.mkdir()
        self.remote = self.root / "fixture.git"
        env = patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.root / "journal"),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{self.remote}.insteadOf",
            "GIT_CONFIG_VALUE_0": f"https://github.com/{REPO}.git",
            "GIT_AUTHOR_NAME": "Fixture", "GIT_COMMITTER_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.test", "GIT_COMMITTER_EMAIL": "fixture@example.test",
        })
        env.start()
        self.addCleanup(env.stop)
        self.git(self.checkout, "init", "-b", "test-base")
        selftest = "marker = 'seed'\n" + "\n" * 12 + "raise SystemExit({})\n"
        self.commit("selftest.py", selftest.format(0))
        self.git(self.checkout, "switch", "-c", "seed-failure")
        self.commit("selftest.py", selftest.format(1))
        self.git(self.checkout, "switch", "test-base")
        self.git(self.checkout, "merge", "--no-ff", "seed-failure")
        self.bad = self.git(self.checkout, "rev-parse", "HEAD")
        self.git(self.checkout, "switch", "-c", "seed-unrelated")
        self.commit("unrelated", "keep me")
        self.git(self.checkout, "switch", "test-base")
        self.git(self.checkout, "merge", "--no-ff", "seed-unrelated")
        self.git(self.checkout, "branch", "main")
        self.git(self.checkout, "clone", "--bare", str(self.checkout), str(self.remote))
        installer = self.checkout / "install_coordinator.py"
        installer.write_text(
            "import sys\nfrom pathlib import Path\n"
            "assert sys.argv[1:] == ['install']\n"
            "Path('installed').touch()\n"
        )
        receipt = patch.object(merge_watch.journal, "installation_receipt")
        receipt.start().return_value = {"checkout": str(self.checkout), "source_sha": self.bad}
        self.addCleanup(receipt.stop)
        self.branch = f"auto-revert-{self.bad}"
        self.commands = []
        self.number = None
        self.landed = None
        self.move_head = False
        self.advance_main = False
        self.base_when_created = None
        self.lose_merge_reply = False
        gh = patch.object(gh_gateway, "run", side_effect=self.gh)
        gh.start()
        self.addCleanup(gh.stop)

    @staticmethod
    def git(directory, *args):
        return subprocess.check_output(
            ["git", "-C", str(directory), *args], stderr=subprocess.PIPE, text=True, timeout=10,
        ).rstrip("\n")

    def commit(self, name, contents):
        (self.checkout / name).write_text(contents)
        self.git(self.checkout, "add", name)
        self.git(self.checkout, "commit", "-m", name)

    def gh(self, argv, **kwargs):
        args = argv[1:]
        self.commands.append(args)
        if args[:2] == ["api", f"repos/{REPO}/commits/{self.bad}/pulls"]:
            result = [
                {"number": 6, "merge_commit_sha": "a" * 40, "merged_at": "yesterday", "base": {"ref": "main"}},
                {"number": 7, "merge_commit_sha": self.bad, "merged_at": "today", "base": {"ref": "main"}},
            ]
        elif args[:2] == ["pr", "list"]:
            self.assertIn(self.branch, args)
            result = [{"number": self.number}] if self.number else []
        elif args[:2] == ["pr", "create"]:
            self.assertEqual(args[args.index("--head") + 1], self.branch)
            self.assertEqual(args[args.index("--base") + 1], "main")
            self.assertEqual(args[args.index("--title") + 1], "Revert #7")
            self.assertIsNone(self.number)
            self.number = 8
            self.base_when_created = self.git(self.remote, "rev-parse", "main")
            return subprocess.CompletedProcess(argv, 0, f"https://github.com/{REPO}/pull/8\n", "")
        elif args[:3] == ["pr", "view", "8"]:
            if self.advance_main:
                base = self.git(self.remote, "rev-parse", "main")
                tree = self.git(self.remote, "rev-parse", f"{base}^{{tree}}")
                newest = self.git(self.remote, "commit-tree", tree, "-p", base, "-m", "Concurrent change")
                self.git(self.remote, "update-ref", "refs/heads/main", newest, base)
                self.advance_main = False
            result = {
                "number": 8, "baseRefName": "main", "baseRefOid": self.base_when_created,
                "headRefName": self.branch,
                "headRefOid": "f" * 40 if self.move_head else self.git(self.remote, "rev-parse", self.branch),
                "isCrossRepository": False, "state": "MERGED" if self.landed else "OPEN",
                "mergeCommit": {"oid": self.landed} if self.landed else None,
            }
        elif args[:3] == ["pr", "merge", "8"]:
            head = self.git(self.remote, "rev-parse", self.branch)
            self.assertEqual(args, ["pr", "merge", "8", "-R", REPO, "--squash", "--match-head-commit", head])
            parent = self.git(self.remote, "rev-parse", "main")
            tree = self.git(self.remote, "merge-tree", "--write-tree", parent, head)
            self.landed = self.git(self.remote, "commit-tree", tree, "-p", parent, "-m", "Revert #7")
            self.git(self.remote, "update-ref", "refs/heads/main", self.landed, parent)
            if self.lose_merge_reply:
                return subprocess.CompletedProcess(argv, 1, "", "response lost")
            result = {}
        else:
            self.fail(f"Unexpected gh command: {args}")
        return subprocess.CompletedProcess(argv, 0, json.dumps(result), "")

    def revert(self):
        return merge_watch.revert_merge(REPO, self.bad, signal="selftest", before=True, after=False)

    def test_seeded_merge_reverts_with_an_exact_pr_and_reinstalls(self):
        def sample(ref, ts):
            head = self.git(self.remote, "rev-parse", ref)
            check = self.git(self.remote, "show", f"{head}:selftest.py")
            code = subprocess.run([sys.executable, "-I", "-c", check], timeout=10).returncode
            with patch.object(tick_health.time, "time", return_value=ts):
                return tick_health.merge_health_tick(
                    [], head=head, selftest="FAIL" if code else "PASS",
                    journal_write=True, pending={"gate_runs": False, "builder_starts": False}, load=0,
                )

        baseline = sample(f"{self.bad}^1", 9)
        first_tick = sample(self.bad, 11)
        newer = self.git(self.remote, "rev-parse", "main")
        self.assertNotEqual(self.bad, newer)
        later_edit = self.git(self.remote, "show", "main:selftest.py").replace("'seed'", "'keep this edit'")
        self.commit("selftest.py", later_edit + "\n")
        self.git(self.remote, "fetch", str(self.checkout), "test-base")
        self.git(self.remote, "update-ref", "refs/heads/main", self.git(self.remote, "rev-parse", "FETCH_HEAD"), newer)
        [regression] = merge_watch.post_merge_watch(
            [baseline, first_tick], {"sha": self.bad, "parent": baseline["head"], "ts": 10},
        )
        target = regression.pop("merge")
        with patch.object(subprocess, "check_output", wraps=subprocess.check_output) as runner:
            self.assertTrue(merge_watch.revert_merge(REPO, target, **regression))
        [pushed] = [call.args[0] for call in runner.call_args_list if "push" in call.args[0]]
        self.assertFalse(any(arg.startswith(("--force", "-f", "+")) for arg in pushed))
        self.assertTrue(pushed[-1].endswith(f":refs/heads/{self.branch}"))
        self.assertTrue(sample("main", 12)["data"]["selftest"])
        self.assertIn("marker = 'keep this edit'", self.git(self.remote, "show", "main:selftest.py"))
        self.assertEqual(self.git(self.remote, "show", "main:unrelated"), "keep me")
        self.assertEqual(self.git(self.remote, "diff-tree", "--no-commit-id", "--name-only", "-r", self.landed), "selftest.py")
        self.assertTrue((self.checkout / "installed").is_file())
        [event] = merge_watch.journal.recent_rows()
        self.assertEqual((event["event"], event["pr"]), ("auto_revert", 8))
        self.assertEqual(
            [event["data"][key] for key in ("merge", "signal", "before", "after", "revert")],
            [self.bad, "selftest", True, False, self.landed],
        )
        call_count = len(self.commands)
        self.assertTrue(self.revert())
        self.assertEqual(len(self.commands), call_count)
        print("test-base: tick 1 detected the older bad SHA, PR #8 restored selftest, one auto_revert receipt")

    def test_bad_input_causes_no_github_calls(self):
        self.assertFalse(merge_watch.revert_merge(REPO, "--force"))
        self.assertFalse(merge_watch.revert_merge("other/repo", self.bad))
        self.assertEqual(self.commands, [])

    def test_moved_pr_head_refuses_merge(self):
        self.move_head = True
        base = self.git(self.remote, "rev-parse", "main")
        self.assertFalse(self.revert())
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), base)
        self.assertFalse((self.checkout / "installed").exists())
        self.assertEqual(list(merge_watch.journal.recent_rows()), [])

    def test_moved_main_refuses_merge_and_resumes_with_the_recorded_base_stale(self):
        self.advance_main = True
        self.assertFalse(self.revert())
        self.assertEqual(self.number, 8)
        self.assertIsNone(self.landed)
        self.assertNotEqual(self.base_when_created, self.git(self.remote, "rev-parse", "main"))
        self.assertTrue(self.revert())
        self.assertEqual(sum(args[:2] == ["pr", "merge"] for args in self.commands), 1)

    def test_off_target_branch_refuses_to_open_a_pr(self):
        base = self.git(self.remote, "rev-parse", "main")
        self.git(self.remote, "update-ref", f"refs/heads/{self.branch}", base)
        self.assertFalse(self.revert())
        self.assertIsNone(self.number)
        self.assertEqual(self.git(self.remote, "rev-parse", "main"), base)
        self.assertEqual(list(merge_watch.journal.recent_rows()), [])

    def test_lost_merge_reply_resumes_without_a_second_merge(self):
        self.lose_merge_reply = True
        self.assertFalse(self.revert())
        self.assertEqual(list(merge_watch.journal.recent_rows()), [])
        self.assertTrue(self.revert())
        self.assertEqual(sum(args[:2] == ["pr", "merge"] for args in self.commands), 1)
        [event] = merge_watch.journal.recent_rows()
        self.assertEqual(event["event"], "auto_revert")
