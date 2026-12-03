from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    import merge_watch
    import tick_health

ACTIVITY = ({"event": "gate_verdict"}, {"event": "launched", "kind": "build", "thread": "fixture"})
PENDING = {"gate_runs": True, "builder_starts": True}
MERGE = {"sha": "b" * 40, "parent": "a" * 40, "ts": 10}


class PostMergeHeal(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        isolated = ExitStack()
        self.addCleanup(isolated.close)
        isolated.enter_context(patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.root / "journal")}))
        isolated.enter_context(patch.object(tick_health.journal, "installation_receipt", return_value={}))
        self.before = self.sample(9, MERGE["parent"])

    def sample(self, ts, head=MERGE["sha"], **overrides):
        inputs = dict(rows=ACTIVITY, selftest="PASS", journal_write=True, pending=PENDING, load=0)
        with patch.object(tick_health.time, "time", return_value=ts):
            return tick_health.merge_health_tick(head=head, **{**inputs, **overrides})

    def test_confirmed_regressions_across_five_signals(self):
        for signal, changes, required in (
            ("selftest", {"selftest": "FAIL"}, 1),
            ("journal_writes", {"journal_write": False}, 1),
            ("gate_runs", {"rows": ACTIVITY[1:]}, 2),
            ("builder_starts", {"rows": ACTIVITY[:1]}, 2),
            ("load", {"load": os.cpu_count() or 1}, 2),
        ):
            with self.subTest(signal=signal):
                samples = [self.before, self.sample(11, **changes), self.sample(12, **changes)]
                result = [dict(merge=MERGE["sha"], signal=signal, before=True, after=False)]
                first_tick = [samples[0], samples[1], samples[1]]
                self.assertEqual(merge_watch.post_merge_watch(first_tick, MERGE), result if required == 1 else [])
                self.assertEqual(merge_watch.post_merge_watch(reversed(samples), MERGE), result)

    def test_no_revert_for_steady_idle_recovered_or_unrelated_ticks(self):
        for first, second in (
            (self.sample(11), self.sample(12)),
            (self.sample(11, rows=(), pending=dict.fromkeys(PENDING, False)), self.sample(12, selftest="not-due")),
            (self.sample(11, rows=()), self.sample(12)),
            (self.sample(11, "c" * 40, selftest="FAIL"), self.sample(12)),
        ):
            self.assertEqual(merge_watch.post_merge_watch([self.before, first, second, self.sample(13, rows=())], MERGE), [])

    def test_unreadable_signals_are_journaled_and_other_signals_still_count(self):
        sample = self.sample(11, rows=[None], load=float("nan"), journal_write=None, selftest="FAIL")
        [event] = tick_health.journal.recent_rows(11)
        self.assertEqual(event["event"], "merge_health_unreadable")
        self.assertCountEqual(event["data"]["signals"], ["gate_runs", "builder_starts", "load", "journal_writes"])
        history = [self.before, "invalid row", sample, self.sample(12, rows=[None])]
        self.assertEqual([r["signal"] for r in merge_watch.post_merge_watch(history, MERGE)], ["selftest"])

    def test_seeded_bad_merge_is_detected_on_a_local_test_branch(self):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", *args],
                cwd=self.root, env=env, text=True, timeout=10, stderr=subprocess.STDOUT,
            ).strip()

        def selftest():
            return "FAIL" if subprocess.call([sys.executable, "health.py"], cwd=self.root, timeout=10) else "PASS"

        git("init", "-q", "-b", "test-base")
        script = self.root / "health.py"
        script.write_text("raise SystemExit(0)\n")
        git("add", "health.py")
        git("commit", "-qm", "Healthy baseline")
        parent = git("rev-parse", "HEAD")
        before = self.sample(8, parent, selftest=selftest())
        git("switch", "-qc", "seed-failure")
        script.write_text("raise SystemExit(1)\n")
        git("commit", "-qam", "Seed failing selftest")
        git("switch", "-q", "test-base")
        git("merge", "--no-ff", "-qm", "Seed a bad merge", "seed-failure")
        sha = git("rev-parse", "HEAD")
        self.assertEqual(git("rev-parse", "HEAD^1"), parent)
        rows = [before, self.sample(9, parent, selftest="not-due"), self.sample(11, sha, selftest=selftest())]
        self.assertEqual(merge_watch.post_merge_watch(rows, dict(sha=sha, parent=parent, ts=10)),
                         [dict(merge=sha, signal="selftest", before=True, after=False)])
        print(f"test-base {sha}: selftest PASS -> FAIL, regression on tick 1")
