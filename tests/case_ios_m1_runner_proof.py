import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
orb = importlib.import_module("orb_dispatch")
bridge = importlib.import_module("orb_bridge")
TICKETS = ROOT / "coordinator/config/tickets.json"
CHECKOUT_ROOT = Path("/Users/shyamsivakumar/Code")
IOS_NAMES = {"CineJar", "catalouge", "openscan", "recoup", "scripture-scroll", "tunerise"}
IOS = "shyamsivakumar/scripture-scroll"
URL = "https://ampcode.com/threads/T-proof"


class IosM1RunnerProof(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        self.journal = self.directory / "journal"
        env = patch.dict(os.environ, {
            "COORDQ_TICKETS_CONFIG": str(TICKETS),
            "COORD_JOURNAL_DIR": str(self.journal),
            "COORD_INBOX_HOOK": "off",
            "ORB_DISPATCH": "1",
        })
        env.start()
        self.addCleanup(env.stop)
        self.config = json.loads(TICKETS.read_text())

    def use_config(self, config):
        path = self.directory / "tickets.json"
        if config is not None:
            path.write_text(json.dumps(config))
        os.environ["COORDQ_TICKETS_CONFIG"] = str(path)

    def refusals(self):
        return [(row["repo"], row["data"]["reason"]) for path in self.journal.glob("events-*.jsonl")
                for line in path.read_text().splitlines() for row in [json.loads(line)]
                if row["event"] == "refused" and row["actor"] == "orb_dispatch"]

    def test_all_six_ios_rows_choose_their_m1_checkout_and_keep_the_pause(self):
        ios = {repo: row for repo, row in self.config["repos"].items() if row.get("platform") == "ios"}
        self.assertEqual({repo.split("/")[-1] for repo in ios}, IOS_NAMES)
        with patch.object(orb, "_run", return_value=URL) as run:
            for repo, row in ios.items():
                with self.subTest(repo=repo):
                    self.assertEqual(row.get("maxBuilders"), {"CineJar": 1, "tunerise": 1, "catalouge": 1}.get(repo.split("/")[-1], 0))  # Shyam 2026-12-06
                    self.assertEqual(row.get("ampRunner"), "m1")
                    self.assertEqual(orb.launch("build", repo=repo)["url"], URL)
                    self.assertEqual(run.call_args.args[0], [
                        "--executor", "runner:m1", "--runner-dir", str(CHECKOUT_ROOT / repo.split("/")[-1]),
                        "--model", orb.model_for("build"), "-x", "build",
                    ])
            self.assertEqual(run.call_count, 6)
        self.assertEqual(self.refusals(), [])

    def test_non_ios_keeps_default_orb(self):
        with patch.object(orb, "_run", return_value=URL) as run:
            orb.launch("build", repo="shyamsivakumar/mac-ops")
        self.assertEqual(run.call_args.args[0], ["--executor", "orb", "--model", orb.model_for("build"),
                                                "-x", "build"])

    def test_missing_or_malformed_config_refuses_before_amp(self):
        for config in (None, {}, {"repos": {}}):
            with self.subTest(config=config):
                self.use_config(config)
                with patch.object(orb, "_run", return_value=URL) as run:
                    with self.assertRaisesRegex(orb.OrbError, "launch settings"):
                        orb.launch("build", repo=IOS)
                run.assert_not_called()
        self.assertEqual(self.refusals(), [(IOS, "launch_settings_unreadable")] * 3)

    def test_missing_or_invalid_m1_target_refuses_before_amp(self):
        for runner, directory in ((None, str(CHECKOUT_ROOT / "scripture-scroll")),
                                  ("m4", str(CHECKOUT_ROOT / "scripture-scroll")),
                                  ("m1", None), ("m1", "scripture-scroll"),
                                  ("m1", str(CHECKOUT_ROOT / "tunerise")),
                                  ("m1", "/tmp/../scripture-scroll")):
            with self.subTest(runner=runner, directory=directory):
                self.config["repos"][IOS].update(ampRunner=runner, ampRunnerDir=directory)
                self.use_config(self.config)
                with patch.object(orb, "_run", return_value=URL) as run, self.assertRaisesRegex(orb.OrbError, "M1 runner"):
                    orb.launch("build", repo=IOS)
                run.assert_not_called()
        self.assertEqual(self.refusals(), [(IOS, "ios_runner_invalid")] * 6)

    def test_bridge_passes_repo_and_returns_refusal_if_amp_cannot_start_runner(self):
        project = {"id": "mcp:sts", "repositoryIdentity": {"displayName": IOS}, "workspaceRoot": "/local"}
        args = {"projectId": "mcp:sts", "message": "build"}
        with patch.object(bridge, "eligible", return_value=True), patch.object(bridge, "remember") as remember:
            with patch.object(orb, "_run", return_value=URL) as run:
                result = bridge.call("t3_thread_launch", args, project)
            self.assertEqual(result["thread"]["threadId"], "T-proof")
            self.assertEqual(run.call_args.args[0][:4], ["--executor", "runner:m1", "--runner-dir",
                                                        str(CHECKOUT_ROOT / "scripture-scroll")])
            remember.assert_called_once()
            remember.reset_mock()
            with patch.object(orb, "_run", side_effect=orb.OrbError("amp --executor exited 1")) as run:
                self.assertEqual(bridge.call("t3_thread_launch", args, project), (1, "amp --executor exited 1"))
            run.assert_called_once()
            remember.assert_not_called()
        self.assertEqual(self.refusals(), [(IOS, "ios_runner_launch_failed")])

    def test_bridge_uses_configured_project_id_when_display_name_is_missing(self):
        project_id = self.config["repos"][IOS]["projectId"]
        project = {"id": project_id, "title": "Scripture Scroll", "workspaceRoot": "/local"}
        args = {"projectId": project_id, "message": "build"}
        with patch.object(bridge, "eligible", return_value=True), patch.object(bridge, "remember"):
            with patch.object(orb, "_run", return_value=URL) as run:
                result = bridge.call("t3_thread_launch", args, project)
        self.assertEqual(result["thread"]["threadId"], "T-proof")
        self.assertEqual(run.call_args.args[0][:4], ["--executor", "runner:m1", "--runner-dir",
                                                    str(CHECKOUT_ROOT / "scripture-scroll")])
        self.use_config({"repos": {}})
        with patch.object(bridge, "eligible", return_value=True), patch.object(orb, "_run") as run:
            self.assertEqual(bridge.call("t3_thread_launch", args, project),
                             (1, "cannot read repository launch settings"))
        run.assert_not_called()

    def test_amp_timeout_and_missing_url_are_journaled_without_retry(self):
        for output, error in ((orb.OrbError("amp --executor timed out"), "timed out"),
                              ("no thread in this output", "no thread URL")):
            with self.subTest(error=error):
                with patch.object(orb, "_run") as run:
                    if isinstance(output, orb.OrbError):
                        run.side_effect = output
                    else:
                        run.return_value = output
                    with self.assertRaisesRegex(orb.OrbError, error):
                        orb.launch("build", repo=IOS)
                run.assert_called_once()
        self.assertEqual(self.refusals(), [(IOS, "ios_runner_launch_failed")] * 2)
