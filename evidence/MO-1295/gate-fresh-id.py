#!/usr/bin/env python3
"""Proof for the fresh gate request id (mac-ops#1295, ticket MO-1432).

Runs the real `ticket gate --dry-run` path (cmd_gate) over a fixture of the
2026-11-30 incident: sams-llm-wiki PR 336 at 3c8c19ee, whose gate thread
c9e04b68 finished FAIL and was relaunched six times onto that same thread.
The pull request is merged now, so the live command refuses before it prints
the launch id; every read here is a fixture and the id comes from the code
under test.

On main the re-gate derives the plain head key, the id T3 already returned.
On this branch it derives the next attempt.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "coordinator" / "bin"))

import proof_file  # noqa: E402

loader = SourceFileLoader("ticket_proof", str(ROOT / "coordinator" / "bin" / "ticket"))
spec = importlib.util.spec_from_loader("ticket_proof", loader)
ticket = importlib.util.module_from_spec(spec)
loader.exec_module(ticket)

REPO = "shyamsivakumar/sams-llm-wiki"
HEAD = "3c8c19ee546bf66dd921f46dc722b6cdf56ddd25"
KEY = f"gate:{REPO}#336:{HEAD}"
TITLE = f"LMW-337 review #336 {HEAD[:8]}"
OLD = "c9e04b688feeeb5f2689aa0795b400fd79b76425f165212e9bd56af77f7416a1"
NEW = "b" * 64

PULL = {"headRefOid": HEAD, "state": "OPEN", "isDraft": False,
        "body": f"Refs #337\nBuilder check: PASS {HEAD}\n", "changedFiles": 2}
ISSUE = {"number": 337, "title": "LMW-337 · Fresh gate request id on a re-gate",
         "body": "## Acceptance and proof\nProof command: ticket gate --dry-run\n"}
REVIEWER = {"id": "kimi", "selection": {"instanceId": "codex", "model": "kimi-k2"}}


def run(threads, receipts):
    """One dry run of cmd_gate over the fixture, and everything it printed."""
    scratch = tempfile.mkdtemp(prefix="gate-fresh-id-")
    Path(scratch, "queue.json").write_text(json.dumps({"next": 1, "items": [], "gatedHeads": {}}))
    Path(scratch, "dispatch-receipts.json").write_text(json.dumps(receipts))
    patches = {
        "fetch_pull": lambda repo, number: PULL,
        "fetch_issue": lambda repo, number: ISSUE,
        "refs_issue": lambda *a, **k: 337,
        "authed_login": lambda: "shyamsivakumar",
        "builder_models": lambda issue, login: (["claude-sonnet-5"], False),
        "gate_reviewer": lambda models: REVIEWER,
        "check_publisher": lambda repo, head, rcfg: True,
        "ascend_repo": lambda repo, rcfg: False,
        "gh_json": lambda *a, **k: [],
        "prompt_hold": lambda *a, **k: False,
        "partial_state": lambda *a, **k: None,
        "size_text": lambda *a, **k: "2 files, 40 code lines",
        "gate_brief": lambda *a, **k: "fixture brief",
        "QUEUE_DIR": scratch,
        "CACHE_DIR": tempfile.mkdtemp(prefix="gate-fresh-lock-"),
        "t3_call": lambda tool, args: {"threads": [row for row in threads
                                                  if args.get("statuses") is None
                                                  or row.get("status") in args["statuses"]]},
    }
    saved = {name: getattr(ticket, name) for name in patches}
    for name, value in patches.items():
        setattr(ticket, name, value)
    saved_fetch = proof_file.fetch
    proof_file.fetch = lambda repo, path, head: ("found", "checks")
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                ticket.cmd_gate(argparse.Namespace(ref=f"{REPO}#336", dry_run=True,
                                                   print_brief=False, print_model=False))
            except SystemExit as exc:
                print(f"exit {exc.code}: {err.getvalue().strip()}")
    finally:
        for name, value in saved.items():
            setattr(ticket, name, value)
        proof_file.fetch = saved_fetch
    return out.getvalue() + err.getvalue()


def line(text, prefix):
    return next((row for row in text.splitlines() if row.startswith(prefix)), "")


def launch_id(text):
    clean = line(text, "client request:")
    if clean:
        return clean.split(": ", 1)[1]
    listed = re.search(r'"clientRequestId": "([^"]+)"', text)
    return listed[1] if listed else ""


finished = [{"threadId": OLD, "status": "completed", "title": TITLE, "clientRequestId": KEY}]
print("plain head key:", KEY)
print()
print("1. re-gate after the finished FAIL thread c9e04b68")
print("   (dispatch-receipts pruned by hand, as the incident notes describe)")
out = run(finished, {})
ident = launch_id(out)
print("  launch client request:", ident)
print("  differs from the plain key:", ident != KEY)
if ident == KEY:
    print("  RED: the re-gate asks T3 for the id it already answered with thread c9e04b68")
    raise SystemExit(1)
assert ident == f"{KEY}:a2", ident
print("  the queued command carries it:", f'"clientRequestId": "{KEY}:a2"' in out)
print()

if not hasattr(ticket, "gate_request_id"):
    print("gate_request_id is absent: every re-gate reuses the plain key: red signature")
    raise SystemExit(1)

print("2. a second dry run while that gate runs")
running = [{"threadId": NEW, "status": "running", "title": TITLE, "clientRequestId": f"{KEY}:a2"}]
kept = ticket.gate_request_id(TITLE, KEY, running, {KEY: NEW})
out = run(running, {KEY: NEW, f"{KEY}:a2": NEW})
print("  id kept:", kept)
print("  the duplicate is refused:", line(out, "exit ")[:120])
assert kept == f"{KEY}:a2"
assert "already on its way" in out
print()

print("3. the same id twice is never derived")
two = [{"threadId": OLD, "status": "completed", "title": TITLE, "clientRequestId": KEY},
       {"threadId": NEW, "status": "completed", "title": TITLE, "clientRequestId": f"{KEY}:a2"}]
print("  next id:", ticket.gate_request_id(TITLE, KEY, two, {KEY: OLD}))
assert ticket.gate_request_id(TITLE, KEY, two, {KEY: OLD}) == f"{KEY}:a3"
print()
# Renamed finished thread with a matching receipt still advances to :a2.
renamed = [{"threadId": OLD, "status": "completed", "title": "Renamed gate thread"}]
print("  renamed with receipt:", ticket.gate_request_id(TITLE, KEY, renamed, {KEY: OLD}))
assert ticket.gate_request_id(TITLE, KEY, renamed, {KEY: OLD}) == f"{KEY}:a2"
# Pruned receipts with a settled gatedHeads record still advances to :a2.
with tempfile.TemporaryDirectory() as qdir:
    Path(qdir, "queue.json").write_text(json.dumps({"items": [], "gatedHeads": {KEY: {"id": 9}}}))
    old_qdir, ticket.QUEUE_DIR = ticket.QUEUE_DIR, qdir
    try:
        print("  pruned receipt, settled gatedHeads:", ticket.gate_request_id(TITLE, KEY, [], {}))
        assert ticket.gate_request_id(TITLE, KEY, [], {}) == f"{KEY}:a2"
        Path(qdir, "queue.json").write_text(json.dumps({"items": [], "gatedHeads": {KEY: {"id": 10, "attempt": 2}}}))
        print("  pruned receipt after :a2, settled gatedHeads:", ticket.gate_request_id(TITLE, KEY, [], {}))
        assert ticket.gate_request_id(TITLE, KEY, [], {}) == f"{KEY}:a3"
    finally:
        ticket.QUEUE_DIR = old_qdir
print()
print("4. the automatic gatekeep retry")
import unittest  # noqa: E402

sys.path.insert(0, str(ROOT))
from tests import test_gatekeep_retry_limit as hook  # noqa: E402


class RetryProof(hook.RetryLimitBase):
    """The gatekeep retry path, over the fixture its own tests use."""

    def runTest(self):
        self.write_queue(heads={self.key: {"id": 4, "retries": 0, "at": None, "givenUp": False}})
        self.run_gatekeep()
        first = self.gate_items()[0]["args"]["clientRequestId"]
        print("  first retry id:", first)
        self.assertEqual(first, f"{self.key}:gate-1:retry:1")
        head = self.read_queue()["gatedHeads"][self.key]
        self.assertEqual((head["retries"], head["retryOf"]), (1, "gate-1"))
        # The retry is queued and its launch has not run, so the only receipt
        # for this head is the dead gate the retry replaces. That is not
        # evidence the retry came back: the head stays open.
        Path(hook.QUEUE_DIR, "dispatch-receipts.json").write_text(
            json.dumps({self.key: "gate-1"}))
        out, _ = self.run_gatekeep()
        print("  retry queued, not launched: gave up lines:",
              [row for row in out.splitlines() if "gave up" in row] or "none")
        self.assertNotIn("gave up", out)
        self.assertFalse(self.read_queue()["gatedHeads"][self.key]["givenUp"])
        # The retry launched and T3 handed back the thread it replaced, so the
        # retry's own receipt is that dead thread and it reviewed nothing.
        retry_id = f"{self.key}:gate-1:retry:1"
        Path(hook.QUEUE_DIR, "dispatch-receipts.json").write_text(
            json.dumps({self.key: "gate-1", retry_id: "gate-1"}))
        self.write_queue(heads=self.read_queue()["gatedHeads"], items=[])
        out, _ = self.run_gatekeep()
        print("  retry that returned its own thread:", next(
            row for row in out.splitlines() if "gave up" in row))
        self.assertIn("gave up", out)
        self.assertTrue(self.read_queue()["gatedHeads"][self.key]["givenUp"])
        self.assertEqual(self.gate_items(), [])


class LegacyRetryProof(RetryProof):
    """A retry queued before the attempt number was part of the id."""

    def runTest(self):
        legacy_id = f"{self.key}:gate-1:retry"
        for name, receipts, expect in (
                ("queued, not launched", {self.key: "gate-1"}, False),
                ("launched, returned the dead gate",
                 {self.key: "gate-1", legacy_id: "gate-1"}, True),
                ("launched, returned a fresh thread",
                 {self.key: "gate-1", legacy_id: "c" * 64}, False)):
            self.write_queue(heads={self.key: {"id": 4, "retries": 1, "at": 1,
                                               "givenUp": False, "retryOf": "gate-1"}}, items=[])
            Path(hook.QUEUE_DIR, "dispatch-receipts.json").write_text(json.dumps(receipts))
            out, _ = self.run_gatekeep()
            gave_up = self.read_queue()["gatedHeads"][self.key]["givenUp"]
            print(f"  legacy {name}: gave up={gave_up}")
            self.assertEqual(gave_up, expect)
            self.assertEqual("gave up" in out, expect)


hook.setUpModule()
result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(
    unittest.TestSuite([RetryProof(), LegacyRetryProof()]))
hook.tearDownModule()
assert result.wasSuccessful()
print()

print("all assertions held")
