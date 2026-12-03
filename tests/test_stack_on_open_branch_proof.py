import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "coordinator" / part) for part in ("bin", "overnight")]

import claims
import journal
import lane_driver as lane

ticket = SimpleNamespace(**runpy.run_path(str(ROOT / "coordinator/bin/ticket")))
TICKET = ticket.cmd_start.__globals__
REPO = "shyamsivakumar/mac-ops"
BASE = "a" * 40
NEXT = "b" * 40
REF = f"{REPO}#2"
REQUEST = f"ticket:{REF}:a1"
BRANCH = "builder/r2a"


class StackProof(unittest.TestCase):
    def setUp(self):
        self.patches = contextlib.ExitStack()
        self.addCleanup(self.patches.close)
        root = Path(self.patches.enter_context(tempfile.TemporaryDirectory()))
        self.patches.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(root / "journal"), "COORD_INBOX_HOOK": "off",
        }))
        self.patches.enter_context(patch.object(journal, "installation_receipt", return_value={}))
        self.output = self.patches.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.errors = self.patches.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.cfg = {
            "repos": {REPO: {"key": "MO", "projectId": "fixture"}},
            "template": ["Scope and non-goals", "Blocked by"],
            "labels": {"stage": ["todo"], "type": ["standard"], "priority": []},
        }
        self.issue = {
            "number": 2, "title": "MO-2 · R2b", "state": "OPEN",
            "body": "## Scope and non-goals\nIn:\n- `src/child.py`\n\n## Blocked by\n#1",
            "url": f"https://github.com/{REPO}/issues/2", "comments": [],
            "labels": [{"name": "stage:todo"}, {"name": "type:standard"}],
            "blockedBy": {"nodes": [], "totalCount": 0},
        }
        self.items = {1: {"state": "open"}, 3: {"state": "open"}}
        self.pull = {
            "number": 7, "state": "open", "draft": False, "merged": False,
            "body": f"Refs #1\nBuilder check: PASS {BASE}",
            "head": {"sha": BASE, "ref": BRANCH, "repo": {"full_name": REPO}},
            "base": {"ref": "main"},
        }
        self.linked = True
        self.unreadable = False
        self.files = ["src/base.py"]
        self.launches = []
        self.patches.enter_context(patch.dict(TICKET, {
            "CACHE_DIR": str(root / "cache"), "QUEUE_DIR": str(root / "queue"),
            "REF_STATE": {}, "load_config": lambda: self.cfg, "fetch_issue": lambda *_: self.issue,
            "gh_json": self.github, "authed_login": lambda: "fixture",
            "resolve_models": lambda *_: ({"id": "builder", "selection": {}}, {"id": "reviewer"}),
            "default_branch": lambda *_: "main", "cluster_stamp": lambda *_: {"arm": None},
            "brief_prefix": lambda *_: "Builder rules", "post_comment": lambda *_: None,
            "swap_stage": lambda *_: None,
            "live_ticket_thread": lambda *_, **__: None, "run": self.launch,
        }))

    def github(self, args, **kwargs):
        if args[0] == "api":
            path = args[-1]
            if path.endswith("/timeline?per_page=100"):
                if path.endswith("/issues/1/timeline?per_page=100") and self.linked:
                    source = {"number": 7, "pull_request": {}, "repository": {"full_name": REPO},
                              "body": "Refs #1"}
                    return [{"event": "cross-referenced", "source": {"issue": source}}]
                return []
            if path.endswith("/pulls/7"):
                if self.unreadable:
                    raise ticket.GhError("offline", "base PR read failed")
                return self.pull
            return self.items[int(path.rsplit("/", 1)[1])]
        if args[:2] == ["pr", "list"]:
            return [{"number": 7, "body": "Refs #1", "files": [{"path": f} for f in self.files]}]
        if args[:2] == ["issue", "list"]:
            return []
        raise AssertionError(args)

    def launch(self, command, _timeout):
        self.assertTrue(claims.live(), "the launch must own its claim")
        self.assertTrue(any(row["event"] == "stack_prepared" for row in journal.recent_rows()),
                        "the stack must be recorded before the launch is queued")
        self.launches.append(json.loads(command[2]))
        return subprocess.CompletedProcess(command, 0, "queued #21", "")

    def start(self, *, dry_run=False):
        ticket.cmd_start(SimpleNamespace(ref=REF, dry_run=dry_run, print_brief=False,
                                          force_text_blockers=False, alongside=False))

    def assert_waits(self):
        with self.assertRaises(SystemExit) as stopped:
            self.start()
        self.assertEqual(stopped.exception.code, 2, self.errors.getvalue())
        self.assertIn(f"text blockers: {REPO}#1 is still open", self.errors.getvalue())
        self.assertEqual(self.launches, [])
        self.assertEqual(claims.live(), [])

    def test_stack_launch_pins_branch_and_attempt_under_real_claim(self):
        self.start()
        payload, = self.launches
        self.assertEqual(payload["clientRequestId"], REQUEST)
        self.assertEqual(payload["workspaceStrategy"], {
            "type": "worktree", "baseRef": f"origin/{BRANCH}", "startFromOrigin": True,
        })
        self.assertIn(f"stackedOn: 7:{BASE}", payload["message"])
        self.assertIn("in draft", payload["message"])
        rows = [r for r in journal.recent_rows() if r["event"] == "stack_prepared"]
        self.assertEqual([(r["ticket"], r["attempt"], r["data"]["stackedOn"]) for r in rows],
                         [(2, 1, f"7:{BASE}")])

    def test_dry_run_and_a_closed_blocker_use_the_right_bases(self):
        self.start(dry_run=True)
        self.assertIn(f"workspace: worktree from origin/{BRANCH}", self.output.getvalue())
        TICKET["REF_STATE"].clear()
        self.items[1]["state"] = "closed"
        self.start(dry_run=True)
        self.assertIn("workspace: worktree from origin/main", self.output.getvalue())
        self.assertEqual(self.launches, [])
        self.assertEqual(list(journal.recent_rows()), [])

    def test_journal_failure_does_not_launch_or_leave_a_claim(self):
        write = journal.emit
        with patch.object(journal, "emit", side_effect=lambda event, *a, **kw:
                          None if event == "stack_prepared" else write(event, *a, **kw)):
            with self.assertRaises(SystemExit) as stopped:
                self.start()
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("stack could not be recorded", self.errors.getvalue())
        self.assertEqual(self.launches, [])
        self.assertEqual(claims.live(), [])

    def test_missing_base_pull_waits(self):
        self.linked = False
        self.assert_waits()

    def test_unreadable_base_pull_waits(self):
        self.unreadable = True
        self.assert_waits()

    def test_failed_stale_draft_fork_and_malformed_base_wait(self):
        good = self.pull.copy()
        for patch_fields in (
            {"body": f"Refs #1\nBuilder check: PASS {NEXT}"},
            {"body": f"Refs #1\nBuilder check: PASS {BASE}\nBuilder check: FAIL {BASE}"},
            {"draft": True}, {"head": {**good["head"], "repo": None}}, {"head": None},
            {"base": {"ref": "another-feature"}},
        ):
            with self.subTest(fields=patch_fields):
                self.pull = {**good, **patch_fields}
                self.assert_waits()

    def test_multiple_blockers_and_requires_wait(self):
        body = self.issue["body"]
        for suffix in (" and #3", "\n\n## Requires\n#1", "\n\n## Requires\n#3"):
            with self.subTest(suffix=suffix):
                self.issue["body"] = body + suffix
                self.assert_waits()

    def test_same_file_still_refuses_a_valid_stack(self):
        self.files = ["src/child.py"]
        with self.assertRaises(SystemExit):
            self.start()
        self.assertIn("overlaps #7 on src/child.py", self.errors.getvalue())
        self.assertEqual(self.launches, [])

    def test_competing_claim_still_refuses_a_valid_stack(self):
        claims.claim(f"{REPO}#9", ["src/child.py"], "other builder", 120, 1)
        with self.assertRaisesRegex(claims.Refused, "held by other builder"):
            self.start()
        self.assertEqual(self.launches, [])

    def test_lane_sends_once_on_new_head_and_once_on_merge(self):
        self.start()
        receipts, sent, keys = {}, [], {}
        current = {"state": "OPEN", "headRefOid": BASE, "baseRefName": "main"}
        offline = queue_down = False

        def read_pr(command, *, fresh):
            self.assertEqual(command[2:4], ["view", "7"])
            self.assertTrue(fresh)
            if offline:
                raise RuntimeError("unreadable base")
            return current

        def queue(command):
            if queue_down:
                raise subprocess.CalledProcessError(1, command, stderr="queue unavailable")
            key = command[command.index("--action-key") + 1]
            self.assertNotIn(key, keys)
            keys[key] = {"id": len(keys) + 1, "state": "queued"}
            sent.append(json.loads(command[2]))
            return f"queued #{len(keys)}"

        for name, replacement in {
            "CFG": self.cfg["repos"], "DRY": False, "stall_receipts": lambda: receipts,
            "read_queue": lambda: {"actionKeys": keys}, "read_json": read_pr, "run": queue,
        }.items():
            self.patches.enter_context(patch.object(lane, name, replacement))

        lane.top_up_fixes({}, {})
        self.assertEqual(sent, [])
        receipts[REQUEST] = "builder-r2b"
        lane.top_up_fixes({}, {})
        self.assertEqual(sent, [])
        current["headRefOid"] = NEXT
        offline = True
        lane.top_up_fixes({}, {})
        self.assertEqual(sent, [])
        offline, queue_down = False, True
        lane.top_up_fixes({}, {})
        self.assertEqual(sent, [])
        queue_down = False
        lane.top_up_fixes({}, {})
        lane.top_up_fixes({}, {})
        self.assertEqual(len(sent), 1)
        self.assertIn(f"rebuild on {NEXT}", sent[0]["message"])
        current["state"] = "CLOSED"
        lane.top_up_fixes({}, {})
        self.assertEqual(len(sent), 1)
        current["state"] = "MERGED"
        lane.top_up_fixes({}, {})
        lane.top_up_fixes({}, {})
        self.assertEqual(len(sent), 2)
        self.assertIn("rebase onto origin/main", sent[1]["message"])
        self.assertEqual([item["threadId"] for item in sent], ["builder-r2b"] * 2)
