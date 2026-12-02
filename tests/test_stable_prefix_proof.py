"""Proof tests for MO-1463: stable-first prompt order for builder and gate briefs."""
import hashlib
import importlib.machinery
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "coordinator" / "bin"
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        loader = importlib.machinery.SourceFileLoader(name, str(path))
        spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


import gate_policy  # noqa: E402
from answer_format import ANSWER_FORMAT  # noqa: E402
from gate_bar import GATE_BAR, SEVERITY_BAR  # noqa: E402

ticket = load_module(BIN / "ticket", "ticket_stable_prefix_under_test")


def _builder_ticket(repo, number, task_type, *, reviewer="astra-sub", arm=None, body=None):
    return {
        "repo": repo,
        "number": number,
        "url": f"https://github.com/{repo}/issues/{number}",
        "type": task_type,
        "reviewerAlias": reviewer,
        "arm": arm,
        "body": body or f"## Goal\nImplement ticket #{number} in {repo}.\n",
    }


def _common_prefix(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return a[:i]


class BuilderStablePrefixProofTests(unittest.TestCase):
    """Builder briefs emit every stable section before any per-ticket line."""

    def _assemble(self, item, request_id, issue=None, bar=False, short_ctx=False):
        with patch.object(ticket, "bar_visible", return_value=bar), \
             patch.object(ticket, "short_context_active", return_value=short_ctx):
            return ticket.assemble_brief({}, item, request_id, issue or {"comments": []})

    def test_same_repo_and_type_share_byte_identical_prefix_up_to_first_per_ticket_line(self):
        for repo in ("shyamsivakumar/mac-ops", "shyamsivakumar/alpha-agent"):
            for task_type in ("standard", "research", "design", "large"):
                with self.subTest(repo=repo, task_type=task_type):
                    t1 = _builder_ticket(repo, 101, task_type, reviewer="astra-sub")
                    t2 = _builder_ticket(repo, 202, task_type, reviewer="opus-4")
                    b1 = self._assemble(t1, f"ticket:{repo}#101:a1")
                    b2 = self._assemble(t2, f"ticket:{repo}#202:a3", issue={"comments": [
                        {"body": "Coordinator decision: keep it tiny.", "createdAt": "2026-12-02T01:00:00Z",
                         "author": {"login": "coord"}, "url": "https://fixture/c1"},
                        {"body": "Coordinator decision: second note.", "createdAt": "2026-12-02T01:05:00Z",
                         "author": {"login": "coord"}, "url": "https://fixture/c2"},
                    ]})
                    marker = "\n\nTicket: "
                    self.assertIn(marker, b1)
                    self.assertIn(marker, b2)
                    p1 = b1.split(marker, 1)[0]
                    p2 = b2.split(marker, 1)[0]
                    self.assertEqual(p1, p2)
                    # Task-type skill lines sit inside the stable prefix, before `Ticket:`.
                    if task_type == "research":
                        self.assertIn(ticket.RESEARCH_SKILL_LINE, p1)
                        self.assertNotIn(ticket.RESEARCH_SKILL_LINE, b1.split(marker, 1)[1])
                    if task_type in ticket.BEST_OF_25_TYPES:
                        self.assertIn(ticket.BEST_OF_25_SKILL_LINE, p1)
                        self.assertNotIn(ticket.BEST_OF_25_SKILL_LINE, b1.split(marker, 1)[1])
                    with patch.object(ticket, "bar_visible", return_value=False):
                        expected_prefix = ticket.brief_prefix(t1)
                        expected_sha = ticket.brief_prefix_sha(t1)
                        other_sha = ticket.brief_prefix_sha(t2)
                    self.assertEqual(p1, expected_prefix)
                    self.assertEqual(expected_sha, other_sha)
                    self.assertEqual(expected_sha, hashlib.sha256(p1.encode()).hexdigest())
                    # No per-ticket facts leak into the stable prefix.
                    for leak in ("101", "202", "astra-sub", "opus-4", "ticket:", "Coordinator decision", "Implement ticket"):
                        self.assertNotIn(leak, p1)
                    # Every required base section stays present in the stable prefix.
                    for section in (ANSWER_FORMAT, ticket.SIZE_RULE, ticket.PREGATE_RULE,
                                    ticket.SELF_GATE_RULE, ticket.EMPIRICAL_BRIEF_RULE):
                        self.assertIn(section, p1)

    def test_brief_prefix_sha_tracks_stable_prefix_changes(self):
        t_std = _builder_ticket("shyamsivakumar/mac-ops", 10, "standard")
        t_res = _builder_ticket("shyamsivakumar/mac-ops", 11, "research")
        t_des = _builder_ticket("shyamsivakumar/mac-ops", 12, "design")
        sha_std = ticket.brief_prefix_sha(t_std)
        sha_res = ticket.brief_prefix_sha(t_res)
        sha_des = ticket.brief_prefix_sha(t_des)
        sha_base = ticket.brief_prefix_sha()
        self.assertEqual(sha_std, sha_base)
        self.assertEqual(len({sha_std, sha_res, sha_des}), 3)
        # Opposite experiment arms for the same repo/type share identical brief_prefix and sha;
        # only the treatment-arm ticket receives SEVERITY_BAR immediately after the common prefix.
        t_ctrl = _builder_ticket("shyamsivakumar/mac-ops", 13, "research", arm="control")
        t_treat = _builder_ticket("shyamsivakumar/mac-ops", 14, "research", arm="treatment")
        self.assertEqual(ticket.brief_prefix(t_ctrl), ticket.brief_prefix(t_treat))
        self.assertEqual(ticket.brief_prefix_sha(t_ctrl), ticket.brief_prefix_sha(t_treat))
        b_ctrl = self._assemble(t_ctrl, "ticket:shyamsivakumar/mac-ops#13:a1", bar=False)
        b_treat = self._assemble(t_treat, "ticket:shyamsivakumar/mac-ops#14:a1", bar=True)
        pref = ticket.brief_prefix(t_ctrl)
        self.assertTrue(b_ctrl.startswith(pref + "\n\nTicket: "))
        self.assertTrue(b_treat.startswith(pref + "\n\n" + SEVERITY_BAR + "\n\nTicket: "))
        self.assertNotIn(SEVERITY_BAR, b_ctrl)
        self.assertIn(SEVERITY_BAR, b_treat)

    def test_no_arg_brief_prefix_and_bad_input_fail_safe(self):
        base = ticket.brief_prefix()
        self.assertNotIn(ticket.RESEARCH_SKILL_PATH, base)
        self.assertNotIn(ticket.BEST_OF_25_SKILL_PATH, base)
        for bad in (None, {}, "not-a-dict", 123):
            self.assertEqual(ticket.brief_prefix(bad), base)
            self.assertEqual(ticket.brief_prefix_sha(bad), hashlib.sha256(base.encode()).hexdigest())

    def test_short_context_mode_preserves_stable_prefix_and_sections(self):
        t = _builder_ticket("shyamsivakumar/mac-ops", 55, "design",
                            body="## Goal\nDo work.\n\n## Context\nBackground.\n")
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"COORD_BRIEF_HISTORY_DIR": tmp}):
            b = self._assemble(t, "ticket:shyamsivakumar/mac-ops#55:a1", short_ctx=True)
        with patch.object(ticket, "bar_visible", return_value=False):
            pref = ticket.brief_prefix(t)
        self.assertTrue(b.startswith(pref + "\n\nTicket: "))
        self.assertIn(ticket.BEST_OF_25_SKILL_LINE, pref)
        self.assertIn("History file (read on demand):", b)

    def test_cmd_start_journals_ticket_specific_brief_prefix_sha(self):
        repo = "shyamsivakumar/mac-ops"
        t = {
            **_builder_ticket(repo, 1463, "research"),
            "key": "MO-1463",
            "title": "MO-1463 · Research prefix",
            "stage": "todo",
            "priority": "2",
            "builderAlias": "neon",
            "builderSelection": {"instanceId": "antigravity", "model": "gemini-4-neon"},
        }
        cfg = {"repos": {repo: {"key": "MO", "projectId": "proj-mo"}}}
        emitted = []
        args = SimpleNamespace(ref=f"{repo}#1463", dry_run=False, print_brief=False,
                               force_text_blockers=False, alongside=False)
        with patch.object(ticket, "with_ticket_lock", return_value=None), \
             patch.object(ticket, "load_config", return_value=cfg), \
             patch.object(ticket, "fetch_issue", return_value={"comments": []}), \
             patch.object(ticket, "validate_start", return_value=t), \
             patch.object(ticket, "authed_login", return_value="me"), \
             patch.object(ticket, "ledger_of", return_value=[]), \
             patch.object(ticket, "cluster_stamp", return_value={"arm": None}), \
             patch.object(ticket, "assert_not_active", return_value=None), \
             patch.object(ticket, "default_branch", return_value="main"), \
             patch.object(ticket, "post_comment", return_value=None), \
             patch.object(ticket, "swap_stage", return_value=None), \
             patch.object(ticket, "run", return_value=SimpleNamespace(returncode=0, stdout="started #1\n", stderr="")), \
             patch.object(ticket.journal, "open_attempt", return_value=None), \
             patch.object(ticket.journal, "end_attempt", return_value=None), \
             patch.object(ticket.journal, "emit", side_effect=lambda *a, **kw: emitted.append((a, kw))), \
             patch.object(ticket, "bar_visible", return_value=False), \
             redirect_stdout(io.StringIO()):
            ticket.cmd_start(args)
        started = [kw for a, kw in emitted if a and a[0] == "ticket_started"]
        self.assertEqual(len(started), 1)
        with patch.object(ticket, "bar_visible", return_value=False):
            self.assertEqual(started[0]["promptPrefixSha"], ticket.brief_prefix_sha(t))
            self.assertNotEqual(started[0]["promptPrefixSha"], ticket.brief_prefix_sha())


class GateStablePrefixProofTests(unittest.TestCase):
    """Gate briefs emit every stable rule and bar before any per-PR/per-ticket line."""

    def test_two_gate_briefs_share_byte_identical_stable_prefix(self):
        h1, h2 = "1" * 40, "2" * 40
        g1 = gate_policy.build_gate_brief(
            {"key": "MO"}, "shyamsivakumar/mac-ops", 1460, 1462, h1, False,
            base="main", proof="| syntax | passed |", proof_path="evidence/MO-1460/check-proof.md",
            proof_state="found", sizes="Computed counts: runtime 20 code lines in 1 code files.")
        g2 = gate_policy.build_gate_brief(
            {"key": "MO"}, "shyamsivakumar/mac-ops", 1463, 1470, h2, False,
            base="release", proof=None, proof_path="evidence/MO-1463/check-proof.md",
            proof_state="missing", prompt=True, partial=True)
        shared = _common_prefix(g1, g2)
        self.assertIn(GATE_BAR, shared)
        self.assertIn(ANSWER_FORMAT, shared)
        expected = gate_policy.gate_brief_prefix()
        self.assertTrue(g1.startswith(expected + "\n\nMO-1460 review and merge"))
        self.assertTrue(g2.startswith(expected + "\n\nMO-1463 review and merge"))
        self.assertTrue(shared.startswith(expected + "\n\n"))
        self.assertEqual(gate_policy.gate_brief_prefix_sha(),
                         hashlib.sha256(expected.encode()).hexdigest())
        # Every stable section is inside the prefix before any per-PR line.
        for section in (
            "Type: review gate",
            "Check out nothing. Do NOT rerun the suite.",
            "Re-read prior gate findings and say whether each is resolved.",
            "Tag findings critical, major, minor with file:line.",
            "Exception (deletion-only PRs):",
            GATE_BAR,
            ANSWER_FORMAT,
            "Never call emp. Never print secrets.",
        ):
            self.assertIn(section, expected)
        # Zero per-PR or per-ticket facts in the stable prefix.
        for leak in (h1, h2, "1460", "1462", "1463", "1470", "MO-", "evidence/MO-", "Computed counts", "release"):
            self.assertNotIn(leak, expected)
        # No per-PR sections were lost in the tail, and standing rules do not repeat there.
        tail1 = g1[len(expected):]
        self.assertNotIn("Check out nothing. Do NOT rerun the suite.", tail1)
        for kept in ("MO-1460 review and merge", f"#{1462} {h1}", "Task: https://github.com/shyamsivakumar/mac-ops/issues/1460",
                     f"git diff origin/main...{h1}", f"Builder check: PASS {h1}", "evidence/MO-1460/check-proof.md",
                     f"Reconfirm the PR head is {h1}", f"PROVIDES: PASS {h1}"):
            self.assertIn(kept, tail1)

    def test_gate_prefix_stable_across_modes_failure_proof_states_and_json_verdict(self):
        h = "a" * 40
        variants = [
            gate_policy.build_gate_brief({"key": "MO"}, "shyamsivakumar/mac-ops", 10, 20, h, False, proof_state="missing"),
            gate_policy.build_gate_brief({"key": "MO"}, "shyamsivakumar/mac-ops", None, 21, h, False, proof_state="unreadable"),
            gate_policy.build_gate_brief({"key": "MO", "merge": "manual"}, "shyamsivakumar/mac-ops", 11, 22, h, False, manual=True),
            gate_policy.build_gate_brief({"key": "ASC"}, "ascend/fixture", 12, 23, h, False, ascend_override=True),
            gate_policy.build_gate_brief({"key": "SRW"}, "shyamsivakumar/strategy-replay-workbench", 13, 24, h, True),
            gate_policy.build_gate_brief({"key": "FIX"}, "shyamsivakumar/fixture", 14, 25, h, False, partial=False),
        ]
        prefix = gate_policy.gate_brief_prefix()
        for brief in variants:
            self.assertTrue(brief.startswith(prefix + "\n\n"))
        jv = gate_policy.build_gate_brief({"key": "MO"}, "shyamsivakumar/mac-ops", 10, 20, h, False, json_verdict=True)
        jv_prefix = gate_policy.gate_brief_prefix(json_verdict=True)
        self.assertIn(gate_policy.JSON_VERDICT_ASK, jv_prefix)
        self.assertTrue(jv.startswith(jv_prefix + "\n\n"))
        self.assertNotEqual(gate_policy.gate_brief_prefix_sha(json_verdict=False),
                            gate_policy.gate_brief_prefix_sha(json_verdict=True))


if __name__ == "__main__":
    unittest.main()
