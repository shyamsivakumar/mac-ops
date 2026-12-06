from contextlib import ExitStack
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    import gh_gateway
    import hourly_selftest
    import merge_watch
    import tick_health

ROOT = BIN.parent.parent
ACTIVITY = ({"event": "gate_verdict"}, {"event": "launched", "kind": "build", "thread": "fixture"})
PENDING = {"gate_runs": True, "builder_starts": True}
MERGE = {"sha": "b" * 40, "parent": "a" * 40, "ts": 10}
SCRIPT = "coordinator/overnight/overnight"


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
        sample = self.sample(11, rows="unreadable", load=float("nan"), journal_write=None, pending=None, selftest="FAIL")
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
        before = self.sample(9, parent, selftest=selftest())
        git("switch", "-qc", "seed-failure")
        script.write_text("raise SystemExit(1)\n")
        git("commit", "-qam", "Seed failing selftest")
        git("switch", "-q", "test-base")
        git("merge", "--no-ff", "-qm", "Seed a bad merge", "seed-failure")
        sha = git("rev-parse", "HEAD")
        self.assertEqual(git("rev-parse", "HEAD^1"), parent)
        after = self.sample(11, sha, selftest=selftest())
        self.assertEqual(merge_watch.post_merge_watch([before, after], dict(sha=sha, parent=parent, ts=10)),
                         [dict(merge=sha, signal="selftest", before=True, after=False)])
        print(f"test-base {sha}: selftest PASS -> FAIL, regression on tick 1")


class ScheduledPostMergeHeal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        probe = subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
            capture_output=True, text=True, timeout=5,
        )
        cls.parent_sandbox = probe.returncode == 71 and "sandbox_apply: Operation not permitted" in probe.stderr
        cls.revert_merge = runpy.run_path(str(ROOT / "evidence/MO-1741/revert_fixture.py"))["RevertMerge"]
        seed = cls.revert_merge()
        seed.setUp()
        try:
            (seed.checkout / SCRIPT).parent.mkdir(parents=True)

            def commit_script(outcome, status):
                seed.commit(SCRIPT, f"print({outcome!r})\nraise SystemExit({status})\n")
                return seed.git(seed.checkout, "rev-parse", "HEAD")

            cls.good = commit_script("PASS seeded-regression", 0)
            cls.bad = commit_script("FAIL seeded-regression: fixture failure", 1)
            seed.commit("second-change", "This change must survive the revert.\n")
            cls.newer = seed.git(seed.checkout, "rev-parse", "HEAD")
            seed.git(seed.checkout, "switch", "-qc", "healthy-side")
            cls.healthy = commit_script("PASS seeded-regression", 0)
            seed.git(seed.checkout, "switch", "-q", "test-base")
            cls.template = tempfile.TemporaryDirectory()
            cls.addClassCleanup(cls.template.cleanup)
            shutil.copytree(seed.root, cls.template.name, symlinks=True, dirs_exist_ok=True)
        finally:
            seed.doCleanups()

    def restore_fixture(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        shutil.copytree(self.template.name, root, symlinks=True, dirs_exist_ok=True)
        fixture = self.revert_merge()
        fixture.root, fixture.checkout, fixture.remote = root, root / "seed", root / "fixture.git"
        env = patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(root / "journal"),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{fixture.remote}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://github.com/shyamsivakumar/mac-ops.git",
            "GIT_AUTHOR_NAME": "Fixture", "GIT_COMMITTER_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.test", "GIT_COMMITTER_EMAIL": "fixture@example.test",
        })
        env.start()
        self.addCleanup(env.stop)
        receipt = patch.object(merge_watch.journal, "installation_receipt")
        receipt.start().return_value = {"checkout": str(fixture.checkout), "source_sha": self.bad}
        self.addCleanup(receipt.stop)
        fixture.bad = self.bad
        fixture.branch = f"auto-revert-{self.bad}"
        fixture.commands = []
        fixture.number = None
        fixture.landed = None
        fixture.move_head = False
        fixture.advance_main = False
        fixture.base_when_created = None
        fixture.lose_merge_reply = False
        gh = patch.object(gh_gateway, "run", side_effect=fixture.gh)
        gh.start()
        self.addCleanup(gh.stop)
        return fixture

    def setUp(self):
        fixture = self.restore_fixture()
        self.fixture = fixture
        self.root = fixture.root
        self.state = self.root / ".local/state/mac-ops/merge-health.json"
        self.script = fixture.checkout / SCRIPT
        isolated = ExitStack()
        self.addCleanup(isolated.close)
        if self.parent_sandbox:
            # macOS refuses a second sandbox in the proof runner. The local fixture inherits the first.
            launch = subprocess.Popen

            def replay_inside_parent(argv, *args, **kwargs):
                if (argv[:2] == ["/usr/bin/sandbox-exec", "-p"]
                        and (argv[-1] == "selftest" or argv[-2] == getattr(tick_health, "JOURNAL_PROBE", None))):
                    argv = argv[3:]
                return launch(argv, *args, **kwargs)

            isolated.enter_context(patch.object(subprocess, "Popen", side_effect=replay_inside_parent))
        isolated.enter_context(patch.dict(os.environ, {
            "XPC_SERVICE_NAME": tick_health.TICK_JOB,
            "COORDQ_TICKETS_CONFIG": str(self.root / "tickets.json"),
            "COORD_TICK_LOCK": str(self.root / "tick.lock"),
            "COORD_TICK_LOG": str(self.root / "tick.log"),
        }))
        isolated.enter_context(patch.object(hourly_selftest.Path, "home", return_value=self.root))
        isolated.enter_context(patch.object(hourly_selftest, "resolve_executable",
                                            return_value=(self.script, "")))
        isolated.enter_context(patch.object(hourly_selftest, "EXPECTED",
                                            frozenset({"seeded-regression"})))
        self.config = self.root / "tickets.json"
        self.config.write_text("{}")
        self.alarm = isolated.enter_context(patch.object(hourly_selftest.alarms, "route_update", return_value="wrote"))
        with patch.object(sys, "path", [str(BIN), *sys.path]):
            self.main = runpy.run_path(str(ROOT / "coordinator/pi/bin/coord-tick"))["main"]
        isolated.enter_context(patch.dict(self.main.__globals__, {
            "tick_alarm": lambda: "",
            "skip_reason": lambda now: "quiet fixture",
        }))
        isolated.enter_context(patch.object(self.main.__globals__["signal"], "signal"))

    def git(self, *args):
        return self.fixture.git(self.fixture.checkout, *args)

    def remote(self, *args):
        return self.fixture.git(self.fixture.remote, *args)

    def commit_script(self, outcome, status):
        self.fixture.commit(str(self.script.relative_to(self.fixture.checkout)),
                            f"print({outcome!r})\nraise SystemExit({status})\n")
        return self.git("rev-parse", "HEAD")

    def install(self, revision, at):
        self.git("checkout", "--detach", revision)
        self.remote("fetch", str(self.fixture.checkout), revision)
        self.remote("update-ref", "refs/heads/main", revision)
        tick_health.journal.installation_receipt.return_value = {
            "source_sha": revision, "checkout": str(self.fixture.checkout), "installed_at": at,
        }

    def tick(self, at):
        with patch.object(tick_health.time, "time", return_value=at):
            self.assertEqual(self.main(), 0)

    def events(self, name):
        return [row for row in tick_health.journal.recent_rows(7000) if row.get("event") == name]

    def test_quiet_tick_replays_two_merges_and_reverts_only_the_culprit(self):
        self.install(self.good, 900)
        self.tick(1000)
        self.install(self.newer, 1500)
        with patch.object(subprocess, "check_output", wraps=subprocess.check_output) as git:
            self.tick(2800)
        [push] = [call.args[0] for call in git.call_args_list if "push" in call.args[0]]
        self.assertFalse(any(arg.startswith(("--force", "-f", "+")) for arg in push))
        self.assertTrue(push[-1].endswith(f":refs/heads/{self.fixture.branch}"))
        self.assertEqual(self.remote("show", "main:second-change"), "This change must survive the revert.")
        self.assertIn("PASS seeded-regression", self.remote("show", "main:coordinator/overnight/overnight"))
        self.assertTrue((self.fixture.checkout / "installed").is_file())
        [receipt] = self.events("auto_revert")
        self.assertEqual({key: receipt["data"][key] for key in ("merge", "signal", "before", "after")},
                         dict(merge=self.bad, signal="selftest", before=True, after=False))
        self.tick(4600)
        self.assertEqual(len(self.events("auto_revert")), 1)
        self.alarm.assert_not_called()
        print("quiet tick 1: reverted older culprit through a PR, retained the later change, reinstalled and wrote auto_revert")

    def test_lost_merge_reply_is_reconciled_on_second_tick(self):
        self.install(self.good, 900)
        self.tick(1000)
        self.install(self.newer, 1500)
        self.fixture.lose_merge_reply = True
        self.tick(2800)
        self.assertEqual(self.events("auto_revert"), [])
        self.tick(4600)
        self.assertEqual(len(self.events("auto_revert")), 1)
        self.assertEqual(sum(command[:2] == ["pr", "merge"] for command in self.fixture.commands), 1)

    def test_journal_probe_replay_reverts_only_the_older_bad_merge(self):
        self.commit_script("PASS seeded-regression", 0)
        writer = self.fixture.checkout / "coordinator/bin/journal.py"
        writer.parent.mkdir(parents=True)
        self.fixture.commit("coordinator/bin/core_store.py", (BIN / "core_store.py").read_text())
        source = (BIN / "journal.py").read_text()
        self.fixture.commit(str(writer.relative_to(self.fixture.checkout)), source)
        good = self.git("rev-parse", "HEAD")
        self.fixture.commit(str(writer.relative_to(self.fixture.checkout)), source + "\ndef emit(*args, **kwargs):\n    return None\n")
        bad = self.git("rev-parse", "HEAD")
        self.fixture.bad = bad
        self.fixture.branch = f"auto-revert-{bad}"
        self.fixture.commit("kept-journal-change", "Keep this later change.\n")
        installed = self.git("rev-parse", "HEAD")
        self.install(good, 900)
        self.tick(1000)
        self.install(installed, 1500)
        emit = tick_health.journal.emit
        with patch.object(tick_health.journal, "emit", side_effect=lambda event, *a, **kw:
                          None if event == "merge_health_probe" else emit(event, *a, **kw)):
            self.tick(2800)
        rows = self.events("auto_revert")
        self.assertEqual(len(rows), 1)
        [row] = rows
        self.assertEqual({key: row["data"][key] for key in ("merge", "signal", "before", "after")},
                         dict(merge=bad, signal="journal_writes", before=True, after=False))
        self.assertEqual(self.remote("show", "main:kept-journal-change"), "Keep this later change.")
        self.alarm.assert_not_called()
        print("quiet tick 1: replayed the journal failure, reverted the older culprit and kept the later merge")

    def test_unreproduced_journal_write_failure_does_not_revert(self):
        self.commit_script("PASS seeded-regression", 0)
        writer = self.fixture.checkout / "coordinator/bin/journal.py"
        writer.parent.mkdir(parents=True)
        self.fixture.commit("coordinator/bin/core_store.py", (BIN / "core_store.py").read_text())
        source = (BIN / "journal.py").read_text()
        path = str(writer.relative_to(self.fixture.checkout))
        self.fixture.commit(path, source)
        base = self.git("rev-parse", "HEAD")
        self.fixture.commit(path, source + """
original_emit = emit
def emit(event, actor, **fields):
    if fields.get("head") != installed_sha() or not installed_sha():
        return None
    return original_emit(event, actor, **fields)
""")
        healthy = self.git("rev-parse", "HEAD")
        self.install(base, 900)
        self.tick(1000)
        self.install(healthy, 1500)
        emit = tick_health.journal.emit
        with patch.object(tick_health.journal, "emit", side_effect=lambda event, *a, **kw:
                          None if event == "merge_health_probe" else emit(event, *a, **kw)):
            self.tick(2800)
        self.assertEqual(self.fixture.commands, [])
        [card] = [call.args[3] for call in self.alarm.call_args_list if call.args[2] == "raise"]
        self.assertEqual(card["why"], "journal_writes")

    def test_healthy_merge_and_unreproduced_failure_do_not_revert(self):
        healthy = self.healthy
        self.install(self.good, 900)
        self.tick(1000)
        self.install(healthy, 1500)
        with patch.object(tick_health, "_merge_selftest", create=True,
                          return_value=("FAIL", "FAIL seeded-regression: transient")):
            self.tick(2800)
        self.tick(4600)
        self.assertEqual(self.fixture.commands, [])
        self.alarm.assert_called_once()

    def health_event(self, at, event, **fields):
        with patch.object(tick_health.time, "time", return_value=at):
            tick_health.journal.emit(event, "fixture", **fields)

    def test_work_queued_once_remains_pending_in_second_observation(self):
        healthy = self.healthy
        gate = dict(repo="fixture/repo", pr=1, head=self.good)
        self.install(self.good, 900)
        self.health_event(950, "gate_verdict", **gate)
        self.health_event(950, "launched", kind="build", thread="first", item=1)
        self.tick(1000)
        self.install(healthy, 1500)
        self.health_event(1600, "gate_queued", **gate)
        self.health_event(1600, "enqueued", kind="build", item=2)
        self.health_event(1600, "enqueued", kind="build", item=3)
        self.tick(2800)
        self.health_event(3000, "dropped", kind="build", item=3)
        self.tick(4600)
        [card] = [call.args[3] for call in self.alarm.call_args_list if call.args[2] == "raise"]
        self.assertIn("gate_runs", card["why"])
        self.assertIn("builder_starts", card["why"])
        self.assertEqual(self.fixture.commands, [])
        self.health_event(4900, "gate_verdict", **gate)
        self.health_event(4900, "dropped", kind="build", item=2)
        self.tick(6400)
        data = json.loads(self.state.read_text())["last"]["data"]
        self.assertIs(data["gate_runs"], True)
        self.assertEqual(data["builder_starts"], "idle")

    def test_second_tick_lost_reply_still_reconciles_after_detection_window(self):
        self.install(self.good, 900)
        self.tick(1000)
        self.install(self.newer, 1500)
        with patch.object(tick_health, "_merge_selftest", return_value=("PASS", None)):
            self.tick(2800)
        self.fixture.lose_merge_reply = True
        self.tick(4600)
        self.assertIn("PASS seeded-regression", self.remote("show", "main:coordinator/overnight/overnight"))
        self.assertEqual(self.events("auto_revert"), [])
        self.tick(6400)
        self.assertTrue((self.fixture.checkout / "installed").is_file())
        self.assertEqual(len(self.events("auto_revert")), 1)
        self.assertEqual(sum(command[:2] == ["pr", "merge"] for command in self.fixture.commands), 1)

    def test_unreadable_predecessor_uses_last_green_for_attribution(self):
        self.install(self.good, 900)
        self.tick(1000)
        self.install(self.bad, 1500)
        with patch.object(tick_health, "_merge_selftest", return_value=(None, None)):
            self.tick(2800)
        self.install(self.newer, 3200)
        self.tick(4600)
        [row] = self.events("auto_revert")
        self.assertEqual(row["data"]["merge"], self.bad)
        self.assertEqual(self.remote("show", "main:second-change"), "This change must survive the revert.")

    def test_incomplete_journal_preserves_confirmed_activity(self):
        self.install(self.good, 900)
        self.health_event(950, "gate_verdict", pr=1)
        self.health_event(950, "launched", kind="build", thread="first", item=1)
        with open(tick_health.journal.journal_path(950), "a") as handle:
            handle.write("unreadable\n")
        self.tick(1000)
        data = json.loads(self.state.read_text())["last"]["data"]
        self.assertIs(data["gate_runs"], True)
        self.assertIs(data["builder_starts"], True)
        self.assertEqual(self.events("merge_health_unreadable"), [])

    def test_off_switch_and_manual_tick_do_not_sample(self):
        self.config.write_text('{"repos":{"shyamsivakumar/mac-ops":{"healMerges":false}}}')
        self.tick(1000)
        self.assertFalse(self.state.exists())
        self.config.write_text("{}")
        with patch.dict(os.environ, {"XPC_SERVICE_NAME": "manual"}):
            self.tick(2800)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.fixture.commands, [])

    def test_unreadable_signals_are_logged_once_and_never_revert(self):
        self.install(self.good, 900)
        self.tick(1000)
        self.install(self.newer, 1500)
        with patch.object(tick_health, "_merge_selftest", create=True, return_value=(None, None)):
            self.tick(2800)
            self.tick(4600)
        [receipt] = self.events("merge_health_unreadable")
        self.assertEqual(receipt["data"]["signals"], ["selftest"])
        self.assertEqual(self.fixture.commands, [])
        self.alarm.assert_not_called()

    def test_install_change_during_check_does_not_record_a_mixed_sample(self):
        self.install(self.good, 900)
        self.tick(1000)
        self.install(self.newer, 1500)
        with patch.object(tick_health, "_merge_selftest", create=True, side_effect=self.change_install):
            self.tick(2800)
        self.assertEqual(json.loads(self.state.read_text())["last"]["head"], self.good)
        self.assertEqual(self.fixture.commands, [])

    def change_install(self):
        self.install(self.good, 2700)
        return "FAIL", "FAIL seeded-regression: fixture failure"

    def test_remote_advanced_before_revert_refuses_the_stale_observation(self):
        healthy = self.healthy
        self.install(self.good, 900)
        self.tick(1000)
        self.install(self.newer, 1500)
        self.remote("fetch", str(self.fixture.checkout), healthy)
        self.remote("update-ref", "refs/heads/main", healthy)
        self.tick(2800)
        self.assertEqual(self.remote("rev-parse", "main"), healthy)
        self.assertFalse(any(command[:2] == ["pr", "create"] for command in self.fixture.commands))
        self.assertEqual(self.events("auto_revert"), [])
        self.alarm.assert_called_once()


if __name__ == "__main__":
    unittest.main()
