import importlib.util
from importlib.machinery import SourceFileLoader
import json
import time
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

BIN = str(Path(__file__).resolve().parents[1] / "coordinator" / "bin")
sys.path.insert(0, BIN)
import orb_bridge as bridge


def load(name, path):
    spec = importlib.util.spec_from_loader(name, SourceFileLoader(name, str(path)))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


class OrbBridgeTests(unittest.TestCase):
    def setUp(self):
        self.queue = tempfile.TemporaryDirectory()
        self.addCleanup(self.queue.cleanup)
        self.env = patch.dict(os.environ, {"ORB_DISPATCH": "1", "COORDQ_DIR": self.queue.name}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop); self.project = {"id": "p1", "title": "repo", "workspaceRoot": str(Path.home())}
        # Dynamic placement uses live load; pin high load so non-LOCAL Amp launch cases stay Amp.
        self.load = patch.object(bridge, "_read_load", return_value=100.0)
        self.load.start()
        self.addCleanup(self.load.stop)

    def test_off_and_local_repos_never_start_orbs(self):
        with patch.dict(os.environ, {"ORB_DISPATCH": "0"}): self.assertIsNone(bridge.call("t3_thread_launch", {"message": "do work"}, self.project))
        for name in ("mac-ops", "openscan", "CineJar", "recoup", "tunerise", "catalouge"):
            p = dict(self.project, repositoryIdentity={"displayName": "shyamsivakumar/" + name})
            # LOCAL repos stay on the M4 (None → local handoff); never Amp (Refs #1451).
            self.assertIsNone(bridge.call("t3_thread_launch", {"message": "do work"}, p))
        self.assertIsNone(bridge.call("t3_thread_launch", {"message": "local"}, {"id": "mac-ops", "repositoryIdentity": None}))
        self.assertIsNone(bridge.call("t3_thread_launch", {"message": "do work"}, {"id": "openscan", "title": "iOS workspace"}))
        self.assertTrue(all(bridge.call("t3_thread_launch", {"message": "do work"}, p)[0] == 1 for p in (None, {})))
        with patch.dict(os.environ, {"ORB_REPOS": "other"}): self.assertEqual(bridge.call("t3_thread_launch", {}, self.project)[0], 1)
        self.assertIsNone(bridge.call("t3_thread_launch", {"scratch": True, "modelSelection": {"model": "gpt-6.2-astra"}}, {}))

    def test_launch_and_read_keep_the_existing_thread_shape(self):
        with tempfile.TemporaryDirectory() as root:
            amp = Path(root, "amp")
            amp.write_text("#!/bin/sh\nif [ \"$2\" = export ]; then printf '%s' \"$FAKE_EXPORT\"; else echo https://ampcode.com/threads/T-abc; fi\n")
            amp.chmod(0o755)
            with patch.dict(os.environ, {"AMP_BIN": str(amp), "FAKE_EXPORT": json.dumps({"messages": [{"role": "assistant", "content": [{"type": "text", "text": "final report"}]}]})}):
                out = bridge.call("t3_thread_launch", {"projectId": "p1", "title": "gate: o/r#1", "message": "review"}, self.project)
                self.assertEqual((out["thread"]["threadId"], out["thread"]["status"]), ("T-abc", "running"))
                read = bridge.call("t3_thread_read", {"threadId": "T-abc"})
                self.assertEqual((read["thread"]["status"], read["items"][0]["text"]), ("completed", "final report"))
        for selected, expected in (("gpt-6.2-astra", "openai/gpt-6.2-astra"), ("openai/gpt-6.2-sol", "openai/gpt-6.2-sol"), ("anthropic/claude-opus-5-5", "anthropic/claude-opus-5-5"), ("gemini-4-neon", "google-vertex/gemini-4-neon"), ("antigravity-acp/gemini-4-neon", "google-vertex/gemini-4-neon"), ("grok-4.7", "xai/grok-4.7")):
            with patch.object(bridge.orb, "launch", return_value={"threadId": "T-model"}) as picked: bridge.call("t3_thread_launch", {"modelSelection": {"model": selected}, "projectId": "p1"}, self.project); self.assertEqual(picked.call_args.args[1], expected)
        self.assertTrue(all(bridge.call("t3_thread_launch", {"modelSelection": selected, "projectId": "p1"}, self.project)[0] == 1 for selected in ({"model": "default"}, {"instanceId": "cursor"}, {"model": ""}, {"model": "morph/morph-dsv41flash"}, {"id": "openscan", "title": "iOS workspace", "repositoryIdentity": None})))
        with patch.object(bridge.orb, "transcript", side_effect=bridge.orb.RateLimited("limited")): self.assertEqual(bridge.call("t3_thread_read", {"threadId": "T-rate"})["thread"]["status"], "failed")

    def test_a_footer_with_two_checks_never_passes_a_head(self):
        two = "findings\nCHECK: PASS aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\nCHECK: PASS bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\nVERDICT: PASS"
        self.assertFalse(bridge.verdict_checks_head(two, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"))
        self.assertTrue(bridge.verdict_checks_head("findings\nCHECK: PASS aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\nVERDICT: PASS", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"))
        spread = "findings\nCHECK: PASS bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\nCHECK: PASS aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\nOpen findings: 0\nVERDICT: PASS"
        self.assertFalse(bridge.verdict_checks_head(spread, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"))
        self.assertFalse(bridge.verdict_checks_head(spread, "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"))
        with patch.object(bridge.orb, "transcript", return_value={"state": "done", "text": two}), patch.object(bridge, "remember") as kept:
            read = bridge.read_thread("T-two", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        self.assertEqual(read["thread"]["status"], "preparing")
        kept.assert_not_called()

    def test_a_busy_registry_lock_returns_a_retryable_read_within_the_deadline(self):
        good = "findings\nCHECK: PASS aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\nVERDICT: PASS"
        path, _ = bridge.registry()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path) + ".lock", "a") as held:
            bridge.fcntl.flock(held, bridge.fcntl.LOCK_EX)
            with patch.object(bridge.orb, "transcript", return_value={"state": "done", "text": good}):
                started = bridge.time.monotonic()
                read = bridge.read_thread("T-busy", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", timeout=0.5)
                spent = bridge.time.monotonic() - started
        self.assertEqual(read["thread"]["status"], "preparing")
        self.assertIn("lock is busy", read["items"][0]["text"])
        self.assertLess(spent, 3)

    def test_live_orbs_merge_into_thread_count_and_project(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"COORDQ_DIR": root}):
            Path(root, "orb-projects.json").write_text(json.dumps({"T-live": "p1", "T-other": "p2"}))
            status = lambda tool, args: {"thread": {"threadId": args["threadId"], "status": "running"}}
            with patch.object(bridge, "call", side_effect=status):
                result = json.loads(bridge.with_orbs('{"total":1,"threads":[{"threadId":"local"}]}', {"ticket:owner/r#1:full-request-id": "T-live", "ticket:r#1": "T-live", "ticket:o/r#2": "mcp:x", "voters:T-live": [{"id": "a"}]}, {"projectId": "p1"}))
            other = bridge.thread_rows({"gate:o/r#1": "T-other"}, "p2", True)
            self.assertEqual((result["total"], [x["threadId"] for x in result["threads"]], other[0]["projectId"]), (2, ["T-live", "local"], "p2"))
        Path(self.queue.name, "orb-projects.json").write_text('{"T-legacy":"p1"}')
        done = lambda tool, args: {"thread": {"status": "completed"}}
        with patch.object(bridge, "call", side_effect=done) as read:
            self.assertEqual(bridge.thread_rows({"gate:r#1": "T-legacy"}, "p1"), [])
            self.assertEqual((bridge.thread_rows({"gate:r#1": "T-legacy"}, "p1"), read.call_count), ([], 1))

    def test_lane_lists_are_dicts_and_respect_completed_only(self):
        driver = load("orb_list_driver_test", Path(BIN).parent / "overnight" / "lane_driver.py")
        Path(self.queue.name, "orb-projects.json").write_text(json.dumps({"T-live": {"projectId": "p1", "title": "ticket:owner/repo#3"}}))
        Path(self.queue.name, "dispatch-receipts.json").write_text(json.dumps({"ticket:owner/repo#3": "T-live"}))
        with patch.object(driver, "run", return_value='{"total":0,"threads":[]}'), patch.object(driver, "CFG", {"repo": {"projectId": "p1"}}):
            for state in ("running", "completed"):
                with self.subTest(state=state):
                    transcripts = []
                    def status(tool, args, state=state, transcripts=transcripts):
                        if tool == "t3_thread_read": transcripts.append(args["threadId"])
                        return {"thread": {"threadId": args["threadId"], "status": state}} if tool == "t3_thread_read" else None
                    with patch.object(driver.orb_bridge, "call", side_effect=status):
                        self.assertEqual(driver.idle_completed_threads(), [])
                        # Orb-eligible projects run in parallel; busy() does not serialize them.
                        self.assertEqual(driver.busy("repo"), "")
                        for more in ({"titleContains": "other"}, {"cursor": "next-page"}):
                            filtered = driver.t3("t3_thread_list", {"projectId": "p1", "statuses": driver.LIVE_THREAD_STATUSES, **more})
                            self.assertEqual((filtered["total"], filtered["threads"]), (0, []), more)
                        self.assertEqual(len(transcripts), 2 if state == "running" else 1)
        bridge.remember("T-live", "p1", "ticket:owner/repo#3", "running")
        self.assertEqual(bridge.registry()[1]["T-live"]["state"], "completed")

    def test_simultaneous_launches_keep_every_project(self):
        original = bridge.registry
        with patch.object(bridge, "registry", side_effect=lambda: time.sleep(0.002) or original()), patch.object(bridge.orb, "launch", side_effect=lambda brief, model, root: {"threadId": brief}):
                with ThreadPoolExecutor(max_workers=8) as pool: launched = list(pool.map(lambda n: bridge.call("t3_thread_launch", {"message": f"T-{n}", "projectId": "p1"}, self.project), range(12)))
        self.assertEqual((len(launched), len(bridge.registry()[1]), [r["projectId"] for r in bridge.registry()[1].values()]), (12, 12, ["p1"] * 12))

    def test_both_dispatch_entry_points_route_to_orbs(self):
        coordq = load("orb_coordq_test", Path(BIN, "coordq"))
        driver = load("orb_driver_test", Path(BIN).parent / "overnight" / "lane_driver.py")
        with patch.object(coordq.orb_bridge, "call", return_value=None), patch.object(coordq.subprocess, "run") as run:
            run.return_value.returncode, run.return_value.stdout = 0, '{"total": 0}'
            self.assertEqual(coordq.t3_call("t3_thread_list", {}), (0, '{"total": 0, "threads": []}'))
        for module, function in ((coordq, coordq.t3_call), (driver, driver.t3)):
            with patch.object(module.orb_bridge, "call", return_value={"thread": {"threadId": "T-x"}}) as route:
                if module is coordq:
                    with patch.object(module, "orb_project", return_value=self.project):
                        code, payload = function("t3_thread_launch", {"projectId": "p1"})
                    self.assertEqual((code, json.loads(payload)), (0, route.return_value))
                else:
                    route = lambda tool, args, project=None, cwd=None: ({"thread": {"threadId": "T-x"}} if tool == "t3_thread_launch" else None)
                    with patch.object(module.orb_bridge, "call", side_effect=route), patch.object(module, "run", return_value="null"):
                        self.assertEqual(function("t3_thread_launch", {"projectId": "p1"}), {"thread": {"threadId": "T-x"}})


    def test_router_task_aliases_reach_role_models(self):
        for title, expected in (("ticket:SRW#1907", "google-vertex/gemini-4-neon"), ("gate:SRW#1", "openai/gpt-6.2-astra")):
            with patch.object(bridge.orb, "launch", return_value={"threadId": "T-router"}) as picked:
                bridge.call("t3_thread_launch", {"title": title, "message": "probe", "projectId": "p1",
                                                 "modelSelection": {"instanceId": "router", "model": "task/standard"}}, self.project)
                actual = picked.call_args.args[1] if picked.call_args else "NO_ORB_LAUNCH"
                self.assertEqual(actual, expected)
