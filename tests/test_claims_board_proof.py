import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

BIN = Path(__file__).resolve().parents[1] / "coordinator" / "bin"
sys.path.insert(0, str(BIN))
import claims
import journal

loader = importlib.machinery.SourceFileLoader("claims_ticket", str(BIN / "ticket"))
spec = importlib.util.spec_from_loader(loader.name, loader)
ticket = importlib.util.module_from_spec(spec)
loader.exec_module(ticket)

REPO = "shyamsivakumar/mac-ops"
FIRST, SECOND = f"{REPO}#1", f"{REPO}#2"


class ClaimsBoardProof(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.journal_dir = self.root / "journal"
        self.use(patch.dict(os.environ, {"COORD_JOURNAL_DIR": str(self.journal_dir), "COORD_INBOX_HOOK": "off"}))
        self.use(patch.object(journal, "installation_receipt", return_value={}))
        self.log = self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def use(self, mock):
        return self.stack.enter_context(mock)

    def acquire(self, ref=FIRST, files=("src/a.py",), owner="builder-one", seconds=30):
        return claims.claim(ref, files, owner, seconds, cost=3)["data"]

    def cli(self, *args):
        return subprocess.run([sys.executable, str(BIN / "claims.py"), *args], check=True,
                              capture_output=True, text=True, timeout=10,
                              env={**os.environ, "HOME": str(self.root)}).stdout

    def test_handover_stuck_release_and_ordered_cli_audit(self):
        with patch.object(claims.time, "time", return_value=1767225599) as clock:
            first = self.acquire(files=("src/a.py", "src/areas/"))
            clock.return_value += 2
            claims.handover(first["claim_id"], "builder-two")
            claims.stuck(first["claim_id"], "waiting for an input")
            current = claims.live()[0]["data"]
            self.assertEqual(current["owner"], "builder-two")
            self.assertEqual(current["expires_at"], first["expires_at"])
            self.assertEqual(current["files"], ["src/a.py", "src/areas"])
            self.assertEqual(current["cost"], 3)
            with self.assertRaisesRegex(claims.Refused, "held by builder-two"):
                self.acquire(SECOND, ("src/areas/inner.py", "src/independent.py"))
            self.assertEqual(claims.audit(SECOND), [])
            other_repo = self.acquire("other/mac-ops#2", ("src/a.py",))
            claims.release(other_repo["claim_id"])
            claims.release(first["claim_id"])
        current = self.acquire(SECOND, ("src/a.py",))
        self.assertEqual(json.loads(self.cli("list"))[0]["data"]["claim_id"], current["claim_id"])
        self.cli("release", current["claim_id"])
        self.assertEqual(json.loads(self.cli("list")), [])
        audit = json.loads(self.cli("audit", FIRST))
        self.assertEqual([row["data"]["action"] for row in audit], ["acquire", "handover", "stuck", "release"])
        self.assertEqual(audit[2]["data"]["reason"], "waiting for an input")
        self.assertEqual([row["data"]["action"] for row in claims.audit(SECOND)], ["acquire", "release"])

    def test_simultaneous_claims_have_one_winner(self):
        barrier = threading.Barrier(2)

        def acquire(ref):
            barrier.wait(timeout=10)
            try:
                return self.acquire(ref, ("src/independent.py", "./src/a.py"), owner=ref)
            except claims.Refused as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(acquire, (FIRST, SECOND)))
        winners = [outcome for outcome in outcomes if isinstance(outcome, dict)]
        self.assertEqual(len(winners), 1)
        self.assertIn(f"held by {winners[0]['owner']}", next(item for item in outcomes if isinstance(item, str)))
        self.assertEqual(len(claims.live()), 1)
        self.assertEqual(len(claims.audit()), 1)

    def test_bad_scope_or_lease_writes_no_claim(self):
        for seconds in (0, -1, float("inf"), float("nan"), True):
            with self.subTest(seconds=seconds), self.assertRaisesRegex(claims.Refused, "positive finite"):
                self.acquire(seconds=seconds)
        for paths in ("/absolute", ("../outside",), ("/absolute",), ("src/sub/..",), (None,)):
            with self.subTest(paths=paths), self.assertRaisesRegex(claims.Refused, "relative"):
                self.acquire(files=paths)
        self.assertEqual(claims.audit(), [])
        self.assertFalse(self.journal_dir.exists())

    def prepare_ticket_commands(self):
        body = "## Scope and non-goals\nIn:\n- `src/a.py`, `src/b.py`: build.\nOut: none\n"
        cfg = {
            "repos": {REPO: {"key": "MO"}},
            "template": [],
            "labels": {"stage": ["todo"], "type": ["quick"], "priority": []},
        }
        self.issues = {n: {"number": n, "title": f"MO-{n} · Claim proof", "state": "OPEN",
                           "body": body, "url": f"https://github.com/{REPO}/issues/{n}",
                           "labels": [{"name": "stage:todo"}, {"name": "type:quick"}],
                           "comments": [], "blockedBy": {"nodes": [], "totalCount": 0}} for n in (1, 2)}
        self.started = []
        self.prs = []
        self.use(patch.object(ticket, "CACHE_DIR", str(self.root / "ticket-cache")))
        self.use(patch.object(ticket, "QUEUE_DIR", str(self.root / "queue")))
        self.use(patch.object(ticket, "load_config", return_value=cfg))
        self.use(patch.object(ticket, "fetch_issue", side_effect=lambda repo, n: self.issues[n]))
        self.use(patch.object(ticket, "gh_json", side_effect=lambda args, **_: self.prs if args[0] == "pr" else self.started))
        self.use(patch.object(ticket, "pull_guard_reasons", return_value=[]))
        self.use(patch.object(ticket, "text_blocker_reasons", return_value=[]))
        self.use(patch.object(ticket, "resolve_models", return_value=({"id": "test", "selection": {}}, {"id": "review"})))
        self.use(patch.object(ticket, "authed_login", return_value="fixture"))
        self.use(patch.object(ticket, "assemble_brief", return_value="fixture"))
        self.use(patch.object(ticket, "brief_prefix_sha", return_value="fixture"))
        self.use(patch.object(ticket, "cluster_stamp", return_value={"arm": None}))
        self.post = self.use(patch.object(ticket, "post_comment"))
        self.use(patch.object(ticket, "swap_stage"))
        self.use(patch.object(ticket, "build_start", side_effect=lambda cfg, t, a, issue: (
            f"ticket:{REPO}#{t['number']}:a{a}", ["fixture"], {"workspaceStrategy": {"type": "worktree", "baseRef": "main"}}
        )))

        def launch(*unused):
            self.assertTrue(claims.live(), "coordq called before the claim was written")
            return SimpleNamespace(returncode=0, stdout="queued #1", stderr="")

        self.launch = self.use(patch.object(ticket, "run", side_effect=launch))

    def start(self, ref, dry_run=False):
        ticket.cmd_start(SimpleNamespace(ref=ref, dry_run=dry_run, print_brief=False,
                                           force_text_blockers=False, alongside=False))

    def test_ticket_start_blocks_and_then_accepts_after_release(self):
        self.prepare_ticket_commands()
        self.start(FIRST, dry_run=True)
        self.assertFalse(self.journal_dir.exists())
        self.start(FIRST)
        held = claims.live()[0]["data"]
        self.assertEqual(held["files"], ["src/a.py", "src/b.py"])
        self.started.append(self.issues[1])
        self.prs.append({"number": 4, "body": "Refs #1", "files": [{"path": "src/a.py"}]})
        with self.assertRaisesRegex(claims.Refused, "held by ticket:shyamsivakumar/mac-ops#1:a1"):
            self.start(SECOND)
        self.assertEqual(self.launch.call_count, 1)
        claims.release(held["claim_id"])
        self.start(SECOND)
        self.assertEqual(self.launch.call_count, 2)

    def test_ticket_start_accepts_at_lease_expiry(self):
        self.prepare_ticket_commands()
        with patch.object(claims.time, "time", return_value=1767225599) as clock:
            first = self.acquire(seconds=2)
            self.started.append(self.issues[1])
            with self.assertRaisesRegex(claims.Refused, "held by builder-one"):
                self.start(SECOND)
            clock.return_value = first["expires_at"]
            self.start(SECOND)
            self.assertEqual([row["ticket"] for row in claims.live()], [2])

    def test_failed_prelaunch_comment_releases_but_uncertain_submit_keeps_lease(self):
        self.prepare_ticket_commands()
        self.post.side_effect = ticket.GhError("offline", "fixture comment failed")
        with self.assertRaises(ticket.GhError):
            self.start(FIRST)
        self.launch.assert_not_called()
        self.assertEqual(claims.live(), [])
        self.post.side_effect = None
        self.launch.side_effect = subprocess.TimeoutExpired("fixture", 1)
        with self.assertRaises(SystemExit):
            self.start(SECOND)
        self.assertIn("timed out", self.log.getvalue())
        self.assertEqual([row["ticket"] for row in claims.live()], [2])

    def test_unreadable_corrupt_or_unwritable_journal_prevents_launch(self):
        self.prepare_ticket_commands()
        self.journal_dir.write_text("not a directory")
        with self.assertRaisesRegex(claims.Refused, "cannot read claims journal"):
            self.start(FIRST)
        self.journal_dir.unlink()
        self.journal_dir.mkdir()
        unreadable = Path(journal.journal_path(journal.time.time()))
        unreadable.mkdir()
        with self.assertRaisesRegex(claims.Refused, "cannot read claims journal"):
            self.start(FIRST)
        unreadable.rmdir()
        unreadable.write_text('{"event":"claim"')
        with self.assertRaisesRegex(claims.Refused, "cannot read claims journal"):
            self.start(FIRST)
        unreadable.unlink()
        with patch.object(claims, "emit", return_value=None):
            with self.assertRaisesRegex(claims.Refused, "cannot write claims journal"):
                self.start(FIRST)
        self.launch.assert_not_called()
        self.post.assert_not_called()

    def test_terminal_commands_release_exact_ticket(self):
        self.prepare_ticket_commands()
        self.start(FIRST)
        other = self.acquire(SECOND, ("independent.py",))
        head = "a" * 40
        close = SimpleNamespace(ref=FIRST, pr=9, head=head, gate_thread="fixture")
        pull = {"state": "MERGED", "headRefOid": head, "body": "Refs #1",
                "mergeCommit": {"oid": "b" * 40}, "baseRefName": "main"}
        checklist = SimpleNamespace(run_check=Mock(return_value={"items": []}), blocking=Mock(return_value=[]))
        with patch.object(ticket, "gh_json", return_value=pull), patch.object(ticket, "t3_call", return_value={
            "items": [{"type": "assistant_message", "text": f"CHECK: PASS {head}\nPROVIDES: PASS {head}\nVERDICT: PASS"}]
        }), patch.object(ticket, "close_check_module", return_value=checklist), patch.object(ticket, "gh"):
            ticket.cmd_close(close)
        self.assertEqual([row["data"]["claim_id"] for row in claims.live()], [other["claim_id"]])
        with patch.object(ticket, "gh"):
            ticket.cmd_abandon(SimpleNamespace(ref=SECOND, reason="fixture"))
        self.assertEqual(claims.live(), [])
        self.assertEqual(claims.audit(SECOND)[-1]["data"]["action"], "release")
