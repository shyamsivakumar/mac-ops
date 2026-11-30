"""gatedHeads rows whose queue item is gone must not strand a MERGEABLE head.

`coordq` is a script without a .py suffix, so it is loaded by path. The queue
directory is temporary so these proofs never touch the live queue.
"""

import argparse
import importlib.util
import io
import json
import os
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REPO = "o/r"
HEAD = "a" * 40
CONFIG = {"repos": {REPO: {"key": "T", "projectId": "P"}}}
RECEIPT = {"kind": "receipt", "attempt": 1, "requestId": "req-1"}
COMMENT = {
    "user": {"login": "me"},
    "body": "attempt 1\n<!-- coordinator-ticket " + json.dumps(RECEIPT) + " -->",
}
BUILDER_THREAD = {
    "providerInstanceId": "minimax",
    "model": "minimax/MiniMax-M3.1-Flash",
}
BUILDER_RUNS = [{"executedModel": "minimax/MiniMax-M3.1-Flash"}]
ASTRA_GATE = {"providerInstanceId": "pi", "model": "morph/morph-kimik31"}

coordq = None
QUEUE_DIR = None
SAVED_COORDQ_DIR = None
SAVED_MODELS = None


def load_coordq():
    path = ROOT / "coordinator" / "bin" / "coordq"
    loader = SourceFileLoader("coordq_gated_heads_prune", str(path))
    spec = importlib.util.spec_from_loader("coordq_gated_heads_prune", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def setUpModule():
    global coordq, QUEUE_DIR, SAVED_COORDQ_DIR, SAVED_MODELS
    SAVED_COORDQ_DIR = os.environ.get("COORDQ_DIR")
    SAVED_MODELS = os.environ.get("COORDINATOR_MODELS")
    QUEUE_DIR = tempfile.mkdtemp(prefix="coordq-gated-heads-prune-")
    os.environ["COORDQ_DIR"] = QUEUE_DIR
    os.environ["COORDINATOR_MODELS"] = str(ROOT / "coordinator" / "models.json")
    coordq = load_coordq()
    launched = {
        "instanceId": ASTRA_GATE["providerInstanceId"],
        "model": ASTRA_GATE["model"],
    }
    first_review = coordq.model_list.entries("review")[0]["selection"]
    if first_review != launched:
        raise AssertionError(
            f"ASTRA_GATE drifted from the first review entry: {first_review}"
        )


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
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class GatedHeadsPruneBase(unittest.TestCase):
    """One open pull request that already has a stranded gatedHeads row."""

    def setUp(self):
        self.saved = {
            name: getattr(coordq, name)
            for name in (
                "gh_json",
                "load_receipts",
                "read_builder_thread",
                "router_chain",
                "subprocess",
                "call",
                "gate_request",
            )
        }
        self.addCleanup(
            lambda: [setattr(coordq, name, value) for name, value in self.saved.items()]
        )
        self.pr = {
            "draft": False,
            "number": 7,
            "head": {"sha": HEAD},
            "body": f"Refs #9\nBuilder check: PASS {HEAD}\n",
        }
        self.key = f"gate:{REPO}#7:{HEAD}"
        coordq.subprocess = types.SimpleNamespace(run=lambda *_a, **_k: FakeRun("me\n"))
        coordq.load_receipts = lambda: {RECEIPT["requestId"]: "builder-1"}
        coordq.read_builder_thread = lambda _thread_id: (BUILDER_THREAD, BUILDER_RUNS)
        coordq.router_chain = lambda _route: []
        coordq.gh_json = self.fake_gh
        coordq.call = lambda tool, args, _rules=None: (0, "{}")
        self.config = os.path.join(QUEUE_DIR, "gatekeep-config.json")
        with open(self.config, "w") as f:
            json.dump(CONFIG, f)

    def fake_gh(self, endpoint):
        if endpoint == f"repos/{REPO}/pulls/7":
            return {"changed_files": 0}
        if endpoint.startswith(f"repos/{REPO}/pulls/7/files"):
            return []
        if endpoint.startswith(f"repos/{REPO}/pulls"):
            return [self.pr]
        if "/issues/" in endpoint and "/comments" in endpoint:
            return [COMMENT]
        if endpoint.startswith(f"repos/{REPO}/commits/"):
            return []
        raise AssertionError(f"unexpected endpoint {endpoint}")

    def write_queue(self, heads=None, items=None, started=None):
        payload = {
            "next": 99,
            "items": items or [],
            "started": started or [],
            "gatedHeads": heads if heads is not None else {},
        }
        with open(os.path.join(QUEUE_DIR, "queue.json"), "w") as f:
            json.dump(payload, f)

    def read_queue(self):
        with open(os.path.join(QUEUE_DIR, "queue.json")) as f:
            return json.load(f)

    def gate_items(self):
        return [
            item
            for item in self.read_queue()["items"]
            if item["tool"] == "t3_thread_launch"
        ]

    def run_gatekeep(self, dry_run=False):
        args = argparse.Namespace(config=self.config, dry_run=dry_run, pr=None)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            coordq.cmd_gatekeep(args)
        return out.getvalue(), err.getvalue()


class OrphanGatedHeadTest(GatedHeadsPruneBase):
    """A gatedHeads id with no items/started row is pruned so the head can gate again."""

    def test_stranded_head_is_pruned_and_regated(self):
        self.write_queue(
            heads={self.key: {"id": 17680, "retries": 0, "at": None, "givenUp": False}}
        )
        out, _ = self.run_gatekeep()
        self.assertIn(f"pruned {self.key}: gate queue item gone", out)
        self.assertEqual(len(self.gate_items()), 1)
        self.assertEqual(
            self.read_queue()["gatedHeads"][self.key]["id"], self.gate_items()[0]["id"]
        )
        self.assertNotEqual(self.gate_items()[0]["id"], 17680)

    def test_live_queue_item_is_not_pruned(self):
        self.write_queue(
            heads={self.key: {"id": 42, "retries": 0, "at": None, "givenUp": False}},
            items=[
                {
                    "id": 42,
                    "tool": "t3_thread_launch",
                    "args": {},
                    "title": "gate",
                    "priority": 5000,
                }
            ],
        )
        out, _ = self.run_gatekeep()
        self.assertNotIn("pruned ", out)
        self.assertEqual(self.read_queue()["gatedHeads"][self.key]["id"], 42)
        self.assertEqual(
            self.gate_items(),
            [
                {
                    "id": 42,
                    "tool": "t3_thread_launch",
                    "args": {},
                    "title": "gate",
                    "priority": 5000,
                }
            ],
        )

    def test_live_started_item_is_not_pruned(self):
        self.write_queue(
            heads={self.key: {"id": 42, "retries": 0, "at": None, "givenUp": False}},
            started=[{"id": 42, "title": "gate", "at": 1.0}],
        )
        out, _ = self.run_gatekeep()
        self.assertNotIn("pruned ", out)
        self.assertEqual(self.read_queue()["gatedHeads"][self.key]["id"], 42)
        self.assertEqual(len(self.gate_items()), 0)


class MissingGateThreadTest(GatedHeadsPruneBase):
    """A vanished gate thread with no queue item is pruned (not left as a permanent skip)."""

    def setUp(self):
        super().setUp()
        coordq.load_receipts = lambda: {
            RECEIPT["requestId"]: "builder-1",
            self.key: "gate-gone",
        }
        coordq.call = self.fake_call

    def fake_call(self, tool, args, _rules=None):
        if tool == "t3_thread_read" and args.get("threadId") == "gate-gone":
            return 1, "thread_not_found"
        return 0, "{}"

    def test_thread_not_found_with_gone_item_is_pruned(self):
        self.write_queue(
            heads={self.key: {"id": 17680, "retries": 0, "at": None, "givenUp": False}}
        )
        out, _ = self.run_gatekeep()
        self.assertIn(f"pruned {self.key}: gate queue item gone", out)
        self.assertEqual(len(self.gate_items()), 1)


if __name__ == "__main__":
    unittest.main()
