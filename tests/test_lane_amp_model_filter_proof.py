"""Proof tests: overnight lane model selection skips Amp-unsupported models (such as cursor:default) when orb dispatch is on."""
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/overnight"))
sys.path.insert(0, str(ROOT / "coordinator/bin"))

import lane_driver as lane  # noqa: E402

SEED = ROOT / "tests/fixtures/models_routing.json"
REPO = "shyamsivakumar/alpha-agent"
PROJECT_ID = "mcp:alpha"
ALL_AMP_BUILD_MODELS = {
    "antigravity:gemini-4-neon",
    "claudeAgent:claude-sonnet-5-5",
    "codex:gpt-6.2-sol",
    "claudeAgent:claude-opus-5-5",
}
ALL_AMP_FIX_MODELS = {
    "antigravity:gemini-4-neon",
    "codex:gpt-6.2-sol",
    "claudeAgent:claude-sonnet-5-5",
}


def _load_coordq():
    name = "coordq_lane_amp_model_filter_proof"
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / "coordinator/bin/coordq"))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class LaneAmpModelFilterProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = patch.dict(
            os.environ,
            {
                "COORDINATOR_MODELS": str(SEED),
                "COORDQ_DIR": str(self.dir),
                "COORD_JOURNAL_DIR": str(self.dir / "journal"),
                "COORD_INBOX_HOOK": "off",
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)

    def test_dead_run_model_skips_cursor_default_and_other_unsupported_models(self):
        neon_thread = {"providerInstanceId": "antigravity", "model": "gemini-4-neon"}

        with patch.dict(os.environ, {"ORB_DISPATCH": "1"}):
            with patch.object(lane.model_list, "blocked_identities", return_value=set()):
                # Usage limit on neon skips cursor:default and codex:gpt-6.1-terra -> picks sonnet.
                picked = lane.dead_run_model(neon_thread, True)
                self.assertEqual(picked, {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"})
                self.assertTrue(lane.orb_bridge.supports_selection(picked, list_name="build"))

            with patch.object(
                lane.model_list,
                "blocked_identities",
                return_value={"antigravity:gemini-4-neon", "claudeAgent:claude-sonnet-5-5"},
            ):
                # Also skips antigravity:gemini-4-carbon -> picks sol.
                picked = lane.dead_run_model(neon_thread, False)
                self.assertEqual(picked["instanceId"], "codex")
                self.assertEqual(picked["model"], "gpt-6.2-sol")
                self.assertTrue(lane.orb_bridge.supports_selection(picked, list_name="build"))

            with patch.object(lane.model_list, "blocked_identities", return_value=set(ALL_AMP_BUILD_MODELS)):
                # Only cursor:default, terra, carbon remain -> returns None cleanly.
                self.assertIsNone(lane.dead_run_model(neon_thread, False))

        # Local-only mode (ORB_DISPATCH=0) keeps cursor:default as fallback.
        with patch.dict(os.environ, {"ORB_DISPATCH": "0"}), \
             patch.object(lane.model_list, "blocked_identities", return_value=set()):
            self.assertEqual(lane.dead_run_model(neon_thread, True), {"instanceId": "cursor", "model": "default"})

    def test_recover_dead_runs_dispatches_amp_supported_fallback_and_handles_exhaustion(self):
        thread = {
            "threadId": "T-dead-1",
            "title": "AT-9 · Fix job",
            "settled": False,
            "providerInstanceId": "antigravity",
            "model": "gemini-4-neon",
            "worktreePath": "/tmp/wt-dead-1",
        }
        launches = []
        settled = []

        def fake_t3(tool, args):
            if tool == "t3_thread_list":
                if args.get("statuses") == ["failed", "interrupted"]:
                    return {"threads": [thread]}
                return {"threads": []}
            if tool == "t3_thread_read":
                return {"thread": thread}
            if tool == "t3_thread_organize":
                settled.append(args["threadId"])
                return {"sequence": 1}
            raise AssertionError(tool)

        def fake_run(cmd):
            if cmd[0] == "git":
                return "worktree /tmp/wt-dead-1\n"
            launches.append(json.loads(cmd[2]))
            return "queued #77"

        cfg = {REPO: {"projectId": PROJECT_ID, "key": "AT"}}
        receipts = {f"ticket:{REPO}#9:a1": "T-dead-1"}

        with patch.dict(os.environ, {"ORB_DISPATCH": "1"}), \
             patch.object(lane, "LANE_REPOS", [REPO]), \
             patch.object(lane, "MERGE_REPOS", []), \
             patch.object(lane, "PATHS", {REPO: "alpha-agent"}), \
             patch.object(lane, "CFG", cfg), \
             patch.object(lane, "DRY", False), \
             patch.object(lane, "t3", side_effect=fake_t3), \
             patch.object(lane, "last_reply", return_value="rate limit exceeded"), \
             patch.object(lane, "stall_receipts", return_value=receipts), \
             patch.object(lane, "read_json", return_value={"state": "OPEN"}), \
             patch.object(lane, "run", side_effect=fake_run), \
             patch.object(lane.orb_dispatch, "live_runner", return_value=None):
            # Case 1: neon rate-limited -> relaunches on sonnet (NOT cursor:default), and coordq accepts it.
            with patch.object(lane.model_list, "blocked_identities", return_value={"antigravity:gemini-4-neon"}), \
                 redirect_stdout(io.StringIO()):
                lane.recover_dead_runs({}, [REPO])

            self.assertEqual(len(launches), 1)
            self.assertEqual(
                launches[0]["modelSelection"],
                {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"},
            )
            self.assertEqual(settled, ["T-dead-1"])

            q = _load_coordq()
            proj = {"id": PROJECT_ID, "repositoryIdentity": {"displayName": REPO}}
            with patch.object(q.orb_bridge, "eligible", return_value=True), \
                 patch.object(q.model_list, "blocked_identities", return_value={"antigravity:gemini-4-neon"}):
                resolved, refusal = q.with_model(launches[0], project=proj)
            self.assertIsNone(refusal)
            self.assertEqual(resolved["modelSelection"], launches[0]["modelSelection"])

            # Case 2: only unsupported models remain -> logs blocked cleanly without calling coordq start.
            launches.clear()
            out = io.StringIO()
            with patch.object(lane.model_list, "blocked_identities", return_value=set(ALL_AMP_BUILD_MODELS)), \
                 redirect_stdout(out):
                lane.recover_dead_runs({}, [REPO])
            self.assertEqual(launches, [])
            self.assertIn("every builder is blocked", out.getvalue())

    def test_lane_fix_send_skips_cursor_default_and_handles_all_unsupported(self):
        launches = []
        pr = {
            "number": 42,
            "state": "OPEN",
            "isDraft": False,
            "headRefOid": "a" * 40,
            "headRefName": "fix/branch",
            "baseRefName": "main",
            "mergeable": "MERGEABLE",
        }

        def fake_run(cmd):
            self.assertEqual(cmd[:2], [lane.COORDQ, "start"])
            launches.append(json.loads(cmd[2]))
            return f"queued #{len(launches)}"

        cfg = {REPO: {"projectId": PROJECT_ID, "key": "AT"}}
        with patch.dict(os.environ, {"ORB_DISPATCH": "1"}), \
             patch.object(lane, "CFG", cfg), \
             patch.object(lane, "DRY", False), \
             patch.object(lane, "pr_action_skip", return_value=(pr, None)), \
             patch.object(lane, "builder_thread", return_value=("", "")), \
             patch.object(lane, "branch_on_origin", return_value=True), \
             patch.object(lane, "t3", return_value={"thread": {}}), \
             patch.object(lane, "run", side_effect=fake_run), \
             patch.object(lane.journal, "emit"):
            with patch.object(
                lane.model_list,
                "blocked_identities",
                return_value={"antigravity:gemini-4-neon", "codex:gpt-6.2-sol"},
            ), redirect_stdout(io.StringIO()):
                result = lane.send(
                    "", "fix findings", "AT#42 fix", {}, f"fix:{REPO}#42:{'a' * 40}",
                    repo=REPO, pr_number=42, worktree_only=True, expected_head="a" * 40,
                )
            self.assertIn("queued #1", result)
            self.assertEqual(len(launches), 1)
            self.assertEqual(
                launches[0]["modelSelection"],
                {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"},
            )

            launches.clear()
            with patch.object(lane.model_list, "blocked_identities", return_value=set(ALL_AMP_FIX_MODELS)):
                skipped = lane.send(
                    "", "fix findings", "AT#42 fix", {}, f"fix:{REPO}#42:{'a' * 40}",
                    repo=REPO, pr_number=42, worktree_only=True, expected_head="a" * 40,
                )
            self.assertIn("no eligible fix model available", skipped)
            self.assertEqual(launches, [])

    def test_lane_fix_park_and_unstick_skip_cursor_default_and_handle_all_unsupported(self):
        launches = []

        def fake_run(cmd):
            if cmd[:2] == [lane.COORDQ, "start"]:
                launches.append(json.loads(cmd[2]))
                return f"queued #{len(launches)}"
            return ""

        cfg = {REPO: {"projectId": PROJECT_ID, "key": "AT"}}
        receipts_file = self.dir / "receipts.json"
        receipts_file.write_text(json.dumps({f"ticket:{REPO}#12:a1": "T-12"}))
        snapshot = {
            "repos": {
                REPO: {
                    "issues": [{"number": 12, "title": "AT-12 · Stuck", "labels": []}],
                    "prs": [],
                }
            }
        }
        now_iso = datetime.now(timezone.utc).isoformat()

        with patch.dict(os.environ, {"ORB_DISPATCH": "1"}), \
             patch.object(lane, "CFG", cfg), \
             patch.object(lane, "DRY", False), \
             patch.object(lane, "RECEIPTS", str(receipts_file)), \
             patch.object(lane, "SNAPSHOT", snapshot), \
             patch.object(lane, "run", side_effect=fake_run):
            # park skips cursor:default + terra when neon is blocked -> picks sonnet.
            with patch.object(lane.model_list, "blocked_identities", return_value={"antigravity:gemini-4-neon"}):
                out = lane.park(REPO, 42, 12, "a" * 40, "VERDICT: FAIL", {})
            self.assertIn("re-cut queued #1", out)
            self.assertEqual(
                launches[-1]["modelSelection"],
                {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"},
            )

            # park waits cleanly when only unsupported models remain.
            launches.clear()
            with patch.object(lane.model_list, "blocked_identities", return_value=set(ALL_AMP_BUILD_MODELS)):
                out = lane.park(REPO, 42, 12, "a" * 40, "VERDICT: FAIL", {})
            self.assertIn("every builder is blocked", out)
            self.assertEqual(launches, [])

            # unstick skips cursor:default + terra when neon is blocked -> picks sonnet.
            ledger = {"cont:T-12": [now_iso, "queued #0"]}
            with patch.object(lane.model_list, "blocked_identities", return_value={"antigravity:gemini-4-neon"}):
                out = lane.unstick(REPO, ledger)
            self.assertIn("unstick #12: queued #1", out)
            self.assertEqual(
                launches[-1]["modelSelection"],
                {"instanceId": "claudeAgent", "model": "claude-sonnet-5-5"},
            )

            # unstick waits cleanly when only unsupported models remain.
            launches.clear()
            ledger = {"cont:T-12": [now_iso, "queued #0"]}
            with patch.object(lane.model_list, "blocked_identities", return_value=set(ALL_AMP_BUILD_MODELS)):
                out = lane.unstick(REPO, ledger)
            self.assertIn("every builder is blocked", out)
            self.assertEqual(launches, [])


if __name__ == "__main__":
    unittest.main()
