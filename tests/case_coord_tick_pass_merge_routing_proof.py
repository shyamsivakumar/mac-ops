"""Proof tests for MO-1456: builder hold-label rule and coord-tick PASS-PR merge routing (Refs #1391)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_coord_tick():
    path = ROOT / "coordinator/pi/bin/coord-tick"
    loader = importlib.machinery.SourceFileLoader("coord_tick_pass_merge_proof", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class TestBuilderHoldLabelRule(unittest.TestCase):
    def test_agent_rules_forbids_adding_shyam_review_and_hold_labels(self):
        rules = (ROOT / "coordinator/config/AGENT-RULES.md").read_text(encoding="utf-8")
        self.assertIn("Never add `merge:shyam-review`", rules)
        self.assertIn("pull_request_update", rules)
        self.assertIn("Do not merge", rules)
        self.assertIn("the lane merges on gate PASS", rules)


class TestCoordTickPassMergeRouting(unittest.TestCase):
    def test_default_prompt_forbids_shyam_merge_asks_and_keeps_tick_md(self):
        mod = load_coord_tick()
        self.assertIn("loop/tick.md", mod.DEFAULT_PROMPT)
        self.assertIn("dont ask me for merges", mod.DEFAULT_PROMPT)
        self.assertIn("HARNESS:", mod.DEFAULT_PROMPT)

    def test_harness_lines_parses_plain_and_marked_lines(self):
        mod = load_coord_tick()
        reply = (
            "NOOP\n"
            "HARNESS: AT#593 passed gate and sits on merge:shyam-review\n"
            "- **HARNESS:** AT#519 gate PASS unmerged\n"
            "ALERT: lanes.log stale 35 min\n"
        )
        self.assertEqual(
            mod.harness_lines(reply),
            [
                "HARNESS: AT#593 passed gate and sits on merge:shyam-review",
                "- **HARNESS:** AT#519 gate PASS unmerged",
            ],
        )
        self.assertEqual(mod.alert_lines(reply), ["ALERT: lanes.log stale 35 min"])

    def test_is_pass_merge_ask_classification(self):
        mod = load_coord_tick()
        positives = [
            "ALERT: AT#593 (AT-153 W2a/W2b) passed its gate on `bbee0bf2` and has sat held by `merge:shyam-review` for about 1h40m — merge it or send it back? (Recommended: yes, merge it)",
            "ALERT: alpha-agent #519 passed its gate on f088827e and is held by `merge:shyam-review`, so its ticket AT-56 cannot close. Merge it, or send it back with what to change? (Recommended: merge it)",
            "ALERT: AT-593 has a gate PASS on head bbee0bf2 and is still unmerged after 3 passes: check why and merge it.",
            "ALERT: SRW#2880 gate PASS unmerged — ready to merge?",
            "ALERT: AT#593 is gate-PASS. Merge it?",
            "ALERT: PR #593 passed the gate and waits on manual-merge",
        ]
        for line in positives:
            self.assertTrue(mod.is_pass_merge_ask(line), msg=line)

        negatives = [
            "ALERT: Zero merges for 86 minutes with 9 open PRs. alpha-agent#519 passed its gate and sits on `merge:shyam-review`. Merge #519?",
            "ALERT: zero merges in 60 minutes across all repos with 7 open pull requests, 4 of them ungated.",
            "ALERT: AT#593 merged without a gate PASS on head bbee0bf2 — investigate.",
            "ALERT: AT#593 merged without a gate-PASS on head bbee0bf2 — investigate.",
            "ALERT: AT#593 has no gate PASS yet; do not merge it.",
            "ALERT: AT#593 has no gate-PASS yet; do not merge it.",
            "ALERT: STS-28 (#89) is at the gate round cap.",
            "ALERT: lanes.log last lines read 'overnight: the parking step did not write its records'.",
            "",
            None,
        ]
        for line in negatives:
            self.assertFalse(mod.is_pass_merge_ask(line), msg=repr(line))

    def test_harness_terminal_selects_harness_and_excludes_coordinator(self):
        mod = load_coord_tick()
        payload = {
            "terminals": [
                {
                    "address": "t56",
                    "agent": "pi",
                    "cwd": "/Users/shyamsivakumar/Code/coordinator",
                    "state": "live",
                    "where": "Coordinator / Pi - Coordinator",
                },
                {
                    "address": "t1j",
                    "agent": "pi",
                    "cwd": "/Users/shyamsivakumar/Code",
                    "state": "live",
                    "where": "Personal / Harness",
                },
            ]
        }
        res = subprocess.CompletedProcess(["hc", "ls"], 0, json.dumps(payload), "")
        with mock.patch.object(mod.subprocess, "run", return_value=res):
            self.assertEqual(mod.coordinator_terminal(), "t56")
            self.assertEqual(mod.harness_terminal(), "t1j")

    def test_harness_terminal_fallback_and_bad_input_fail_closed(self):
        mod = load_coord_tick()
        # Fallback to /Code/mac-ops live pi terminal, never Coordinator even if titled Harness.
        fallback_payload = {
            "terminals": [
                {
                    "address": "t56",
                    "agent": "pi",
                    "cwd": "/Users/shyamsivakumar/Code/coordinator",
                    "state": "live",
                    "where": "Coordinator / Harness",
                },
                {
                    "address": "t9x",
                    "agent": "pi",
                    "cwd": "/Users/shyamsivakumar/Code/mac-ops",
                    "state": "live",
                    "where": "Personal / Ops",
                },
            ]
        }
        res = subprocess.CompletedProcess(["hc", "ls"], 0, json.dumps(fallback_payload), "")
        with mock.patch.object(mod.subprocess, "run", return_value=res):
            self.assertEqual(mod.harness_terminal(), "t9x")

        # Bad inputs: malformed JSON, non-zero exit, non-list terminals, dead terminal.
        bad_cases = [
            subprocess.CompletedProcess(["hc", "ls"], 0, "{bad json", ""),
            subprocess.CompletedProcess(["hc", "ls"], 1, json.dumps(fallback_payload), "err"),
            subprocess.CompletedProcess(["hc", "ls"], 0, json.dumps({"terminals": "oops"}), ""),
            subprocess.CompletedProcess(
                ["hc", "ls"],
                0,
                json.dumps(
                    {
                        "terminals": [
                            {
                                "address": "t1j",
                                "agent": "pi",
                                "cwd": "/Users/shyamsivakumar/Code",
                                "state": "exited",
                                "where": "Personal / Harness",
                            }
                        ]
                    }
                ),
                "",
            ),
        ]
        for bad in bad_cases:
            with mock.patch.object(mod.subprocess, "run", return_value=bad):
                self.assertIsNone(mod.harness_terminal())

    def test_deliver_splits_mixed_alerts_and_never_falls_back_to_coordinator(self):
        mod = load_coord_tick()
        pass_ask = "ALERT: AT#593 passed its gate on `bbee0bf2` and has sat held by `merge:shyam-review` — merge it or send it back? (Recommended: yes, merge it)"
        harness_note = "HARNESS: AT#593 gate PASS held by merge:shyam-review"
        ops_alert = "ALERT: lanes.log silent for 20 min"

        sent = []

        def fake_run(cmd, **kwargs):
            sent.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with tempfile.TemporaryDirectory(prefix="coord-tick-route-") as tmp:
            log_path = Path(tmp) / "tick.log"
            with mock.patch.multiple(
                mod,
                LOG_PATH=log_path,
                coordinator_terminal=lambda: "t56",
                harness_terminal=lambda: "t1j",
            ), mock.patch.object(mod.subprocess, "run", side_effect=fake_run):
                mod.deliver([ops_alert, pass_ask, pass_ask], [harness_note])

            self.assertEqual(
                sent,
                [
                    ["hc", "send", "t56", f"Tick alert: {ops_alert}"],
                    ["hc", "send", "t1j", f"Tick harness alert: {pass_ask}"],
                    ["hc", "send", "t1j", f"Tick harness alert: {harness_note}"],
                ],
            )
            log_text = log_path.read_text(encoding="utf-8")
            self.assertIn("alert sent to t56", log_text)
            self.assertIn("harness alert sent to t1j", log_text)

        # Partial failure: Harness offline must NOT fall back to Coordinator t56.
        sent.clear()
        with tempfile.TemporaryDirectory(prefix="coord-tick-offline-") as tmp:
            log_path = Path(tmp) / "tick.log"
            with mock.patch.multiple(
                mod,
                LOG_PATH=log_path,
                coordinator_terminal=lambda: "t56",
                harness_terminal=lambda: None,
            ), mock.patch.object(mod.subprocess, "run", side_effect=fake_run):
                mod.deliver([pass_ask], [harness_note])

            self.assertEqual(sent, [])
            self.assertIn("harness alert not delivered, no live harness terminal", log_path.read_text(encoding="utf-8"))

    def test_run_tick_and_timeout_forward_harness_lines(self):
        mod = load_coord_tick()
        reply = (
            "HARNESS: AT#593 passed gate on 77f6c4e5 and is held by merge:shyam-review\n"
            "ALERT: lanes.log stale\n"
        )
        delivered = []

        with tempfile.TemporaryDirectory(prefix="coord-tick-run-") as tmp:
            log_path = Path(tmp) / "tick.log"
            with mock.patch.multiple(
                mod,
                LOG_PATH=log_path,
                candidate_models=lambda _avail=None: ["antigravity-acp/gemini-4-neon"],
                _run_once=lambda env, fd, model: (0, reply, ""),
                deliver=lambda alerts, harness=None: delivered.append((alerts, harness)),
            ):
                code = mod.run_tick({}, 0)
            self.assertEqual(code, 0)
            self.assertEqual(
                delivered,
                [
                    (
                        ["ALERT: lanes.log stale"],
                        ["HARNESS: AT#593 passed gate on 77f6c4e5 and is held by merge:shyam-review"],
                    )
                ],
            )

        # Mid-wait timeout path in _run_once forwards HARNESS lines too.
        delivered.clear()

        class FakeProc:
            pid = 99999

            def communicate(self, timeout=None):
                raise subprocess.TimeoutExpired(["pi"], timeout)

            def poll(self):
                return 0

        with tempfile.TemporaryDirectory(prefix="coord-tick-timeout-") as tmp:
            log_path = Path(tmp) / "tick.log"
            with mock.patch.multiple(
                mod,
                LOG_PATH=log_path,
                end_group=lambda proc, grace=10: (reply, ""),
                deliver=lambda alerts, harness=None: delivered.append((alerts, harness)),
            ), mock.patch.object(mod.subprocess, "Popen", return_value=FakeProc()):
                code, _, _ = mod._run_once({}, 0, "antigravity-acp/gemini-4-neon")
            self.assertEqual(code, 124)
            self.assertEqual(
                delivered,
                [
                    (
                        ["ALERT: lanes.log stale"],
                        ["HARNESS: AT#593 passed gate on 77f6c4e5 and is held by merge:shyam-review"],
                    )
                ],
            )


if __name__ == "__main__":
    unittest.main()
