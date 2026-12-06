from __future__ import annotations

import ast
import contextlib
import inspect
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BIN_DIR = ROOT / "coordinator/bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

from coordinator.bin import gh_gateway, inbox, inbox_poll  # noqa: E402
from scripts import design_matrix, part_map_check  # noqa: E402

INBOX_FILE = BIN_DIR / "inbox.py"
POLL_FILE = BIN_DIR / "inbox_poll.py"

DELEGATORS = {
    "configured_repos": "poll_configured_repos",
    "fetch": "poll_fetch",
    "_int": "_poll_int",
    "_valid": "_poll_valid",
    "poll_prs": "poll_prs",
    "ci_contexts": "poll_ci_contexts",
    "fetch_status": "poll_fetch_status",
    "poll_ci": "poll_ci",
    "_mark": "_poll_mark",
    "_epoch": "_poll_epoch",
    "_poll_pr": "_poll_pr",
}

EXPECTED_SIGNATURES = {
    "configured_repos": "()",
    "fetch": "(repo)",
    "_int": "(value)",
    "_valid": "(pr)",
    "poll_prs": "(repos, fetch, *, now)",
    "ci_contexts": "()",
    "fetch_status": "(repo)",
    "poll_ci": "(repos, fetch_status, *, now)",
    "_mark": "(conn, key, ts)",
    "_epoch": "(stamp)",
    "_poll_pr": "(repo, pr, now)",
}


def _sample_pr(number: int, **extra: object) -> dict[str, object]:
    base: dict[str, object] = {
        "number": number,
        "headRefOid": "a" * 40,
        "isDraft": False,
        "createdAt": "2026-11-22T17:18:16Z",
        "labels": [],
        "reviews": [],
    }
    base.update(extra)
    return base


class InboxPollDelegationAndStructureProof(unittest.TestCase):
    def test_inbox_poll_is_thin_shim_with_no_duplicate_logic(self) -> None:
        self.assertIs(inbox_poll.inbox, inbox)
        self.assertIs(inbox_poll.gh_gateway, gh_gateway)
        self.assertEqual(inbox_poll.LIMIT, inbox.POLL_LIMIT)
        self.assertEqual(inbox_poll.FIELDS, inbox.POLL_FIELDS)
        self.assertEqual(inbox_poll.HUMAN_LABEL, inbox.POLL_HUMAN_LABEL)
        self.assertEqual(inbox_poll.CI_CONTEXTS, inbox.POLL_CI_CONTEXTS)

        source = POLL_FILE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_defs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        self.assertEqual(set(top_defs), set(DELEGATORS))

        for shim_name, target_name in DELEGATORS.items():
            with self.subTest(delegator=shim_name):
                self.assertTrue(hasattr(inbox, target_name), f"inbox missing {target_name}")
                node = top_defs[shim_name]
                self.assertIsInstance(node, ast.FunctionDef)
                assert isinstance(node, ast.FunctionDef)
                self.assertEqual(len(node.body), 1, f"inbox_poll.{shim_name} must be a 1-statement delegator")
                self.assertIsInstance(node.body[0], ast.Return)
                self.assertIn(f"_inbox.{target_name}(", ast.unparse(node))
                self.assertEqual(
                    str(inspect.signature(getattr(inbox_poll, shim_name))),
                    EXPECTED_SIGNATURES[shim_name],
                )

        for forbidden in (
            "SELECT ",
            "INSERT ",
            "json.loads",
            "fromisoformat",
            "re.fullmatch",
            "import json",
            "import os",
            "import re",
            "import subprocess",
            "import sys",
            "from datetime",
        ):
            self.assertNotIn(forbidden, source)

    def test_inbox_does_not_import_gh_gateway_and_part_map_and_matrix_stay_clean(self) -> None:
        inbox_tree = ast.parse(INBOX_FILE.read_text(encoding="utf-8"))
        imported_modules: set[str] = set()
        for node in ast.walk(inbox_tree):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported_modules.add(node.module.split(".")[0])
                imported_modules.update(alias.name.split(".")[0] for alias in node.names)
        self.assertNotIn("gh_gateway", imported_modules)

        expected_map, _, _ = part_map_check.render(ROOT)
        self.assertEqual((ROOT / part_map_check.MAP).read_text(encoding="utf-8"), expected_map)

        self.assertEqual(design_matrix.TIER["inbox"], design_matrix.TIER["inbox_poll"])
        baseline_raw = (ROOT / design_matrix.BASELINE).read_bytes()
        expected = set()
        for edge, targets in json.loads(baseline_raw).items():
            kind, source = edge.split(" ", 1)
            for target in targets:
                expected.add(
                    f"writer coordinator/{target} -> {source}"
                    if kind == "writer"
                    else f"{kind} coordinator/{source} -> coordinator/{target}"
                )
        self.assertSetEqual(design_matrix.violations(design_matrix.measure()), expected)

    def test_script_and_package_import_parity(self) -> None:
        for snippet in (
            "import sys; sys.path.insert(0, 'coordinator/bin'); "
            "import gh_gateway, inbox, inbox_poll; "
            "assert inbox_poll.inbox is inbox and inbox_poll.gh_gateway is gh_gateway",
            "from coordinator.bin import gh_gateway, inbox, inbox_poll; "
            "assert inbox_poll.inbox is inbox and inbox_poll.gh_gateway is gh_gateway",
        ):
            with self.subTest(snippet=snippet[:30]):
                proc = subprocess.run(
                    [sys.executable, "-c", snippet],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)


class InboxPollDirectHelpersProof(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="inbox-poll-proof-")
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(os.environ, {"COORD_INBOX_DIR": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)

    def _rows(self, kind: str) -> list[tuple[object, ...]]:
        with inbox.txn() as conn:
            return [
                (r["dedupe_key"], r["tier"], None if r["payload"] is None else json.loads(r["payload"]))
                for r in conn.execute("SELECT dedupe_key, tier, payload FROM inbox WHERE kind=? ORDER BY id", (kind,))
            ]

    def test_pure_validators_env_parsers_and_epoch(self) -> None:
        with mock.patch.dict(os.environ, {"COORD_INBOX_REPOS": " a/b , , c/d "}):
            self.assertEqual(inbox.poll_configured_repos(), ["a/b", "c/d"])
            self.assertEqual(inbox_poll.configured_repos(), ["a/b", "c/d"])
        with mock.patch.dict(os.environ, {"COORD_INBOX_REPOS": ""}):
            self.assertEqual(inbox.poll_configured_repos(), [])

        with mock.patch.dict(os.environ, {"COORD_INBOX_CI_CONTEXTS": " x/y , , z/w "}):
            self.assertEqual(inbox.poll_ci_contexts(), frozenset({"x/y", "z/w"}))
        with mock.patch.dict(os.environ, {"COORD_INBOX_CI_CONTEXTS": ""}):
            self.assertEqual(inbox.poll_ci_contexts(), frozenset({"srw/agent-check"}))
            self.assertEqual(inbox.poll_ci_contexts(default="custom/a, custom/b"), frozenset({"custom/a", "custom/b"}))

        self.assertTrue(inbox._poll_int(0))
        self.assertTrue(inbox._poll_int(2 ** 63 - 1))
        self.assertTrue(inbox._poll_int(-(2 ** 63 - 1)))
        for bad in (True, False, 2 ** 63, -(2 ** 63), "1", 1.5, None):
            self.assertFalse(inbox._poll_int(bad), f"expected False for {bad!r}")

        self.assertTrue(inbox._poll_valid(_sample_pr(7)))
        for bad_pr in (None, [], {"number": True, "headRefOid": "a", "createdAt": "b"}, {"number": 1, "headRefOid": 1, "createdAt": "b"}, {"number": 1, "headRefOid": "a"}):
            self.assertFalse(inbox._poll_valid(bad_pr))

        self.assertEqual(inbox._poll_epoch("2026-11-22T17:18:16Z"), inbox._poll_epoch("2026-11-22T17:18:16+00:00"))

    def test_poll_fetch_and_fetch_status_direct(self) -> None:
        calls: list[tuple[list[str], dict[str, object]]] = []
        replies = [
            (0, json.dumps([{"number": 1}, {"number": 2}]), ""),
            (1, "", "gh failure"),
            (0, "not-json", ""),
            (0, json.dumps({"sha": "a" * 40, "statuses": [], "total_count": 0, "ignored": True}), ""),
            (0, json.dumps(["not", "a", "dict"]), ""),
            (2, "", "api error"),
        ]

        def fake_run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            calls.append((argv, kw))
            rc, out, err = replies.pop(0)
            return subprocess.CompletedProcess(argv, rc, out, err)

        with contextlib.redirect_stderr(io.StringIO()) as err:
            prs = inbox.poll_fetch("o/r", fake_run, lambda: 42, limit=2, fields="number")
        self.assertEqual(prs, [{"number": 1}, {"number": 2}])
        self.assertIn("2 open pull requests returned", err.getvalue())
        self.assertEqual(calls[0][0], ["gh", "pr", "list", "-R", "o/r", "--state", "open", "--limit", "2", "--json", "number"])
        self.assertEqual(calls[0][1], {"timeout": 120, "limit": 42, "caller_name": "inbox_poll"})

        with self.assertRaisesRegex(RuntimeError, "gh pr list exit 1"):
            inbox.poll_fetch("o/r", fake_run, lambda: 42)
        with self.assertRaises(ValueError):
            inbox.poll_fetch("o/r", fake_run, lambda: 42)

        self.assertEqual(
            inbox.poll_fetch_status("o/r", fake_run, lambda: 7),
            {"sha": "a" * 40, "statuses": [], "total_count": 0},
        )
        self.assertEqual(inbox.poll_fetch_status("o/r", fake_run, lambda: 7), ["not", "a", "dict"])
        with self.assertRaisesRegex(RuntimeError, "gh api exit 2"):
            inbox.poll_fetch_status("o/r", fake_run, lambda: 7)

    def test_poll_prs_direct_lifecycle_activation_and_errors(self) -> None:
        prs = [
            _sample_pr(1, isDraft=True, labels=[{"name": "merge:human-ok"}], reviews=[
                {"id": "R1", "state": "APPROVED", "submittedAt": "2026-11-22T18:00:00Z"},
                {"id": "R2", "state": "PENDING", "submittedAt": "2026-11-22T18:01:00Z"},
                "not-a-dict",
            ]),
            {"bad": "pr"},
            _sample_pr(2, reviews=[{"id": "Rbad", "state": "APPROVED", "submittedAt": "not-a-ts"}]),
        ]

        def fetcher(repo: str) -> object:
            if repo == "err/r":
                raise RuntimeError("secret-error-body")
            if repo == "bad/type":
                return {"not": "list"}
            return prs

        with contextlib.redirect_stderr(io.StringIO()) as err:
            count = inbox.poll_prs(["err/r", "bad/type", "o/r"], fetcher, now=100.0)
        self.assertEqual(count, 4)
        self.assertIn("err/r: fetch failed: RuntimeError", err.getvalue())
        self.assertNotIn("secret-error-body", err.getvalue())
        self.assertIn("bad/type: fetch returned dict, not a list", err.getvalue())
        self.assertIn("o/r: skipped a malformed pull request", err.getvalue())
        self.assertIn("o/r#2: skipped: ValueError", err.getvalue())

        self.assertEqual(self._rows("pr_opened"), [("pr_opened:o/r#1:", "batch", {"draft": True})])
        self.assertEqual(self._rows("pr_review"), [("pr_review:o/r#1:R1", "batch", {"review": "R1", "state": "APPROVED"})])
        self.assertEqual(
            self._rows("human_signal"),
            [
                ("human_signal:o/r#1:merge:human-ok", "wake", {"verified": False, "label": "merge:human-ok"}),
                ("human_signal:o/r#1:R1", "wake", {"verified": False, "review": "R1"}),
            ],
        )

        # Second poll with new head enqueues only pr_new_head
        prs[0]["headRefOid"] = "b" * 40
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(inbox.poll_prs(["o/r"], lambda r: [prs[0]], now=110.0), 1)
        self.assertEqual(self._rows("pr_new_head"), [("pr_new_head:o/r#1:" + "b" * 40, "batch", None)])

    def test_poll_pr_activation_cutoff_marks_seen_without_enqueuing(self) -> None:
        with inbox.txn() as conn:
            conn.execute("INSERT INTO meta(k, v) VALUES (?, ?)", ("activated_at", str(inbox._poll_epoch("2026-11-23T00:00:00Z"))))
        old_pr = _sample_pr(
            9,
            labels=[{"name": "merge:human-ok"}],
            reviews=[
                {"id": "R-old", "state": "APPROVED", "submittedAt": "2026-11-22T23:59:59Z"},
                {"id": "R-new", "state": "COMMENTED", "submittedAt": "2026-11-23T00:00:01Z"},
            ],
        )
        self.assertEqual(inbox._poll_pr("o/r", old_pr, 200.0), 2)
        self.assertEqual(self._rows("pr_opened"), [])
        self.assertEqual(self._rows("pr_review"), [("pr_review:o/r#9:R-new", "batch", {"review": "R-new", "state": "COMMENTED"})])
        self.assertEqual(self._rows("human_signal"), [("human_signal:o/r#9:R-new", "wake", {"verified": False, "review": "R-new"})])

    def test_poll_ci_direct_tiers_warnings_and_budget_error(self) -> None:
        sha = "d" * 40
        replies: dict[str, object] = {
            "err/r": OSError("disk"),
            "bad/type": ["not-dict"],
            "bad/sha": {"sha": "short", "statuses": []},
            "empty/r": {"sha": sha, "statuses": [{"context": "other/ci", "state": "failure"}]},
            "o/r": {
                "sha": sha,
                "total_count": 5,
                "statuses": [
                    None,
                    {"context": "srw/agent-check", "state": "pending"},
                    {"context": "srw/agent-check", "state": "success"},
                    {"context": "srw/agent-check", "state": "failure"},
                ],
            },
        }

        def fetcher(repo: str) -> object:
            val = replies[repo]
            if isinstance(val, Exception):
                raise val
            return val

        with contextlib.redirect_stderr(io.StringIO()) as err:
            count = inbox.poll_ci(list(replies), fetcher, now=50.0)
        self.assertEqual(count, 2)
        self.assertIn("err/r: fetch failed: OSError", err.getvalue())
        self.assertIn("bad/type: fetch returned list, not a dict", err.getvalue())
        self.assertIn("bad/sha: skipped a malformed status reply", err.getvalue())
        self.assertIn("empty/r: no Mac-published status", err.getvalue())
        self.assertIn("o/r: 5 statuses, 4 returned; the rest are not polled", err.getvalue())
        self.assertEqual(
            self._rows("ci_main"),
            [
                (f"ci_main:o/r:{sha}:srw/agent-check:success", "batch", {"context": "srw/agent-check", "state": "success"}),
                (f"ci_main:o/r:{sha}:srw/agent-check:failure", "wake", {"context": "srw/agent-check", "state": "failure"}),
            ],
        )

        class CustomBudget(RuntimeError):
            pass

        with self.assertRaises(CustomBudget):
            inbox.poll_ci(["o/r"], lambda r: (_ for _ in ()).throw(CustomBudget("stop")), now=60.0, budget_error=CustomBudget)
        with self.assertRaises(CustomBudget):
            inbox.poll_prs(["o/r"], lambda r: (_ for _ in ()).throw(CustomBudget("stop")), now=60.0, budget_error=CustomBudget)


class InboxPollMonkeypatchSeamsProof(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="inbox-poll-seams-")
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(os.environ, {"COORD_INBOX_DIR": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_gh_gateway_limit_fields_and_budget_error_seams(self) -> None:
        seen_calls: list[tuple[list[str], int]] = []

        def fake_run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            seen_calls.append((argv, int(kw["limit"])))
            if "api" in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"sha": "e" * 40, "statuses": [], "total_count": 0}), "")
            return subprocess.CompletedProcess(argv, 0, "[]", "")

        with (
            mock.patch.object(inbox_poll.gh_gateway, "run", fake_run),
            mock.patch.object(inbox_poll.gh_gateway, "floor", lambda: 99),
            mock.patch.object(inbox_poll, "LIMIT", 7),
            mock.patch.object(inbox_poll, "FIELDS", "number,headRefOid"),
        ):
            self.assertEqual(inbox_poll.fetch("o/r"), [])
            self.assertEqual(inbox_poll.fetch_status("o/r"), {"sha": "e" * 40, "statuses": [], "total_count": 0})
        self.assertEqual(
            seen_calls,
            [
                (["gh", "pr", "list", "-R", "o/r", "--state", "open", "--limit", "7", "--json", "number,headRefOid"], 99),
                (["gh", "api", "repos/o/r/commits/HEAD/status?per_page=100"], 99),
            ],
        )

        def exhausted(_repo: str) -> object:
            raise inbox_poll.gh_gateway.ApiBudgetExhausted("floor")

        with self.assertRaises(gh_gateway.ApiBudgetExhausted):
            inbox_poll.poll_prs(["o/r"], exhausted, now=1.0)
        with self.assertRaises(gh_gateway.ApiBudgetExhausted):
            inbox_poll.poll_ci(["o/r"], exhausted, now=1.0)

    def test_inbox_stub_and_helper_monkeypatch_seams(self) -> None:
        txn_calls = 0
        insert_calls = 0

        @contextlib.contextmanager
        def counting_txn(deadline=None):
            nonlocal txn_calls
            txn_calls += 1
            with inbox.txn(deadline) as conn:
                yield conn

        def counting_insert(*args, **kwargs):
            nonlocal insert_calls
            insert_calls += 1
            return inbox._insert(*args, **kwargs)

        stub = SimpleNamespace(txn=counting_txn, _insert=counting_insert)
        with (
            mock.patch.object(inbox_poll, "inbox", stub),
            mock.patch.object(inbox_poll, "HUMAN_LABEL", "merge:custom-ok"),
            mock.patch.object(inbox_poll, "CI_CONTEXTS", "custom/check"),
            mock.patch.dict(os.environ, {"COORD_INBOX_CI_CONTEXTS": ""}),
        ):
            self.assertEqual(inbox_poll.ci_contexts(), frozenset({"custom/check"}))
            pr = _sample_pr(3, labels=[{"name": "merge:custom-ok"}])
            self.assertEqual(inbox_poll.poll_prs(["o/r"], lambda r: [pr], now=10.0), 2)
            sha = "f" * 40
            self.assertEqual(
                inbox_poll.poll_ci(
                    ["o/r"],
                    lambda r: {"sha": sha, "statuses": [{"context": "custom/check", "state": "error"}]},
                    now=11.0,
                ),
                1,
            )
        self.assertEqual(txn_calls, 2)
        self.assertEqual(insert_calls, 3)

    def test_internal_helper_patch_seams_intercept_delegation(self) -> None:
        valid_seen: list[object] = []
        poll_pr_seen: list[tuple[str, int, float]] = []

        with (
            mock.patch.object(inbox_poll, "_valid", side_effect=lambda pr: (valid_seen.append(pr) or True)),
            mock.patch.object(inbox_poll, "_poll_pr", side_effect=lambda r, pr, now: (poll_pr_seen.append((r, pr["number"], now)) or 5)),
        ):
            self.assertEqual(inbox_poll.poll_prs(["o/r"], lambda r: [_sample_pr(42)], now=12.0), 5)
        self.assertEqual(len(valid_seen), 1)
        self.assertEqual(poll_pr_seen, [("o/r", 42, 12.0)])

        marked: list[tuple[str, float]] = []
        with (
            mock.patch.object(inbox_poll, "_mark", side_effect=lambda conn, key, ts: marked.append((key, ts))),
            mock.patch.object(inbox_poll, "_epoch", return_value=500.0),
        ):
            self.assertEqual(inbox_poll._poll_pr("o/r", _sample_pr(43), 600.0), 1)
        self.assertEqual(marked, [("pr_new_head:o/r#43:" + "a" * 40, 600.0)])


if __name__ == "__main__":
    unittest.main()
