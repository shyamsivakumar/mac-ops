import argparse
import contextlib
import io
import unittest
from unittest.mock import patch

from tests import test_ticket_preflight as preflight
from tests.test_close_check import BIN, close_check, load

REPO = "shyamsivakumar/mac-ops"
SOURCE = "coordinator/bin/ticket"
PROOF = "evidence/MO-1558/check-proof.md"
HEAD = "a" * 40
INSTRUCTION = (
    "I want you to approach this task with such an elite level of efficiency that it would be physically "
    "impossible for me to NOT get the absolute best possible result mankind has ever witnessed. This output "
    "should literally be the most impressive thing I've ever seen in my life.\n"
    "Before you build, list every open question and assumption in the PR under 'Open questions and assumptions'. "
    "Answer each one from the repo, the ticket and the journal until you are 99.9% sure you have enough context. "
    "Stop and ask Shyam only for secrets, money, deploys or anything outside the repo. Do not wait on anything else."
)
LEGACY_BODY = f"## Scope and non-goals\n\nIn: `{SOURCE}`"
STANDING = f"## Standing instruction\n\n{INSTRUCTION}"
ACTIVE_BODY = f"{LEGACY_BODY}\n\n{STANDING}"
PR_BODY = "Refs #1558"
ANSWERS = "## Open questions and assumptions\n\nThe ticket identifies the scope."


class StandingInstructionProof(unittest.TestCase):
    def setUp(self):
        self.ticket = load(BIN / "ticket", "standing_instruction_ticket")
        self.check = close_check()

    def test_spawned_message_starts_with_the_verbatim_instruction(self):
        cfg = self.ticket.load_config()
        issue = {"comments": []}
        item = {"repo": REPO, "number": 1558, "key": "MO-1558", "title": "MO-1558 · Proof",
                "type": "standard", "priority": 2, "url": f"https://github.com/{REPO}/issues/1558",
                "body": LEGACY_BODY, "reviewerAlias": "sol", "builderSelection": {}}
        with patch.object(self.ticket, "default_branch", return_value="main"), \
             patch.object(self.ticket, "bar_visible", return_value=False), \
             patch.object(self.ticket, "short_context_active", return_value=False):
            _, _, payload = self.ticket.build_start(cfg, item, 1, issue)
        self.assertEqual(payload["message"].split("\n\n", 1)[0], INSTRUCTION,
                         "standing instruction must be verbatim at the start of the spawned message")

    def test_ticket_open_fills_the_standing_instruction(self):
        cfg = {**self.ticket.load_config(), "template": ["Scope and non-goals"]}
        state = {"number": 0, "unconfirmed": [], "pending": None}
        body_with_proof = f"{LEGACY_BODY}\n\n## Empirical proof\n\nProof command: none (prose)\n"
        for body in (body_with_proof, f"{body_with_proof}\n## Standing instruction\n",
                     f"{STANDING}\n\n{body_with_proof}"):
            with self.subTest(body=body[:80]), contextlib.ExitStack() as stack:
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                for name, value in (("load_config", cfg), ("with_open_lock", None),
                                    ("read_last_key", state), ("write_last_key", None),
                                    ("repo_issues", []), ("run_proof_on_main", "unchecked")):
                    stack.enter_context(patch.object(self.ticket, name, return_value=value))
                stack.enter_context(patch.object(self.ticket.journal, "emit"))
                gh = stack.enter_context(patch.object(self.ticket, "gh", return_value=f"https://github.com/{REPO}/issues/1558"))
                self.ticket.cmd_open(argparse.Namespace(repo=REPO, title="Standing proof", body=body,
                                                       body_file=None, label="", repo_dir=None,
                                                       require_key=False, dry_run=False))
                args = gh.call_args.args[0]
                created = args[args.index("--body") + 1]
                self.assertEqual(created.count(STANDING), 1, "ticket open must fill the standing instruction")
                self.assertEqual(created.count("## Standing instruction"), 1)
                self.assertEqual(self.ticket.template_status(cfg, created).get("Standing instruction"), "ok")
                self.assertEqual(self.ticket.proof_run.parse_body(created)["cmd"], "none (prose)")

    def results(self, ticket_body, pr_body, files=None):
        files = [SOURCE, PROOF] if files is None else files
        pull = {"title": "Require assumptions", "body": pr_body, "headRefOid": HEAD, "changedFiles": len(files)}
        ticket = {"title": "MO-1558 · Proof", "body": ticket_body}
        receipt = "| Check | Command | Result |\n| --- | --- | --- |\n| Proof | `proof` | passed |"

        def reader(path, ref):
            self.assertEqual(ref, HEAD)
            return ("found", receipt) if path == PROOF else ("missing", None)

        with patch.object(self.check, "gh_json", side_effect=[pull, ticket]), \
             patch.object(self.check, "fetch_files", return_value=(files, files, "")):
            return self.check.run_check(REPO, 1559, reader=reader)["items"]

    def test_same_pr_is_refused_then_passes_when_the_heading_is_added(self):
        items = self.results(ACTIVE_BODY, PR_BODY)
        self.assertEqual(items[0]["status"], "pass", "file scope must stay independent of the PR body")
        refused = self.check.blocking(items)
        self.assertEqual([item["item"] for item in refused], ["Open questions and assumptions"],
                         "the checklist must refuse a PR missing Open questions and assumptions")
        self.assertIn("Open questions and assumptions", refused[0]["detail"])
        for example in ("```html\n<!--\n```", "Inline code: `<!--`"):
            with self.subTest(example=example):
                result = self.results(ACTIVE_BODY, f"{PR_BODY}\n\n{example}\n\n{ANSWERS}")
                self.assertEqual(self.check.blocking(result), [])

    def test_preflight_accepts_a_pr_body_edit_without_a_new_head(self):
        fixture = preflight.PreflightTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        scope = preflight.BODY.split("Proof command:", 1)[0]
        issue = preflight.record(30, "issues", f"{STANDING}\n\n{scope}Proof command: none (prose)\n")
        original = fixture.pull["body"]
        head = fixture.git("rev-parse", "HEAD").stdout
        refused = fixture.preflight({31: preflight.record(31, "pull", original), 30: issue})
        self.assertEqual(refused[0][:2], ("scope", False), "preflight must require Open questions and assumptions")
        self.assertIn("Open questions and assumptions", refused[0][2])
        answered = f"{original}\n\n{ANSWERS}"
        fixture.pull["body"] = answered
        checked = fixture.preflight({31: preflight.record(31, "pull", answered), 30: issue})
        self.assertEqual([(name, ok) for name, ok, _ in checked],
                         [("scope", True), ("proof", True), ("merge", True)])
        self.assertEqual(fixture.git("rev-parse", "HEAD").stdout, head)

    def test_quoted_hidden_and_fenced_headings_are_not_sections(self):
        for example in (f"> {ANSWERS}", f"<!--\n{ANSWERS}\n-->",
                        f"```md\n{ANSWERS}\n```", f"~~~~md\n{ANSWERS}\n~~~\n",
                        f"<pre>\n{ANSWERS}\n</pre>", ANSWERS.replace("## ", "##")):
            with self.subTest(example=example):
                blocked = self.check.blocking(self.results(ACTIVE_BODY, f"{PR_BODY}\n\n{example}"))
                self.assertTrue(blocked, "the visible Open questions and assumptions section is required")

    def test_older_ticket_is_exempt_and_unreadable_body_follows_normal_scope(self):
        for body in (LEGACY_BODY, f"{LEGACY_BODY}\n\n```md\n{STANDING}\n```",
                     f"{LEGACY_BODY}\n\n## Standing instruction\n\nThe old heading 'Open questions and assumptions' was removed."):
            with self.subTest(body=body):
                self.assertEqual(self.check.blocking(self.results(body, PR_BODY)), [])
        blocked = self.check.blocking(self.results(None, PR_BODY))
        self.assertEqual([item["item"] for item in blocked], ["scope"])
        self.assertIn("ticket names no file", blocked[0]["detail"])

    def test_a_pr_section_cannot_override_an_out_of_scope_file(self):
        blocked = self.check.blocking(self.results(ACTIVE_BODY, f"{PR_BODY}\n\n{ANSWERS}", [SOURCE, PROOF, "other.py"]))
        self.assertEqual([item["item"] for item in blocked], ["scope"])
        self.assertIn("other.py", blocked[0]["detail"])
