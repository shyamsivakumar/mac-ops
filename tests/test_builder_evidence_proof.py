import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_gatekeep_backstop_reviewer import load_coordq
from tests.test_ticket_gate_live import load_ticket


class BuilderEvidenceProof(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.coordq = load_coordq()
        cls.ticket = load_ticket()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.router = root / "task-router.ts"
        self.router.write_text("""const ROUTES: Record<string, string[]> = {
    mixed: ["anthropic/claude-sonnet", "codex/gpt-sol"],
    build: ["codex/gpt-sol", "google/gemini-neon",],
    plain: ["gpt-nosep"],
    broken: ["codex/gpt-sol", bad],
};
""", encoding="utf-8")
        (root / "dispatch-receipts.json").write_text(json.dumps({"req": "builder"}))
        intent = json.dumps({"kind": "intent", "attempt": 1, "requestId": "req"})
        self.issue = {"comments": [{"id": "comment", "author": {"login": "me"},
                                    "body": f"<!-- coordinator-ticket {intent} -->"}]}
        self.enter_patch(patch.object(self.ticket, "QUEUE_DIR", directory.name))
        self.enter_patch(patch.object(self.coordq, "gate_model", side_effect=lambda models, **_: models))
        real_open = open

        def open_fixture(path, *args, **kwargs):
            if str(path).endswith("/.pi/agent/extensions/task-router.ts"):
                path = self.router
            return real_open(path, *args, **kwargs)

        self.enter_patch(patch("builtins.open", side_effect=open_fixture))

    def enter_patch(self, patcher):
        self.addCleanup(patcher.stop)
        patcher.start()

    def assert_evidence(self, thread, runs, expected, live=False):
        with patch.object(self.ticket, "t3_call", return_value={"thread": thread, "recentRuns": runs}):
            self.assertEqual(self.ticket.builder_models(self.issue, "me"), (expected, live))
        self.assertEqual(self.coordq.backstop_model(thread, runs), expected)

    def test_six_builder_shapes(self):
        router = {"providerInstanceId": "router"}
        codex = {"providerInstanceId": "codex"}
        cases = (
            ("executed", {**router, "model": "task/mixed"}, [
                {"ordinal": 2, "steps": [{"executedModel": "codex/gpt-sol"}, {"executedModel": "google/gemini-neon"}]},
                {"ordinal": 1, "executedModel": "old-model"},
            ], ["codex/gpt-sol", "google/gemini-neon"]),
            ("mixed route", {**router, "model": "task/mixed"}, [], []),
            ("other vendors", {**codex, "model": "task/build"}, [], ["codex/gpt-sol", "google/gemini-neon"]),
            ("stored model", {**codex, "model": "gpt-sol"}, [
                {"ordinal": 2, "executedModel": ""},
                {"ordinal": 1, "executedModel": "old-model"},
            ], ["gpt-sol"]),
            ("stored Claude", {"providerInstanceId": "claudeAgent", "model": "sonnet"}, [], ["claude"]),
            ("no data", {}, [], []),
        )
        for label, thread, runs, expected in cases:
            with self.subTest(label=label):
                self.assert_evidence(thread, runs, expected)

    def test_bad_route_input_does_not_supply_evidence(self):
        for route in ("build", "task/plain", "task/broken", "task/unknown", None, 7):
            with self.subTest(route=route):
                self.assert_evidence({"providerInstanceId": "router", "model": route}, [], [])

    def test_unreadable_router_source_preserves_executed_evidence(self):
        thread = {"providerInstanceId": "router", "model": "task/mixed"}
        self.router.unlink()
        self.assert_evidence(thread, [], [])
        self.router.write_bytes(b"\xff")
        self.assert_evidence(thread, [], [])
        self.assert_evidence(thread, [{"executedModel": "codex/gpt-sol"}], ["codex/gpt-sol"])

    def test_ticket_liveness_reflects_the_current_read(self):
        for status, live in (("running", True), ("completed", False)):
            with self.subTest(status=status):
                self.assert_evidence({"status": status}, [], [], live=live)
