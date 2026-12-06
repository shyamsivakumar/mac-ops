from __future__ import annotations

import ast
import contextlib
import hashlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BIN_DIR = ROOT / "coordinator/bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

from coordinator.bin import inbox, inbox_outbox  # noqa: E402
from scripts import design_matrix  # noqa: E402

INBOX_FILE = BIN_DIR / "inbox.py"
OUTBOX_FILE = BIN_DIR / "inbox_outbox.py"

DELEGATORS = {
    "shadow_on": "outbox_shadow_on",
    "_insert": "_outbox_insert",
    "add": "outbox_add",
    "_claim": "_outbox_claim",
    "drain": "outbox_drain",
    "reap": "outbox_reap",
    "_notice_key": "_outbox_notice_key",
    "_insert_notice": "_outbox_insert_notice",
    "request_notice": "outbox_request_notice",
    "close_requests": "outbox_close_requests",
    "reissue_due": "outbox_reissue_due",
}

EXPECTED_SIGNATURES = {
    "shadow_on": "()",
    "_insert": "(conn, run_id, index, kind, target, body, reason, now)",
    "add": "(run_id, index, kind, target, body, *, reason=None, now)",
    "_claim": "(skip, clock, lease)",
    "drain": "(sender, *, now, shadow=None, lease=600, limit=50, clock=None)",
    "reap": "(*, now)",
    "_notice_key": "(repo, pr, head, action, again=False)",
    "_insert_notice": "(conn, run_id, repo, pr, head, action, ts, again)",
    "request_notice": "(run_id, index, repo, pr, head, action, *, now)",
    "close_requests": "(*, now)",
    "reissue_due": "(*, now)",
}


class InboxOutboxDelegationAndStructureProof(unittest.TestCase):
    def test_inbox_outbox_is_thin_shim_with_no_duplicate_logic(self) -> None:
        self.assertIs(inbox_outbox.inbox, inbox)
        self.assertEqual(inbox_outbox.NOTICE_PREFIX, inbox.NOTICE_PREFIX)
        self.assertEqual(inbox_outbox.OWN_NOTICE, inbox.OWN_NOTICE)
        self.assertEqual(inbox_outbox.CLOSED_NOTICE, inbox.CLOSED_NOTICE)
        self.assertEqual(inbox_outbox.KINDS, inbox.OUTBOX_KINDS)
        self.assertEqual(inbox_outbox.REISSUE_AFTER, inbox.REISSUE_AFTER)

        source = OUTBOX_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_defs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        self.assertEqual(set(top_defs), set(DELEGATORS))

        for shim_name, target_name in DELEGATORS.items():
            with self.subTest(delegator=shim_name):
                self.assertTrue(hasattr(inbox, target_name), f"inbox missing {target_name}")
                node = top_defs[shim_name]
                self.assertIsInstance(node, ast.FunctionDef)
                assert isinstance(node, ast.FunctionDef)
                self.assertEqual(len(node.body), 1, f"inbox_outbox.{shim_name} must be a 1-statement delegator")
                self.assertIsInstance(node.body[0], ast.Return)
                self.assertIn(f"_inbox.{target_name}(", ast.unparse(node))
                self.assertEqual(
                    str(inspect.signature(getattr(inbox_outbox, shim_name))),
                    EXPECTED_SIGNATURES[shim_name],
                )

        for forbidden in ("SELECT ", "INSERT ", "UPDATE ", "DELETE ", "import hashlib", "import json", "import os"):
            self.assertNotIn(forbidden, source)

    def test_original_inbox_symbols_preserved_without_collision(self) -> None:
        self.assertIsInstance(inbox.KINDS, frozenset)
        self.assertIn("pr_merged", inbox.KINDS)
        self.assertNotEqual(inbox.KINDS, inbox.OUTBOX_KINDS)
        self.assertEqual(
            str(inspect.signature(inbox.reap)),
            "(*, now)",
        )
        self.assertIn("source", inspect.signature(inbox._insert).parameters)
        self.assertIn("run_id", inspect.signature(inbox._outbox_insert).parameters)

    def test_same_tier_and_design_matrix_clean(self) -> None:
        self.assertEqual(design_matrix.TIER["inbox"], design_matrix.TIER["inbox_outbox"])
        baseline_raw = (ROOT / design_matrix.BASELINE).read_bytes()
        expected = set()
        for edge, targets in json.loads(baseline_raw).items():
            kind, source = edge.split(" ", 1)
            for target in targets:
                expected.add(
                    f"writer coordinator/{target} -> {source}"
                    if kind == "writer"
                    else f"{kind} coordinator/{source} -> coordinator/{target}"
                )
        self.assertSetEqual(design_matrix.violations(design_matrix.measure()), expected)


class InboxOutboxFunctionalProof(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="inbox-outbox-proof-")
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(os.environ, {"COORD_INBOX_DIR": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)

    def _statuses(self) -> list[tuple[object, ...]]:
        with inbox.txn() as conn:
            return [tuple(r) for r in conn.execute("SELECT status, attempts, reason FROM outbox ORDER BY id")]

    def test_shadow_on_and_add_validation_and_dedupe(self) -> None:
        for val, expected in ((None, True), ("", True), ("1", True), ("0", False)):
            env = {} if val is None else {"COORD_INBOX_SHADOW": val}
            with mock.patch.dict(os.environ, env, clear=False):
                if val is None:
                    os.environ.pop("COORD_INBOX_SHADOW", None)
                self.assertEqual(inbox_outbox.shadow_on(), expected)
                self.assertEqual(inbox.outbox_shadow_on(), expected)

        for run_id, kind, reason in (
            ("r1", "bogus", None),
            ("r1", "none", None),
            ("r1", "none", "   "),
            ("notice-spoof", "hc_send", None),
        ):
            with self.subTest(run_id=run_id, kind=kind, reason=reason):
                with self.assertRaises(ValueError):
                    inbox_outbox.add(run_id, 0, kind, "t1", "body", reason=reason, now=1.0)

        self.assertTrue(inbox_outbox.add("r1", 0, "hc_send", "t1", "hello", now=1.0))
        self.assertFalse(inbox_outbox.add("r1", 0, "hc_send", "t1", "dup", now=2.0))
        self.assertTrue(inbox_outbox.add("r1", 1, "none", None, "", reason="noop", now=2.0))

    def test_drain_shadow_live_limit_clock_errors_and_reap(self) -> None:
        inbox_outbox.add("r1", 0, "hc_send", "t1", "m0", now=1.0)
        inbox_outbox.add("r1", 1, "none", None, "", reason="quiet", now=1.0)
        inbox_outbox.add("r1", 2, "coordq_send", "q1", "m2", now=1.0)

        with mock.patch.dict(os.environ, {"COORD_INBOX_SHADOW": "1"}):
            self.assertEqual(inbox_outbox.drain(lambda r: (_ for _ in ()).throw(AssertionError("sent")), now=2.0), {"would_send": 2})

        ticks = iter([10.0, 11.0, 12.0, 13.0, 14.0])
        sent_bodies: list[str] = []

        def flaky(row: dict[str, object]) -> None:
            if row["body"] == "m2":
                raise RuntimeError("boom")
            sent_bodies.append(str(row["body"]))

        result = inbox_outbox.drain(flaky, now=10.0, shadow=False, lease=100, limit=5, clock=lambda: next(ticks))
        self.assertEqual(result, {"sent": 2, "errors": 1})
        self.assertEqual(sent_bodies, ["m0"])
        self.assertEqual(
            self._statuses(),
            [("sent", 1, None), ("sent", 0, "quiet"), ("sending", 1, None)],
        )

        # Boundary: lease_until == now must NOT reap (13.0 + 100 == 113.0)
        self.assertEqual(inbox_outbox.reap(now=113.0), {"unknown": 0})
        self.assertEqual(inbox_outbox.reap(now=113.1), {"unknown": 0, "requeued": 1})

        # Exhaust attempts on coordq_send (2nd and 3rd attempts)
        for t in (200.0, 400.0):
            self.assertEqual(inbox_outbox.drain(lambda r: 1 / 0, now=t, shadow=False, lease=50), {"sent": 0, "errors": 1})
            expected_reap = {"unknown": 0, "requeued": 1} if t == 200.0 else {"unknown": 0, "failed": 1}
            self.assertEqual(inbox_outbox.reap(now=t + 60.0), expected_reap)

        # KeyboardInterrupt propagates without being swallowed as an error
        inbox_outbox.add("r2", 0, "hc_send", "t2", "kb", now=500.0)
        with self.assertRaises(KeyboardInterrupt):
            inbox_outbox.drain(lambda r: (_ for _ in ()).throw(KeyboardInterrupt()), now=501.0, shadow=False, lease=10)
        self.assertEqual(inbox_outbox.reap(now=512.0), {"unknown": 1})

    def test_late_sender_lease_fencing(self) -> None:
        inbox_outbox.add("fence", 0, "coordq_send", "q", "payload", now=1.0)
        seen_attempts: list[int] = []

        def slow_sender(row: dict[str, object]) -> None:
            seen_attempts.append(int(row["attempts"]))
            if len(seen_attempts) == 1:
                self.assertEqual(inbox_outbox.reap(now=1000.0), {"unknown": 0, "requeued": 1})
                self.assertEqual(inbox_outbox.drain(slow_sender, now=1001.0, shadow=False), {"sent": 1, "errors": 0})

        self.assertEqual(inbox_outbox.drain(slow_sender, now=2.0, shadow=False), {"sent": 0, "errors": 0})
        self.assertEqual(seen_attempts, [1, 2])
        self.assertEqual(self._statuses(), [("sent", 2, None)])

    def test_request_notice_close_and_reissue_lifecycle(self) -> None:
        head = "a" * 40
        expected_key = "notice-" + hashlib.sha256(json.dumps(["o/r", 7, head, "merge"]).encode()).hexdigest()
        self.assertEqual(inbox_outbox._notice_key("o/r", 7, head, "merge"), expected_key)
        self.assertEqual(inbox_outbox._notice_key("o/r", 7, head, "merge", again=True), expected_key + "-again")

        self.assertTrue(inbox_outbox.request_notice("run1", 0, "o/r", 7, head, "merge", now=100.0))
        self.assertFalse(inbox_outbox.request_notice("run2", 0, "o/r", 7, head, "merge", now=101.0))
        # Plain non-own request_notice must not break close_requests JSON parsing
        self.assertTrue(inbox_outbox.add("run1", 1, "request_notice", "o/r#7", "not-json", now=100.0))

        # Exact boundary: ts == now - REISSUE_AFTER does not reissue
        self.assertEqual(inbox_outbox.reissue_due(now=100.0 + inbox_outbox.REISSUE_AFTER), 0)
        self.assertEqual(inbox_outbox.reissue_due(now=100.0 + inbox_outbox.REISSUE_AFTER + 1), 1)
        self.assertEqual(inbox_outbox.reissue_due(now=100.0 + inbox_outbox.REISSUE_AFTER + 50), 0)

        # Earlier merge does not close; merge at exact notice ts closes both original and -again
        inbox.enqueue("pr_merged", "m:old", source="journal", ts=99.0, repo="o/r", pr=7)
        self.assertEqual(inbox_outbox.close_requests(now=200.0), 0)
        inbox.enqueue("pr_merged", "m:exact", source="journal", ts=100.0, repo="o/r", pr=7)
        self.assertEqual(inbox_outbox.close_requests(now=200.0), 2)
        self.assertEqual(inbox_outbox.drain(lambda r: None, now=201.0, shadow=True), {"would_send": 1})

    def test_direct_inbox_outbox_api_works_standalone(self) -> None:
        self.assertTrue(inbox.outbox_add("direct", 0, "hc_send", "t9", "hi", now=5.0))
        delivered: list[str] = []
        self.assertEqual(inbox.outbox_drain(lambda r: delivered.append(r["body"]), now=6.0, shadow=False), {"sent": 1, "errors": 0})
        self.assertEqual(delivered, ["hi"])
        self.assertTrue(inbox.outbox_request_notice("direct", 1, "o/r", 3, "b" * 40, "act", now=10.0))
        self.assertEqual(inbox.outbox_reissue_due(now=10.0 + inbox.REISSUE_AFTER + 1), 1)
        inbox.enqueue("pr_merged", "m:direct", source="journal", ts=15.0, repo="o/r", pr=3)
        self.assertEqual(inbox.outbox_close_requests(now=20.0), 2)


class InboxOutboxMonkeypatchSeamsProof(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="inbox-outbox-seams-")
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(os.environ, {"COORD_INBOX_DIR": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_monkeypatch_inbox_outbox_inbox_stub_with_only_txn(self) -> None:
        txn_calls = 0

        @contextlib.contextmanager
        def counting_txn(deadline=None):
            nonlocal txn_calls
            txn_calls += 1
            with inbox.txn(deadline) as conn:
                yield conn

        stub_inbox = SimpleNamespace(txn=counting_txn)
        with mock.patch.object(inbox_outbox, "inbox", stub_inbox):
            self.assertTrue(inbox_outbox.add("s1", 0, "hc_send", "t1", "hi", now=1.0))
            self.assertEqual(inbox_outbox.drain(lambda r: None, now=2.0, shadow=True), {"would_send": 1})
            self.assertEqual(inbox_outbox.drain(lambda r: None, now=3.0, shadow=False), {"sent": 1, "errors": 0})
            self.assertEqual(inbox_outbox.reap(now=4.0), {"unknown": 0})
            self.assertTrue(inbox_outbox.request_notice("s1", 1, "o/r", 1, "c" * 40, "merge", now=5.0))
            self.assertEqual(inbox_outbox.close_requests(now=6.0), 0)
            self.assertEqual(inbox_outbox.reissue_due(now=7.0), 0)
        self.assertGreaterEqual(txn_calls, 8)

    def test_monkeypatch_inbox_txn_propagates_to_shim_and_direct(self) -> None:
        real_txn = inbox.txn
        calls = 0

        @contextlib.contextmanager
        def wrapped_txn(deadline=None):
            nonlocal calls
            calls += 1
            with real_txn(deadline) as conn:
                yield conn

        with mock.patch.object(inbox, "txn", wrapped_txn):
            self.assertTrue(inbox_outbox.add("t1", 0, "hc_send", "t", "x", now=1.0))
            self.assertTrue(inbox.outbox_add("t2", 0, "hc_send", "t", "y", now=2.0))
        self.assertEqual(calls, 2)

    def test_monkeypatch_internal_helpers_and_constants(self) -> None:
        with mock.patch.object(inbox_outbox, "_insert", return_value="patched") as insert_mock:
            self.assertEqual(inbox_outbox.add("r", 0, "hc_send", "t", "b", now=1.0), "patched")
            insert_mock.assert_called_once()

        with mock.patch.object(inbox_outbox, "shadow_on", return_value=True):
            self.assertEqual(inbox_outbox.drain(lambda r: None, now=1.0), {"would_send": 0})

        with mock.patch.object(inbox_outbox, "_claim", return_value=None) as claim_mock:
            self.assertEqual(inbox_outbox.drain(lambda r: None, now=1.0, shadow=False), {"sent": 0, "errors": 0})
            claim_mock.assert_called_once()

        with mock.patch.object(inbox_outbox, "_notice_key", return_value="notice-fixed"):
            self.assertTrue(inbox_outbox.request_notice("r", 0, "o/r", 1, "d" * 40, "a", now=1.0))
            with inbox.txn() as conn:
                row = conn.execute("SELECT dedupe_key FROM outbox WHERE run_id='r'").fetchone()
            self.assertEqual(row[0], "notice-fixed")

        with mock.patch.object(inbox_outbox, "_insert_notice", return_value=True) as ins_notice:
            self.assertTrue(inbox_outbox.request_notice("r2", 0, "o/r", 2, "e" * 40, "a", now=1.0))
            ins_notice.assert_called_once()

        with mock.patch.object(inbox_outbox, "REISSUE_AFTER", 10):
            self.assertTrue(inbox_outbox.request_notice("r3", 0, "o/r", 3, "f" * 40, "a", now=100.0))
            self.assertEqual(inbox_outbox.reissue_due(now=110.0), 1)
            self.assertEqual(inbox_outbox.reissue_due(now=111.0), 1)

        with mock.patch.object(inbox_outbox, "KINDS", ("custom_kind",)):
            self.assertTrue(inbox_outbox.add("r4", 0, "custom_kind", "t", "b", now=1.0))

        with mock.patch.object(inbox_outbox, "NOTICE_PREFIX", "custom-"):
            self.assertTrue(inbox_outbox._notice_key("o/r", 1, "h", "a").startswith("custom-"))
            with self.assertRaises(ValueError):
                inbox_outbox.add("custom-1", 0, "hc_send", "t", "b", now=1.0)

    def test_inbox_worker_finish_monkeypatch_seam_rolls_back(self) -> None:
        import inbox as script_inbox
        import inbox_outbox as script_outbox
        import inbox_worker

        script_inbox.enqueue("alarm", "alarm:test:0", source="journal", ts=1.0)
        claimed = script_inbox.claim("coordinator", worker="w", now=2.0)
        real_insert = script_outbox._insert
        seen = 0

        def fail_second(*args):
            nonlocal seen
            seen += 1
            if seen == 2:
                raise RuntimeError("boom on second insert")
            return real_insert(*args)

        with mock.patch.object(script_outbox, "_insert", fail_second):
            with self.assertRaisesRegex(RuntimeError, "boom on second insert"):
                inbox_worker.finish(claimed, "NOTHING: a\nNOTHING: b", now=3.0)

        with script_inbox.txn() as conn:
            self.assertEqual([r[0] for r in conn.execute("SELECT status FROM inbox")], ["claimed"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 0)


class InboxOutboxImportParityProof(unittest.TestCase):
    def test_script_and_package_import_parity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="inbox-outbox-parity-") as tmpdir:
            pkg_code = (
                "import json, os, sys;"
                f"sys.path.insert(0, {str(ROOT)!r});"
                "from coordinator.bin import inbox, inbox_outbox;"
                "assert inbox_outbox.inbox is inbox;"
                "assert inbox_outbox.add('pkg', 0, 'hc_send', 't', 'hi', now=1.0) is True;"
                "out = inbox_outbox.drain(lambda r: None, now=2.0, shadow=False);"
                "print(json.dumps(out))"
            )
            script_code = (
                "import json, os, sys;"
                f"sys.path.insert(0, {str(BIN_DIR)!r});"
                "import inbox, inbox_outbox;"
                "assert inbox_outbox.inbox is inbox;"
                "assert inbox_outbox.add('scr', 0, 'hc_send', 't', 'hi', now=1.0) is True;"
                "out = inbox_outbox.drain(lambda r: None, now=2.0, shadow=False);"
                "print(json.dumps(out))"
            )
            for label, code in (("package", pkg_code), ("script", script_code)):
                with self.subTest(mode=label):
                    env = {**os.environ, "COORD_INBOX_DIR": os.path.join(tmpdir, label)}
                    env.pop("PYTHONPATH", None)
                    proc = subprocess.run(
                        [sys.executable, "-I", "-c", code],
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 0, f"{label} failed: {proc.stderr}")
                    self.assertEqual(json.loads(proc.stdout.strip()), {"sent": 1, "errors": 0})


if __name__ == "__main__":
    unittest.main()
