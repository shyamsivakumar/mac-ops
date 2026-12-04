"""Empirical proof tests for #1388: product-repo close scope & transient close retries."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = str(ROOT / "coordinator/bin")
OVERNIGHT = str(ROOT / "coordinator/overnight")
for p in (BIN, OVERNIGHT):
    if p not in sys.path:
        sys.path.insert(0, p)

import close_check  # noqa: E402
import lane_driver  # noqa: E402


def _load_ticket():
    path = ROOT / "coordinator/bin/ticket"
    loader = importlib.machinery.SourceFileLoader("ticket_mod_1388", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ticket_mod = _load_ticket()


class LaneCloseProductScopeProofTest(unittest.TestCase):
    def test_product_repo_companion_and_evidence_files_pass_run_check_without_cost_lookup(self):
        head = "a" * 40
        merge = "b" * 40
        repo = "shyamsivakumar/alpha-agent"
        pull = {
            "state": "MERGED",
            "headRefOid": head,
            "body": f"Refs #530\nBuilder check: PASS {head}\n",
            "mergeCommit": {"oid": merge},
            "title": "AT-94: channel learning",
            "changedFiles": 3,
        }
        issue_doc = {
            "title": "AT-94 · channel learning",
            "body": "## Scope\nIn:\n- `bot1/src/learn.ts`\n\nOut:\n- `bot1/src/live_exec.ts`\n",
        }
        pr_files = [
            {"filename": "bot1/src/learn.ts"},
            {"filename": "evidence/AT-94/channel-learning-proof.cjs"},
            {"filename": "web/package.json"},
        ]

        def fake_gh(args, timeout=close_check.GH_TIMEOUT):
            if args[:2] == ["pr", "view"]:
                return pull
            if args[:2] == ["issue", "view"]:
                return issue_doc
            if args[0] == "api" and "/pulls/602/files" in args[1]:
                return pr_files
            raise AssertionError(f"unexpected gh_json call: {args}")

        with patch.object(close_check, "gh_json", side_effect=fake_gh), \
             patch.object(close_check, "report_state", side_effect=AssertionError("must not query MO-1068 cost report outside mac-ops")):
            result = close_check.run_check(repo, 602, 530)

        self.assertEqual(close_check.blocking(result["items"]), [])
        scope_item = next(i for i in result["items"] if i["item"] == "scope")
        self.assertEqual(scope_item["status"], close_check.PASS)
        self.assertIn("evidence/AT-94/channel-learning-proof.cjs", scope_item["detail"])

    def test_product_repo_explicit_exclusion_and_missing_builder_check_and_unreadable_diff_still_fail(self):
        head = "c" * 40
        merge = "d" * 40
        repo = "shyamsivakumar/alpha-agent"
        issue_doc = {
            "title": "AT-95 · channel fix",
            "body": "## Scope\nIn:\n- `bot1/src/learn.ts`\n\nOut:\n- `bot1/src/live_exec.ts`\n",
        }
        # 1. Explicit Out: exclusion blocks close
        pull_ok = {
            "state": "MERGED",
            "headRefOid": head,
            "body": f"Refs #531\nBuilder check: PASS {head}\n",
            "mergeCommit": {"oid": merge},
            "title": "AT-95",
            "changedFiles": 2,
        }

        def gh_excluded(args, timeout=close_check.GH_TIMEOUT):
            if args[:2] == ["pr", "view"]:
                return pull_ok
            if args[:2] == ["issue", "view"]:
                return issue_doc
            return [{"filename": "bot1/src/learn.ts"}, {"filename": "bot1/src/live_exec.ts"}]

        with patch.object(close_check, "gh_json", side_effect=gh_excluded):
            res = close_check.run_check(repo, 603, 531)
        blocked = close_check.blocking(res["items"])
        self.assertEqual([b["item"] for b in blocked], ["scope"])
        self.assertIn("bot1/src/live_exec.ts", blocked[0]["detail"])

        # 2. Missing Builder check line still blocks close
        pull_no_check = dict(pull_ok, body="Refs #531\n", changedFiles=1)

        def gh_no_check(args, timeout=close_check.GH_TIMEOUT):
            if args[:2] == ["pr", "view"]:
                return pull_no_check
            if args[:2] == ["issue", "view"]:
                return issue_doc
            return [{"filename": "bot1/src/learn.ts"}]

        with patch.object(close_check, "gh_json", side_effect=gh_no_check):
            res = close_check.run_check(repo, 603, 531)
        self.assertEqual([b["item"] for b in close_check.blocking(res["items"])], ["proof file"])

        # 3. Unreadable PR file list still blocks close
        def gh_file_err(args, timeout=close_check.GH_TIMEOUT):
            if args[:2] == ["pr", "view"]:
                return pull_ok
            if args[:2] == ["issue", "view"]:
                return issue_doc
            raise RuntimeError("gh api failed: 502 Bad Gateway")

        with patch.object(close_check, "gh_json", side_effect=gh_file_err):
            res = close_check.run_check(repo, 603, 531)
        blocked = close_check.blocking(res["items"])
        self.assertEqual([b["item"] for b in blocked], ["scope"])
        self.assertTrue(blocked[0].get("unknown"))

    def test_mac_ops_remains_strict_on_unlisted_files(self):
        head = "e" * 40
        merge = "f" * 40
        pull = {
            "state": "MERGED",
            "headRefOid": head,
            "body": f"Refs #1388\nBuilder check: PASS {head}\n",
            "mergeCommit": {"oid": merge},
            "title": "MO-1388 · strict check",
            "changedFiles": 2,
        }
        issue_doc = {
            "title": "MO-1388 · strict check",
            "body": "## Scope\nIn:\n- `coordinator/bin/close_check.py`\n",
        }

        def fake_gh(args, timeout=close_check.GH_TIMEOUT):
            if args[:2] == ["pr", "view"]:
                return pull
            if args[:2] == ["issue", "view"]:
                return issue_doc
            return [
                {"filename": "coordinator/bin/close_check.py"},
                {"filename": "coordinator/bin/unlisted.py"},
            ]

        def fake_reader(path, ref):
            if path == close_check.COST_REPORT:
                return "missing", None
            return close_check.proof_file.MISSING, None

        with patch.object(close_check, "gh_json", side_effect=fake_gh):
            res = close_check.run_check(close_check.MAC_OPS_REPO, 1399, 1388, reader=fake_reader)
        scope_item = next(i for i in res["items"] if i["item"] == "scope")
        self.assertEqual(scope_item["status"], close_check.FAIL)
        self.assertIn("coordinator/bin/unlisted.py", scope_item["detail"])

    def test_ticket_main_exits_2_on_refuse_and_1_on_gh_error(self):
        with patch.object(sys, "argv", ["ticket", "close", "shyamsivakumar/alpha-agent#530", "--pr", "602", "--head", "a" * 40, "--gate-thread", "mcp:t1"]), \
             patch.object(ticket_mod, "cmd_close", side_effect=ticket_mod.Refuse("checklist failed")):
            with self.assertRaises(SystemExit) as cm:
                ticket_mod.main()
            self.assertEqual(cm.exception.code, 2)

        with patch.object(sys, "argv", ["ticket", "close", "shyamsivakumar/alpha-agent#530", "--pr", "602", "--head", "a" * 40, "--gate-thread", "mcp:t1"]), \
             patch.object(ticket_mod, "cmd_close", side_effect=ticket_mod.GhError("rate-limit", "502")):
            with self.assertRaises(SystemExit) as cm:
                ticket_mod.main()
            self.assertEqual(cm.exception.code, 1)

    def test_close_after_merge_retries_transient_errors_and_locks_on_permanent_refusal(self):
        repo = "shyamsivakumar/alpha-agent"
        head = "1" * 40
        lkey = f"after-merge:{repo}#602:{head}"
        tkey = f"close-retries:{repo}#602:{head}"

        with patch.dict(lane_driver.CFG, {repo: {"key": "AT"}}):
            # 1. Transient exit 1 -> retries without locking or raising card, succeeds on attempt 2
            ledger = {}
            err1 = subprocess.CalledProcessError(1, ["ticket", "close"], stderr="gh failed (transient): 502")
            with patch.object(lane_driver, "after_merge", side_effect=[err1, None]), \
                 patch.object(lane_driver, "publish_decision") as pub, \
                 patch.object(lane_driver, "settle_ticket_threads"), \
                 patch.object(lane_driver, "fast_forward_main"):
                self.assertFalse(lane_driver.close_after_merge(repo, 602, head, 530, "mcp:g1", ledger))
                self.assertNotIn(lkey, ledger)
                self.assertEqual(ledger[tkey], 1)
                pub.assert_not_called()
                self.assertTrue(lane_driver.close_after_merge(repo, 602, head, 530, "mcp:g1", ledger))
                self.assertEqual(ledger[lkey], "closed")
                self.assertNotIn(tkey, ledger)

            # 2. TimeoutExpired exhausts CLOSE_TRANSIENT_RETRIES and then locks + raises card
            ledger_to = {}
            to_err = subprocess.TimeoutExpired(["ticket", "close"], 60)
            with patch.object(lane_driver, "after_merge", side_effect=to_err), \
                 patch.object(lane_driver, "publish_decision") as pub:
                for i in range(lane_driver.CLOSE_TRANSIENT_RETRIES - 1):
                    self.assertFalse(lane_driver.close_after_merge(repo, 602, head, 530, "mcp:g1", ledger_to))
                    self.assertNotIn(lkey, ledger_to)
                    self.assertEqual(ledger_to[tkey], i + 1)
                self.assertFalse(lane_driver.close_after_merge(repo, 602, head, 530, "mcp:g1", ledger_to))
                self.assertEqual(ledger_to[lkey], "close failed")
                self.assertNotIn(tkey, ledger_to)
                pub.assert_called_once()

            # 3. Permanent exit 2 or exit 1 'refused:' locks immediately without retrying
            for rc in (2, 1):
                ledger_ref = {}
                err_ref = subprocess.CalledProcessError(rc, ["ticket", "close"], stderr="refused: the close checklist failed")
                with patch.object(lane_driver, "after_merge", side_effect=err_ref), \
                     patch.object(lane_driver, "failed_checklist_lines", return_value=["scope: fail"]), \
                     patch.object(lane_driver, "publish_decision") as pub:
                    self.assertFalse(lane_driver.close_after_merge(repo, 602, head, 530, "mcp:g1", ledger_ref))
                    self.assertEqual(ledger_ref[lkey], "close failed")
                    self.assertNotIn(tkey, ledger_ref)
                    pub.assert_called_once()

            # 4. t3 call timeout (exit 2 with "t3 call " in stderr) is still treated as transient
            ledger_t3 = {}
            err_t3 = subprocess.CalledProcessError(2, ["ticket", "close"], stderr="refused: t3 call t3_thread_read timed out after 30s")
            with patch.object(lane_driver, "after_merge", side_effect=err_t3), \
                 patch.object(lane_driver, "publish_decision") as pub:
                self.assertFalse(lane_driver.close_after_merge(repo, 602, head, 530, "mcp:g1", ledger_t3))
                self.assertNotIn(lkey, ledger_t3)
                self.assertEqual(ledger_t3[tkey], 1)
                pub.assert_not_called()

    def test_round1_exclusions_case_and_unknown_retry(self):
        # 1. Explicit Out: exclusions for dotfiles, extensionless repo files, and backticked bare names fail closed
        for excluded_spec, changed in [
            ("Out: `.gitignore`", ".gitignore"),
            ("Out: Makefile", "Makefile"),
            ("Out: CODEOWNERS", "CODEOWNERS"),
            ("Out: `custom_bin`", "custom_bin"),
            ("Out: `bin/my file`", "bin/my file"),
            ("Out: `[id].tsx`", "[id].tsx"),
            ("Out: `web/src/pages/[id].tsx`", "web/src/pages/[id].tsx"),
            ("Out: `web/src/pages/[id]/`", "web/src/pages/[id]/page.tsx"),
            ("Out: Cargo.lock", "Cargo.lock"),
            ("Out: README", "README"),
            ("Out: custom_tool", "custom_tool"),
            ("Out: src/*.py", "src/extra.py"),
            ("Out: `web/pages/[id]/*.tsx`", "web/pages/[id]/profile.tsx"),
            ("Out: `none`", "none"),
        ]:
            body = f"## Scope\nIn: `src/main.py`\n{excluded_spec}\n"
            res = close_check.item_scope(body, ["src/main.py", changed], strict=False)
            self.assertEqual(res["status"], close_check.FAIL, f"{excluded_spec} allowed {changed}")
            self.assertIn(changed, res["detail"])
        for sibling_path in ("web/src/pages/home.tsx", "web/src/pages/i.tsx", "web/src/pages/d.tsx"):
            sibling = close_check.item_scope(
                "## Scope\nIn: `src/main.py`\nOut: `web/src/pages/[id].tsx`\n",
                ["src/main.py", sibling_path],
                strict=False,
            )
            self.assertEqual(sibling["status"], close_check.PASS, f"blocked sibling {sibling_path}: {sibling}")
        for strict_mode in (True, False):
            in_dir = "In: web/pages/\nOut: `web/pages/[id]/*.tsx`\n"
            self.assertEqual(close_check.item_scope(in_dir, ["web/pages/[id]/profile.tsx"], strict=strict_mode)["status"], close_check.FAIL)
            self.assertEqual(close_check.item_scope(in_dir, ["web/pages/i/profile.tsx"], strict=strict_mode)["status"], close_check.PASS)
        self.assertEqual(close_check.item_scope("In: n/\nOut: `n/a`\n", ["n/a"], strict=True)["status"], close_check.FAIL)
        self.assertEqual(close_check.item_scope("In: n/\nOut: `n/a`\n", ["n/b"], strict=True)["status"], close_check.PASS)
        self.assertEqual(close_check.item_scope("In: src/\nOut: `./docs`\n", ["docs/deploy.md"], strict=False)["status"], close_check.FAIL)
        self.assertEqual(close_check.item_scope("In: src/\nOut: `./docs`\n", ["web/docs/deploy.md"], strict=False)["status"], close_check.PASS)
        self.assertEqual(close_check.item_scope("In: src/\nOut: `./README.md`\n", ["README.md"], strict=False)["status"], close_check.FAIL)
        self.assertEqual(close_check.item_scope("In: src/\nOut: `./README.md`\n", ["web/README.md"], strict=False)["status"], close_check.PASS)
        self.assertEqual(close_check.item_scope("In: `src/main.py`\nOut: the `docs` directory\n", ["src/main.py", "docs/deploy.md"], strict=False)["status"], close_check.FAIL)
        self.assertEqual(close_check.item_scope("In: `src/main.py`\nOut: the `docs` directory\n", ["src/main.py", "docs-old/deploy.md"], strict=False)["status"], close_check.PASS)
        self.assertEqual(close_check.item_scope("In: `src/main.py`\nOut: .github\n", ["src/main.py", ".github/workflows/ci.yml"], strict=False)["status"], close_check.FAIL)

        # 2. Mixed-case shyamsivakumar/Mac-Ops keeps strict mac-ops scope, proof, and cost checks
        head = "e" * 40
        merge = "f" * 40
        pull = {
            "state": "MERGED",
            "headRefOid": head,
            "body": f"Refs #1388\nBuilder check: PASS {head}\n",
            "mergeCommit": {"oid": merge},
            "title": "MO-1388 · case check",
            "changedFiles": 2,
        }
        issue_doc = {"title": "MO-1388 · case check", "body": "## Scope\nIn: `coordinator/bin/close_check.py`\n"}

        def fake_gh(args, timeout=close_check.GH_TIMEOUT):
            if args[:2] == ["pr", "view"]:
                return pull
            if args[:2] == ["issue", "view"]:
                return issue_doc
            return [{"filename": "coordinator/bin/close_check.py"}, {"filename": "coordinator/bin/unlisted.py"}]

        def fake_reader(path, ref):
            return ("missing", None) if path == close_check.COST_REPORT else (close_check.proof_file.MISSING, None)

        with patch.object(close_check, "gh_json", side_effect=fake_gh):
            res = close_check.run_check("shyamsivakumar/Mac-Ops", 1399, 1388, reader=fake_reader)
        blocked_items = [b["item"] for b in close_check.blocking(res["items"])]
        self.assertIn("scope", blocked_items)
        self.assertIn("proof file", blocked_items)

        # 3. Unknown-only close check (e.g. GitHub 502 on PR files or cost report) exits 1 without comment/card
        cost_unknown = close_check.item_cost("", "unknown", "502 Bad Gateway")
        self.assertTrue(cost_unknown.get("unknown"))
        checks_unknown = close_check.item_checks(close_check.proof_file.UNREADABLE, None)
        self.assertTrue(checks_unknown.get("unknown"))
        args = type("Args", (), {
            "ref": "shyamsivakumar/alpha-agent#530",
            "pr": 602,
            "head": head,
            "gate_thread": "mcp:g1",
            "dry_run": False,
        })()
        passing_reply = f"PROVIDES: PASS {head}\nCHECK: PASS {head}\nVERDICT: PASS"
        for unknown_items in (
            [
                {"item": "scope", "status": close_check.FAIL, "required": True, "unknown": True,
                 "detail": "the pull request files could not be read: 502"},
                {"item": "proof file", "status": close_check.PASS, "required": True, "detail": "ok"},
                {"item": "checks", "status": close_check.SKIPPED, "required": False, "detail": "ok"},
                {"item": "cost note", "status": close_check.SKIPPED, "required": False, "detail": "ok"},
            ],
            [
                {"item": "scope", "status": close_check.PASS, "required": True, "detail": "ok"},
                {"item": "proof file", "status": close_check.PASS, "required": True, "detail": "ok"},
                {"item": "checks", "status": close_check.PASS, "required": True, "detail": "ok"},
                cost_unknown,
            ],
        ):
            with patch.object(ticket_mod, "gh_json", return_value={
                    "state": "MERGED", "headRefOid": head, "body": "Refs #530\n",
                    "mergeCommit": {"oid": merge}, "baseRefName": "main",
                 }), \
                 patch.object(ticket_mod, "t3_call", return_value={"items": [{"type": "assistant_message", "text": passing_reply}]}), \
                 patch.object(ticket_mod, "close_check_module", return_value=type("CC", (), {
                     "run_check": staticmethod(lambda *a, _u=unknown_items, **k: {"items": _u}),
                     "blocking": staticmethod(close_check.blocking),
                 })()), \
                 patch.object(ticket_mod.alarms, "route_update") as route_update, \
                 patch.object(ticket_mod, "gh") as gh_call:
                with self.assertRaises(SystemExit) as cm:
                    ticket_mod.cmd_close(args)
                self.assertEqual(cm.exception.code, 1)
                route_update.assert_not_called()
                gh_call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
