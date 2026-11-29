"""Tests for the gatekeep backstop reviewer.

`coordq` is a script without a .py suffix, so it is loaded by path. The
queue directory is a temporary one, so a proof never touches the live
queue.
"""
import argparse
import importlib.util
import io
import json
import os
import tempfile
import types
import unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REPO = "o/r"
HEAD = "a" * 40
CONFIG = {"repos": {REPO: {"key": "T", "projectId": "P"}}}
RECEIPT = {"kind": "receipt", "attempt": 1, "requestId": "req-1"}
COMMENT = {"user": {"login": "me"},
           "body": "attempt 1\n<!-- coordinator-ticket "
                   + json.dumps(RECEIPT)
                   + " -->"}
# The builder ran on a router route and its run recorded no executed model.
THREAD = {"providerInstanceId": "router", "model": "task/ui"}
RUNS = [{"executedModel": None}]
# The task/ui route can run a Claude model, so the route is a Claude build.
ROUTE = ["anthropic/claude-sonnet-5-5", "codex/gpt-6.1-terra"]
GATE_KEY = f"gate:{REPO}#7:{HEAD}"

coordq = None
QUEUE_DIR = None
SAVED_COORDQ_DIR = None
SAVED_MODELS = None


def load_coordq():
    path = ROOT / "coordinator" / "bin" / "coordq"
    loader = SourceFileLoader("coordq_cli", str(path))
    spec = importlib.util.spec_from_loader("coordq_cli", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def setUpModule():
    """Point coordq at a temporary queue for the length of this module.

    `coordq` reads `COORDQ_DIR` when it is loaded, so the variable is set
    before the module is loaded and put back when the tests are done.
    """
    global coordq, QUEUE_DIR, SAVED_COORDQ_DIR, SAVED_MODELS
    SAVED_COORDQ_DIR = os.environ.get("COORDQ_DIR")
    SAVED_MODELS = os.environ.get("COORDINATOR_MODELS")
    QUEUE_DIR = tempfile.mkdtemp(prefix="coordq-gatekeep-")
    os.environ["COORDQ_DIR"] = QUEUE_DIR
    os.environ["COORDINATOR_MODELS"] = str(ROOT / "coordinator" / "models.json")
    coordq = load_coordq()


def tearDownModule():
    if SAVED_COORDQ_DIR is None:
        os.environ.pop("COORDQ_DIR", None)
    else:
        os.environ["COORDQ_DIR"] = SAVED_COORDQ_DIR
    if SAVED_MODELS is None:
        os.environ.pop("COORDINATOR_MODELS", None)
    else:
        os.environ["COORDINATOR_MODELS"] = SAVED_MODELS


class FakeRun:
    def __init__(self, stdout=""):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = 0


class GatekeepBase(unittest.TestCase):
    """The board, the builder and the check of one pull request."""

    def setUp(self):
        self.saved = {name: getattr(coordq, name)
                      for name in ("gh_json", "load_receipts", "read_builder_thread",
                                   "router_chain", "subprocess", "builder_thread_for_issue",
                                   "gate_proof", "call")}
        self.addCleanup(lambda: [setattr(coordq, name, value)
                                 for name, value in self.saved.items()])
        self.pr = {"draft": False, "number": 7, "head": {"sha": HEAD}, "changed_files": 0,
                   "body": f"Refs #9\nBuilder check: PASS {HEAD}\n"}
        coordq.subprocess = types.SimpleNamespace(
            run=lambda *a, **k: FakeRun("me\n"))
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "thread-1"}
        coordq.read_builder_thread = lambda thread_id: (THREAD, RUNS)
        coordq.router_chain = lambda route: ROUTE
        coordq.builder_thread_for_issue = lambda repo, issue: "thread-1"
        coordq.gate_proof = lambda settings, repo, issue, head: ("missing", None, None)
        coordq.gh_json = self.fake_gh

    def fake_gh(self, endpoint, **options):
        if endpoint.endswith("/files?per_page=100"):
            return []
        if endpoint.startswith(f"repos/{REPO}/pulls"):
            return [self.pr]
        if "/issues/" in endpoint and endpoint.endswith("/comments?per_page=100"):
            return [COMMENT]
        if endpoint.startswith(f"repos/{REPO}/commits/"):
            return []
        raise AssertionError(f"unexpected endpoint {endpoint}")


class GatekeepBackstopTest(GatekeepBase):
    """A builder without an executed model is gated, not skipped."""

    def candidates(self):
        errors = io.StringIO()
        with redirect_stderr(errors):
            events = list(coordq.gate_candidates(CONFIG))
        self.errors = errors.getvalue()
        return events

    def test_the_candidate_uses_the_backstop_reviewer(self):
        events = self.candidates()
        candidates = [e for e in events if e["kind"] == "candidate"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["args"]["modelSelection"],
                         coordq.gate_model([], key=GATE_KEY))

    def test_missing_orb_metadata_uses_backstop_without_aborting(self):
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-unavailable"}
        coordq.call = lambda *args: (1, "orb transcript unavailable")
        candidates = [event for event in self.candidates() if event["kind"] == "candidate"]
        self.assertEqual((len(candidates), candidates[0]["backstop"]), (1, True))
        self.assertEqual(candidates[0]["args"]["modelSelection"], coordq.backstop_model({}, []))

    def test_missing_local_t3_metadata_remains_fatal(self):
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.call = lambda *args: (1, "local transcript unavailable")
        with self.assertRaisesRegex(RuntimeError, "cannot read builder run"):
            self.candidates()

    def test_transient_orb_read_defers_instead_of_backstop(self):
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-rate"}
        coordq.call = lambda *args: (1, "429 rate limit from amp")
        events = self.candidates()
        self.assertEqual([e["kind"] for e in events if e["kind"] in {"candidate", "skip"}],
                         ["skip"])
        self.assertIn("orb builder read deferred", events[0]["reason"])


    def test_service_outage_defers_even_when_unavailable_appears(self):
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-503"}
        coordq.call = lambda *args: (1, "503 Service Unavailable, try again")
        events = self.candidates()
        self.assertEqual([e["kind"] for e in events if e["kind"] in {"candidate", "skip"}],
                         ["skip"])
        self.assertIn("orb builder read deferred", events[0]["reason"])

    def test_orb_bridge_rate_limit_defers_through_t3_call(self):
        """Astra F1: bridge must not convert RateLimited into exit-0 empty metadata."""
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-bridge-rate"}
        Path(QUEUE_DIR, "orb-projects.json").write_text(json.dumps({
            "T-orb-bridge-rate": {"projectId": "P", "model": "morph/morph-dsv41flash", "state": "completed"}
        }))
        with patch.dict(os.environ, {"ORB_DISPATCH": "1"}), \
             patch.object(coordq.orb_bridge.orb, "transcript",
                          side_effect=coordq.orb_bridge.orb.RateLimited("T-orb-bridge-rate was rate limited: 429")):
            events = self.candidates()
        self.assertEqual([e["kind"] for e in events if e["kind"] in {"candidate", "skip"}],
                         ["skip"])
        self.assertIn("orb builder read deferred", events[0]["reason"])

    def test_orb_bridge_success_uses_recorded_model(self):
        """Astra F1: successful orb transcript read must keep vendor exclusion."""
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-ok"}
        Path(QUEUE_DIR, "orb-projects.json").write_text(json.dumps({
            "T-orb-ok": {"projectId": "P", "model": "morph/morph-dsv41flash", "state": "completed"}
        }))
        with patch.dict(os.environ, {"ORB_DISPATCH": "1"}), \
             patch.object(coordq.orb_bridge.orb, "transcript",
                          return_value={"state": "done", "text": "builder done"}):
            candidates = [e for e in self.candidates() if e["kind"] == "candidate"]
        self.assertEqual(len(candidates), 1)
        self.assertFalse(candidates[0]["backstop"])
        self.assertEqual(candidates[0]["builderModels"], ["morph/morph-dsv41flash"])

    def test_remembered_orb_model_keeps_vendor_exclusion(self):
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-known"}
        Path(QUEUE_DIR, "orb-projects.json").write_text(json.dumps({
            "T-orb-known": {"projectId": "P", "model": "morph/morph-dsv41flash", "state": "completed"}
        }))
        coordq.call = lambda *args: (1, "orb transcript unavailable")
        candidates = [e for e in self.candidates() if e["kind"] == "candidate"]
        self.assertEqual(len(candidates), 1)
        self.assertFalse(candidates[0]["backstop"])
        self.assertEqual(candidates[0]["builderModels"], ["morph/morph-dsv41flash"])
        self.assertEqual(candidates[0]["args"]["modelSelection"],
                         coordq.gate_model(["morph/morph-dsv41flash"], key=GATE_KEY))

    def test_opaque_amp_export_exit_uses_recorded_model(self):
        """Astra: `amp threads exited 1` must not defer forever when a model was recorded."""
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-gone"}
        Path(QUEUE_DIR, "orb-projects.json").write_text(json.dumps({
            "T-orb-gone": {"projectId": "P", "model": "morph/morph-dsv41flash", "state": "completed"}
        }))
        coordq.call = lambda *args: (1, "amp threads exited 1")
        candidates = [e for e in self.candidates() if e["kind"] == "candidate"]
        self.assertEqual(len(candidates), 1)
        self.assertFalse(candidates[0]["backstop"])
        self.assertEqual(candidates[0]["builderModels"], ["morph/morph-dsv41flash"])

    def test_opaque_amp_exit_1_with_suffix_defers(self):
        """Astra A4: only the bare exit-1 diagnostic is expected-missing."""
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-exit1-suffix"}
        Path(QUEUE_DIR, "orb-projects.json").write_text(json.dumps({
            "T-orb-exit1-suffix": {"projectId": "P", "model": "morph/morph-dsv41flash", "state": "completed"}
        }))
        coordq.call = lambda *args: (1, "amp threads exited 1: permission denied")
        events = self.candidates()
        self.assertEqual([e["kind"] for e in events if e["kind"] in {"candidate", "skip"}],
                         ["skip"])
        self.assertIn("orb builder read deferred", events[0]["reason"])

    def test_transcript_reader_auth_failure_defers(self):
        """Astra A2: reader/auth failures are not evidence the transcript is absent."""
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-reader-auth"}
        coordq.call = lambda *args: (1, "transcript reader unavailable: authentication failed")
        events = self.candidates()
        self.assertEqual([e["kind"] for e in events if e["kind"] in {"candidate", "skip"}],
                         ["skip"])
        self.assertIn("orb builder read deferred", events[0]["reason"])

    def test_opaque_amp_export_exit_2_defers(self):
        """Astra: opaque exit codes other than 1 stay transient and must DEFER."""
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-exit2"}
        Path(QUEUE_DIR, "orb-projects.json").write_text(json.dumps({
            "T-orb-exit2": {"projectId": "P", "model": "morph/morph-dsv41flash", "state": "completed"}
        }))
        coordq.call = lambda *args: (1, "amp threads exited 2")
        events = self.candidates()
        self.assertEqual([e["kind"] for e in events if e["kind"] in {"candidate", "skip"}],
                         ["skip"])
        self.assertIn("orb builder read deferred", events[0]["reason"])

    def test_opaque_amp_export_exit_without_record_uses_backstop(self):
        """Astra: a permanently missing Amp thread with no record still gets Astra-first."""
        coordq.read_builder_thread = self.saved["read_builder_thread"]
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "T-orb-gone-bare"}
        coordq.call = lambda *args: (1, "amp threads exited 1")
        candidates = [e for e in self.candidates() if e["kind"] == "candidate"]
        self.assertEqual((len(candidates), candidates[0]["backstop"]), (1, True))
        self.assertEqual(
            candidates[0]["args"]["modelSelection"], coordq.backstop_model({}, []))

    def test_already_gated_head_does_not_read_builder_metadata(self):
        queue_file = Path(QUEUE_DIR, "queue.json")
        self.addCleanup(queue_file.unlink, missing_ok=True)
        coordq.save({"items": [], "gatedHeads": {GATE_KEY: {"id": 1}}})
        coordq.builder_thread_for_issue = lambda *args: self.fail("builder lookup repeated")
        coordq.read_builder_thread = lambda *args: self.fail("transcript reread")
        self.assertEqual(self.candidates(), [])

    def test_no_skip_is_reported(self):
        events = self.candidates()
        skips = [e for e in events if e["kind"] == "skip"]
        self.assertEqual([e["reason"] for e in skips], [])

    def test_unreadable_builder_is_marked_not_logged_during_scanning(self):
        self.candidates()
        self.assertEqual(self.errors, "")

    def test_two_issue_receipts_keep_one_backstop_gate(self):
        self.pr["body"] = f"Refs #9\nRefs #10\nBuilder check: PASS {HEAD}\n"
        candidates = [event for event in self.candidates() if event["kind"] == "candidate"]
        self.assertEqual((len(candidates), candidates[0]["backstop"], self.errors), (1, True, ""))

    def test_a_pull_request_without_a_passing_check_is_not_gated(self):
        self.pr["body"] = "Refs #9\n"
        events = self.candidates()
        self.assertEqual([e for e in events if e["kind"] == "candidate"], [])

    def test_a_builder_with_a_known_model_is_gated_by_astra(self):
        coordq.read_builder_thread = lambda thread_id: (
            {"providerInstanceId": "claudeAgent", "model": "claude-sonnet-5"}, [])
        events = self.candidates()
        candidates = [e for e in events if e["kind"] == "candidate"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["args"]["modelSelection"],
                         coordq.gate_model(["claude-sonnet-5"], key=GATE_KEY))
        self.assertEqual([l for l in self.errors.splitlines() if l.startswith("backstop ")], [])

    def test_a_minimax_builder_gets_astra(self):
        coordq.read_builder_thread = lambda thread_id: (
            {"providerInstanceId": "minimax", "model": "minimax/MiniMax-M3.1-Flash"}, [])
        events = self.candidates()
        candidates = [e for e in events if e["kind"] == "candidate"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["args"]["modelSelection"],
                         coordq.gate_model(["minimax/MiniMax-M3.1-Flash"], key=GATE_KEY))


class GatekeepQueueTest(GatekeepBase):
    """Two gatekeep runs queue one gate for the same head."""

    def setUp(self):
        super().setUp()
        self.stderrs = []
        self.config = os.path.join(QUEUE_DIR, "gatekeep-config.json")
        with open(self.config, "w") as f:
            json.dump(CONFIG, f)
        queue_file = os.path.join(QUEUE_DIR, "queue.json")
        if os.path.exists(queue_file):
            os.remove(queue_file)

    def run_gatekeep(self):
        args = argparse.Namespace(config=self.config, dry_run=False)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            coordq.cmd_gatekeep(args)
        self.stderrs.append(err.getvalue())
        return out.getvalue()

    def test_backstop_message_appears_only_for_a_new_gate(self):
        self.run_gatekeep()
        self.assertEqual(self.stderrs[0].count("executedModel unreadable (orb/common); using gate reviewer"), 1)
        self.run_gatekeep()
        self.assertEqual(self.stderrs[1].count("backstop "), 0)

    def test_two_runs_queue_one_gate(self):
        self.run_gatekeep()
        self.run_gatekeep()
        with open(os.path.join(QUEUE_DIR, "queue.json")) as f:
            queue = json.load(f)
        gates = [item for item in queue["items"] if item["tool"] == "t3_thread_launch"]
        self.assertEqual(len(gates), 1)
        self.assertEqual(gates[0]["args"]["modelSelection"],
                         coordq.gate_model([], key=GATE_KEY))

    def test_a_gated_head_is_not_stuck(self):
        for _ in range(coordq.STUCK_COUNT):
            self.run_gatekeep()
        with open(os.path.join(QUEUE_DIR, "gatekeep-stuck.txt")) as f:
            self.assertEqual(f.read(), "")
        with open(os.path.join(QUEUE_DIR, "queue.json")) as f:
            queue = json.load(f)
        self.assertEqual(queue.get("gatekeepSkips", {}), {})


if __name__ == "__main__":
    unittest.main()
