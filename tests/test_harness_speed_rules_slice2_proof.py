"""Proof tests for Slice 2/2 of Shyam's 2026-12-01 harness speed rules (Refs #1378)."""
import argparse
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator" / "bin"))
import gate_bar  # noqa: E402

HEAD = "c" * 40


def _load_script(name, rel_path):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / rel_path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class HarnessSpeedRulesSlice2ProofTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        with patch.dict(os.environ, {"COORDQ_DIR": cls.tmp.name,
                                     "COORDINATOR_MODELS": str(ROOT / "coordinator/models.json")}):
            cls.q = _load_script("coordq_speed_s2", "coordinator/bin/coordq")
        cls.ticket = _load_script("ticket_speed_s2", "coordinator/bin/ticket")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        with self.q.Lock(True):
            queue = self.q.load()
            queue.pop("sizeStatuses", None)
            queue.pop("fixedHeads", None)
            queue["items"] = []
            self.q.save(queue)

    def test_gate_bar_documents_size_guidance_and_minor_only_pass(self):
        self.assertIn("Size guidance (Shyam, 2026-12-01)", gate_bar.GATE_BAR)
        self.assertIn("dependent chain of PRs", gate_bar.GATE_BAR)
        self.assertIn("New files under `web/` that change no existing behavior are never re-cut for size", gate_bar.GATE_BAR)
        self.assertIn("Keep paper-only rules, review holds, `mac-ops` strict size rules, and landing rules as they are", gate_bar.GATE_BAR)
        self.assertIn("A gate round with only minor findings passes", gate_bar.SEVERITY_BAR)

    def test_coordq_pr_size_and_gate_sizes_product_guidance_vs_mac_ops_strict(self):
        new_web = [
            {"filename": "web/src/Page.tsx", "status": "added", "additions": 300, "deletions": 0},
            {"filename": "web/src/Card.tsx", "status": "added", "additions": 120, "deletions": 0},
            {"filename": "evidence/AT-1/check-proof.md", "status": "added", "additions": 20, "deletions": 0},
        ]
        big_backend = [
            {"filename": f"src/mod_{i}.py", "status": "modified", "additions": 80, "deletions": 10, "patch": "@@"}
            for i in range(5)
        ]

        # Product repo: new web/ is "ok", large non-web is "over_cap" (never "recut")
        with patch.object(self.q, "gh_json", return_value=new_web):
            ev_web = self.q.pr_size("shyamsivakumar/alpha-agent", 701, {"labels": []})
            txt_web = self.q.gate_sizes("shyamsivakumar/alpha-agent", 701)
        self.assertEqual(ev_web["size"], "ok")
        self.assertTrue(ev_web["newWebOnly"])
        self.assertIn("guidance 150 lines, 3 files", txt_web)
        self.assertIn("never re-cut for size", txt_web)

        with patch.object(self.q, "gh_json", return_value=big_backend):
            ev_big = self.q.pr_size("shyamsivakumar/alpha-agent", 702, {"labels": []})
        self.assertEqual(ev_big["size"], "over_cap")
        self.assertFalse(ev_big["newWebOnly"])
        self.assertEqual(self.q.size_class(new_web, whole=False, strict=False), "ok")
        self.assertEqual(self.q.size_class(big_backend, whole=False, strict=False), "over_cap")

        # mac-ops stays strict: same 420-line new web/ PR is "recut" and posts failure status
        with patch.object(self.q, "gh_json", return_value=new_web):
            ev_mo = self.q.pr_size("shyamsivakumar/mac-ops", 703, {"labels": []})
            txt_mo = self.q.gate_sizes("shyamsivakumar/mac-ops", 703)
        self.assertEqual(ev_mo["size"], "recut")
        self.assertFalse(ev_mo["newWebOnly"])
        self.assertIn("caps 300 lines, 3 files", txt_mo)  # mac-ops strict cap is 300 counted lines (Shyam, 2026-12-02)
        self.assertNotIn("never re-cut for size", txt_mo)
        done = subprocess.CompletedProcess([], 0, json.dumps({"state": "failure", "context": "mac-ops/size"}), "")
        with patch.object(self.q.gh_gateway, "run", return_value=done):
            self.assertEqual(self.q.post_size_status("shyamsivakumar/mac-ops", HEAD, ev_mo), "failure")

    def test_coordq_cmd_fix_skips_minor_only_and_uses_single_round_prompt(self):
        repo = "shyamsivakumar/alpha-agent"
        receipts = Path(self.tmp.name) / "dispatch-receipts.json"
        receipts.write_text(json.dumps({f"gate:{repo}#88:{HEAD}": "gate-88"}))
        tickets = Path(self.tmp.name) / "tickets.json"
        tickets.write_text(json.dumps({"repos": {repo: {"key": "AT", "projectId": "proj-at"}}}))
        pr_json = json.dumps({"state": "open", "head": {"sha": HEAD, "ref": "builder/feat"}, "body": ""})
        fake_gh = type("R", (), {"returncode": 0, "stdout": pr_json, "stderr": ""})()

        # Minor-only gate round with CHECK: PASS is refused by cmd_fix (no fixer needed)
        minor_block = json.dumps({"verdict": "FAIL", "findings": [
            {"id": "F1", "severity": "minor", "bar_clause": "style", "path": "a.py", "line": 1, "text": "nit", "fixed_when": "n/a"}
        ]})
        minor_reply = f"```json\n{minor_block}\n```\nCHECK: PASS {HEAD}\nVERDICT: FAIL"
        gate_minor = json.dumps({"items": [{"type": "assistant_message", "text": minor_reply}]})
        with patch.object(self.q, "TICKETS_CONFIG", str(tickets)), \
             patch.object(self.q.gh_gateway, "run", return_value=fake_gh), \
             patch.object(self.q, "call", return_value=(0, gate_minor)):
            with self.assertRaises(SystemExit) as ctx:
                self.q.cmd_fix(argparse.Namespace(ref=f"{repo}#88"))
        self.assertNotEqual(ctx.exception.code, 0)

        # Major finding launches 1-round fixer instructing to skip minors
        gate_major = json.dumps({"items": [{"type": "assistant_message", "text": "Major: real bug\nVERDICT: FAIL"}]})
        fixer = {"selection": {"instanceId": "codex", "model": "gpt-5.4"}}
        with patch.object(self.q, "TICKETS_CONFIG", str(tickets)), \
             patch.object(self.q.gh_gateway, "run", return_value=fake_gh), \
             patch.object(self.q, "call", return_value=(0, gate_major)), \
             patch.object(self.q.model_list, "first_available", return_value=fixer), \
             redirect_stdout(io.StringIO()):
            self.q.cmd_fix(argparse.Namespace(ref=f"{repo}#88"))
        msg = self.q.load()["items"][-1]["args"]["message"]
        self.assertIn("skip minors", msg)
        self.assertIn("Push fixes in this single round", msg)

    def test_ticket_check_body_and_cmd_size_product_guidance_vs_mac_ops_strict(self):
        cfg = {
            "limits": {"maxCodeLines": 150, "maxCodeFiles": 3},
            "repos": {
                "shyamsivakumar/alpha-agent": {"key": "AT"},
                "shyamsivakumar/mac-ops": {"key": "MO"},
            },
        }
        large_body = (
            "Size: 320 code lines\n"
            "## Scope\nIn:\n- `a.py`\n- `b.py`\n- `c.py`\n- `d.py`\n"
            "Proof command: `echo ok`\n"
        )
        with patch.object(self.ticket, "template_status", return_value={}):
            # Product repo allows > 150 lines and > 3 files
            self.assertIsNone(self.ticket.check_body(cfg, large_body, [], repo="shyamsivakumar/alpha-agent"))
            # mac-ops and default (repo=None) stay strict
            self.assertIn("cap is 3", self.ticket.check_body(cfg, large_body, [], repo="shyamsivakumar/mac-ops"))
            self.assertIn("cap is 3", self.ticket.check_body(cfg, large_body, []))

        new_web = [
            {"filename": "web/src/View.tsx", "status": "added", "additions": 220, "deletions": 0},
            {"filename": "web/src/Row.tsx", "status": "added", "additions": 140, "deletions": 0},
        ]
        big_backend = [
            {"filename": f"src/m{i}.py", "status": "modified", "additions": 60, "deletions": 5}
            for i in range(4)
        ]
        edited_test = [*new_web, {"filename": "tests/test_existing.py", "status": "modified", "additions": 2, "deletions": 1}]

        # Product repo: new web/ passes with exemption; large backend passes with guidance; edited test still fails
        buf = io.StringIO()
        with patch.object(self.ticket, "load_config", return_value=cfg), \
             patch.object(self.ticket, "diff_files", return_value=new_web), \
             redirect_stdout(buf):
            self.ticket.cmd_size(SimpleNamespace(base="origin/main", repo="shyamsivakumar/alpha-agent", issue=501))
        self.assertIn("new-web-only exemption", buf.getvalue())

        buf = io.StringIO()
        with patch.object(self.ticket, "load_config", return_value=cfg), \
             patch.object(self.ticket, "diff_files", return_value=big_backend), \
             redirect_stdout(buf):
            self.ticket.cmd_size(SimpleNamespace(base="origin/main", repo="shyamsivakumar/alpha-agent", issue=502))
        self.assertIn("size guidance:", buf.getvalue())

        with patch.object(self.ticket, "load_config", return_value=cfg), \
             patch.object(self.ticket, "diff_files", return_value=edited_test), \
             patch.object(self.ticket, "ticket_scope_files", return_value=set()), \
             redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                self.ticket.cmd_size(SimpleNamespace(base="origin/main", repo="shyamsivakumar/alpha-agent", issue=503))
        self.assertEqual(ctx.exception.code, 1)

        # mac-ops: same oversized new web/ PR still fails strictly
        with patch.object(self.ticket, "load_config", return_value=cfg), \
             patch.object(self.ticket, "diff_files", return_value=new_web), \
             redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx_mo:
                self.ticket.cmd_size(SimpleNamespace(base="origin/main", repo="shyamsivakumar/mac-ops", issue=1378))
        self.assertEqual(ctx_mo.exception.code, 1)

        # F1: omitting --repo infers target repo from git origin remote (product passes with TNR key; mac-ops fails)
        cfg_tnr = {**cfg, "repos": {**cfg["repos"], "shyamsivakumar/tunerise": {"key": "TNR"}}}
        buf = io.StringIO()
        with patch.object(self.ticket, "load_config", return_value=cfg_tnr), \
             patch.object(self.ticket.subprocess, "check_output", return_value="https://github.com/shyamsivakumar/tunerise.git\n"), \
             patch.object(self.ticket, "diff_files", return_value=new_web), \
             redirect_stdout(buf):
            self.ticket.cmd_size(SimpleNamespace(base="origin/main", repo=None, issue=42))
        self.assertIn("new-web-only exemption", buf.getvalue())
        self.assertIn("evidence/TNR-42/check-proof.md", buf.getvalue())

        with patch.object(self.ticket, "load_config", return_value=cfg_tnr), \
             patch.object(self.ticket.subprocess, "check_output", return_value="git@github.com:shyamsivakumar/mac-ops.git\n"), \
             patch.object(self.ticket, "diff_files", return_value=new_web), \
             redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx_infer_mo:
                self.ticket.cmd_size(SimpleNamespace(base="origin/main", repo=None, issue=42))
        self.assertEqual(ctx_infer_mo.exception.code, 1)

        # F1: generated builder brief carries the repo in Size check and documents product size guidance
        t_prod = {
            "repo": "shyamsivakumar/tunerise", "number": 42, "url": "https://github.com/shyamsivakumar/tunerise/issues/42",
            "body": "Body", "type": "feature", "key": "TNR-42", "title": "TNR-42 · ui", "priority": None,
            "builderSelection": {"instanceId": "codex", "model": "gpt-5.4"}, "labels": [],
        }
        with patch.object(self.ticket, "brief_reviewer", return_value="codex/gpt-6.2-astra"), \
             patch.object(self.ticket, "bar_visible", return_value=False), \
             patch.object(self.ticket, "coordinator_decisions", return_value=[]), \
             patch.object(self.ticket, "short_context_active", return_value=False):
            brief = self.ticket.assemble_brief(cfg_tnr, t_prod, "ticket:shyamsivakumar/tunerise#42:a1", {})
        self.assertIn("`ticket size --repo shyamsivakumar/tunerise --issue 42`", brief)
        self.assertIn("For product repositories, 150 lines / 3 files is guidance", brief)

        # F3: oversized product ticket emits advisory size guidance note
        note = self.ticket.size_guidance_note(cfg, large_body, [], repo="shyamsivakumar/alpha-agent")
        self.assertIsNotNone(note)
        self.assertIn("size guidance (shyamsivakumar/alpha-agent)", note)
        self.assertIsNone(self.ticket.size_guidance_note(cfg, large_body, [], repo="shyamsivakumar/mac-ops"))

    def test_ticket_cmd_gate_paginates_files_before_web_exemption(self):
        # F2: page 1 has 100 new web/ files, page 2 modifies src/worker.py -> must NOT claim web/ exemption
        page1 = [{"filename": f"web/src/C{i}.tsx", "status": "added", "additions": 5, "deletions": 0} for i in range(100)]
        page2 = [{"filename": "src/worker.py", "status": "modified", "additions": 3, "deletions": 1}]
        cfg = {
            "limits": {"maxCodeLines": 150, "maxCodeFiles": 3},
            "repos": {"shyamsivakumar/tunerise": {"key": "TNR", "projectId": "proj-tnr"}},
        }
        pull = {
            "number": 9, "state": "OPEN", "isDraft": False, "baseRefName": "main",
            "headRefOid": HEAD, "body": f"Refs #42\nBuilder check: PASS {HEAD}",
            "changedFiles": 101,
        }
        issue = {"number": 42, "title": "TNR-42 · ui", "body": "Body", "labels": []}
        gh_calls = []

        def fake_gh_json(args, **_kw):
            gh_calls.append(args)
            if args and "pulls/9/files" in args[-1]:
                return [page1, page2]
            return []

        buf = io.StringIO()
        with patch.object(self.ticket, "load_config", return_value=cfg), \
             patch.object(self.ticket, "fetch_pull", return_value=pull), \
             patch.object(self.ticket, "refs_issue", return_value=42), \
             patch.object(self.ticket, "fetch_issue", return_value=issue), \
             patch.object(self.ticket, "builder_models", return_value=([], False)), \
             patch.object(self.ticket, "authed_login", return_value="bot"), \
             patch.object(self.ticket, "gate_reviewer", return_value={"selection": {"instanceId": "codex", "model": "gpt-6.2-astra"}}), \
             patch.object(self.ticket, "check_publisher", return_value="builder"), \
             patch.object(self.ticket, "ascend_repo", return_value=False), \
             patch.object(self.ticket, "prompt_hold", return_value=False), \
             patch.object(self.ticket, "gh_json", side_effect=fake_gh_json), \
             patch("proof_file.fetch", return_value=("missing", None)), \
             redirect_stdout(buf):
            self.ticket.cmd_gate(SimpleNamespace(ref="shyamsivakumar/tunerise#9", pre_pr=False, print_model=False, print_brief=True, dry_run=False))
        files_call = next(c for c in gh_calls if "pulls/9/files" in c[-1])
        self.assertIn("--paginate", files_call)
        self.assertIn("--slurp", files_call)
        self.assertIn("runtime 503 code lines in 101 code files", buf.getvalue())  # new lines only: the fixture's deleted line is not charged
        self.assertNotIn("New files under web/ (no existing behavior changed): never re-cut for size.", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
