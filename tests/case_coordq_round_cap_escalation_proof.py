import argparse
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
COORDQ_PATH = ROOT / "coordinator" / "bin" / "coordq"
AGENT_RULES_PATH = ROOT / "coordinator" / "config" / "AGENT-RULES.md"


def load_coordq():
    loader = importlib.machinery.SourceFileLoader("coordq_roundcap_proof_mod", str(COORDQ_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class _Run:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class TestCoordqRoundCapEscalation(unittest.TestCase):
    def setUp(self):
        self.coordq = load_coordq()
        self.repo = "shyamsivakumar/alpha-agent"
        self.head = "3fdf9ac0" + "0" * 32
        self.head_b = "47773103" + "0" * 32
        self.config = {"repos": {self.repo: {"key": "AT", "projectId": "fixture"}}}

    def _pr(self, number=590, labels=(), head=None):
        return {
            "draft": False,
            "state": "open",
            "number": number,
            "head": {"sha": head or self.head},
            "base": {"ref": "main"},
            "title": "AT-139 account hold fix",
            "body": f"Builder check: PASS {head or self.head}\n",
            "changed_files": 1,
            "labels": [{"name": name} for name in labels],
        }

    def _run_candidates(self, pr, ledger, run_stub, *, only=None, queue_data=None, cached_login=None):
        cfg = {**self.config, "only": only} if only is not None else self.config
        with tempfile.TemporaryDirectory() as scratch, \
             patch.object(self.coordq, "DIR", scratch), \
             patch.object(self.coordq.gh_gateway, "run", run_stub), \
             patch.object(self.coordq, "gate_proof", return_value=("none", "", "path")), \
             patch.object(self.coordq, "gate_prompt_state", return_value=self.coordq.prompt_paths.CLEAR), \
             patch.object(self.coordq, "backstop_model", return_value={"instanceId": "fixture", "model": "m"}), \
             patch.object(self.coordq, "gate_args", return_value={}), \
             contextlib.redirect_stderr(io.StringIO()) as errors:
            if queue_data is not None:
                pathlib.Path(scratch, "queue.json").write_text(json.dumps(queue_data))
            if cached_login is not None:
                pathlib.Path(scratch, "gh-login").write_text(cached_login)
            found = list(self.coordq.gate_candidates(cfg, ledger))
        return found, errors.getvalue()

    def test_keep_fixing_label_waives_cap_on_full_and_targeted_scans_with_no_comment_read(self):
        pr = self._pr(590, labels=("gate:keep-fixing",))
        endpoints = []

        def run_stub(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            endpoints.append(ep)
            if ep == f"repos/{self.repo}/pulls?state=open&per_page=100":
                return _Run(json.dumps([[pr]]))
            if ep == f"repos/{self.repo}/pulls/590":
                return _Run(json.dumps(pr))
            if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                return _Run("[[]]")
            raise AssertionError(f"unexpected endpoint read: {ep}")

        self.assertTrue(self.coordq.cap_waived(pr))
        self.assertFalse(self.coordq.cap_waived(self._pr(590)))
        self.assertFalse(self.coordq.cap_waived({"labels": ["bad", None]}))
        self.assertFalse(self.coordq.cap_waived({"labels": True}))
        self.assertFalse(self.coordq.cap_waived("not-a-dict"))

        ledger = {f"rounds:{self.repo}#590": {"count": 4, "head": "a" * 40}}
        found_full, _ = self._run_candidates(pr, ledger, run_stub, only=None)
        self.assertEqual([e["kind"] for e in found_full], ["candidate"])
        self.assertFalse(any("/comments" in ep for ep in endpoints))

        endpoints.clear()
        found_only, _ = self._run_candidates(pr, ledger, run_stub, only=(self.repo, 590))
        self.assertEqual([e["kind"] for e in found_only], ["candidate"])
        self.assertFalse(any("/comments" in ep for ep in endpoints))

    def test_full_scan_without_label_makes_no_comment_reads(self):
        pr = self._pr(590)
        pr_scalar_labels = {**self._pr(591), "labels": True}

        def run_stub(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            if ep == f"repos/{self.repo}/pulls?state=open&per_page=100":
                return _Run(json.dumps([[pr, pr_scalar_labels]]))
            raise AssertionError(f"full scan must not read {ep} for a capped PR")

        ledger = {
            f"rounds:{self.repo}#590": {"count": 3, "head": "a" * 40},
            f"rounds:{self.repo}#591": {"count": 3, "head": "b" * 40},
        }
        found, errors = self._run_candidates(pr, ledger, run_stub, only=None)
        self.assertEqual([e["kind"] for e in found], ["skip", "skip"])
        self.assertEqual([e["reason"] for e in found], ["at the gate round cap", "at the gate round cap"])
        self.assertIn("at the gate round cap, no gate queued", errors)

    def test_targeted_pr_accepts_one_extra_round_per_escalation_comment_and_binds_head(self):
        pr_a = self._pr(590, head=self.head)
        pr_b = self._pr(590, head=self.head_b)
        one_comment = [{
            "id": 101,
            "user": {"login": "shyamsivakumar"},
            "body": (
                "Coordinator escalation decision (2026-12-01): no re-cut. "
                "One more gate on the current head is approved."
            ),
        }]
        two_comments = one_comment + [{
            "id": 202,
            "user": {"login": "shyamsivakumar"},
            "body": "\n\n**Coordinator escalation decision** (2026-12-01): extra gate approved.",
        }]

        for rounds, comments, expected_kind, expected_grant in (
            (3, one_comment, "candidate", f"{self.repo}#590:101"),
            (4, one_comment, "skip", None),
            (10, one_comment, "skip", None),
            (4, two_comments, "candidate", f"{self.repo}#590:101"),
            (5, two_comments, "skip", None),
        ):
            comment_reads = []

            def run_stub(argv, _comments=comments, _reads=comment_reads, **kwargs):
                if argv[:3] == ["gh", "api", "user"]:
                    return _Run("shyamsivakumar\n")
                ep = argv[-1]
                if ep == f"repos/{self.repo}/pulls/590":
                    return _Run(json.dumps(pr_a))
                if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                    _reads.append(ep)
                    return _Run(json.dumps([_comments]))
                if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                    return _Run("[[]]")
                raise AssertionError(f"unexpected endpoint: {ep}")

            ledger = {f"rounds:{self.repo}#590": {"count": rounds, "head": "a" * 40}}
            found, _ = self._run_candidates(pr_a, ledger, run_stub, only=(self.repo, 590))
            self.assertEqual([e["kind"] for e in found], [expected_kind], f"rounds={rounds}")
            self.assertEqual(found[0].get("escalationGrant"), expected_grant)
            self.assertEqual(len(comment_reads), 1)

        # Once comment 101 is bound to head A, head B pushed before the lane records failure is blocked,
        # while a retry of head A reuses its own reservation.
        grants_q = {"next": 1, "items": [], "gatedHeads": {}, "escalationGrants": {f"{self.repo}#590:101": self.head}}

        def run_head(pr_obj):
            def _stub(argv, **kwargs):
                if argv[:3] == ["gh", "api", "user"]:
                    return _Run("shyamsivakumar\n")
                ep = argv[-1]
                if ep == f"repos/{self.repo}/pulls/590":
                    return _Run(json.dumps(pr_obj))
                if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                    return _Run(json.dumps([one_comment]))
                if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                    return _Run("[[]]")
                raise AssertionError(f"unexpected endpoint: {ep}")
            return _stub

        ledger3 = {f"rounds:{self.repo}#590": {"count": 3, "head": "a" * 40}}
        found_b, _ = self._run_candidates(pr_b, ledger3, run_head(pr_b), only=(self.repo, 590), queue_data=grants_q)
        self.assertEqual([e["kind"] for e in found_b], ["skip"])
        self.assertEqual(found_b[0]["reason"], "at the gate round cap")

        found_a_retry, _ = self._run_candidates(pr_a, ledger3, run_head(pr_a), only=(self.repo, 590), queue_data=grants_q)
        self.assertEqual([e["kind"] for e in found_a_retry], ["candidate"])
        self.assertEqual(found_a_retry[0].get("escalationGrant"), f"{self.repo}#590:101")

    def test_cmd_gatekeep_records_escalation_grant_and_blocks_second_head(self):
        pr_a = self._pr(590, head=self.head)
        pr_b = self._pr(590, head=self.head_b)
        comment = [{"id": 777, "user": {"login": "shyamsivakumar"},
                    "body": "Coordinator escalation decision (2026-12-01): one more gate approved."}]
        active_pr = [pr_a]

        def run_stub(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            if ep == f"repos/{self.repo}/pulls/590":
                return _Run(json.dumps(active_pr[0]))
            if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                return _Run(json.dumps([comment]))
            if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                return _Run("[[]]")
            raise AssertionError(f"unexpected endpoint: {ep}")

        with tempfile.TemporaryDirectory() as scratch, \
             patch.object(self.coordq, "DIR", scratch), \
             patch.object(self.coordq, "LANE_LEDGER", str(pathlib.Path(scratch) / "lanes-ledger.json")), \
             patch.object(self.coordq.gh_gateway, "run", run_stub), \
             patch.object(self.coordq.gh_gateway, "remaining_or_none", return_value=None), \
             patch.object(self.coordq, "gate_proof", return_value=("none", "", "path")), \
             patch.object(self.coordq, "gate_prompt_state", return_value=self.coordq.prompt_paths.CLEAR), \
             patch.object(self.coordq, "backstop_model", return_value={"instanceId": "fixture", "model": "m"}), \
             patch.object(self.coordq, "gate_args", return_value={"title": "gate", "modelSelection": {"instanceId": "fixture", "model": "m"}, "message": "m"}), \
             patch.object(self.coordq, "post_size_status", return_value=None), \
             patch.object(self.coordq, "prereview_gate", return_value=True), \
             patch.object(self.coordq.journal, "emit", return_value=None), \
             contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(io.StringIO()):
            pathlib.Path(scratch, "lanes-ledger.json").write_text(json.dumps({f"rounds:{self.repo}#590": {"count": 3}}))
            cfg_path = pathlib.Path(scratch, "cfg.json")
            cfg_path.write_text(json.dumps(self.config))
            self.coordq.cmd_gatekeep(argparse.Namespace(config=str(cfg_path), dry_run=False, pr=f"{self.repo}#590"))
            q1 = json.loads(pathlib.Path(scratch, "queue.json").read_text())
            self.assertEqual(len(q1["items"]), 1)
            self.assertEqual(q1["escalationGrants"][f"{self.repo}#590:777"], self.head)

            # Head B pushed before the lane records failure must not reuse comment 777.
            active_pr[0] = pr_b
            self.coordq.cmd_gatekeep(argparse.Namespace(config=str(cfg_path), dry_run=False, pr=f"{self.repo}#590"))
            q2 = json.loads(pathlib.Path(scratch, "queue.json").read_text())
            self.assertEqual(len(q2["items"]), 1)

    def test_stale_cached_login_cannot_authorize_after_account_switch(self):
        pr = self._pr(590)
        old_owner_comment = [{"id": 101, "user": {"login": "old-account"},
                              "body": "Coordinator escalation decision (2026-12-01): one more gate."}]
        new_owner_comment = [{"id": 102, "user": {"login": "new-account"},
                              "body": "Coordinator escalation decision (2026-12-01): one more gate."}]
        ledger = {f"rounds:{self.repo}#590": {"count": 3, "head": "a" * 40}}

        for comments, expected in ((old_owner_comment, "skip"), (new_owner_comment, "candidate")):
            def run_stub(argv, _comments=comments, **kwargs):
                if argv[:3] == ["gh", "api", "user"]:
                    return _Run("new-account\n")
                ep = argv[-1]
                if ep == f"repos/{self.repo}/pulls/590":
                    return _Run(json.dumps(pr))
                if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                    return _Run(json.dumps([_comments]))
                if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                    return _Run("[[]]")
                raise AssertionError(f"unexpected endpoint: {ep}")

            found, _ = self._run_candidates(pr, ledger, run_stub, only=(self.repo, 590), cached_login="old-account\n")
            self.assertEqual([e["kind"] for e in found], [expected])

    def test_escalation_matcher_rejects_headings_questions_denials_indented_and_fenced_code(self):
        bad_comments = [
            {"id": 1, "user": {"login": "someone-else"}, "body": "Coordinator escalation decision (2026-12-01): one more gate."},
            {"id": 2, "user": {"login": "shyamsivakumar"}, "body": "> Coordinator escalation decision (2026-12-01): one more gate."},
            {"id": 3, "user": {"login": "shyamsivakumar"}, "body": "Note: see Coordinator escalation decision: one more gate."},
            {"id": 4, "user": {"login": "shyamsivakumar"}, "body": "Example:\n```\nCoordinator escalation decision (2026-12-01): one more gate\n```"},
            {"id": 5, "user": {"login": "shyamsivakumar"}, "body": "    Coordinator escalation decision (2026-12-01): one more gate"},
            {"id": 6, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision? one more gate"},
            {"id": 7, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision (2026-12-01): re-cut, do not gate again."},
            {"id": 8, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision (2026-12-01): no more gates; re-cut."},
            {"id": 9, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision (2026-12-01): logged for audit only."},
            {"id": 10, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision: should we allow one more gate?"},
            {"id": 12, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision: do not keep fixing."},
            {"id": 13, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision: one more gate if tests pass."},
            {"id": 14, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision: No additional gate"},
            {"id": 15, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision: one more gate is not approved."},
            {"id": 16, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision: one more gate?"},
            {"id": 17, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision (2026-12-01): no re-cut, do not gate."},
            {"id": 18, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision: no extra gate."},
            {"id": 0, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision (2026-12-01): one more gate."},
            {"id": -1, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision (2026-12-01): one more gate."},
            {"id": "101", "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision (2026-12-01): one more gate."},
            {"id": True, "user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision (2026-12-01): one more gate."},
        ]
        self.assertEqual(self.coordq.escalation_decision_ids(bad_comments, "shyamsivakumar"), [])
        self.assertEqual(self.coordq.escalation_decision_ids("not-a-list", "shyamsivakumar"), [])
        self.assertEqual(self.coordq.escalation_decision_ids(bad_comments, ""), [])

        # Valid full directives — including verbatim production comments whose rationale mentions "not"/"If"
        # and a quoted denial on a later line — are accepted.
        valid_comments = [
            {"id": 11, "user": {"login": "shyamsivakumar"},
             "body": "Coordinator escalation decision (2026-12-01): one more gate.\n> earlier note: do not gate"},
            {"id": 7316185536, "user": {"login": "shyamsivakumar"},
             "body": "Coordinator escalation decision (2026-12-01): no re-cut. The round-3 gate on 3fdf9ac0 failed only because no decision was recorded (not 1 hour per PR). If that gate finds only minor items, it passes."},
            {"id": 7316186069, "user": {"login": "shyamsivakumar"},
             "body": "Coordinator escalation decision (2026-12-01): no re-cut. A fixer reruns both proofs; one more gate on that head is approved."},
            {"id": 19, "user": {"login": "shyamsivakumar"},
             "body": "Coordinator escalation decision: keep fixing."},
        ]
        self.assertEqual(self.coordq.escalation_decision_ids(valid_comments, "shyamsivakumar"), [11, 7316185536, 7316186069, 19])

    def test_damaged_ledger_row_and_read_or_login_failures_fail_closed_with_reasons(self):
        pr = self._pr(590)

        # Damaged rounds: row fails closed with distinct reason on both full and targeted scans.
        for bad_row in ("bad", {}, {"count": "3"}, {"count": -1}, {"count": True}):
            def run_full(argv, **kwargs):
                if argv[:3] == ["gh", "api", "user"]:
                    return _Run("shyamsivakumar\n")
                if argv[-1] == f"repos/{self.repo}/pulls?state=open&per_page=100":
                    return _Run(json.dumps([[pr]]))
                raise AssertionError(f"unexpected endpoint: {argv[-1]}")

            found, _ = self._run_candidates(pr, {f"rounds:{self.repo}#590": bad_row}, run_full, only=None)
            self.assertEqual([e["kind"] for e in found], ["skip"])
            self.assertEqual(found[0]["reason"], "at the gate round cap (round count unreadable)")

        ledger = {f"rounds:{self.repo}#590": {"count": 3, "head": "a" * 40}}
        read_reason = "at the gate round cap (PR comments could not be read)"
        valid_grant = {"id": 101, "user": {"login": "shyamsivakumar"},
                       "body": "Coordinator escalation decision (2026-12-01): one more gate."}
        for mode, response in (
            ("http_500", _Run("", "gh: Internal Server Error (HTTP 500)", 1)),
            ("bad_json", _Run("{not json")),
            ("empty_outer", _Run("[]")),
            ("single_object", _Run(json.dumps(valid_grant))),
            ("non_array_page", _Run(json.dumps([valid_grant]))),
            ("malformed_row_mixed", _Run(json.dumps([[valid_grant, {"id": 102, "user": None, "body": "x"}]]))),
            ("malformed_row_blank_login", _Run(json.dumps([[valid_grant, {"id": 103, "user": {"login": "  "}, "body": "x"}]]))),
            ("malformed_row_zero_id", _Run(json.dumps([[{**valid_grant, "id": 0}]]))),
            ("malformed_row_str_id", _Run(json.dumps([[{**valid_grant, "id": "101"}]]))),
            ("timeout", subprocess.TimeoutExpired(["gh"], 40)),
            ("oserror", OSError("gh missing")),
        ):
            def run_fail(argv, _resp=response, **kwargs):
                if argv[:3] == ["gh", "api", "user"]:
                    return _Run("shyamsivakumar\n")
                ep = argv[-1]
                if ep == f"repos/{self.repo}/pulls/590":
                    return _Run(json.dumps(pr))
                if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                    if isinstance(_resp, Exception):
                        raise _resp
                    return _resp
                raise AssertionError(f"unexpected endpoint: {ep}")

            found, errors = self._run_candidates(pr, ledger, run_fail, only=(self.repo, 590))
            self.assertEqual([e["kind"] for e in found], ["skip"], mode)
            self.assertEqual(found[0]["reason"], read_reason, mode)
            self.assertIn(read_reason, errors, mode)

        # Damaged non-dict escalationGrants in queue.json fails closed cleanly in gate_candidates and cmd_gatekeep;
        # explicit JSON null is treated as an empty map.
        def run_valid_grant(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            if ep == f"repos/{self.repo}/pulls/590":
                return _Run(json.dumps(pr))
            if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                return _Run(json.dumps([[valid_grant]]))
            if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                return _Run("[[]]")
            raise AssertionError(f"unexpected endpoint: {ep}")

        for bad_grants in ([], ["bad"], "bad", 123):
            found, errors = self._run_candidates(
                pr, ledger, run_valid_grant, only=(self.repo, 590),
                queue_data={"next": 1, "items": [], "gatedHeads": {}, "escalationGrants": bad_grants},
            )
            self.assertEqual([e["kind"] for e in found], ["skip"], repr(bad_grants))
            self.assertEqual(found[0]["reason"], "at the gate round cap (escalation grants unreadable)", repr(bad_grants))
            self.assertIn("escalation grants unreadable", errors)

        with tempfile.TemporaryDirectory() as scratch, \
             patch.object(self.coordq, "DIR", scratch), \
             patch.object(self.coordq, "LANE_LEDGER", str(pathlib.Path(scratch) / "lanes-ledger.json")), \
             patch.object(self.coordq.gh_gateway, "run", run_valid_grant), \
             patch.object(self.coordq.gh_gateway, "remaining_or_none", return_value=None), \
             patch.object(self.coordq, "gate_proof", return_value=("none", "", "path")), \
             patch.object(self.coordq, "gate_prompt_state", return_value=self.coordq.prompt_paths.CLEAR), \
             patch.object(self.coordq, "backstop_model", return_value={"instanceId": "fixture", "model": "m"}), \
             patch.object(self.coordq, "gate_args", return_value={"title": "gate", "modelSelection": {"instanceId": "fixture", "model": "m"}, "message": "m"}), \
             patch.object(self.coordq, "post_size_status", return_value=None), \
             patch.object(self.coordq, "prereview_gate", return_value=True), \
             patch.object(self.coordq.journal, "emit", return_value=None):
            pathlib.Path(scratch, "lanes-ledger.json").write_text(json.dumps(ledger))
            cfg_path = pathlib.Path(scratch, "cfg.json")
            cfg_path.write_text(json.dumps(self.config))
            # Explicit JSON null works cleanly.
            pathlib.Path(scratch, "queue.json").write_text(json.dumps({"next": 1, "items": [], "gatedHeads": {}, "escalationGrants": None}))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.coordq.cmd_gatekeep(argparse.Namespace(config=str(cfg_path), dry_run=False, pr=f"{self.repo}#590"))
            q_null = json.loads(pathlib.Path(scratch, "queue.json").read_text())
            self.assertEqual(q_null["escalationGrants"][f"{self.repo}#590:101"], self.head)

            # Corrupt escalationGrants arriving before the lock in cmd_gatekeep prints no 'queued' and does not crash.
            pathlib.Path(scratch, "queue.json").write_text(json.dumps({"next": 1, "items": [], "gatedHeads": {}, "escalationGrants": ["bad"]}))
            cand = [{"kind": "candidate", "backstop": False, "pr": f"{self.repo}#590", "head": self.head,
                     "key": f"gate:{self.repo}#590:{self.head}", "builderModels": [],
                     "args": {"title": "gate", "modelSelection": {"instanceId": "fixture", "model": "m"}, "message": "m"},
                     "scopeIssue": None, "login": "shyamsivakumar", "prAuthor": "shyamsivakumar",
                     "escalationGrant": f"{self.repo}#590:101"}]
            with patch.object(self.coordq, "gate_candidates", return_value=iter(cand)), \
                 contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                self.coordq.cmd_gatekeep(argparse.Namespace(config=str(cfg_path), dry_run=False, pr=f"{self.repo}#590"))
            self.assertNotIn("queued ", out.getvalue())
            self.assertEqual(json.loads(pathlib.Path(scratch, "queue.json").read_text())["items"], [])

        # Live login lookup failures (empty, nonzero, timeout, OSError) report distinct reason;
        # cached gh-login allows gate_candidates to reach round_cap_check cleanly.
        for mode, login_resp in (
            ("empty", _Run("\n")),
            ("nonzero", _Run("", "auth failed", 1)),
            ("timeout", subprocess.TimeoutExpired(["gh"], 40)),
            ("oserror", OSError("gh missing")),
        ):
            def run_login_fail(argv, _resp=login_resp, **kwargs):
                if argv[:3] == ["gh", "api", "user"]:
                    if isinstance(_resp, Exception):
                        raise _resp
                    return _resp
                if argv[-1] == f"repos/{self.repo}/pulls/590":
                    return _Run(json.dumps(pr))
                raise AssertionError(f"failed login must not read {argv[-1]}")

            found, errors = self._run_candidates(pr, ledger, run_login_fail, only=(self.repo, 590), cached_login="shyamsivakumar\n")
            self.assertEqual([e["kind"] for e in found], ["skip"], mode)
            self.assertEqual(found[0]["reason"], "at the gate round cap (authenticated login unavailable)", mode)
            self.assertIn("authenticated login unavailable", errors, mode)

        # ApiBudgetExhausted propagates from both live login and comments reads.
        for fail_ep in ("user", "comments"):
            def run_exhausted(argv, _ep=fail_ep, **kwargs):
                if argv[:3] == ["gh", "api", "user"]:
                    if _ep == "user":
                        raise self.coordq.gh_gateway.ApiBudgetExhausted("quota")
                    return _Run("shyamsivakumar\n")
                ep = argv[-1]
                if ep == f"repos/{self.repo}/pulls/590":
                    return _Run(json.dumps(pr))
                if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                    raise self.coordq.gh_gateway.ApiBudgetExhausted("quota")
                raise AssertionError(f"unexpected endpoint: {ep}")

            with self.assertRaises(self.coordq.gh_gateway.ApiBudgetExhausted):
                self._run_candidates(pr, ledger, run_exhausted, only=(self.repo, 590), cached_login="shyamsivakumar\n")

    def test_agent_rules_forbids_builders_posting_escalation_decision(self):
        text = AGENT_RULES_PATH.read_text(encoding="utf-8")
        self.assertIn("Coordinator escalation decision", text)

    def test_escalation_comments_are_bounded_and_cannot_run_ten_rounds(self):
        pr = self._pr(715, head="e" * 40)
        # 6 owner-authored escalation comments still cap at GATE_ROUND_CAP + MAX_ESCALATION_GRANTS (5).
        many_comments = [
            {"id": 200 + i, "user": {"login": "shyamsivakumar"},
             "body": "Coordinator escalation decision: one more gate."}
            for i in range(6)
        ]

        def run_many(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            if ep == f"repos/{self.repo}/pulls/715":
                return _Run(json.dumps(pr))
            if ep == f"repos/{self.repo}/issues/715/comments?per_page=100":
                return _Run(json.dumps([many_comments]))
            if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                return _Run("[[]]")
            raise AssertionError(f"unexpected endpoint: {ep}")

        # At count = 5 (3 + 2), even 6 escalation comments cannot unlock round 6+.
        found, _ = self._run_candidates(
            pr, {f"rounds:{self.repo}#715": {"count": 5, "head": "d" * 40}},
            run_many, only=(self.repo, 715),
        )
        self.assertEqual([e["kind"] for e in found], ["skip"])
        self.assertEqual(found[0]["reason"], "at the gate round cap")

        # Generic "Coordinator decision, round 4, keep fixing" comments unlock zero rounds.
        generic = [{"id": 301, "user": {"login": "shyamsivakumar"},
                    "body": "Coordinator decision, round 4, keep fixing."}]
        self.assertEqual(self.coordq.escalation_decision_ids(generic, "shyamsivakumar"), [])

    def test_cmd_start_and_cmd_gate_refuse_past_round_cap_without_waiver(self):
        head = "f" * 40
        prev_head = "e" * 40
        pr_unwaived = self._pr(715, head=head)
        pr_waived = self._pr(715, head=head, labels=("gate:keep-fixing",))

        def start_ns(req_id):
            payload = {
                "title": f"AT-714 review #715 {head[:8]}",
                "message": "Review this PR",
                "taskType": "review",
                "clientRequestId": req_id,
                "modelSelection": {"instanceId": "fixture", "model": "m"},
            }
            return argparse.Namespace(
                tool="t3_thread_launch", args=json.dumps(payload), title=payload["title"],
                priority=0, action_key=None, claim=None, sync_drain=False, runner_job=False,
            )

        with tempfile.TemporaryDirectory() as scratch:
            ledger_path = pathlib.Path(scratch, "lanes-ledger.json")
            cfg_path = pathlib.Path(scratch, "cfg.json")
            cfg_path.write_text(json.dumps(self.config))
            ledger_path.write_text(json.dumps({f"rounds:{self.repo}#715": {"count": 3, "head": prev_head}}))

            with patch.object(self.coordq, "DIR", scratch), \
                 patch.object(self.coordq, "LANE_LEDGER", str(ledger_path)), \
                 patch.object(self.coordq, "with_model", side_effect=lambda a: (a, None)), \
                 patch.object(self.coordq, "harness_only_refusal", return_value=None), \
                 patch.object(self.coordq, "wants_rules", return_value=False), \
                 patch.object(self.coordq, "schema_refusal", return_value=None), \
                 patch.object(self.coordq, "drain"), \
                 patch.object(self.coordq, "_kick_dispatch"), \
                 patch.object(self.coordq.journal, "emit"):
                # 1) coordq start refuses gate:/regate:/vote: at >= 3 failed rounds (ticket gate path).
                for prefix in ("gate", "regate", "vote"):
                    with patch.object(self.coordq.gh_gateway, "run", return_value=_Run(json.dumps(pr_unwaived))), \
                         contextlib.redirect_stderr(io.StringIO()) as err:
                        with self.assertRaises(SystemExit) as stop:
                            self.coordq.cmd_start(start_ns(f"{prefix}:{self.repo}#715:{head}"))
                    self.assertNotEqual(stop.exception.code, 0)
                    self.assertIn("design note", err.getvalue().lower())

                # 2) Unreadable PR during waiver check fails closed.
                with patch.object(self.coordq.gh_gateway, "run", return_value=_Run("", "err", 1)), \
                     contextlib.redirect_stderr(io.StringIO()) as err:
                    with self.assertRaises(SystemExit):
                        self.coordq.cmd_start(start_ns(f"gate:{self.repo}#715:{head}"))
                self.assertIn("waiver check unavailable", err.getvalue())

                # 3) Explicit human gate:keep-fixing label allows coordq start through.
                with patch.object(self.coordq.gh_gateway, "run", return_value=_Run(json.dumps(pr_waived))), \
                     contextlib.redirect_stdout(io.StringIO()) as out:
                    self.coordq.cmd_start(start_ns(f"gate:{self.repo}#715:{head}"))
                self.assertIn("queued #", out.getvalue())

                # 4) coordq gate refuses at >= 3 failed rounds without gate:keep-fixing.
                with patch.object(self.coordq.gh_gateway, "run", return_value=_Run(json.dumps(pr_unwaived))), \
                     contextlib.redirect_stderr(io.StringIO()) as err:
                    with self.assertRaises(SystemExit) as stop:
                        self.coordq.cmd_gate(argparse.Namespace(config=str(cfg_path), ref=f"{self.repo}#715"))
                self.assertNotEqual(stop.exception.code, 0)
                self.assertIn("design note", err.getvalue().lower())

                # 5) Below GATE_ROUND_CAP (count=2), coordq start succeeds with zero GitHub reads.
                ledger_path.write_text(json.dumps({f"rounds:{self.repo}#716": {"count": 2, "head": prev_head}}))
                with patch.object(self.coordq.gh_gateway, "run", side_effect=AssertionError("unexpected gh read")), \
                     contextlib.redirect_stdout(io.StringIO()) as out:
                    self.coordq.cmd_start(start_ns(f"gate:{self.repo}#716:{head}"))
                self.assertIn("queued #", out.getvalue())


if __name__ == "__main__":
    unittest.main()
