import io
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import mock_open, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "coordinator" / "overnight"))

import turn_cap


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_payload(run_id, started, items, *, run_status="running", ordinal=1):
    payload = {
        "recentRuns": [
            {
                "runId": run_id,
                "ordinal": ordinal,
                "status": run_status,
                "startedAt": _iso(started),
            }
        ]
    }
    if items is not None:
        payload["items"] = items
    return payload


class SupervisorProgressCutProofTests(unittest.TestCase):
    def _run_handle(self, now, thread, state, read_response, *, dry_run=False):
        actions = []
        reads = []
        logs = mock_open()

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        def fake_call(cli, tool, args):
            if tool == "t3_thread_read":
                reads.append(dict(args))
                if isinstance(read_response, Exception):
                    raise read_response
                return read_response
            actions.append((tool, dict(args)))
            return {"ok": True}

        with patch.object(turn_cap, "datetime", Clock), \
             patch.object(turn_cap, "call", side_effect=fake_call), \
             patch.object(turn_cap, "save_state") as save_mock, \
             patch("builtins.open", logs):
            turn_cap.handle_thread("t3", thread, state, dry_run)
        written = [c.args[0] for c in logs().write.call_args_list]
        return actions, reads, written, save_mock

    def test_long_healthy_turn_never_cut_over_two_hours(self):
        origin = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        state = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
        thread = {"threadId": "th-long", "title": "MO-1409 healthy long turn", "message": ""}

        for minute in range(3, 124, 3):
            now = origin + timedelta(minutes=minute)
            last_item = now - timedelta(minutes=2)
            payload = _read_payload(
                "run:long",
                origin,
                [
                    {"position": 0, "runId": "run:long", "type": "user_message", "status": "completed", "updatedAt": _iso(origin)},
                    {"position": minute, "runId": "run:long", "type": "command_execution", "status": "completed", "updatedAt": _iso(last_item)},
                ],
            )
            actions, reads, _, _ = self._run_handle(now, thread, state, payload)
            self.assertEqual(
                actions,
                [],
                f"healthy long turn was cut at {minute} min despite recent item silence of 2 min",
            )
            self.assertEqual(reads[-1].get("view"), "activity")
            self.assertGreater(reads[-1].get("beforePosition", 0), 0)

    def test_model_silence_cut_after_10_minutes_not_at_10(self):
        origin = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        last_item = origin + timedelta(minutes=5)
        thread = {"threadId": "th-model", "title": "MO-1409 model silence", "message": ""}
        items = [
            {"position": 0, "runId": "run:m1", "type": "user_message", "status": "completed", "updatedAt": _iso(origin)},
            {"position": 1, "runId": "run:m1", "type": "reasoning", "status": "completed", "updatedAt": _iso(last_item)},
            # Noise item 1 min ago must not reset model silence.
            {"position": 2, "runId": "run:m1", "type": "checkpoint", "status": "completed", "updatedAt": _iso(last_item + timedelta(minutes=9))},
        ]
        payload = _read_payload("run:m1", origin, items)

        state_10 = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
        actions_10, _, _, _ = self._run_handle(last_item + timedelta(minutes=10), thread, state_10, payload)
        self.assertEqual(actions_10, [], "turn was cut at exactly 10 min model silence")

        state_11 = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
        actions_11, _, written, save_mock = self._run_handle(last_item + timedelta(minutes=11), thread, state_11, payload)
        self.assertEqual(
            actions_11,
            [("t3_thread_interrupt", {"threadId": "th-model", "runId": "run:m1"})],
            "turn silent for 11 min was not cut for model silence",
        )
        self.assertTrue(any("cap hit" in line and "model-silence" in line for line in written))
        self.assertIn("run:m1", state_11["handled"])
        self.assertIn("th-model", state_11["parked"])
        self.assertTrue(save_mock.called)

        # Second pass on already-handled run does not interrupt again.
        actions_dup, _, _, _ = self._run_handle(last_item + timedelta(minutes=12), thread, state_11, payload)
        self.assertEqual(actions_dup, [])

        # Dry run performs no interrupt, no log writes, and no state save.
        state_dry = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
        actions_dry, _, written_dry, save_dry = self._run_handle(
            last_item + timedelta(minutes=11), thread, state_dry, payload, dry_run=True
        )
        self.assertEqual(actions_dry, [])
        self.assertEqual(written_dry, [])
        self.assertFalse(save_dry.called)

    def test_tool_in_progress_not_cut_at_49_or_50_min_and_cut_at_51_min(self):
        origin = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        tool_at = origin + timedelta(minutes=5)
        thread = {"threadId": "th-tool", "title": "MO-1409 tool silence", "message": ""}

        for tool_type in ("command_execution", "dynamic_tool", "mcp_tool_call", "subagent", "web_search"):
            items = [
                {"position": 0, "runId": "run:t1", "type": "user_message", "status": "completed", "updatedAt": _iso(origin)},
                {"position": 1, "runId": "run:t1", "type": tool_type, "status": "running", "updatedAt": _iso(tool_at)},
            ]
            payload = _read_payload("run:t1", origin, items)
            for mins in (49, 50):
                state = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
                actions, _, _, _ = self._run_handle(tool_at + timedelta(minutes=mins), thread, state, payload)
                self.assertEqual(actions, [], f"{tool_type} running {mins} min was cut before 50 min tool silence")

            state_51 = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
            actions_51, _, written_51, _ = self._run_handle(tool_at + timedelta(minutes=51), thread, state_51, payload)
            self.assertEqual(
                actions_51,
                [("t3_thread_interrupt", {"threadId": "th-tool", "runId": "run:t1"})],
                f"{tool_type} running 51 min was not cut for tool silence",
            )
            self.assertTrue(any("tool-silence" in line for line in written_51))

        # Completed latest sibling tool uses 10-min model silence even if an older item still reports running.
        parallel_items = [
            {"position": 0, "runId": "run:tp", "type": "user_message", "status": "completed", "updatedAt": _iso(origin)},
            {"position": 5, "runId": "run:tp", "type": "command_execution", "status": "running", "updatedAt": _iso(tool_at)},
            {"position": 6, "runId": "run:tp", "type": "dynamic_tool", "status": "completed", "updatedAt": _iso(tool_at + timedelta(seconds=10))},
        ]
        parallel_payload = _read_payload("run:tp", origin, parallel_items)
        state_p11 = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
        actions_p11, _, written_p11, _ = self._run_handle(
            tool_at + timedelta(minutes=11), thread, state_p11, parallel_payload
        )
        self.assertEqual(
            actions_p11,
            [("t3_thread_interrupt", {"threadId": "th-tool", "runId": "run:tp"})],
            "completed latest sibling tool silent 11 min was not cut for model silence",
        )
        self.assertTrue(any("model-silence" in line for line in written_p11))

        # Completed tool call uses 10-min model silence, not 15-min tool silence.
        done_items = [
            {"position": 0, "runId": "run:td", "type": "user_message", "status": "completed", "updatedAt": _iso(origin)},
            {"position": 1, "runId": "run:td", "type": "command_execution", "status": "completed", "updatedAt": _iso(tool_at)},
        ]
        state_d11 = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
        actions_d11, _, _, _ = self._run_handle(
            tool_at + timedelta(minutes=11), thread, state_d11, _read_payload("run:td", origin, done_items)
        )
        self.assertEqual(
            actions_d11,
            [("t3_thread_interrupt", {"threadId": "th-tool", "runId": "run:td"})],
            "completed tool call silent 11 min was not cut",
        )

    def test_unreadable_items_fall_back_to_135_min_backstop_never_early_cut(self):
        origin = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        thread = {"threadId": "th-unreadable", "title": "MO-1409 unreadable items", "message": ""}
        bad_payloads = [
            _read_payload("run:u1", origin, None),
            {**_read_payload("run:u2", origin, None), "items": "corrupt"},
            _read_payload("run:u3", origin, []),
            _read_payload("run:u4", origin, [{"position": 1, "runId": "run:old", "type": "reasoning", "status": "completed", "updatedAt": _iso(origin - timedelta(hours=2))}]),
            _read_payload("run:u5", origin, [{"position": 1, "runId": "run:u5", "type": "reasoning", "status": "completed", "updatedAt": "not-a-timestamp"}]),
            _read_payload("run:u6", origin, [
                {"position": 1, "runId": "run:u6", "type": "reasoning", "status": "completed", "updatedAt": _iso(origin)},
                {"position": 2, "runId": "run:u6", "type": "command_execution", "status": "running"},
            ]),
        ]

        for idx, payload in enumerate(bad_payloads):
            run_id = payload["recentRuns"][0]["runId"]
            for mins in (11, 46, 135):
                state = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
                actions, _, _, _ = self._run_handle(origin + timedelta(minutes=mins), thread, state, payload)
                self.assertEqual(
                    actions,
                    [],
                    f"case {idx} with unreadable items was cut early at {mins} min before 135-min backstop",
                )
            state_cut = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
            actions_cut, _, written_cut, _ = self._run_handle(
                origin + timedelta(minutes=135, seconds=1), thread, state_cut, payload
            )
            self.assertEqual(
                actions_cut,
                [("t3_thread_interrupt", {"threadId": "th-unreadable", "runId": run_id})],
                f"case {idx} with unreadable items was not cut at 135-min backstop",
            )
            self.assertTrue(any("backstop" in line for line in written_cut))

    def test_unreadable_turn_state_leaves_turn_alone_and_logs_why(self):
        origin = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        now = origin + timedelta(minutes=20)
        threads = [
            {"threadId": "th-err", "title": "MO-1409 subprocess error", "status": "running", "message": ""},
            {"threadId": "th-bad-json", "title": "MO-1409 malformed payload", "status": "running", "message": ""},
            {"threadId": "th-no-start", "title": "MO-1409 missing startedAt", "status": "running", "message": ""},
            {"threadId": "th-stalled", "title": "MO-1409 stalled sibling", "status": "running", "message": ""},
        ]
        actions = []
        stderr = io.StringIO()
        logs = mock_open()

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        def fake_call(cli, tool, args):
            if tool == "t3_thread_read":
                tid = args["threadId"]
                if tid == "th-err":
                    raise subprocess.CalledProcessError(1, "t3mcp", stderr="connection refused")
                if tid == "th-bad-json":
                    return {"recentRuns": [{"runId": "run:bad", "status": "running", "startedAt": "bogus-date"}]}
                if tid == "th-no-start":
                    return {"recentRuns": [{"runId": "run:nostart", "status": "running"}]}
                return _read_payload(
                    "run:stalled",
                    origin,
                    [{"position": 0, "runId": "run:stalled", "type": "user_message", "status": "completed", "updatedAt": _iso(origin)}],
                )
            actions.append((tool, dict(args)))
            return {"ok": True}

        state = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
        with patch.object(turn_cap, "datetime", Clock), \
             patch.object(turn_cap, "load_state", return_value=state), \
             patch.object(turn_cap, "save_state"), \
             patch.object(turn_cap, "running_threads", return_value=iter(threads)), \
             patch.object(turn_cap, "call", side_effect=fake_call), \
             patch("builtins.open", logs), \
             patch("sys.stderr", stderr):
            turn_cap.one_pass(dry_run=False)

        self.assertEqual(
            actions,
            [("t3_thread_interrupt", {"threadId": "th-stalled", "runId": "run:stalled"})],
            "unreadable turn states must not be cut while healthy sibling stall is still cut",
        )
        err_text = stderr.getvalue()
        self.assertIn("th-err", err_text)
        self.assertIn("th-bad-json", err_text)
        self.assertIn("th-no-start", err_text)

    def test_mid_wait_state_changes_completed_and_heavy_busy(self):
        origin = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        thread = {"threadId": "th-mid", "title": "MO-1409 mid-wait", "message": ""}

        # Mid-wait state change 1: thread completed between list and read.
        done_payload = _read_payload("run:done", origin, [], run_status="completed")
        state_done = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
        actions_done, _, _, _ = self._run_handle(origin + timedelta(minutes=30), thread, state_done, done_payload)
        self.assertEqual(actions_done, [])

        # Mid-wait state change 2: heavy busy wait pauses silence clock and resumes cleanly.
        state_hw = {"handled": [], "wrapped": {}, "wrapped_at": {}, "finalized": []}
        items = [{"position": 0, "runId": "run:hw", "type": "user_message", "status": "completed", "updatedAt": _iso(origin)}]
        payload = _read_payload("run:hw", origin, items)

        thread["message"] = "WAITING: heavy busy"
        a1, _, _, _ = self._run_handle(origin + timedelta(minutes=5), thread, state_hw, payload)
        self.assertEqual(a1, [])

        thread["message"] = ""
        # 30 min waited on heavy busy -> active silence is still only 5 min, must not cut.
        a2, _, _, _ = self._run_handle(origin + timedelta(minutes=35), thread, state_hw, payload)
        self.assertEqual(a2, [], "turn was cut immediately after heavy busy wait ended")

        # 6 min later -> 11 min active silence -> cut.
        a3, _, _, _ = self._run_handle(origin + timedelta(minutes=41), thread, state_hw, payload)
        self.assertEqual(
            a3,
            [("t3_thread_interrupt", {"threadId": "th-mid", "runId": "run:hw"})],
            "turn silent 11 active min after heavy busy was not cut",
        )

    def test_progress_cut_constants_replace_45_min_wall_cap(self):
        self.assertFalse(hasattr(turn_cap, "CAP_SECONDS"), "old 45-min CAP_SECONDS must be removed")
        self.assertEqual(turn_cap.MODEL_SILENCE_SECONDS, 600)
        self.assertEqual(turn_cap.TOOL_SILENCE_SECONDS, 3000)
        self.assertEqual(turn_cap.BACKSTOP_SECONDS, 8100)


if __name__ == "__main__":
    unittest.main()
