"""The pre-flight reads the ticket a ref names, not the pull request body."""
import importlib.util
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BODY = ("## Scope and non-goals\nIn:\n- `app.py`: edit.\n\n## Acceptance and proof\n"
        'Proof command: python3 -c "import app,sys; sys.exit(0 if app.V==2 else 1)"\n')


def load_ticket():
    loader = SourceFileLoader("ticket_cli_preflight", str(ROOT / "coordinator" / "tools" / "ticket"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


ticket = load_ticket()


def record(number, kind, body):
    return {"number": number, "title": "MO-30 · Preflight", "body": body,
            "url": f"https://github.com/o/r/{kind}/{number}"}


def fetch_from(table):
    """A fetch_issue stand-in that answers from a table."""

    def fetch(repo, number):
        if number not in table:
            raise ticket.GhError("not_found", f"no issue {number}")
        return table[number]

    return fetch


class RefTest(unittest.TestCase):
    def resolve(self, ref, table):
        with patch.object(ticket, "fetch_issue", fetch_from(table)):
            return ticket.ticket_of_ref("o/r", ref, None)

    def test_a_ticket_ref_is_the_ticket(self):
        found = record(30, "issues", BODY)
        self.assertEqual(self.resolve(30, {30: found}), (None, 30, found, ""))

    def test_a_pull_request_ref_reads_the_ticket_it_names(self):
        ticket_30 = record(30, "issues", BODY)
        self.assertEqual(self.resolve(31, {31: record(31, "pull", "Refs #30\n"), 30: ticket_30}),
                         (31, 30, ticket_30, ""))

    def test_a_pull_request_that_names_no_ticket_says_so(self):
        finding = self.resolve(31, {31: record(31, "pull", "Builder check: PASS abc\n")})
        self.assertIsNone(finding[2])
        self.assertIn("pull request #31 names no ticket", finding[3])

    def test_several_references_take_the_first_ticket(self):
        finding = self.resolve(31, {31: record(31, "pull", "Refs #30, #32\n"), 30: record(30, "issues", BODY)})
        self.assertEqual(finding[:2], (31, 30))

    def test_an_unreadable_input_is_named(self):
        for table, message in (({}, "no issue 31"), ({31: record(31, "pull", "Refs #30\n")}, "no issue 30")):
            with self.subTest(message=message):
                finding = self.resolve(31, table)
                self.assertIsNone(finding[2])
                self.assertIn(message, finding[3])


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="preflight-fixture-")
        self.addCleanup(self.tmp.cleanup)
        self.pull = {"baseRefName": "release", "body": "Builder check: PASS abc\n\nRefs #30\n"}
        origin = str(Path(self.tmp.name, "origin.git"))
        self.work = str(Path(self.tmp.name, "work"))
        subprocess.run(["git", "init", "--bare", origin], check=True, capture_output=True, text=True)
        subprocess.run(["git", "clone", origin, self.work], check=True, capture_output=True, text=True)
        self.git("checkout", "-b", "main")
        Path(self.work, "app.py").write_text("V=1\n")
        self.git("add", "app.py")
        self.git("-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-m", "base")
        self.git("push", "-u", "origin", "main")
        self.git("push", "origin", "main:release")
        self.git("checkout", "-b", "mo30")
        Path(self.work, "app.py").write_text("V=2\n")
        self.git("-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-am", "the change")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.work, *args], check=True, capture_output=True, text=True)

    def preflight(self, table):
        with patch.object(ticket, "fetch_issue", fetch_from(table)), \
                patch.object(ticket.close_check_module(), "gh_json", return_value=self.pull):
            return ticket.run_preflight("o/r", 31, repo_dir=self.work)

    def test_the_pull_request_ref_checks_the_ticket_and_its_own_base(self):
        results = self.preflight({31: record(31, "pull", self.pull["body"]), 30: record(30, "issues", BODY)})
        self.assertEqual([(name, ok) for name, ok, _ in results],
                         [("scope", True), ("proof", True), ("merge", True)])
        self.assertIn("clean merge with origin/release", results[2][2])

    def test_a_pull_request_that_names_no_ticket_names_that_cause(self):
        scope = self.preflight({31: record(31, "pull", "Builder check: PASS abc\n")})[0]
        self.assertIn("pull request #31 names no ticket", scope[2])
        self.assertNotIn("names no file", scope[2])


class AlongsideEvidenceTest(unittest.TestCase):
    EVIDENCE_345 = (
        "## Scope and non-goals\nIn:\n"
        "- Publish the design and evidence on this issue, with a versioned copy at "
        "`evidence/AT-345/wheel-paper-contract.md`.\n\nOut: live trading.\n"
    )
    DOCS_PURE = (
        "## Scope and non-goals\nIn:\n\n"
        "- `docs/runbooks/at8-learner-history-backfill.md`: Record the supported source read.\n\nOut: runtime.\n"
    )
    DOCS_PLUS_CODE_PROSE = (
        "## Scope and non-goals\nIn:\n"
        "- `docs/run.md`: update notes.\n"
        "- Edit `bot1/executor.js` to change retry.\n\nOut: none.\n"
    )
    INLINE_IN_382 = (
        "## Scope and non-goals\nIn: unfinished AT-23 acceptance.\n"
        "- `evidence/AT-382/` holds the offline proof and capture evidence.\n"
        "Out: live trading.\n"
    )
    CODE_463 = "## Scope and non-goals\nIn:\n- `bot1/executor.js`: update retry.\nOut: none.\n"
    UNSCOPED = "## Scope and non-goals\nIn:\n- Fix the retry behavior.\nOut: none.\n"
    README_MD = "## Scope and non-goals\nIn:\n- `README.md`: update notes.\nOut: none.\n"
    HARBOR_TASK = "## Scope and non-goals\nIn:\n- `evals/harbor/tasks/example/task.toml`: add task.\nOut: none.\n"

    def run_overlap(self, issue_num, body, started, prs=()):
        def fake_gh(args, fresh=False):
            return list(prs) if args[0] == "pr" else list(started)

        with patch.object(ticket, "gh_json", side_effect=fake_gh):
            return ticket.scope_overlap("o/r", {"number": issue_num, "body": body}, alongside=True)

    def test_started_evidence_and_docs_tickets_do_not_block_alongside_code_start(self):
        started = [
            {"number": 345, "body": self.EVIDENCE_345},
            {"number": 356, "body": self.DOCS_PURE},
            {"number": 382, "body": self.INLINE_IN_382},
            {"number": 390, "body": self.README_MD},
            {"number": 391, "body": self.HARBOR_TASK},
        ]
        self.assertEqual(self.run_overlap(463, self.CODE_463, started), [])

    def test_evidence_and_docs_target_tickets_can_start_alongside(self):
        started = [{"number": 463, "body": self.CODE_463}]
        for num, body in (
            (345, self.EVIDENCE_345),
            (356, self.DOCS_PURE),
            (382, self.INLINE_IN_382),
            (390, self.README_MD),
            (391, self.HARBOR_TASK),
        ):
            with self.subTest(num=num):
                self.assertEqual(self.run_overlap(num, body, started), [])

    def test_evidence_target_still_refuses_when_started_ticket_is_unscoped(self):
        with self.assertRaises(ticket.Refuse) as ctx:
            self.run_overlap(345, self.EVIDENCE_345, [{"number": 500, "body": self.UNSCOPED}])
        self.assertIn("#500 is started and names no files", str(ctx.exception))

    def test_truly_unscoped_or_mixed_docs_code_tickets_still_refuse_alongside(self):
        with self.assertRaises(ticket.Refuse) as ctx:
            self.run_overlap(500, self.UNSCOPED, [])
        self.assertIn("Scope In that names a readable file", str(ctx.exception))
        with self.assertRaises(ticket.Refuse) as ctx2:
            self.run_overlap(463, self.CODE_463, [{"number": 500, "body": self.UNSCOPED}])
        self.assertIn("#500 is started and names no files", str(ctx2.exception))
        with self.assertRaises(ticket.Refuse):
            self.run_overlap(502, "## Scope\nIn:\n- `evidence/../bot1/a.js`: bad.\n", [])
        with self.assertRaises(ticket.Refuse):
            self.run_overlap(
                505,
                "## Scope and non-goals\nIn:\n- `docs/run.md`: also edit `bot1/executor.js`.\nOut: none.\n",
                [{"number": 463, "body": self.CODE_463}],
            )

    def test_overlapping_code_tickets_still_detected(self):
        started = [{"number": 463, "body": self.CODE_463}]
        self.assertEqual(self.run_overlap(464, self.CODE_463, started), [(463, "bot1/executor.js")])
        self.assertEqual(self.run_overlap(503, self.DOCS_PLUS_CODE_PROSE, started), [(463, "bot1/executor.js")])
        inline_docs = "## Scope and non-goals\nIn: Edit `bot1/executor.js`\n- `docs/run.md`: notes.\nOut: none.\n"
        self.assertEqual(self.run_overlap(504, inline_docs, started), [(463, "bot1/executor.js")])
        inline_code = "## Scope and non-goals\nIn: Edit `bot1/executor.js`\n- `bot1/parser.js`: notes.\nOut: none.\n"
        self.assertEqual(self.run_overlap(506, inline_code, started), [(463, "bot1/executor.js")])

