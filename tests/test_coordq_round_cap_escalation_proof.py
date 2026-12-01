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
        self.config = {"repos": {self.repo: {"key": "AT", "projectId": "fixture"}}}

    def _pr(self, number=590, labels=()):
        return {
            "draft": False,
            "state": "open",
            "number": number,
            "head": {"sha": self.head},
            "base": {"ref": "main"},
            "title": "AT-139 account hold fix",
            "body": f"Builder check: PASS {self.head}\n",
            "changed_files": 1,
            "labels": [{"name": name} for name in labels],
        }

    def _run_candidates(self, pr, ledger, run_stub, *, only=None):
        cfg = {**self.config, "only": only} if only is not None else self.config
        with tempfile.TemporaryDirectory() as scratch, \
             patch.object(self.coordq, "DIR", scratch), \
             patch.object(self.coordq.gh_gateway, "run", run_stub), \
             patch.object(self.coordq, "gate_proof", return_value=("none", "", "path")), \
             patch.object(self.coordq, "gate_prompt_state", return_value=self.coordq.prompt_paths.CLEAR), \
             patch.object(self.coordq, "backstop_model", return_value={"instanceId": "fixture", "model": "m"}), \
             patch.object(self.coordq, "gate_args", return_value={}), \
             contextlib.redirect_stderr(io.StringIO()) as errors:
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

    def test_targeted_pr_accepts_one_extra_round_per_escalation_comment(self):
        pr = self._pr(590)
        one_comment = [{
            "user": {"login": "shyamsivakumar"},
            "body": (
                "Coordinator escalation decision (2026-12-01): no re-cut. "
                "One more gate on the current head is approved.\n"
                "Coordinator escalation decision: duplicate line in same comment still counts once."
            ),
        }]
        two_comments = one_comment + [{
            "user": {"login": "shyamsivakumar"},
            "body": "\n\n**Coordinator escalation decision** (2026-12-01): second extra gate approved.",
        }]

        for rounds, comments, expected_kind in (
            (3, one_comment, "candidate"),
            (4, one_comment, "skip"),
            (10, one_comment, "skip"),
            (4, two_comments, "candidate"),
            (5, two_comments, "skip"),
        ):
            comment_reads = []

            def run_stub(argv, _comments=comments, _reads=comment_reads, **kwargs):
                if argv[:3] == ["gh", "api", "user"]:
                    return _Run("shyamsivakumar\n")
                ep = argv[-1]
                if ep == f"repos/{self.repo}/pulls/590":
                    return _Run(json.dumps(pr))
                if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                    _reads.append(ep)
                    return _Run(json.dumps([_comments]))
                if ep.endswith("/files?per_page=100") or ep.endswith("/statuses?per_page=100"):
                    return _Run("[[]]")
                raise AssertionError(f"unexpected endpoint: {ep}")

            ledger = {f"rounds:{self.repo}#590": {"count": rounds, "head": "a" * 40}}
            found, _ = self._run_candidates(pr, ledger, run_stub, only=(self.repo, 590))
            self.assertEqual([e["kind"] for e in found], [expected_kind], f"rounds={rounds}, comments={len(comments)}")
            # active_pr and main loop must share one comment read (no duplicate read).
            self.assertEqual(len(comment_reads), 1, f"expected 1 comment read, got {len(comment_reads)}")

    def test_escalation_decisions_bad_input_fenced_code_and_untrusted_author_fail_closed(self):
        bad_comments = [
            {"user": {"login": "someone-else"}, "body": "Coordinator escalation decision (2026-12-01): untrusted"},
            {"user": {"login": "shyamsivakumar"}, "body": "> Coordinator escalation decision (2026-12-01): quoted"},
            {"user": {"login": "shyamsivakumar"}, "body": "Note: see Coordinator escalation decision policy"},
            {
                "user": {"login": "shyamsivakumar"},
                "body": "Example template:\n```\nCoordinator escalation decision (2026-12-01): template\n```",
            },
            {"user": None, "body": "Coordinator escalation decision: null user"},
            {"user": {"login": "shyamsivakumar"}, "body": None},
            "not-a-dict",
        ]
        self.assertEqual(self.coordq.escalation_decisions(bad_comments, "shyamsivakumar"), 0)
        self.assertEqual(self.coordq.escalation_decisions("not-a-list", "shyamsivakumar"), 0)
        self.assertEqual(self.coordq.escalation_decisions(bad_comments, ""), 0)

        pr = self._pr(590)

        def run_bad(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            if ep == f"repos/{self.repo}/pulls/590":
                return _Run(json.dumps(pr))
            if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                return _Run(json.dumps([bad_comments]))
            raise AssertionError(f"unexpected endpoint: {ep}")

        ledger = {f"rounds:{self.repo}#590": {"count": 3, "head": "a" * 40}}
        found, _ = self._run_candidates(pr, ledger, run_bad, only=(self.repo, 590))
        self.assertEqual([e["kind"] for e in found], ["skip"])
        self.assertEqual(found[0]["reason"], "at the gate round cap")

    def test_comment_read_and_envelope_failures_report_reason_and_budget_propagates(self):
        pr = self._pr(590)
        ledger = {f"rounds:{self.repo}#590": {"count": 3, "head": "a" * 40}}
        read_reason = "at the gate round cap (PR comments could not be read)"

        # Single-object JSON envelope (not a list of pages) must not grant a round.
        single_obj = json.dumps({
            "user": {"login": "shyamsivakumar"},
            "body": "Coordinator escalation decision (2026-12-01): non-array envelope",
        })
        for mode, response in (
            ("http_500", _Run("", "gh: Internal Server Error (HTTP 500)", 1)),
            ("bad_json", _Run("{not json")),
            ("single_object", _Run(single_obj)),
            ("non_array_page", _Run(json.dumps([{"user": {"login": "shyamsivakumar"}, "body": "Coordinator escalation decision: flat"}]))),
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

        # Empty authenticated login reports its distinct reason without reading comments.
        def run_empty_login(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("\n")
            ep = argv[-1]
            if ep == f"repos/{self.repo}/pulls/590":
                return _Run(json.dumps(pr))
            raise AssertionError(f"empty login must not read {ep}")

        found, errors = self._run_candidates(pr, ledger, run_empty_login, only=(self.repo, 590))
        self.assertEqual([e["kind"] for e in found], ["skip"])
        self.assertEqual(found[0]["reason"], "at the gate round cap (authenticated login unavailable)")
        self.assertIn("authenticated login unavailable", errors)

        def run_exhausted(argv, **kwargs):
            if argv[:3] == ["gh", "api", "user"]:
                return _Run("shyamsivakumar\n")
            ep = argv[-1]
            if ep == f"repos/{self.repo}/pulls/590":
                return _Run(json.dumps(pr))
            if ep == f"repos/{self.repo}/issues/590/comments?per_page=100":
                raise self.coordq.gh_gateway.ApiBudgetExhausted("quota could not be read")
            raise AssertionError(f"unexpected endpoint: {ep}")

        with self.assertRaises(self.coordq.gh_gateway.ApiBudgetExhausted):
            self._run_candidates(pr, ledger, run_exhausted, only=(self.repo, 590))

    def test_agent_rules_forbids_builders_posting_escalation_decision(self):
        text = AGENT_RULES_PATH.read_text(encoding="utf-8")
        self.assertIn("Coordinator escalation decision", text)


if __name__ == "__main__":
    unittest.main()
