import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from coordinator.overnight import turn_cap
from tests.test_learned_limits_proof import START, THREAD, read_payload

LIMITS = {"git": 120, "model_turn": 740}
RECENT_FILE_CHANGE = int((START + timedelta(seconds=120)).timestamp() * 1e9)


class ProgressRecheckProof(unittest.TestCase):
    def test_local_progress_arrives_during_t3_recheck(self):
        for change in ((RECENT_FILE_CHANGE, {}), (0, {"42": "0:00.02"})):
            with self.subTest(change=change):
                reads = 0
                local = (0, {})
                actions = []
                state = {"handled": []}
                payload = read_payload("git fetch", worktree="/fixture")

                def call(cli, tool, args):
                    nonlocal reads, local
                    if tool == "t3_thread_read":
                        reads += 1
                        if reads == 3:
                            local = change
                        return payload
                    actions.append(tool)
                    return {"ok": True}

                with patch.object(turn_cap, "call", side_effect=call), \
                        patch.object(turn_cap, "local_progress", side_effect=lambda *a: local) as sample, \
                        patch.object(turn_cap, "datetime", wraps=datetime) as clock, \
                        patch.object(turn_cap, "save_state"), patch.object(turn_cap, "log_hit"):
                    clock.now.return_value = START
                    turn_cap.handle_thread("t3", THREAD, state, False, LIMITS)
                    clock.now.return_value = START + timedelta(seconds=121)
                    turn_cap.handle_thread("t3", THREAD, state, False, LIMITS)

                self.assertEqual(actions, [], "local progress during the recheck must keep the run alive")
                self.assertEqual(reads, 3)
                self.assertEqual([entry.args for entry in sample.call_args_list],
                                 [("/fixture", True), ("/fixture", True)])

    def test_idle_pid_in_first_cpu_sample_is_not_progress(self):
        payload = read_payload("git fetch", worktree="/fixture")
        actions = []
        state = {"handled": []}

        def call(cli, tool, args):
            if tool == "t3_thread_read":
                return payload
            actions.append(tool)
            return {"ok": True}

        with patch.object(turn_cap, "call", side_effect=call), \
                patch.object(turn_cap, "local_progress", return_value=(0, {"42": "0:00.00"})), \
                patch.object(turn_cap, "datetime", wraps=datetime) as clock, \
                patch.object(turn_cap, "save_state"), patch.object(turn_cap, "log_hit"):
            clock.now.return_value = START
            turn_cap.handle_thread("t3", THREAD, state, False, LIMITS)
            clock.now.return_value = START + timedelta(seconds=121)
            turn_cap.handle_thread("t3", THREAD, state, False, LIMITS)
        self.assertEqual(actions, ["t3_thread_interrupt"])

    def test_shared_project_root_and_unavailable_workspace(self):
        for workspace in ("/shared", None):
            with self.subTest(workspace=workspace):
                actions = []
                state = {"handled": []}
                payload = read_payload("git fetch", worktree=None)

                def call(cli, tool, args):
                    if tool == "t3_project_list":
                        return {"projects": [{"id": "project", "workspaceRoot": workspace}]}
                    if tool == "t3_thread_list":
                        return {"threads": [{**THREAD, "status": "running", "projectId": "project"}]}
                    if tool == "t3_thread_read":
                        return payload
                    actions.append(tool)
                    return {"ok": True}

                with patch.object(turn_cap.subprocess, "run") as proc, \
                        patch.object(turn_cap, "load_learned", return_value=LIMITS), \
                        patch.object(turn_cap, "load_state", return_value=state), \
                        patch.object(turn_cap, "datetime", wraps=datetime) as clock, \
                        patch.object(turn_cap, "call", side_effect=call), \
                        patch.object(turn_cap, "local_progress", return_value=(RECENT_FILE_CHANGE, {})) as sample, \
                        patch.object(turn_cap, "save_state"), patch.object(turn_cap, "log_hit"):
                    proc.return_value.stdout = "t3_project_list"
                    clock.now.return_value = START + timedelta(seconds=121)
                    turn_cap.one_pass(False)
                    self.assertEqual(actions, [], "a healthy or unobservable shared-root run was cut")
                    if workspace:
                        sample.assert_called_once_with("/shared", True)
                    else:
                        sample.assert_not_called()
                        clock.now.return_value = START + timedelta(seconds=3001)
                        turn_cap.one_pass(False)
                        self.assertEqual(actions, ["t3_thread_interrupt"])


if __name__ == "__main__":
    unittest.main()
