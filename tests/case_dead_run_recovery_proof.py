"""Proof tests for recover_dead_runs refusal, harness-only skip, stdout-only receipt, and prefix stripping (Refs #1351)."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/overnight"))
import lane_driver as lane  # noqa: E402


class DeadRunRecoveryProofTests(unittest.TestCase):
    def test_strip_continue_prefix_is_idempotent(self):
        self.assertEqual(
            lane.strip_continue_prefix("Continue shyamsivakumar/mac-ops#1291: Continue mac-ops#1291: MO-1429 · Title"),
            "MO-1429 · Title",
        )
        self.assertEqual(lane.strip_continue_prefix("Continue shyamsivakumar/mac-ops#1291:"), "")
        self.assertEqual(lane.strip_continue_prefix("Continue shyamsivakumar/mac-ops#1291"), "")

    def test_run_coordq_start_ignores_stderr_on_zero_exit(self):
        done = subprocess.CompletedProcess([], 0, stdout="", stderr="warning: deprecated flag\n")
        with patch.object(lane.gh_gateway, "run", return_value=done):
            self.assertEqual(lane.run([lane.COORDQ, "start", "{}", "--priority", "800"]), "")
        ok = subprocess.CompletedProcess([], 0, stdout="queued #99\n", stderr="warning: minor\n")
        with patch.object(lane.gh_gateway, "run", return_value=ok):
            self.assertEqual(lane.run([lane.COORDQ, "start", "{}", "--priority", "800"]), "queued #99")

    def test_harness_skip_policy_refusal_and_temporary_retry(self):
        harness_repo = "shyamsivakumar/mac-ops"
        prod_repo = "shyamsivakumar/alpha-agent"
        harness_threads = [
            {"threadId": "fixture-h-open", "title": "MO-1291", "settled": False},
            {"threadId": "fixture-h-closed", "title": "MO-1300", "settled": False},
        ]
        prod_threads = [
            {"threadId": "fixture-perm-refused", "title": "AT-8 · Held", "settled": False},
            {"threadId": "fixture-temp-refused", "title": "AT-11 · Busy", "settled": False},
            {"threadId": "fixture-transient", "title": "AT-10 · Transient", "settled": False},
            {"threadId": "fixture-next", "title": "Continue shyamsivakumar/alpha-agent#9: Continue shyamsivakumar/alpha-agent#9: AT-9 · Good", "settled": False},
        ]
        wt = {
            "fixture-h-open": "/tmp/wt-h1", "fixture-h-closed": "/tmp/wt-h2",
            "fixture-perm-refused": "/tmp/wt-shared", "fixture-next": "/tmp/wt-shared",
            "fixture-temp-refused": "/tmp/wt-temp", "fixture-transient": "/tmp/wt-trans",
        }
        launches, settled, issue_states = [], [], {"1291": "OPEN", "1300": "CLOSED", "8": "OPEN", "9": "OPEN", "10": "OPEN", "11": "OPEN"}

        def t3(tool, args):
            if tool == "t3_thread_list":
                if args.get("statuses") == ["failed", "interrupted"]:
                    return {"threads": harness_threads if args.get("projectId") == "proj-h" else prod_threads}
                return {"threads": []}
            if tool == "t3_thread_read":
                tid = args["threadId"]
                return {"thread": {"threadId": tid, "worktreePath": wt[tid], "modelSelection": {"model": "gpt-5.4"}}}
            if tool == "t3_thread_organize":
                settled.append(args["threadId"])
                return {}
            raise AssertionError(tool)

        def fake_read_json(cmd):
            return {"state": issue_states[str(cmd[3])]}

        def fake_run(cmd):
            if cmd[0] == "git":
                return "\n".join(f"worktree {p}" for p in set(wt.values())) + "\n"
            payload = json.loads(cmd[2])
            launches.append(payload)
            title = payload["title"]
            if "AT-8" in title:
                raise subprocess.CalledProcessError(2, cmd, output="", stderr="refused: AT-8 is held for Shyam (merge:shyam-review)")
            if "AT-11" in title:
                raise subprocess.CalledProcessError(2, cmd, output="", stderr="refused: the action key k1 is already queued as coordq #5")
            if "AT-10" in title:
                raise subprocess.CalledProcessError(1, cmd, output="", stderr="temporary sqlite lock")
            return "queued #42"

        receipts = {
            f"ticket:{harness_repo}#1291:a1": "fixture-h-open",
            f"ticket:{harness_repo}#1300:a1": "fixture-h-closed",
            f"ticket:{prod_repo}#8:a1": "fixture-perm-refused",
            f"ticket:{prod_repo}#11:a1": "fixture-temp-refused",
            f"ticket:{prod_repo}#10:a1": "fixture-transient",
            f"ticket:{prod_repo}#9:a1": "fixture-next",
        }
        cfg = {
            harness_repo: {"projectId": "proj-h", "builtBy": "harness"},
            prod_repo: {"projectId": "proj-p"},
        }
        with patch.object(lane, "LANE_REPOS", [harness_repo, prod_repo]), \
             patch.object(lane, "PATHS", {harness_repo: "mac-ops", prod_repo: "alpha-agent"}), \
             patch.object(lane, "CFG", cfg), patch.object(lane, "DRY", False), \
             patch.object(lane, "t3", side_effect=t3), patch.object(lane, "last_reply", return_value="stopped"), \
             patch.object(lane, "stall_receipts", return_value=receipts), \
             patch.object(lane, "read_json", side_effect=fake_read_json), \
             patch.object(lane, "run", side_effect=fake_run):
            ledger = {}
            lane.recover_dead_runs(ledger)
            self.assertEqual([p["title"] for p in launches], [
                "Continue shyamsivakumar/alpha-agent#8: AT-8 · Held",
                "Continue shyamsivakumar/alpha-agent#11: AT-11 · Busy",
                "Continue shyamsivakumar/alpha-agent#10: AT-10 · Transient",
                "Continue shyamsivakumar/alpha-agent#9: AT-9 · Good",
            ])
            self.assertIn("dead-relaunch-harness:fixture-h-open", ledger)
            self.assertIn("dead-relaunch-refused:fixture-perm-refused", ledger)
            self.assertNotIn("dead-relaunch-refused:fixture-temp-refused", ledger)
            self.assertNotIn("dead-relaunch-refused:fixture-transient", ledger)
            self.assertIn("fixture-h-closed", settled)
            self.assertIn("fixture-next", settled)
            # If harness policy is later removed, fixture-h-open becomes eligible again without permanent lockout
            cfg[harness_repo] = {"projectId": "proj-h"}
            issue_states["1291"] = "CLOSED"
            lane.recover_dead_runs(ledger)
            self.assertIn("fixture-h-open", settled)


if __name__ == "__main__":
    unittest.main()
