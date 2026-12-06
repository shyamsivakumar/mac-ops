import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tests import policy_gym_proof as policy_gym
from coordinator.overnight import turn_cap


START = datetime(2026, 12, 1, tzinfo=timezone.utc)
THREAD = {"threadId": "thread", "title": "MO-1481", "message": ""}
RUN = "run:proof"
LIMITS = {"full_check": 720, "git": 120, "model_turn": 740}


def read_payload(command, update=0, *, output="", kind="command_execution", worktree=None):
    return {
        "recentRuns": [{"status": "running", "runId": RUN, "startedAt": START.isoformat()}],
        "thread": {"worktreePath": worktree},
        "items": [{
            "itemId": "work", "position": 1, "runId": RUN, "type": kind, "status": "running",
            "text": f"$ {command}\n{output}", "updatedAt": (START + timedelta(seconds=update)).isoformat(),
        }],
    }


class LearnedLimitsProofTests(unittest.TestCase):
    def setUp(self):
        self.state = {"handled": []}
        self.actions = []

    def tick(self, seconds, payload, *, limits=LIMITS, recheck=None, tail=None, dry_run=False):
        def call(cli, tool, args):
            if tool == "t3_thread_read":
                if args.get("itemId"):
                    return {"items": [tail]}
                return answers.pop(0) if answers else payload
            self.actions.append((tool, args))
            return {"ok": True}

        answers = [payload, recheck] if recheck is not None else []
        with patch.object(turn_cap, "datetime", wraps=datetime) as clock, \
                patch.object(turn_cap, "call", side_effect=call), \
                patch.object(turn_cap, "save_state"), patch.object(turn_cap, "log_hit"):
            clock.now.return_value = START + timedelta(seconds=seconds)
            turn_cap.handle_thread("t3", THREAD, self.state, dry_run, limits)

    def assert_cut(self):
        self.assertEqual(self.actions, [("t3_thread_interrupt", {"threadId": "thread", "runId": RUN})])

    def test_silent_full_check_uses_its_limit_at_production_entry_point(self):
        payload = read_payload("/bin/zsh -lc 'timeout 300 python3 scripts/mac_ops_fast_check.py'")
        self.tick(720, payload)
        self.assertEqual(self.actions, [])
        self.tick(721, payload, dry_run=True)
        self.assertEqual(self.actions, [])
        self.tick(721, payload)
        self.assert_cut()
        self.assertEqual(self.state["parked"], ["thread"])

    def test_model_after_completed_command_uses_model_limit(self):
        payload = read_payload("git status")
        payload["items"][0]["status"] = "completed"
        self.tick(739, payload)
        self.assertEqual(self.actions, [])
        self.tick(741, payload)
        self.assert_cut()

    def test_unlearned_command_uses_incumbent_tool_silence(self):
        payload = read_payload("python3 -m unittest")
        self.tick(2999, payload)
        self.assertEqual(self.actions, [])
        self.tick(3001, payload)
        self.assert_cut()

    def test_output_and_test_count_keep_long_check_alive(self):
        for count, seconds in enumerate(range(0, 9601, 300), 1):
            self.tick(seconds, read_payload("bash scripts/check.sh", output=f"Ran {count} tests"))
            self.assertEqual(self.actions, [], f"cut while test count was rising at {seconds}s")
        self.tick(9600 + 721, read_payload("bash scripts/check.sh", output=f"Ran {count} tests"))
        self.assert_cut()

    def test_live_classifier_agrees_with_gym(self):
        samples = {
            "full_check": ("bash scripts/check.sh", "timeout 900 python3 ./scripts/mac_ops_fast_check.py --proof proof.md"),
            "unittest": ("uv run python3 -m unittest tests.test_example",),
            "git": ("git diff",),
            "gh": ("gh pr view",),
            "build": ("heavy xcodebuild build", "pnpm run build"),
            True: ("gitfoo", "sleep 30", "python3 scripts/mac_ops_fast_check.py --quick"),
        }
        for expected, commands in samples.items():
            for command in commands:
                with self.subTest(command=command):
                    item = read_payload(f"/bin/zsh -lc '{command}'")["items"][0]
                    self.assertEqual(policy_gym.item_kind("command_execution", command), expected)
                    self.assertEqual(turn_cap.command_kind(item), expected)
        self.assertEqual(turn_cap.command_kind({"type": "reasoning", "status": "running"}), "model_turn")
        self.assertIs(turn_cap.command_kind({"type": "mcp_tool_call", "status": "running"}), True)

    def test_progress_beyond_first_activity_page(self):
        payload = read_payload("git fetch")
        payload["items"][0].update(textTruncated=True, nextTextOffset=4096)
        self.tick(60, payload, tail={"text": "partial output", "textTruncated": False})
        completed = {"text": "partial output with new lines", "textTruncated": False}
        self.tick(130, payload, tail=completed)
        self.assertEqual(self.actions, [])
        self.tick(251, payload, tail=completed)
        self.assert_cut()

    def test_file_change_item_protects_active_tool_with_completed_sibling(self):
        payload = read_payload("bash scripts/check.sh")
        change = {**payload["items"][0], "itemId": "edit", "position": 2,
                  "type": "file_change", "status": "completed"}
        for seconds in range(120, 9601, 120):
            change["updatedAt"] = (START + timedelta(seconds=seconds)).isoformat()
            payload["items"] = [payload["items"][0], change]
            self.tick(seconds + 30, payload)
            self.assertEqual(self.actions, [])
        self.tick(9600 + 721, payload)
        self.assert_cut()

    def test_local_file_and_cpu_samples_keep_run_alive(self):
        payload = read_payload("git fetch", worktree="/fixture")
        changed = int((START + timedelta(seconds=173)).timestamp() * 1e9)
        with patch.object(turn_cap, "local_progress", side_effect=[
            (0, {"42": "0:05.00"}), (changed, {"42": "0:05.00"}),
            (changed, {"42": "0:07.00"}), (changed, {"42": "0:07.00"}),
        ]):
            self.tick(60, payload)
            self.tick(181, payload)
            self.assertEqual(self.actions, [], "file changed")
            self.tick(303, payload)
            self.assertEqual(self.actions, [], "CPU time increased")
            self.tick(424, payload)
        self.assert_cut()

    def test_worktree_read_failure_leaves_the_learned_run_alone(self):
        payload = read_payload("git fetch", worktree="/fixture")
        with patch.object(turn_cap, "local_progress", return_value=(None, {})):
            self.tick(130, payload)
        self.assertEqual(self.actions, [])

    def test_progress_during_interrupt_recheck_leaves_run_alone(self):
        payload = read_payload("git fetch")
        self.tick(121, payload, recheck=read_payload("git fetch", 121, output="Receiving objects"))
        self.assertEqual(self.actions, [])

    def test_history_requires_exact_accepted_map_and_bad_inputs_use_incumbent(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()) as logs:
            root = Path(tmp)
            policy, history = root / "turn_cap.json", root / "history.jsonl"
            self.assertEqual(turn_cap.load_learned(root), {})
            policy.write_text("{")
            self.assertEqual(turn_cap.load_learned(root), {})
            policy.write_text(json.dumps({"learned": {"git": True}}))
            self.assertEqual(turn_cap.load_learned(root), {})
            policy.write_text(json.dumps({"learned": LIMITS}))
            self.assertEqual(turn_cap.load_learned(root), {})
            rows = [
                {"learned": LIMITS, "accepted": False},
                {"learned": LIMITS, "accepted": 1},
                {"learned": {**LIMITS, "git": 120.0}, "accepted": True},
                {"learned": {"git": 120}, "accepted": True},
            ]
            history.write_text("\n".join(map(json.dumps, rows)) + "\n{\n")
            defaults = turn_cap.load_learned(root)
            self.assertEqual(defaults, {})
            self.assertIn("no gym ACCEPT", logs.getvalue())
            self.tick(3001, read_payload("git status"), limits=defaults)
            self.assert_cut()
            with history.open("a") as source:
                source.write(json.dumps({"learned": LIMITS, "accepted": True}) + "\n")
            self.assertEqual(turn_cap.load_learned(root), LIMITS)

    def test_pass_loads_policy_before_reading_threads(self):
        payload = read_payload("git fetch")
        with patch.object(turn_cap, "load_learned", return_value=LIMITS) as load, \
                patch.object(turn_cap, "load_state", return_value=self.state), \
                patch.object(turn_cap, "running_threads", return_value=[THREAD]), \
                patch.object(turn_cap, "datetime", wraps=datetime) as clock, \
                patch.object(turn_cap, "call", side_effect=[payload, payload, {"ok": True}]) as calls, \
                patch.object(turn_cap, "save_state"), patch.object(turn_cap, "log_hit"):
            clock.now.return_value = START + timedelta(seconds=121)
            turn_cap.one_pass(False)
        load.assert_called_once()
        self.assertEqual([c.args[1] for c in calls.call_args_list],
                         ["t3_thread_read", "t3_thread_read", "t3_thread_interrupt"])

    def test_file_probe_detects_tracked_edit_with_real_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", tmp], check=True, timeout=15)
            path = root / "work"
            path.write_text("first")
            subprocess.run(["git", "-C", tmp, "add", "work"], check=True, timeout=15)
            first, _ = turn_cap.local_progress(tmp, False)
            path.write_text("second")
            second, _ = turn_cap.local_progress(tmp, False)
            self.assertGreater(second, first)


if __name__ == "__main__":
    unittest.main()
