from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import ExitStack
import importlib.util
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "cleaner", Path(__file__).resolve().parents[1] / "scripts/worktree-cleaner/cleaner.py")
cleaner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleaner)
KNOWN, MISSING, NEW = (("fixture/one", char * 40) for char in "abc")
OTHER = ("fixture/two", MISSING[1])


class CommitCacheTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        scratch = Path(stack.enter_context(TemporaryDirectory()))
        self.cache, self.log = scratch / "github-commits.json", scratch / "gh-usage.jsonl"
        self.log.touch()
        self.now = 1_800_000_000
        self.errors = {
            MISSING: f"No commit found for SHA: {MISSING[1]} (HTTP 422)",
            OTHER: "Not Found (HTTP 404)",
        }
        clock = SimpleNamespace(time=lambda: self.now, monotonic=time.monotonic)
        stack.enter_context(patch.object(cleaner, "time", clock))
        stack.enter_context(patch.multiple(cleaner.gh_gateway, time=clock, USAGE_LOG=self.log,
                                          _launch=lambda: self.github, cache_enabled=lambda: False,
                                          guard_floor=lambda *args, **kwargs: None))

    def github(self, argv, **kwargs):
        repo, sha = argv[2].removeprefix("repos/").split("/commits/")
        error = self.errors.get((repo, sha), "")
        return subprocess.CompletedProcess(argv, int(bool(error)), "" if error else sha, error)

    def charged(self):
        rows = (json.loads(line) for line in self.log.read_text().splitlines())
        return sum(row.get("cost", 1) for row in rows if row["route"] == "repos/*/*/commits/*")

    def scan(self, *keys, refresh=False):
        before = self.charged()
        client = cleaner.GitHub(self.cache)
        present = [client.commit_present(*key, refresh=refresh) for key in keys]
        client.save_cache()
        return present, self.charged() - before

    def test_hour_of_scheduled_scans(self):
        keys = (KNOWN, MISSING, OTHER)
        scans = []
        for worktrees in (keys, keys, keys, (*keys, NEW)):
            scans.append(self.scan(*worktrees))
            self.now += 900
        counts = [count for _, count in scans]
        print(f"Fixture gh-usage.jsonl: {sum(counts)} charged calls/hour, scans={counts}")
        for found, _ in scans[:3]:
            self.assertEqual(found, [True, False, False])
        self.assertEqual(scans[-1][0], [True, False, False, True])
        self.assertEqual(counts, [3, 0, 2, 1])

    def test_fresh_failure_and_later_publication(self):
        self.assertEqual(self.scan(KNOWN), ([True], 1))
        self.errors[KNOWN] = "Not Found (HTTP 404)"
        self.assertEqual(self.scan(KNOWN, refresh=True), ([False], 1))
        self.assertEqual(self.scan(KNOWN), ([False], 1))
        del self.errors[KNOWN]
        self.assertEqual(self.scan(KNOWN), ([False], 0))
        self.now += 1800
        self.assertEqual(self.scan(KNOWN), ([True], 1))

    def test_unreadable_cache_and_partial_failure(self):
        self.cache.mkdir()
        self.errors[NEW] = "Validation failed (HTTP 422)"
        self.assertEqual(self.scan(KNOWN, NEW, (KNOWN[0], "../HEAD")), ([True, False, False], 2))
        self.cache.rmdir()
        self.assertEqual(self.scan(KNOWN, NEW), ([True, False], 2))
        self.assertEqual(self.scan(KNOWN, NEW), ([True, False], 1))

    def test_duplicate_cold_lookups_share_one_request(self):
        started, release = Event(), Event()
        client = cleaner.GitHub(self.cache)

        def delayed(argv, **kwargs):
            if not started.is_set():
                started.set()
                self.assertTrue(release.wait(5))
            return self.github(argv, **kwargs)

        with patch.object(cleaner.gh_gateway, "_launch", return_value=delayed), ThreadPoolExecutor(2) as pool:
            first = pool.submit(client.commit_present, *KNOWN)
            try:
                self.assertTrue(started.wait(5))
                second = pool.submit(client.commit_present, *KNOWN)
                with self.assertRaises(TimeoutError):
                    second.result(timeout=0.1)
            finally:
                release.set()
            self.assertTrue(first.result(timeout=5) and second.result(timeout=5))
        self.assertEqual(self.charged(), 1)

    def test_inventory_timeout_leaves_commit_unverified(self):
        def stalled(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 30)

        with patch.object(cleaner.gh_gateway, "_launch", return_value=stalled):
            self.assertFalse(cleaner.GitHub(self.cache).commit_present(*KNOWN))
            with self.assertRaisesRegex(cleaner.SafetyError, "command_unavailable:gh"):
                cleaner.GitHub(self.cache).commit_present(*KNOWN, refresh=True)

    def test_pr_lists_reused_across_scans_until_ttl(self):
        calls = []

        def gh(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps([{"number": 1, "state": "MERGED", "headRefName": argv[6]}]), "")

        with patch.object(cleaner, "run", gh):
            lists, counts = [], []
            for refresh, step in ((False, 0), (False, 900), (True, 0), (False, cleaner.PR_CACHE_TTL)):
                self.now += step
                client = cleaner.GitHub(self.cache)
                lists.append([client.prs("fixture/one", branch, refresh=refresh) for branch in ("a", "b")])
                client.save_cache()
                counts.append(len(calls) - sum(counts))
        print(f"gh pr list calls per scan: {counts}")
        self.assertEqual(counts, [2, 0, 2, 2])
        self.assertEqual([[found[0]["headRefName"] for found in row] for row in lists], [["a", "b"]] * 4)


class CleanerLockTests(unittest.TestCase):
    def test_second_run_waits_for_the_first(self):
        with TemporaryDirectory() as scratch, ExitStack() as stack:
            root = Path(scratch)
            stack.enter_context(cleaner.cleaner_lock(root))
            def second_run():
                with cleaner.cleaner_lock(root):
                    pass

            with ThreadPoolExecutor(1) as pool:
                started = time.monotonic()
                waiting = pool.submit(second_run)
                time.sleep(0.3)
                self.assertFalse(waiting.done())
                stack.close()
                waiting.result(timeout=5)
                self.assertLess(time.monotonic() - started, 5)

    def test_lock_still_refused_after_the_wait(self):
        with TemporaryDirectory() as scratch, cleaner.cleaner_lock(Path(scratch)):
            with patch.object(cleaner, "LOCK_WAIT_SECONDS", 0), self.assertRaisesRegex(cleaner.SafetyError, "cleaner_already_running"):
                with cleaner.cleaner_lock(Path(scratch)):
                    pass


class ProcessCwdTests(unittest.TestCase):
    def test_held_only_inside_the_worktree(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            for name in ("a/src", "wt", "wt2"):
                (root / name).mkdir(parents=True)
            listing = f"p1\nn{root}/a/src\np2\nn{root}/wt2\n"
            with patch.object(cleaner, "run", return_value=subprocess.CompletedProcess([], 0, listing, "")):
                cleaner.process_cwds(refresh=True)
                held = [cleaner.holds_cwd(root / name, refresh=False) for name in ("a", "a/src", "wt", "wt2")]
        self.assertEqual(held, [True, True, False, True])
