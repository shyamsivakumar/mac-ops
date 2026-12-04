"""Proof tests for MO-1419: batched decision queue for irreversible asks."""

import calendar
from contextlib import redirect_stderr
import fcntl
import importlib.util
from importlib.machinery import SourceFileLoader
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
QUEUE_MOD_PATH = ROOT / "coordinator/bin/decision_queue.py"


def load_module(name, path):
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def utc_ts(year, month, day, hour=12, minute=0, second=0):
    return float(calendar.timegm((year, month, day, hour, minute, second, 0, 0, 0)))


class DecisionQueueProofTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mo1419-dq-")
        self.addCleanup(self.tmp.cleanup)
        self.journal_dir = Path(self.tmp.name) / "journal"
        self.journal_dir.mkdir()
        self.queue_file = Path(self.tmp.name) / "decision-queue.json"
        self.decisions_path = Path(self.tmp.name) / "decisions.json"
        self.decisions_path.write_text(json.dumps({"items": []}))
        self.env = {
            "COORD_JOURNAL_DIR": str(self.journal_dir),
            "COORD_DECISION_QUEUE": str(self.queue_file),
            "COORDINATOR_DECISIONS": str(self.decisions_path),
            "COORD_INBOX_HOOK": "off",
        }
        self.dq = load_module("decision_queue_mo1419_proof", QUEUE_MOD_PATH)

    def _read_queue(self):
        return json.loads(self.queue_file.read_text(encoding="utf-8"))

    def _journal_rows(self):
        return [
            json.loads(line)
            for p in sorted(self.journal_dir.glob("events-*.jsonl"))
            for line in p.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_enqueue_once_batch_answer_and_expire_default(self):
        now = time.time()
        mh = {
            "subject": "prompt-merge-MO-1419",
            "category": "merge_hold",
            "title": "Merge PR #1419 (loop code)?",
            "default": "hold",
            "deadline": now + 3600,
            "options": ["merge", "hold", "close"],
        }
        sp = {
            "subject": "spend-api-tier",
            "category": "spend",
            "title": "Approve paid API key for parser?",
            "default": "deny",
            "deadline": now + 1800,
        }
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("must not shell out")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("must not shell out")), \
                mock.patch.object(subprocess, "check_output", side_effect=AssertionError("must not shell out")):
            self.assertEqual(self.dq.batch_message(now=now), "")

            r1 = self.dq.enqueue(mh, now=now)
            self.assertEqual(r1["status"], "queued")
            # Duplicate enqueue lands once and preserves original default/deadline.
            dup = self.dq.enqueue({**mh, "default": "merge", "deadline": now + 60}, now=now + 10)
            self.assertEqual(dup["status"], "duplicate")
            self.assertEqual(dup["item"]["default"], "hold")
            self.assertEqual(dup["item"]["deadline"], now + 3600)

            r2 = self.dq.enqueue(sp, now=now)
            self.assertEqual(r2["status"], "queued")

            # One batched message lists both, ordered by earliest deadline first.
            msg = self.dq.batch_message(now=now + 5)
            lines = msg.splitlines()
            self.assertEqual(lines[0], "Pending irreversible decisions (2):")
            self.assertIn("[spend] spend-api-tier", lines[1])
            self.assertIn("default: deny", lines[1])
            self.assertIn("[merge_hold] prompt-merge-MO-1419", lines[2])
            self.assertIn("default: hold", lines[2])
            self.assertIn("options: merge / hold / close", lines[2])

            # Before answer, answer() returns None and leaves queue intact.
            self.assertIsNone(self.dq.answer("prompt-merge-MO-1419", now=now + 10))
            self.assertEqual(len(self._read_queue()["items"]), 2)

            # Recording Shyam's decision via journal clears the queue item.
            self.dq.journal.record_decision("prompt-merge-MO-1419", "merge", "shyam", "coordq")
            got = self.dq.answer("prompt-merge-MO-1419", now=now + 20)
            self.assertIsNotNone(got)
            self.assertEqual(got["answer"], "merge")
            self.assertEqual(got["by"], "shyam")
            self.assertNotIn("prompt-merge-MO-1419", self._read_queue()["items"])
            self.assertIn("spend-api-tier", self._read_queue()["items"])

            # Repeat answer() is idempotent and returns the decision record.
            again = self.dq.answer("prompt-merge-MO-1419", now=now + 25)
            self.assertEqual(again["answer"], "merge")

            # Before deadline, expire() does nothing.
            self.assertEqual(self.dq.expire(now=now + 1799), [])
            self.assertIn("spend-api-tier", self._read_queue()["items"])

            # At/after deadline, expire() applies ONLY the item's default and records it.
            exp = self.dq.expire(now=now + 1800)
            self.assertEqual(len(exp), 1)
            self.assertEqual(exp[0]["subject"], "spend-api-tier")
            self.assertEqual(exp[0]["answer"], "deny")
            self.assertEqual(exp[0]["by"], "default")
            self.assertEqual(exp[0]["source"], "decision_queue")
            self.assertTrue(exp[0]["default_applied"])

            rec = self.dq.journal.latest_decision("spend-api-tier", now=now + 1805)
            self.assertIsNotNone(rec)
            self.assertEqual(rec["answer"], "deny")
            self.assertEqual(self.dq.batch_message(now=now + 1805), "")

    def test_refuses_non_irreversible_and_accepts_all_irreversible_categories(self):
        now = time.time()
        with mock.patch.dict(os.environ, self.env):
            for bad_cat in ("action", "alarm", "retry", "status", "reversible", "info", "", "   ", None, 42):
                with self.assertRaises(ValueError):
                    self.dq.enqueue({
                        "subject": f"bad-{bad_cat}",
                        "category": bad_cat,
                        "default": "skip",
                        "deadline": now + 600,
                    }, now=now)

            # Explicit irreversible=False is refused even with an irreversible category.
            with self.assertRaises(ValueError):
                self.dq.enqueue({
                    "subject": "flagged-false",
                    "category": "merge_hold",
                    "irreversible": False,
                    "default": "hold",
                    "deadline": now + 600,
                }, now=now)

            self.assertFalse(self.queue_file.exists())

            # Every documented irreversible category and alias is accepted.
            valid = (
                ("mh-1", "merge_hold"),
                ("mh-2", "merge holds"),
                ("sp-1", "spend"),
                ("pm-1", "permissions"),
                ("dd-1", "deleting data"),
                ("ma-1", "merge-authority"),
                ("dr-1", "deny_rules"),
                ("fp-1", "force_push"),
                ("as-1", "ascend"),
            )
            for idx, (subj, cat) in enumerate(valid):
                res = self.dq.enqueue({
                    "subject": subj,
                    "category": cat,
                    "default": "hold",
                    "deadline": now + 600 + idx,
                }, now=now)
                self.assertEqual(res["status"], "queued", f"failed for {cat}")
            self.assertEqual(len(self._read_queue()["items"]), len(valid))

    def test_mid_wait_state_change_answer_beats_expire_and_stale_prior_does_not_clear(self):
        now = time.time()
        with mock.patch.dict(os.environ, self.env):
            # Case 1: Shyam answers after enqueue, before expire() runs (even past deadline).
            self.dq.enqueue({
                "subject": "merge-hold-race",
                "category": "merge_hold",
                "default": "hold",
                "deadline": now + 60,
            }, now=now)
            self.dq.journal.record_decision("merge-hold-race", "merge", "shyam", "coordq")
            exp = self.dq.expire(now=now + 120)
            self.assertEqual(exp, [])
            # Shyam's answer was preserved, NOT overwritten by default "hold".
            rec = self.dq.journal.latest_decision("merge-hold-race", now=now + 125)
            self.assertEqual(rec["answer"], "merge")
            self.assertEqual(rec["by"], "shyam")
            self.assertNotIn("merge-hold-race", self._read_queue()["items"])

            # Case 2: Re-enqueue same subject later -> stale earlier decision must NOT clear the new hold.
            later = now + 300
            r = self.dq.enqueue({
                "subject": "merge-hold-race",
                "category": "merge_hold",
                "default": "hold",
                "deadline": later + 600,
            }, now=later)
            self.assertEqual(r["status"], "queued")
            self.assertIsNotNone(r["item"]["prior_ts"])
            self.assertIsNone(self.dq.answer("merge-hold-race", now=later + 10))
            self.assertIn("merge-hold-race", self.dq.batch_message(now=later + 10))

            # Recording a genuinely newer decision clears the re-enqueued hold.
            with mock.patch.object(self.dq.journal.time, "time", return_value=rec["ts"] + 5.0):
                self.dq.journal.record_decision("merge-hold-race", "close", "shyam", "coordq")
            got = self.dq.answer("merge-hold-race", now=later + 20)
            self.assertIsNotNone(got)
            self.assertEqual(got["answer"], "close")
            self.assertNotIn("merge-hold-race", self._read_queue()["items"])

    def test_unwritable_queue_falls_back_to_legacy_card_and_logs(self):
        now = time.time()
        item = {
            "subject": "prompt-merge-AT-999",
            "category": "merge_hold",
            "title": "Merge AT-999 loop change?\nExtra injected line",
            "default": "hold",
            "deadline": now + 3600,
            "options": ["merge", "hold"],
        }
        # Point queue at a path inside a read-only directory so write fails cleanly.
        ro_dir = Path(self.tmp.name) / "readonly"
        ro_dir.mkdir()
        os.chmod(ro_dir, 0o555)
        self.addCleanup(lambda: os.chmod(ro_dir, 0o755))
        bad_qpath = ro_dir / "decision-queue.json"

        err = StringIO()
        with mock.patch.dict(os.environ, {**self.env, "COORD_DECISION_QUEUE": str(bad_qpath)}), \
                redirect_stderr(err):
            res = self.dq.enqueue(item, now=now)

        self.assertEqual(res["status"], "fallback")
        self.assertEqual(res["card"], "wrote")
        self.assertIn("write failed for prompt-merge-AT-999", err.getvalue())
        self.assertIn("raised legacy card", err.getvalue())

        # Today's legacy decisions board received the card intact (merge hold NOT lost).
        board = json.loads(self.decisions_path.read_text(encoding="utf-8"))
        self.assertEqual(len(board["items"]), 1)
        card = board["items"][0]
        self.assertEqual(card["id"], "prompt-merge-AT-999")
        self.assertEqual(card["kind"], "action")
        self.assertNotIn("\n", card["title"])
        self.assertIn("default=hold", card["why"])

        # Journal logged the fallback event.
        events = [r["event"] for r in self._journal_rows()]
        self.assertIn("decision_queue_fallback", events)

    def test_unwritable_queue_and_failed_fallback_card_raises_retryable_error(self):
        now = time.time()
        item = {
            "subject": "prompt-merge-AT-1000",
            "category": "merge_hold",
            "title": "Merge AT-1000 loop change?",
            "default": "hold",
            "deadline": now + 3600,
        }
        ro_dir = Path(self.tmp.name) / "readonly-both"
        ro_dir.mkdir()
        os.chmod(ro_dir, 0o555)
        self.addCleanup(lambda: os.chmod(ro_dir, 0o755))
        bad_qpath = ro_dir / "decision-queue.json"
        missing_board = ro_dir / "missing-decisions.json"

        err = StringIO()
        with mock.patch.dict(os.environ, {
            **self.env,
            "COORD_DECISION_QUEUE": str(bad_qpath),
            "COORDINATOR_DECISIONS": str(missing_board),
        }), redirect_stderr(err):
            with self.assertRaises(RuntimeError) as ctx:
                self.dq.enqueue(item, now=now)
        self.assertIn("delivery failed for prompt-merge-AT-1000", str(ctx.exception))
        self.assertIn("write and legacy card failed", err.getvalue())
        events = [r["event"] for r in self._journal_rows()]
        self.assertIn("decision_queue_fallback_failed", events)

        # Custom fallback raising OSError also propagates RuntimeError.
        err2 = StringIO()
        with mock.patch.dict(os.environ, {**self.env, "COORD_DECISION_QUEUE": str(bad_qpath)}), \
                redirect_stderr(err2):
            with self.assertRaises(RuntimeError):
                self.dq.enqueue(item, now=now, fallback=lambda _card: (_ for _ in ()).throw(OSError("disk full")))
        self.assertIn("disk full", err2.getvalue())

    def test_expire_answer_race_under_shared_journal_lock_preserves_operator_answer(self):
        now = time.time()
        with mock.patch.dict(os.environ, self.env):
            self.dq.enqueue({
                "subject": "race-merge-hold",
                "category": "merge_hold",
                "default": "hold",
                "deadline": now + 60,
            }, now=now)

            # Hook the exact window after expire()'s initial latest_decision read returns None
            # and before _record_default acquires the shared journal flock.
            jpath = self.dq.journal.journal_path(now)
            real_latest = self.dq.journal.latest_decision
            entered_race = threading.Event()
            release_lock = threading.Event()
            seen_first = {"done": False}
            result_box = {}

            def racing_latest(subj, now=None):
                res = real_latest(subj, now=now)
                if subj == "race-merge-hold" and not seen_first["done"]:
                    seen_first["done"] = True
                    entered_race.set()
                    # Wait until operator thread holds the shared journal flock.
                    release_lock.wait(timeout=5)
                return res

            def run_expire():
                with mock.patch.dict(os.environ, self.env), \
                        mock.patch.object(self.dq.journal, "latest_decision", side_effect=racing_latest):
                    result_box["expired"] = self.dq.expire(now=now + 120)

            t = threading.Thread(target=run_expire)
            t.start()
            self.assertTrue(entered_race.wait(timeout=5))

            # Operator acquires the EXACT same flock on journal_path, lets expire() race into
            # _record_default (blocking on flock), appends operator decision, then unlocks.
            fd = os.open(jpath, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                release_lock.set()
                time.sleep(0.05)
                op_ts = time.time()
                op_row = {
                    "v": 1, "ts": op_ts, "event": "decision", "actor": "coordq",
                    **{k: None for k in self.dq.journal.COMMON},
                    "data": {"subject": "race-merge-hold", "answer": "merge", "by": "shyam", "source": "coordq"},
                }
                os.write(fd, (json.dumps(op_row, separators=(",", ":")) + "\n").encode())
            finally:
                os.close(fd)

            t.join(timeout=5)
            self.assertFalse(t.is_alive())
            # expire() MUST NOT have appended the default over Shyam's answer.
            self.assertEqual(result_box["expired"], [])
            rec = self.dq.journal.latest_decision("race-merge-hold", now=now + 130)
            self.assertIsNotNone(rec)
            self.assertEqual(rec["answer"], "merge")
            self.assertEqual(rec["by"], "shyam")
            self.assertNotIn("race-merge-hold", self._read_queue()["items"])
            dec_rows = [r for r in self._journal_rows() if r["event"] == "decision" and r["data"]["subject"] == "race-merge-hold"]
            self.assertEqual(len(dec_rows), 1)

    def test_partial_failure_keeps_unrecorded_merge_hold_pending_and_clears_others(self):
        now = time.time()
        with mock.patch.dict(os.environ, self.env):
            for idx, (subj, cat, dval) in enumerate((
                ("p-1-spend", "spend", "deny"),
                ("p-2-merge-hold", "merge_hold", "hold"),
                ("p-3-perms", "permissions", "deny"),
            )):
                self.dq.enqueue({
                    "subject": subj,
                    "category": cat,
                    "default": dval,
                    "deadline": now + 100 + idx,
                }, now=now)

            # Fail the 2nd journal default write (for p-2-merge-hold) at the OS boundary.
            real_open = self.dq.os.open
            jpath = self.dq.journal.journal_path(now)
            j_opens = {"n": 0}

            def fail_second_journal_open(path, *args, **kwargs):
                if str(path) == str(jpath):
                    j_opens["n"] += 1
                    if j_opens["n"] == 2:
                        raise OSError("ENOSPC")
                return real_open(path, *args, **kwargs)

            err = StringIO()
            with mock.patch.object(self.dq.os, "open", side_effect=fail_second_journal_open), \
                    redirect_stderr(err):
                expired = self.dq.expire(now=now + 200)

            self.assertEqual([e["subject"] for e in expired], ["p-1-spend", "p-3-perms"])
            self.assertIn("expire kept p-2-merge-hold pending", err.getvalue())
            # p-2-merge-hold is STILL pending in queue (never silently dropped!).
            remaining = self._read_queue()["items"]
            self.assertEqual(list(remaining.keys()), ["p-2-merge-hold"])

            # Once journal recovers, next expire() records p-2-merge-hold's default cleanly.
            expired2 = self.dq.expire(now=now + 210)
            self.assertEqual(len(expired2), 1)
            self.assertEqual(expired2[0]["subject"], "p-2-merge-hold")
            self.assertEqual(expired2[0]["answer"], "hold")
            self.assertEqual(self._read_queue()["items"], {})

    def test_queue_save_failure_after_default_recorded_does_not_duplicate(self):
        now = time.time()
        with mock.patch.dict(os.environ, self.env):
            self.dq.enqueue({
                "subject": "save-fail-hold",
                "category": "merge_hold",
                "default": "hold",
                "deadline": now + 60,
            }, now=now)
            err = StringIO()
            with mock.patch.object(self.dq, "_save", side_effect=OSError("ENOSPC")), \
                    redirect_stderr(err):
                exp1 = self.dq.expire(now=now + 120)
            self.assertEqual(len(exp1), 1)
            self.assertIn("could not save queue", err.getvalue())
            # Item is still in file, but decision IS in journal; next expire clears without re-recording.
            exp2 = self.dq.expire(now=now + 130)
            self.assertEqual(exp2, [])
            self.assertEqual(self._read_queue()["items"], {})
            dec_rows = [r for r in self._journal_rows() if r["event"] == "decision" and r["data"]["subject"] == "save-fail-hold"]
            self.assertEqual(len(dec_rows), 1)

    def test_bad_inputs_and_corrupt_queue_file_fail_safe(self):
        now = time.time()
        with mock.patch.dict(os.environ, self.env):
            bad_items = [
                None,
                "not-a-dict",
                {"subject": "", "category": "spend", "default": "deny", "deadline": now + 60},
                {"subject": "bad\x00nul", "category": "spend", "default": "deny", "deadline": now + 60},
                {"subject": "no-default", "category": "spend", "default": "   ", "deadline": now + 60},
                {"subject": "no-deadline", "category": "spend", "default": "deny"},
                {"subject": "nan-dl", "category": "spend", "default": "deny", "deadline": float("nan")},
                {"subject": "bool-dl", "category": "spend", "default": "deny", "deadline": True},
                {"subject": "neg-dl", "category": "spend", "default": "deny", "deadline": -5},
                {"subject": "bad-str-dl", "category": "spend", "default": "deny", "deadline": "not-a-date"},
                {"subject": "bad-title", "category": "spend", "default": "deny", "deadline": now + 60, "title": 123},
                {"subject": "bad-opts-str", "category": "spend", "default": "deny", "deadline": now + 60, "options": "yes"},
                {"subject": "bad-opts-empty", "category": "spend", "default": "deny", "deadline": now + 60, "options": ["yes", " "]},
            ]
            for bad in bad_items:
                with self.assertRaises(ValueError, msg=f"should reject {bad!r}"):
                    self.dq.enqueue(bad, now=now)

            for bad_subj in ("", "   ", None, 123):
                self.assertIsNone(self.dq.answer(bad_subj, now=now))
            for bad_now in (True, float("nan"), float("inf"), -1, "garbage"):
                with self.assertRaises(ValueError):
                    self.dq.expire(now=bad_now)
                with self.assertRaises(ValueError):
                    self.dq.batch_message(now=bad_now)

            # Corrupt JSON queue file: NEVER overwritten; enqueue falls back; read paths fail safe.
            self.queue_file.write_text("{corrupt json", encoding="utf-8")
            err = StringIO()
            with redirect_stderr(err):
                fb = self.dq.enqueue({
                    "subject": "hold-on-corrupt",
                    "category": "merge_hold",
                    "default": "hold",
                    "deadline": now + 600,
                }, now=now)
                self.assertEqual(fb["status"], "fallback")
                self.assertEqual(self.dq.batch_message(now=now), "")
                self.assertEqual(self.dq.expire(now=now + 1000), [])
                self.dq.journal.record_decision("hold-on-corrupt", "merge", "shyam", "coordq")
                self.assertIsNone(self.dq.answer("hold-on-corrupt", now=now))
            self.assertEqual(self.queue_file.read_text(encoding="utf-8"), "{corrupt json")
            self.assertIn("could not read queue", err.getvalue())

    def test_multi_value_staggered_batch_iso_deadline_and_month_boundary(self):
        dec_ts = utc_ts(2026, 12, 31, 23, 30, 0)
        jan_ts = utc_ts(2027, 1, 1, 0, 30, 0)
        with mock.patch.dict(os.environ, self.env):
            items = [
                {"subject": "mv-delete", "category": "delete_data", "title": "Drop old tables?\nline2",
                 "default": "keep", "deadline": "2027-01-01T00:00:00Z", "options": ["delete", "keep"]},
                {"subject": "mv-hold", "category": "merge_hold", "title": "Merge loop PR #1?",
                 "default": "hold", "deadline": "2027-01-01T02:00:00Z", "options": ["merge", "hold"]},
                {"subject": "mv-perm", "category": "permissions", "title": "Grant staging token?",
                 "default": "deny", "deadline": "2027-01-01T04:00:00Z"},
            ]
            for it in items:
                self.assertEqual(self.dq.enqueue(it, now=dec_ts)["status"], "queued")

            msg = self.dq.batch_message(now=dec_ts + 60)
            lines = msg.splitlines()
            self.assertEqual(len(lines), 4)
            self.assertEqual(lines[0], "Pending irreversible decisions (3):")
            self.assertIn("Drop old tables? line2", lines[1])
            self.assertIn("mv-hold", lines[2])
            self.assertIn("mv-perm", lines[3])

            # Answer mv-perm in Dec; verify month-boundary lookup clears it in Jan.
            with mock.patch.object(self.dq.journal.time, "time", return_value=dec_ts + 120):
                self.dq.journal.record_decision("mv-perm", "deny", "shyam", "coordq")
            ans = self.dq.answer("mv-perm", now=jan_ts)
            self.assertIsNotNone(ans)
            self.assertEqual(ans["answer"], "deny")

            # At 00:30Z, only mv-delete has passed its 00:00Z deadline; mv-hold stays pending!
            with mock.patch.object(self.dq.journal.time, "time", return_value=jan_ts):
                exp = self.dq.expire(now=jan_ts)
            self.assertEqual([e["subject"] for e in exp], ["mv-delete"])
            self.assertEqual(exp[0]["answer"], "keep")
            self.assertEqual(list(self._read_queue()["items"].keys()), ["mv-hold"])

            msg2 = self.dq.batch_message(now=jan_ts + 10)
            self.assertEqual(len(msg2.splitlines()), 2)
            self.assertIn("mv-hold", msg2)


if __name__ == "__main__":
    unittest.main()
