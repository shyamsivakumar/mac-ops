import asyncio
import hashlib
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from coordinator.bin import cli_runner, journal
from coordinator.bin.runner import Runner


class RunnerWorkspaceTest(unittest.IsolatedAsyncioTestCase):
    def git(self, path, *args):
        return subprocess.check_output(["git", "-C", path, *args], stderr=subprocess.PIPE, text=True).strip()

    async def test_flag_off_managed_workspace_and_terminal_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, home, log = (root / name for name in ("source", "home", "journal"))
            for path in (source, home, log):
                path.mkdir()
            self.git(source, "init", "--template=")
            for message in ("base", "review"):
                self.git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                         "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", message)
            base, review = (self.git(source, "rev-parse", ref) for ref in ("HEAD^", "HEAD"))
            config, started, release = root / "tickets.json", asyncio.Queue(), asyncio.Event()
            adapter = cli_runner.CliRunner("codex", source, home, included_only=True)
            async def spawn(*args, cwd, **kwargs):
                started.put_nowait((Path(cwd), self.git(cwd, "rev-parse", "HEAD"), self.git(cwd, "branch", "--show-current")))
                return SimpleNamespace(pid=1, returncode=0, communicate=communicate)
            async def communicate(prompt=None):
                if prompt is not None:
                    await release.wait()
                return b"VERDICT: PASS", b""

            with patch.dict("os.environ", COORD_JOURNAL_DIR=str(log), COORD_INBOX_HOOK="off",
                            COORDQ_TICKETS_CONFIG=str(config)), patch.object(cli_runner.asyncio, "create_subprocess_exec", spawn), \
                    patch.object(cli_runner.os, "killpg"), patch.object(tempfile, "tempdir", str(root)):
                runner = Runner()
                job = dict(repo="owner/repo", head=review, base_ref="HEAD^", branch="shadow/review", prompt="Review")
                config.write_text('{"RUNNER_PORT": false}')
                release.set()
                legacy = runner.start(adapter, pr=1, **job)
                self.assertEqual((await runner.read(legacy, wait=5))["head"], review)
                legacy_path, checkout_head, branch = started.get_nowait()
                self.assertEqual((checkout_head, branch, legacy_path.exists()), (review, "", False))
                config.write_text('{"RUNNER_PORT": true}')
                release.clear()
                managed = runner.start(adapter, pr=2, **job)
                self.assertEqual(runner.start(adapter, pr=2, **job), managed)
                with self.assertRaisesRegex(ValueError, "different workspace"):
                    runner.start(adapter, pr=2, **dict(job, base_ref=review))
                path, checkout_head, branch = await asyncio.wait_for(started.get(), 5)
                self.assertTrue(path.parent.name.startswith("runner-" + hashlib.sha256(managed.encode()).hexdigest()[:16]))
                self.assertEqual((checkout_head, branch), (base, "shadow/review"))
                self.assertEqual((await runner.read(managed))["state"], "running")
                with self.assertRaisesRegex(ValueError, "base ref and branch"):
                    runner.start(adapter, pr=3, **dict(job, branch=None))
                failed = runner.start(adapter, pr=4, **dict(job, branch="invalid..branch"))
                result = await runner.read(failed, wait=5)
                self.assertEqual((result["head"], result["evidence"]["outcome"]), (None, "failed"))
                self.assertEqual(list(root.glob("runner-*")), [path.parent])
                stopped = runner.start(adapter, pr=5, **job)
                stopped_path, _, _ = await asyncio.wait_for(started.get(), 5)
                runner.stop(stopped)
                self.assertEqual((await runner.read(stopped, wait=5))["evidence"]["outcome"], "stopped")
                self.assertFalse(stopped_path.exists())
                config.write_text("{}")
                release.set()
                self.assertEqual((await runner.read(managed, wait=5))["head"], base)
                self.assertFalse(path.exists())
                rows = [row for row in journal.recent_rows() if row["event"] == "job_ended"]
                self.assertCountEqual([(row["data"]["job_id"], row["head"], row["data"]["outcome"]) for row in rows],
                                      [(legacy, review, "completed"), (managed, base, "completed"),
                                       (failed, None, "failed"), (stopped, None, "stopped")])
                self.assertEqual(self.git(source, "branch", "--list", job["branch"]), "")
                print(f"workspace journal: 4 admitted, {len(rows)} ended, 0 lost, 0 duplicate")
