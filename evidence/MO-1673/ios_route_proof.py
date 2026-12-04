import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coordinator/bin"))

import orb_bridge as bridge
import route


IOS_REPO = "shyamsivakumar/openscan"
M1_ARGS = ["--executor", "runner:m1", "--runner-dir"]


class IosPlacementTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = root / "tickets.json"
        self.settings = json.loads((ROOT / "coordinator/config/tickets.json").read_text())
        self.config.write_text(json.dumps(self.settings))
        self.ios = {repo: row for repo, row in self.settings["repos"].items() if row.get("platform") == "ios"}
        (root / "queue").mkdir()
        env = patch.dict(os.environ, {
            "COORDQ_TICKETS_CONFIG": str(self.config),
            "COORDQ_DIR": str(root / "queue"),
            "COORD_JOURNAL_DIR": str(root / "journal"),
            "COORD_INBOX_HOOK": "off",
            "ORB_DISPATCH": "1",
        })
        env.start()
        self.addCleanup(env.stop)
        self.journal = root / "journal"

    def dispatch(self, repo, title="Build iOS", *, display=True, request=None):
        project_id = self.settings["repos"][repo]["projectId"]
        project = {"id": project_id, "workspaceRoot": str(ROOT)}
        if display:
            project["repositoryIdentity"] = {"displayName": repo}
        return bridge.call("t3_thread_launch", {
            "projectId": project_id, "title": title, "message": "fixture",
            "clientRequestId": request,
            "modelSelection": {"model": "gpt-6.2-sol"},
        }, project)

    def refusals(self):
        return [row["data"]["reason"] for path in self.journal.glob("events-*.jsonl")
                for line in path.read_text().splitlines() for row in [json.loads(line)]
                if row["event"] == "refused"]

    def test_route_place_excludes_local_and_other_remote_manifests(self):
        manifests = {
            "local": {"workspace": "local", "provider": "m1"},
            "cloud": {"workspace": "remote", "provider": "builtin"},
            "native": {"workspace": "remote", "provider": "m1"},
        }
        job = {"platform": "ios", "identities": [IOS_REPO]}
        metrics = dict(live_local=None, slots=None, load=None, cpus=1, local_repos=[IOS_REPO], rows=[])
        self.assertEqual(route.place(job, manifests, **metrics)[0], "native")
        del manifests["native"]
        self.assertIsNone(route.place(job, manifests, **metrics)[0])

    def test_registered_ios_routes_every_job_kind_to_its_native_checkout(self):
        self.assertEqual(len(self.ios), 6)
        for repo, row in self.ios.items():
            for title in ("Build iOS", "Fix iOS", "gate: iOS", "TestFlight"):
                with self.subTest(repo=repo, title=title), patch.object(
                    bridge.orb, "_run", return_value="https://ampcode.com/threads/T-fixture",
                ) as launch:
                    result = self.dispatch(repo, title, display=title != "gate: iOS")
                    self.assertEqual(result["thread"]["threadId"], "T-fixture")
                    self.assertEqual(launch.call_args.args[0][:4], M1_ARGS + [row["ampRunnerDir"]])

    def test_invalid_or_unreachable_m1_returns_a_journaled_refusal(self):
        row = self.settings["repos"][IOS_REPO]
        row["ampRunner"] = "builtin"
        self.config.write_text(json.dumps(self.settings))
        with patch.object(bridge.orb, "_run") as launch:
            self.assertEqual(self.dispatch(IOS_REPO)[0], 1)
        launch.assert_not_called()
        row["ampRunner"] = "m1"
        self.config.write_text(json.dumps(self.settings))
        with patch.object(bridge.orb, "_run", side_effect=bridge.orb.OrbError("amp --executor timed out")) as launch:
            self.assertEqual(self.dispatch(IOS_REPO), (1, "amp --executor timed out"))
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[0][:4], M1_ARGS + [row["ampRunnerDir"]])
        self.assertEqual(self.refusals(), ["ios_runner_invalid", "ios_runner_launch_failed"])

    def test_request_can_start_on_m1_after_a_definite_refusal(self):
        request = f"ticket:{IOS_REPO}#1:a1"
        retry = bridge.orb.LaunchRefused("amp --executor could not run: OSError")
        with patch.object(bridge.orb, "_run", side_effect=[retry, "https://ampcode.com/threads/T-fixture"]) as launch:
            self.assertEqual(self.dispatch(IOS_REPO, request=request), (1, str(retry)))
            started = self.dispatch(IOS_REPO, request=request)
            self.assertTrue(started["thread"]["threadId"].startswith("runner:"))
            self.assertEqual(self.dispatch(IOS_REPO, request=request), started)
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(self.refusals(), ["ios_runner_launch_failed"])

    def test_repaired_runner_settings_release_the_same_request(self):
        request = f"ticket:{IOS_REPO}#2:a1"
        self.settings["repos"][IOS_REPO]["ampRunner"] = "builtin"
        self.config.write_text(json.dumps(self.settings))
        with patch.object(bridge.orb, "_run", return_value="https://ampcode.com/threads/T-repaired") as launch:
            refusal = self.dispatch(IOS_REPO, request=request)
            self.assertEqual(refusal[0], 1)
            self.assertIn("needs the M1 runner", refusal[1])
            launch.assert_not_called()
            self.settings["repos"][IOS_REPO]["ampRunner"] = "m1"
            self.config.write_text(json.dumps(self.settings))
            started = self.dispatch(IOS_REPO, request=request)
            self.assertTrue(started["thread"]["threadId"].startswith("runner:"))
            launch.assert_called_once()
        self.assertEqual(self.refusals(), ["ios_runner_invalid"])

    def test_unreadable_config_refuses_registered_ios_before_any_launch(self):
        self.config.write_text("{invalid JSON")
        with patch.object(bridge.orb, "_run") as launch:
            self.assertEqual(self.dispatch(IOS_REPO), (1, "cannot read repository launch settings"))
            self.assertIsNone(self.dispatch("shyamsivakumar/mac-ops"))
        launch.assert_not_called()
        self.assertEqual(self.refusals(), ["launch_settings_unreadable"])

    def test_missing_launch_receipt_keeps_a_managed_request_waiting(self):
        request = f"ticket:{IOS_REPO}#3:a1"
        with patch.object(bridge.orb, "_run", side_effect=bridge.orb.OrbError("launch receipt missing")) as launch:
            initial = self.dispatch(IOS_REPO, request=request)
            replay = self.dispatch(IOS_REPO, request=request)
        self.assertEqual(initial, replay)
        self.assertEqual(initial[0], 1)
        self.assertIn("dispatch step timed out", initial[1])
        launch.assert_called_once()
        self.assertEqual(self.refusals(), ["ios_runner_launch_failed"])

    def test_mac_ops_keeps_local_placement(self):
        with patch.object(bridge, "_read_live_local", return_value=0), patch.object(
            bridge, "_read_load", return_value=0.0,
        ), patch.object(bridge.orb, "_run") as launch:
            self.assertIsNone(self.dispatch("shyamsivakumar/mac-ops", "Build mac-ops"))
        launch.assert_not_called()
