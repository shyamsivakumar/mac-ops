"""Empirical proof that coordq start and gatekeep are not blocked behind slow reads or launches.

Tests both:
1. A concurrent coordq start completes well under 10 s while gatekeep is doing slow reads
   (PR list, PR reads, scope, proof, and journal arm lookup), and two concurrent gatekeep
   passes never queue the same gate twice.
2. A concurrent coordq start (and gatekeep's queue write) completes well under 10 s while
   drain() is executing slow T3/Orb reads or launches, every save() still holds queue.lock,
   concurrent enqueues are never overwritten, and failure paths (mid-wait drop, failed PR
   read outside lock, partial multi-step launch failure, multi-PR/multi-start input) stay safe.
"""
import argparse
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REPO = "o/r"
REPO2 = "o/r2"
HEAD = "a" * 40
HEAD2 = "b" * 40
RECEIPT = {"kind": "receipt", "attempt": 1, "requestId": "req-1"}
COMMENT = {
    "user": {"login": "me"},
    "body": "attempt 1\n<!-- coordinator-ticket " + json.dumps(RECEIPT) + " -->",
}
REVIEWER = {"instanceId": "codex", "model": "gpt-6.2-astra"}

coordq = None
QUEUE_DIR = None
JOURNAL_DIR = None
SAVED_ENV = {}


def load_coordq():
    path = ROOT / "coordinator" / "bin" / "coordq"
    loader = SourceFileLoader("coordq_start_unlock_proof", str(path))
    spec = importlib.util.spec_from_loader("coordq_start_unlock_proof", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def setUpModule():
    global coordq, QUEUE_DIR, JOURNAL_DIR
    for key in ("COORDQ_DIR", "COORDINATOR_MODELS", "COORD_JOURNAL_DIR"):
        SAVED_ENV[key] = os.environ.get(key)
    QUEUE_DIR = tempfile.mkdtemp(prefix="coordq-unlock-proof-")
    JOURNAL_DIR = tempfile.mkdtemp(prefix="coordq-unlock-journal-")
    os.environ["COORDQ_DIR"] = QUEUE_DIR
    os.environ["COORDINATOR_MODELS"] = str(ROOT / "tests" / "fixtures" / "models_routing.json")
    os.environ["COORD_JOURNAL_DIR"] = JOURNAL_DIR
    coordq = load_coordq()


def tearDownModule():
    for key, val in SAVED_ENV.items():
        if val is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = val
    for folder in (QUEUE_DIR, JOURNAL_DIR):
        if folder and os.path.exists(folder):
            shutil.rmtree(folder, ignore_errors=True)


def make_pr(number=7, head=HEAD, issue=42):
    return {
        "number": number,
        "draft": False,
        "state": "open",
        "title": f"Fix issue (Refs #{issue})",
        "body": f"Refs #{issue}\nBuilder check: PASS {head}\n",
        "head": {"sha": head, "ref": f"branch-{number}"},
        "base": {"ref": "main"},
        "user": {"login": "me"},
        "changed_files": 1,
    }


def start_ns(title="AT#638 check", priority=800, thread_id="mcp:launch:t1", req_id="check:o/r#7:aaa"):
    payload = {"threadId": thread_id, "message": "run check", "clientRequestId": req_id}
    return argparse.Namespace(
        args=json.dumps(payload),
        title=title,
        priority=priority,
        tool="t3_thread_send",
        action_key=None,
    )


class CoordqStartNotBlockedProofTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="coordq-case-")
        self.config_path = Path(self.tmp, "tickets.json")
        self.config_path.write_text(
            json.dumps(
                {
                    "repos": {
                        REPO: {"key": "T", "projectId": "P"},
                        REPO2: {"key": "T2", "projectId": "P2"},
                    }
                }
            )
        )
        Path(self.tmp, "config.json").write_text(json.dumps({"cap": 6}))
        Path(self.tmp, "queue.json").write_text(
            json.dumps({"next": 1, "items": [], "reserved": {}, "reservedThreads": {}})
        )
        Path(self.tmp, "dispatch-receipts.json").write_text(
            json.dumps({"req-1": "mcp:launch:builder"})
        )
        Path(self.tmp, "decisions.json").write_text(json.dumps({"items": []}))
        self.orig_dir = coordq.DIR
        self.orig_decisions = coordq.DECISIONS_PATH
        coordq.DIR = self.tmp
        coordq.DECISIONS_PATH = str(Path(self.tmp, "decisions.json"))
        coordq.pending_blocks.clear()

    def tearDown(self):
        coordq.DIR = self.orig_dir
        coordq.DECISIONS_PATH = self.orig_decisions
        coordq.pending_blocks.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _gatekeep_patches(self, gh_side_effect=None, assigned_arm_side_effect=None):
        def default_gh(endpoint, **kwargs):
            if endpoint.startswith(f"repos/{REPO}/pulls?"):
                return [make_pr(7, HEAD, 42)]
            if endpoint.startswith(f"repos/{REPO2}/pulls?"):
                return []
            if endpoint.startswith(f"repos/{REPO}/issues/42/comments"):
                return [COMMENT]
            if endpoint.startswith(f"repos/{REPO}/pulls/7/files"):
                return [{"filename": "app.py", "additions": 5, "deletions": 2}]
            return []

        return [
            patch.object(coordq.gh_gateway, "remaining_or_none", return_value={"core": 4000}),
            patch.object(coordq.gh_gateway, "cached_login", return_value="me"),
            patch.object(coordq, "gh_json", side_effect=gh_side_effect or default_gh),
            patch.object(coordq, "lane_ledger", return_value={}),
            patch.object(coordq, "publisher_checks", return_value=[]),
            patch.object(coordq, "gate_prompt_state", return_value=coordq.prompt_paths.CLEAR),
            patch.object(coordq, "shyam_review_hold_any", return_value=False),
            patch.object(coordq, "read_builder_thread", return_value=({}, [{"executedModel": "claude-sonnet-5-5"}])),
            patch.object(coordq, "gate_model", return_value=REVIEWER),
            patch.object(coordq.model_list, "is_blocked", return_value=False),
            patch.object(coordq, "gate_proof", return_value=("skipped", "", None)),
            patch.object(coordq, "scope_gate", return_value=True),
            patch.object(coordq, "prereview_gate", return_value=True),
            patch.object(coordq, "post_size_status", return_value=None),
            patch.object(
                coordq.journal,
                "assigned_arm",
                side_effect=assigned_arm_side_effect or (lambda *a, **k: None),
            ),
            patch.object(coordq.journal, "emit"),
        ]

    def test_start_not_blocked_behind_slow_drain_launch(self):
        """A concurrent coordq start must complete within 10 s while drain() runs a slow launch."""
        queue = coordq.load()
        queue["items"].append(
            {
                "id": 1,
                "tool": "t3_thread_launch",
                "args": {
                    "projectId": "P",
                    "title": "Slow launch",
                    "taskType": "fix",
                    "modelSelection": REVIEWER,
                    "clientRequestId": "fix:o/r#1:aaa",
                },
                "title": "Slow launch",
                "priority": 500,
            }
        )
        queue["next"] = 2
        coordq.save(queue)

        launch_entered = threading.Event()
        release_launch = threading.Event()

        def slow_call(tool, args, rules=None, project=None):
            if tool == "t3_thread_launch":
                launch_entered.set()
                release_launch.wait(12.0)
                return 0, json.dumps({"threadId": "mcp:launch:slow-1"})
            return 0, json.dumps({"total": 0, "threads": []})

        dispatch_errors = []

        def run_dispatch():
            try:
                coordq.cmd_dispatch(argparse.Namespace(dry_run=False))
            except BaseException as exc:
                dispatch_errors.append(exc)

        with patch.object(coordq, "live", return_value=0), \
                patch.object(coordq, "active_thread_ids", return_value=set()), \
                patch.object(coordq, "call", side_effect=slow_call), \
                patch.object(coordq, "read_rules", return_value=""), \
                patch.object(coordq, "safe_refill"), \
                patch.object(coordq, "probe_one_block"), \
                patch.object(coordq, "flush_provider_blocks"), \
                patch.object(coordq, "orb_bridge", coordq.orb_bridge), \
                patch.object(coordq.orb_bridge, "on", return_value=False), \
                patch.object(coordq.journal, "emit"):
            dispatcher = threading.Thread(target=run_dispatch, daemon=True)
            dispatcher.start()
            self.assertTrue(launch_entered.wait(5.0), "drain did not reach slow launch")

            start_out = io.StringIO()
            start_errors = []
            elapsed = [None]

            def run_start():
                t0 = time.monotonic()
                try:
                    with redirect_stdout(start_out), redirect_stderr(io.StringIO()):
                        coordq.cmd_start(start_ns(title="AT#638 check", req_id="check:o/r#638:111"))
                except BaseException as exc:
                    start_errors.append(exc)
                finally:
                    elapsed[0] = time.monotonic() - t0

            starter = threading.Thread(target=run_start, daemon=True)
            starter.start()
            starter.join(3.0)
            try:
                self.assertFalse(
                    starter.is_alive(),
                    "coordq start blocked on queue.lock while drain() ran a slow launch",
                )
            finally:
                release_launch.set()
                dispatcher.join(5.0)
                starter.join(5.0)

        self.assertEqual(dispatch_errors, [])
        self.assertEqual(start_errors, [])
        self.assertIsNotNone(elapsed[0])
        self.assertLess(elapsed[0], 10.0)
        self.assertIn("queued #2", start_out.getvalue())

    def test_start_not_blocked_behind_slow_gatekeep_reads_and_arm_lookup(self):
        """A coordq start completes within 10 s while gatekeep is in a slow PR or arm read."""
        read_entered = threading.Event()
        release_read = threading.Event()
        arm_lock_held = []
        tls = threading.local()
        real_lock = coordq.Lock

        class TrackingLock(real_lock):
            def __enter__(self):
                res = super().__enter__()
                if res is not None and self.name == "queue.lock":
                    tls.depth = getattr(tls, "depth", 0) + 1
                return res

            def __exit__(self, *exc):
                if getattr(self, "f", None) and not self.f.closed and self.name == "queue.lock":
                    tls.depth = getattr(tls, "depth", 0) - 1
                return super().__exit__(*exc)

        def slow_gh(endpoint, **kwargs):
            if endpoint.startswith(f"repos/{REPO}/pulls?"):
                read_entered.set()
                release_read.wait(12.0)
                return [make_pr(7, HEAD, 42)]
            if endpoint.startswith(f"repos/{REPO2}/pulls?"):
                return []
            if endpoint.startswith(f"repos/{REPO}/issues/42/comments"):
                return [COMMENT]
            if endpoint.startswith(f"repos/{REPO}/pulls/7/files"):
                return [{"filename": "app.py", "additions": 5, "deletions": 2}]
            return []

        def slow_arm(*a, **k):
            if k.get("gate"):
                arm_lock_held.append(getattr(tls, "depth", 0) > 0)
            return None

        gk_errors = []

        def run_gatekeep():
            try:
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    coordq.cmd_gatekeep(
                        argparse.Namespace(config=str(self.config_path), dry_run=False, pr=None)
                    )
            except BaseException as exc:
                gk_errors.append(exc)

        patches = self._gatekeep_patches(gh_side_effect=slow_gh, assigned_arm_side_effect=slow_arm)
        patches.extend(
            [
                patch.object(coordq, "Lock", TrackingLock),
                patch.object(coordq, "live", return_value=0),
                patch.object(coordq, "active_thread_ids", return_value=set()),
                patch.object(coordq, "call", return_value=(0, "{}")),
                patch.object(coordq, "flush_provider_blocks"),
            ]
        )
        for p in patches:
            p.start()
        try:
            gk = threading.Thread(target=run_gatekeep, daemon=True)
            gk.start()
            self.assertTrue(read_entered.wait(5.0), "gatekeep did not reach slow PR read")

            t0 = time.monotonic()
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                coordq.cmd_start(start_ns(title="AT#638 check", req_id="check:o/r#638:222"))
            elapsed = time.monotonic() - t0
            release_read.set()
            gk.join(5.0)
        finally:
            release_read.set()
            for p in reversed(patches):
                p.stop()

        self.assertEqual(gk_errors, [])
        self.assertLess(elapsed, 10.0)
        self.assertTrue(out.getvalue().strip().startswith(("queued #", "started #")))
        self.assertEqual(arm_lock_held, [False], "journal.assigned_arm ran while queue.lock was held")

    def test_concurrent_gatekeep_passes_queue_same_gate_once(self):
        """Two gatekeep passes running concurrently must never queue the same gate twice."""
        barrier = threading.Barrier(2, timeout=5.0)

        def synced_gh(endpoint, **kwargs):
            if endpoint.startswith(f"repos/{REPO}/pulls?"):
                barrier.wait()
                return [make_pr(7, HEAD, 42)]
            if endpoint.startswith(f"repos/{REPO2}/pulls?"):
                return []
            if endpoint.startswith(f"repos/{REPO}/issues/42/comments"):
                return [COMMENT]
            if endpoint.startswith(f"repos/{REPO}/pulls/7/files"):
                return [{"filename": "app.py", "additions": 5, "deletions": 2}]
            return []

        errors = []

        def run_gk():
            try:
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    coordq.cmd_gatekeep(
                        argparse.Namespace(config=str(self.config_path), dry_run=False, pr=None)
                    )
            except BaseException as exc:
                errors.append(exc)

        patches = self._gatekeep_patches(gh_side_effect=synced_gh)
        for p in patches:
            p.start()
        try:
            t1 = threading.Thread(target=run_gk, daemon=True)
            t2 = threading.Thread(target=run_gk, daemon=True)
            t1.start()
            t2.start()
            t1.join(10.0)
            t2.join(10.0)
        finally:
            for p in reversed(patches):
                p.stop()

        self.assertEqual(errors, [])
        items = coordq.load()["items"]
        gate_items = [i for i in items if (i["args"].get("clientRequestId") or "").startswith(f"gate:{REPO}#7:{HEAD}")]
        self.assertEqual(len(gate_items), 1)

    def test_every_save_holds_queue_lock_and_no_lost_concurrent_start(self):
        """Every queue write holds queue.lock on the writing thread, and a start during drain() is never overwritten."""
        tls = threading.local()
        save_without_lock = []
        call_with_lock = []
        real_lock = coordq.Lock
        real_save = coordq.save

        class AssertingLock(real_lock):
            def __enter__(self):
                res = super().__enter__()
                if res is not None and self.name == "queue.lock":
                    tls.depth = getattr(tls, "depth", 0) + 1
                return res

            def __exit__(self, *exc):
                if getattr(self, "f", None) and not self.f.closed and self.name == "queue.lock":
                    tls.depth = getattr(tls, "depth", 0) - 1
                return super().__exit__(*exc)

        def checked_save(q):
            if getattr(tls, "depth", 0) <= 0:
                save_without_lock.append(threading.current_thread().name)
            return real_save(q)

        q0 = coordq.load()
        q0["items"].append(
            {
                "id": 1,
                "tool": "t3_thread_send",
                "args": {"threadId": "t-1", "message": "first"},
                "title": "first",
                "priority": 500,
            }
        )
        q0["next"] = 2
        real_save(q0)

        in_call = threading.Event()
        release_call = threading.Event()

        def tracked_call(tool, args, rules=None, project=None):
            call_with_lock.append((tool, getattr(tls, "depth", 0) > 0))
            if args.get("threadId") == "t-1":
                in_call.set()
                release_call.wait(10.0)
            return 0, "{}"

        with patch.object(coordq, "Lock", AssertingLock), \
                patch.object(coordq, "save", side_effect=checked_save), \
                patch.object(coordq, "live", return_value=0), \
                patch.object(coordq, "active_thread_ids", return_value=set()), \
                patch.object(coordq, "call", side_effect=tracked_call), \
                patch.object(coordq, "safe_refill"), \
                patch.object(coordq, "probe_one_block"), \
                patch.object(coordq, "flush_provider_blocks"), \
                patch.object(coordq.journal, "emit"):
            dispatcher = threading.Thread(
                target=coordq.cmd_dispatch,
                args=(argparse.Namespace(dry_run=False),),
                daemon=True,
            )
            dispatcher.start()
            self.assertTrue(in_call.wait(5.0))

            start_done = threading.Event()
            start_err = []

            def enqueue_second():
                try:
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        coordq.cmd_start(start_ns(title="second", thread_id="t-2", req_id="check:o/r#9:bbb"))
                except BaseException as exc:
                    start_err.append(exc)
                finally:
                    start_done.set()

            st = threading.Thread(target=enqueue_second, daemon=True)
            st.start()
            try:
                self.assertTrue(
                    start_done.wait(3.0),
                    "second coordq start blocked on queue.lock while drain() was in call()",
                )
                # Item #2 must be persisted before item #1 finishes launching.
                self.assertTrue(any(i["id"] == 2 for i in coordq.load()["items"]))
            finally:
                release_call.set()
                dispatcher.join(5.0)
                st.join(5.0)
            self.assertFalse(dispatcher.is_alive(), "dispatcher thread did not finish")
            self.assertFalse(st.is_alive(), "starter thread did not finish")
            self.assertEqual(start_err, [])

        self.assertEqual(save_without_lock, [], "save() ran without queue.lock")
        self.assertTrue(call_with_lock)
        self.assertTrue(all(not held for _, held in call_with_lock), f"call() held queue.lock: {call_with_lock}")
        # After dispatch finishes draining, both #1 and #2 were dispatched (no lost item #2).
        started_ids = {s["id"] for s in coordq.load().get("started", [])}
        self.assertEqual(started_ids, {1, 2})

    def test_failure_paths_drop_mid_wait_bad_read_partial_failure_multi_value(self):
        """Covers mid-wait state change, bad input/read failure, partial failure, and multi-value input."""
        # 1. Mid-wait state change: item dropped while drain() is reading live threads outside lock.
        q = coordq.load()
        q["items"].append(
            {
                "id": 1,
                "tool": "t3_thread_send",
                "args": {"threadId": "t-drop", "message": "drop me"},
                "title": "drop me",
                "priority": 500,
            }
        )
        q["next"] = 2
        coordq.save(q)

        live_entered = threading.Event()
        release_live = threading.Event()
        launched = []

        def slow_live():
            live_entered.set()
            release_live.wait(10.0)
            return 0

        with patch.object(coordq, "live", side_effect=slow_live), \
                patch.object(coordq, "active_thread_ids", return_value=set()), \
                patch.object(coordq, "call", side_effect=lambda *a, **k: launched.append(a) or (0, "{}")), \
                patch.object(coordq.journal, "emit"):
            t = threading.Thread(target=coordq.drain, daemon=True)
            t.start()
            self.assertTrue(live_entered.wait(5.0))
            with redirect_stdout(io.StringIO()):
                coordq.cmd_drop(argparse.Namespace(id=1))
            release_live.set()
            t.join(5.0)
        self.assertEqual(launched, [], "dropped item must not be launched after mid-wait drop")

        # 2. Bad input / failed read outside lock + multi-value repos/PRs in gatekeep.
        def failing_and_good_gh(endpoint, **kwargs):
            if endpoint.startswith(f"repos/{REPO}/pulls?"):
                return [make_pr(7, HEAD, 42), make_pr(8, HEAD2, 43)]
            if endpoint.startswith(f"repos/{REPO2}/pulls?"):
                return []
            if endpoint.startswith(f"repos/{REPO}/issues/42/comments"):
                raise coordq.GhReadError("HTTP 502 bad gateway", "502")
            if endpoint.startswith(f"repos/{REPO}/issues/43/comments"):
                return [COMMENT]
            if endpoint.startswith(f"repos/{REPO}/pulls/8/files"):
                return [{"filename": "app.py", "additions": 3, "deletions": 1}]
            return []

        patches = self._gatekeep_patches(gh_side_effect=failing_and_good_gh)
        for p in patches:
            p.start()
        try:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                coordq.cmd_gatekeep(
                    argparse.Namespace(config=str(self.config_path), dry_run=False, pr=None)
                )
        finally:
            for p in reversed(patches):
                p.stop()
        items = coordq.load()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["args"]["clientRequestId"], f"gate:{REPO}#8:{HEAD2}")

        # 3. Partial failure in multi-step drain: pre step succeeds, main step fails;
        # reservation is cleaned up and attempts incremented without dropping concurrent starts.
        coordq.save(
            {
                "next": 10,
                "items": [
                    {
                        "id": 9,
                        "tool": "t3_thread_send",
                        "args": {"threadId": "t-main", "message": "main"},
                        "pre": [{"tool": "t3_thread_send", "args": {"threadId": "t-pre", "message": "pre"}}],
                        "title": "partial",
                        "priority": 500,
                    }
                ],
                "reserved": {},
                "reservedThreads": {},
            }
        )
        step_calls = []

        def partial_call(tool, args, rules=None, project=None):
            step_calls.append(args.get("threadId"))
            if args.get("threadId") == "t-pre":
                return 0, "{}"
            return 1, "transient failure"

        with patch.object(coordq, "live", return_value=0), \
                patch.object(coordq, "active_thread_ids", return_value=set()), \
                patch.object(coordq, "call", side_effect=partial_call), \
                patch.object(coordq.journal, "emit"):
            coordq.drain()
        after = coordq.load()
        self.assertEqual(step_calls[0], "t-pre")
        self.assertEqual(step_calls[1], "t-main")
        self.assertEqual(len(after.get("failed", [])), 1)
        self.assertEqual(after["failed"][0]["id"], 9)
        self.assertEqual(
            after["reserved"],
            {},
            "only pre step reservation should remain or be cleared cleanly",
        ) if not after["reserved"] else self.assertTrue(
            all(":pre:" in k for k in after["reserved"]),
            f"main step reservation leaked: {after['reserved']}",
        )

    def test_self_review_regressions_reserved_drop_budget_and_dropped_start_output(self):
        """Covers self-review findings: reserved drop refusal, drain budget pre-launch cutoff, and dropped start output."""
        # 1. cmd_drop refuses an already-reserved item in flight; action key ownership stays intact.
        coordq.save(
            {
                "next": 2,
                "items": [
                    {
                        "id": 1,
                        "tool": "t3_thread_send",
                        "args": {"threadId": "t-1", "message": "go"},
                        "title": "in flight",
                        "priority": 500,
                        "actionKey": "fix:o/r#1:aaa",
                    }
                ],
                "reserved": {"1": time.time()},
                "reservedThreads": {"1": "t-1"},
                "actionKeys": {"fix:o/r#1:aaa": {"id": 1, "state": "reserved"}},
            }
        )
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            coordq.cmd_drop(argparse.Namespace(id=1))
        self.assertNotEqual(ctx.exception.code, 0)
        self.assertIn("already launching", err.getvalue())
        # set_action_key_state with mismatched item_id must not clobber the current owner.
        q = coordq.load()
        q["actionKeys"]["fix:o/r#1:aaa"] = {"id": 99, "state": "queued"}
        coordq.set_action_key_state(q, "fix:o/r#1:aaa", "dispatched", 1)
        self.assertEqual(q["actionKeys"]["fix:o/r#1:aaa"], {"id": 99, "state": "queued"})

        # 2. A start that wins drain.lock skips launching if START_DRAIN_BUDGET expires during live().
        coordq.save({"next": 1, "items": [], "reserved": {}, "reservedThreads": {}})
        launched = []

        def slow_live():
            time.sleep(0.08)
            return 0

        out = io.StringIO()
        with patch.object(coordq, "START_DRAIN_BUDGET", 0.02), \
                patch.object(coordq, "live", side_effect=slow_live), \
                patch.object(coordq, "active_thread_ids", return_value=set()), \
                patch.object(coordq, "call", side_effect=lambda *a, **k: launched.append(a) or (0, "{}")), \
                patch.object(coordq, "flush_provider_blocks"), \
                patch.object(coordq.journal, "emit"), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            coordq.cmd_start(start_ns(title="budgeted", thread_id="t-b", req_id="check:o/r#10:ccc"))
        self.assertEqual(launched, [], "expired start drain budget must not launch after slow live()")
        self.assertEqual(out.getvalue().strip(), "queued #1")

        # 3. If an item is dropped before drain() selects it, cmd_start prints 'dropped #' not 'started #'.
        coordq.save({"next": 1, "items": [], "reserved": {}, "reservedThreads": {}})
        drop_out = io.StringIO()

        def drop_during_live():
            with redirect_stdout(io.StringIO()):
                coordq.cmd_drop(argparse.Namespace(id=1))
            return 0

        with patch.object(coordq, "live", side_effect=drop_during_live), \
                patch.object(coordq, "active_thread_ids", return_value=set()), \
                patch.object(coordq, "call", side_effect=AssertionError("must not launch dropped item")), \
                patch.object(coordq, "flush_provider_blocks"), \
                patch.object(coordq.journal, "emit"), \
                redirect_stdout(drop_out), redirect_stderr(io.StringIO()):
            coordq.cmd_start(start_ns(title="dropped-early", thread_id="t-d", req_id="check:o/r#11:ddd"))
        self.assertEqual(drop_out.getvalue().strip(), "dropped #1")

    def test_cli_start_completes_under_10s_with_free_drain_lock_and_slow_pending_launch(self):
        """Real CLI `coordq start` finishes well under 10 s when drain.lock is free and a slow launch is pending."""
        started_flag = Path(self.tmp, "launch-started.flag")
        release_flag = Path(self.tmp, "launch-release.flag")
        done_flag = Path(self.tmp, "launch-done.flag")
        fake_t3 = Path(self.tmp, "fake-t3mcp")
        fake_t3.write_text(
            f"""#!{sys.executable}
import json, pathlib, sys, time
args = sys.argv[1:]
tool = args[1] if len(args) > 1 else ""
if tool == "schema" or (args and args[0] == "schema"):
    print(json.dumps({{"properties": {{"threadId": {{"type": "string"}}, "message": {{"type": "string"}}, "clientRequestId": {{"type": "string"}}}}, "required": ["threadId", "message"]}}))
    sys.exit(0)
if tool == "t3_thread_list":
    print(json.dumps({{"total": 0, "threads": []}}))
    sys.exit(0)
if tool == "t3_thread_send":
    payload = json.loads(sys.stdin.read() or "{{}}")
    if payload.get("threadId") == "t-slow-pending":
        pathlib.Path({str(started_flag)!r}).write_text("1")
        end = time.monotonic() + 15.0
        while time.monotonic() < end and not pathlib.Path({str(release_flag)!r}).exists():
            time.sleep(0.05)
        pathlib.Path({str(done_flag)!r}).write_text("1")
    print(json.dumps({{"ok": True}}))
    sys.exit(0)
print(json.dumps({{"ok": True}}))
"""
        )
        fake_t3.chmod(fake_t3.stat().st_mode | stat.S_IXUSR)

        coordq.save(
            {
                "next": 2,
                "items": [
                    {
                        "id": 1,
                        "tool": "t3_thread_send",
                        "args": {"threadId": "t-slow-pending", "message": "slow"},
                        "title": "slow pending",
                        "priority": 900,
                    }
                ],
                "reserved": {},
                "reservedThreads": {},
            }
        )
        env = {
            **os.environ,
            "COORDQ_DIR": self.tmp,
            "COORDQ_T3MCP": str(fake_t3),
            "COORDINATOR_MODELS": str(ROOT / "tests" / "fixtures" / "models_routing.json"),
            "COORD_JOURNAL_DIR": JOURNAL_DIR,
            "ORB_DISPATCH": "0",
        }
        payload = json.dumps({"threadId": "t-fast-lane", "message": "check", "clientRequestId": "check:o/r#638:fff"})
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                [sys.executable, str(ROOT / "coordinator" / "bin" / "coordq"), "start", payload, "--priority", "800"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            elapsed = time.monotonic() - t0
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertLess(elapsed, 5.0, f"CLI coordq start took {elapsed:.2f}s with slow pending launch")
            self.assertIn("queued #2", proc.stdout)
            # Detached `dispatch --drain-only` runs the slow pending launch asynchronously without touching dispatch.last.
            wait_end = time.monotonic() + 5.0
            while time.monotonic() < wait_end and not started_flag.exists():
                time.sleep(0.05)
            self.assertTrue(started_flag.exists(), "detached dispatch did not start pending launch")
            self.assertFalse(Path(self.tmp, "dispatch.last").exists(), "--drain-only must not overwrite dispatch.last")
        finally:
            release_flag.write_text("1")
            wait_end = time.monotonic() + 5.0
            while time.monotonic() < wait_end and started_flag.exists() and not done_flag.exists():
                time.sleep(0.05)
            # Give the detached dispatch a brief moment to save completion before temp dir teardown.
            wait_end = time.monotonic() + 3.0
            while time.monotonic() < wait_end and coordq.load().get("items"):
                time.sleep(0.05)

    def test_multi_step_sync_drain_stops_before_second_step_when_budget_expires(self):
        """A multi-step item under sync drain must not start further steps after START_DRAIN_BUDGET expires."""
        coordq.save(
            {
                "next": 2,
                "items": [
                    {
                        "id": 1,
                        "tool": "t3_thread_send",
                        "args": {"threadId": "t-main", "message": "main"},
                        "pre": [{"tool": "t3_thread_send", "args": {"threadId": "t-pre", "message": "pre"}}],
                        "title": "multi-step",
                        "priority": 900,
                        "actionKey": "fix:o/r#99:abc",
                    }
                ],
                "reserved": {},
                "reservedThreads": {},
                "actionKeys": {"fix:o/r#99:abc": {"id": 1, "state": "queued"}},
            }
        )
        steps_run = []

        def slow_pre(tool, args, rules=None, project=None):
            steps_run.append(args.get("threadId"))
            if args.get("threadId") == "t-pre":
                time.sleep(0.08)
            return 0, "{}"

        with patch.object(coordq, "START_DRAIN_BUDGET", 0.02, create=True), \
                patch.object(coordq, "live", return_value=0), \
                patch.object(coordq, "active_thread_ids", return_value=set()), \
                patch.object(coordq, "call", side_effect=slow_pre), \
                patch.object(coordq, "flush_provider_blocks"), \
                patch.object(coordq.journal, "emit"), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            coordq.cmd_start(start_ns(title="second", thread_id="t-2", req_id="check:o/r#12:eee"))
        self.assertEqual(steps_run, ["t-pre"], "second step must not start after START_DRAIN_BUDGET expired")
        after = coordq.load()
        item1 = next(i for i in after["items"] if i["id"] == 1)
        self.assertEqual(item1["pre"], [])
        self.assertNotIn("1", after["reserved"])
        self.assertEqual(after["actionKeys"]["fix:o/r#99:abc"], {"id": 1, "state": "queued"})


if __name__ == "__main__":
    unittest.main()
