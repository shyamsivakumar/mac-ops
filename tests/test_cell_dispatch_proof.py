import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from tests.test_check_proof import BIN, ROOT, load

REPO = "shyamsivakumar/mac-ops"
POLICY = {
    "A": {"units": ["alpha"]},
    "B": {"units": ["beta"]},
    "C": {"units": ["gamma"]},
    "D": {"units": ["delta:coupled"]},
    "Independent": {"units": ["solo"]},
}
MODULES = {
    "alpha": "from beta import touch as beta\ndef touch(): beta()\n",
    "beta": "from alpha import touch as alpha\nfrom gamma import touch as gamma\ndef touch(): alpha(); gamma()\n",
    "gamma": "from beta import touch as beta\nfrom delta import coupled\ndef touch(): beta(); coupled()\n",
    "delta": "from gamma import touch\ndef coupled(): touch()\ndef free(): pass\n",
    "solo": "def touch(): pass\n",
}


class CellDispatchProof(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="cell-dispatch-")))
        self.bin = self.root / "coordinator/bin"
        self.bin.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True, timeout=10)
        for name, code in MODULES.items():
            (self.bin / f"{name}.py").write_text(code)
        (self.root / "scripts").mkdir()
        shutil.copyfile(ROOT / "scripts/design_matrix.py", self.root / "scripts/design_matrix.py")
        (self.root / "policy").mkdir()
        self.policy = self.root / "policy/fr_dp.json"
        self.policy.write_text(json.dumps(POLICY))
        self.queue = self.root / "queue"
        self.queue.mkdir()
        self.ticket = load(BIN / "ticket", "cell_dispatch_ticket")
        self.requests = []
        self.threads = {}
        self.issues = {}
        self.queued = []
        self.receipts = {}
        self.attempts = {}
        self.unlisted = set()
        self.cfg = {
            "repos": {REPO: {"key": "MO", "checkout": str(self.root), "projectId": "fixture"}},
            "template": [],
            "labels": {"stage": ["todo", "started"], "type": ["quick"], "priority": []},
        }
        self.stack.enter_context(patch.dict(os.environ, {
            "COORD_JOURNAL_DIR": str(self.root / "journal"), "COORD_INBOX_HOOK": "off", "ORB_DISPATCH": "",
        }))
        self.stack.enter_context(patch.multiple(
            self.ticket, CACHE_DIR=str(self.root / "cache"), QUEUE_DIR=str(self.queue),
        ))
        for name, stub in {
            "load_config": lambda: self.cfg,
            "fetch_issue": lambda repo, number: self.issues[number],
            "pull_guard_reasons": lambda *_: [],
            "gh_json": lambda args, **_: [] if args[0] == "pr" else [
                i for i in self.issues.values() if {"name": "stage:started"} in i["labels"]
            ],
            "resolve_models": lambda *_: ({"id": "fixture", "selection": {}}, {"id": "review"}),
            "authed_login": lambda: "fixture",
            "assemble_brief": lambda *_: "fixture",
            "cluster_stamp": lambda *_: {"arm": None},
            "default_branch": lambda _: "main",
            "brief_prefix_sha": lambda _: "fixture",
            "run": self.enqueue,
            "t3_call": self.read_threads,
            "post_comment": lambda *_: None,
            "swap_stage": lambda repo, n, old, new: self.issues[n].update(
                labels=[{"name": new}, {"name": "type:quick"}]
            ),
        }.items():
            self.stack.enter_context(patch.object(self.ticket, name, stub))
        self.stack.enter_context(patch.object(self.ticket.journal, "installation_receipt", return_value={}))

    def issue(self, number, *paths):
        scope = ", ".join(f"`{path}`" for path in paths)
        self.issues[number] = {
            "number": number, "state": "OPEN", "title": f"MO-{number} · Cell proof",
            "body": f"## Scope and non-goals\nIn:\n- {scope}\nOut: none\n",
            "url": f"https://github.com/{REPO}/issues/{number}", "comments": [],
            "labels": [{"name": "stage:todo"}, {"name": "type:quick"}],
            "blockedBy": {"nodes": [], "totalCount": 0},
        }

    def enqueue(self, command, timeout):
        args = json.loads(command[2])
        self.requests.append(args["clientRequestId"])
        self.queued.append({"args": args, "id": len(self.requests)})
        self.write_queue()
        return subprocess.CompletedProcess(command, 0, f"queued #{len(self.requests)}", "")

    def write_queue(self):
        path = self.queue / "queue.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"items": self.queued, "launchAttempts": self.attempts}))
        tmp.replace(path)

    def launch(self, number):
        selected = next(item for item in self.queued if f"#{number}:" in item["args"]["clientRequestId"])
        request = selected["args"]["clientRequestId"]
        thread = f"fixture-{number}"
        self.receipts[request] = thread
        (self.queue / "dispatch-receipts.json").write_text(json.dumps(self.receipts))
        self.threads[thread] = {"threadId": thread, "status": "running"}
        self.queued.remove(selected)
        self.write_queue()

    def read_threads(self, tool, args):
        self.assertEqual(tool, "t3_thread_list")
        return {"threads": [thread for key, thread in self.threads.items()
                            if key not in self.unlisted and thread["status"] in args["statuses"]]}

    def start(self, n, *, dry_run=False):
        self.ticket.cmd_start(argparse.Namespace(
            ref=f"{REPO}#{n}", dry_run=dry_run, print_brief=False, force_text_blockers=False, alongside=False,
        ))

    def refused(self, n, message, **kwargs):
        output = io.StringIO()
        with contextlib.redirect_stderr(output), self.assertRaises(SystemExit) as status:
            self.start(n, **kwargs)
        self.assertEqual(status.exception.code, 2)
        self.assertRegex(output.getvalue(), message)

    def test_same_cell_waits_through_queue_and_run_then_retries(self):
        self.issue(1, "coordinator/bin/alpha.py")
        self.issue(2, "coordinator/bin/beta.py")
        self.start(1)
        self.refused(2, r"overlaps #1 on coupled cell A x B")
        self.launch(1)
        self.threads["fixture-1"]["status"] = "waiting"
        self.refused(2, r"overlaps #1 on coupled cell A x B")
        self.assertEqual(self.requests, [f"ticket:{REPO}#1:a1"])
        self.threads["fixture-1"]["status"] = "idle"
        self.start(2)
        self.launch(2)
        self.assertEqual(self.threads["fixture-2"]["status"], "running")
        deferred = [row for row in self.ticket.journal.recent_rows() if row["event"] == "start_deferred"]
        self.assertEqual([row["data"]["overlaps"] for row in deferred], [
            [{"ref": 1, "path": "coupled cell A x B"}],
            [{"ref": 1, "path": "coupled cell A x B"}],
        ])
        print("cell proof: 2 deferrals on A x B (#1 queued, then waiting); #2 started after #1 ended")

    def test_different_cells_in_one_block_and_uncoupled_scope_can_run(self):
        self.issue(1, "coordinator/bin/alpha.py")
        self.issue(2, "coordinator/bin/delta.py::coupled")
        self.issue(3, "coordinator/bin/delta.py::free", "coordinator/bin/solo.py")
        self.start(1)
        self.launch(1)
        self.start(2)
        self.launch(2)
        self.start(3)
        self.launch(3)
        self.assertEqual([t["status"] for t in self.threads.values()], ["running"] * 3)
        print("cell proof: A x B and C x D in one block ran together; uncoupled scope also ran")

    def test_unlisted_accepted_launch_holds_cell_until_reconciled(self):
        self.issue(1, "coordinator/bin/alpha.py")
        self.issue(2, "coordinator/bin/beta.py")
        self.start(1)
        self.launch(1)
        request = self.requests[0]
        self.unlisted.add("fixture-1")
        self.attempts[request] = {"thread": "fixture-1"}
        self.write_queue()
        self.refused(2, r"overlaps #1 on coupled cell A x B")
        self.threads["fixture-1"]["status"] = "completed"
        self.attempts[request]["outcome"] = "completed"
        self.write_queue()
        self.start(2)
        self.assertEqual(self.requests, [f"ticket:{REPO}#1:a1", f"ticket:{REPO}#2:a1"])

    def test_exact_scope_survives_broad_file_claim_and_issue_edit(self):
        self.issue(1, "coordinator/bin/*notes*.py")
        self.issue(2, "coordinator/bin/beta.py")
        self.start(1)
        self.launch(1)
        claim = self.ticket.claims.live()[0]["data"]
        self.assertEqual(claim["files"], ["coordinator/bin"])
        self.ticket.claims.release(claim["claim_id"])
        self.issues[1]["body"] = self.issues[2]["body"]
        self.start(2)
        self.assertEqual(len(self.requests), 2)

    def test_root_directory_scope_maps_its_files_to_cells(self):
        self.issue(1, "coordinator/bin/beta.py")
        self.issue(2, "coordinator/")
        self.start(1)
        self.launch(1)
        self.ticket.claims.release(self.ticket.claims.live()[0]["data"]["claim_id"])
        self.refused(2, r"overlaps #1 on coupled cell A x B")

    def test_dry_run_checks_local_threads_without_touching_amp_or_cell_locks(self):
        self.issue(1, "coordinator/bin/alpha.py")
        self.issue(2, "coordinator/bin/delta.py::coupled")
        self.start(1)
        files = set(Path(self.ticket.CACHE_DIR).glob("cell-*.lock"))
        rows = list(self.ticket.journal.recent_rows())
        with patch.dict(os.environ, {"ORB_DISPATCH": "1"}), patch(
            "orb_bridge.with_orbs", side_effect=AssertionError("local start must not inspect Amp threads"),
        ), contextlib.redirect_stdout(io.StringIO()):
            self.start(2, dry_run=True)
        self.assertEqual(set(Path(self.ticket.CACHE_DIR).glob("cell-*.lock")), files)
        self.assertEqual(list(self.ticket.journal.recent_rows()), rows)
        self.assertEqual(len(self.requests), 1)

    def test_multiple_functions_map_to_their_cells(self):
        self.issue(1, "coordinator/bin/gamma.py")
        self.issue(2, "coordinator/bin/delta.py::free,coupled")
        self.start(1)
        self.launch(1)
        self.refused(2, r"overlaps #1 on coupled cell C x D")
        self.assertEqual(len(self.requests), 1)

    def test_unparseable_module_and_unmapped_job_refuse_without_enqueue(self):
        self.issue(1, "coordinator/bin/alpha.py")
        (self.bin / "beta.py").write_text("def broken(\n")
        self.refused(1, r"fr_dp:.*beta\.py")
        (self.bin / "beta.py").write_text(MODULES["beta"])
        self.policy.write_text(json.dumps({**POLICY, "MissingJob": {"units": ["solo:missing"]}}))
        self.refused(1, r"fr_dp:.*MissingJob.*solo:missing")
        self.assertEqual(self.requests, [])

    def test_rejected_submission_releases_cell(self):
        self.issue(1, "coordinator/bin/alpha.py")
        self.issue(2, "coordinator/bin/beta.py")
        with patch.object(self.ticket, "run", return_value=subprocess.CompletedProcess(
            ["coordq"], 2, "", "refused: fixture dispatch rejected the start",
        )), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.start(1)
        self.start(2)
        self.assertEqual(self.requests, [f"ticket:{REPO}#2:a1"])

    def test_parallel_start_checks_after_first_submission(self):
        self.issue(1, "coordinator/bin/alpha.py")
        self.issue(2, "coordinator/bin/beta.py")
        inside_submit = threading.Event()
        release_submit = threading.Event()

        def pause_first(command, timeout):
            if "#1:" in command[2]:
                inside_submit.set()
                if not release_submit.wait(10):
                    raise AssertionError("first start never released")
            return self.enqueue(command, timeout)

        shared_lock_held = threading.Event()
        flock = fcntl.flock

        def observe_flock(handle, flags):
            if (threading.current_thread().name == "cell-proof_1" and flags == fcntl.LOCK_EX
                    and not shared_lock_held.is_set()):
                if getattr(handle, "name", "").rsplit("/", 1)[-1].startswith("cell-"):
                    with self.assertRaises(BlockingIOError):
                        flock(handle, flags | fcntl.LOCK_NB)
                    shared_lock_held.set()
            flock(handle, flags)

        with patch.object(self.ticket, "run", pause_first), patch.object(fcntl, "flock", observe_flock):
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="cell-proof") as pool:
                first = pool.submit(self.start, 1)
                try:
                    self.assertTrue(inside_submit.wait(5))
                    second = pool.submit(self.refused, 2, r"overlaps #1 on coupled cell A x B")
                    self.assertTrue(shared_lock_held.wait(5), "second start never found a held cell lock")
                finally:
                    release_submit.set()
                first.result(timeout=10)
                second.result(timeout=10)
        self.assertEqual(self.requests, [f"ticket:{REPO}#1:a1"])


if __name__ == "__main__":
    unittest.main()
