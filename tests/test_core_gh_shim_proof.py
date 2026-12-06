"""Proof tests for Stage 2 P1.3b: merge_watch shim onto Tier-0 core_gh."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from coordinator.bin import core_gh, merge_watch
from scripts import design_matrix

ROOT = Path(__file__).resolve().parents[1]


class MergeWatchShimDelegationProof(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.jdir = self.root / "journal"
        self.jdir.mkdir()
        self.state = self.root / "cursors.json"
        self.repo = "o/demo"
        self.now = time.time()
        self.merged_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 3600))
        self.env = {"COORD_JOURNAL_DIR": str(self.jdir), "COORD_INBOX_HOOK": "off"}

    def test_constants_and_direct_functions_delegate_to_core_gh(self) -> None:
        self.assertIs(merge_watch.journal, core_gh.journal)
        self.assertIs(merge_watch.REFS, core_gh.REFS)
        self.assertIs(merge_watch.LANE_EV, core_gh.LANE_EV)
        self.assertEqual(merge_watch.STATE, core_gh.STATE)
        self.assertEqual(merge_watch.TICKETS, core_gh.TICKETS)
        self.assertEqual(merge_watch.LOOKBACK, core_gh.LOOKBACK)
        self.assertEqual(merge_watch.LIMIT, core_gh.LIMIT)
        self.assertIs(merge_watch._REQUIRED_HEALTH_TICKS, core_gh._REQUIRED_HEALTH_TICKS)

        self.assertIs(merge_watch.watched_repos, core_gh.watched_repos)
        self.assertIs(merge_watch.gh_merged, core_gh.gh_merged)
        self.assertIs(merge_watch.classify_path, core_gh.classify_path)
        self.assertIs(merge_watch.post_merge_watch, core_gh.post_merge_watch)
        self.assertIs(merge_watch.revert_merge, core_gh.revert_merge)

    def test_emit_merged_once_delegates_and_respects_patched_journal(self) -> None:
        fields = {"path": "human", "merged_at": self.merged_at}
        with patch.dict(os.environ, self.env, clear=False):
            with patch.object(core_gh, "emit_merged_once", wraps=core_gh.emit_merged_once) as spy:
                row = merge_watch.emit_merged_once(self.repo, 41, "a" * 40, 41, fields, self.now)
        spy.assert_called_once_with(self.repo, 41, "a" * 40, 41, fields, self.now)
        self.assertIsInstance(row, dict)
        assert isinstance(row, dict)
        self.assertEqual(row["pr"], 41)

        fake_journal = Mock()
        fake_journal.emit.return_value = {"event": "merged", "pr": 42}
        with patch.object(merge_watch, "journal", fake_journal):
            patched = merge_watch.emit_merged_once(self.repo, 42, "b" * 40, 42, fields, self.now)
        self.assertEqual(patched, {"event": "merged", "pr": 42})
        fake_journal.emit.assert_called_once_with(
            "merged", "merge_watch", repo=self.repo, pr=42, head="b" * 40, ticket=42, **fields
        )

    def test_run_watch_delegates_to_core_gh_and_honors_shim_patches(self) -> None:
        prs = [
            {
                "number": 101,
                "headRefOid": "a" * 40,
                "body": "Refs #101\n",
                "mergedAt": self.merged_at,
                "mergedBy": {"login": "dev", "is_bot": False},
            },
            {
                "number": 102,
                "headRefOid": "b" * 40,
                "body": "Refs #102\n",
                "mergedAt": self.merged_at,
                "mergedBy": {"login": "dev", "is_bot": False},
            },
        ]

        def fake_gh(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps(prs), "")

        seen: list[int] = []
        real_emit = merge_watch.emit_merged_once

        def intercept_emit(
            repo: str,
            number: int,
            head: str,
            ticket: int | None,
            fields: dict[str, object],
            now: float | None = None,
        ) -> dict[str, object] | None:
            seen.append(number)
            if number == 101:
                return None
            return real_emit(repo, number, head, ticket, fields, now)

        with patch.dict(os.environ, self.env, clear=False):
            with patch.object(core_gh, "run_watch", wraps=core_gh.run_watch) as watch_spy:
                with patch.object(merge_watch, "emit_merged_once", side_effect=intercept_emit) as emit_mock:
                    written = merge_watch.run_watch(
                        state_path=str(self.state),
                        lookback_days=3,
                        now=self.now,
                        run=fake_gh,
                        repos={self.repo: {}},
                    )
        watch_spy.assert_called_once()
        self.assertEqual(emit_mock.call_count, 2)
        self.assertEqual(seen, [101, 102])
        self.assertEqual(written, 1)
        # Cursor held because PR 101 emit returned None.
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8")), {})

        with patch.dict(os.environ, self.env, clear=False):
            with patch.object(merge_watch, "watched_repos", return_value={self.repo: {}}) as repos_mock:
                with patch.object(merge_watch, "gh_merged", return_value=[]) as gh_mock:
                    written2 = merge_watch.run_watch(
                        state_path=str(self.state),
                        lookback_days=3,
                        now=self.now,
                    )
        repos_mock.assert_called_once_with()
        gh_mock.assert_called_once()
        self.assertEqual(written2, 0)

    def test_main_delegates_to_core_gh_merge_watch_main(self) -> None:
        with patch.object(core_gh, "merge_watch_main", return_value=0) as main_spy:
            rc = merge_watch.main(["--dry-run"])
        self.assertEqual(rc, 0)
        main_spy.assert_called_once_with(["--dry-run"])


class CoreGhScriptImportAndDesignMatrixTier0Proof(unittest.TestCase):
    def test_script_mode_import_resolves_core_gh(self) -> None:
        code = (
            "import core_gh, merge_watch; "
            "assert merge_watch.journal is core_gh.journal; "
            "assert merge_watch.REFS is core_gh.REFS; "
            "assert merge_watch.watched_repos is core_gh.watched_repos; "
            "assert merge_watch.gh_merged is core_gh.gh_merged; "
            "assert merge_watch.classify_path is core_gh.classify_path; "
            "assert merge_watch.post_merge_watch is core_gh.post_merge_watch; "
            "assert merge_watch.revert_merge is core_gh.revert_merge"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": str(ROOT / "coordinator" / "bin")},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_core_gh_registered_in_tier_zero_without_violations(self) -> None:
        self.assertIn("core_gh", design_matrix.TIERS[0].split())
        self.assertEqual(design_matrix.TIER.get("core_gh"), 0)
        self.assertEqual(design_matrix.tier(Path("coordinator/bin/core_gh.py")), 0)

        rows = design_matrix.measure()
        self.assertIn(
            ("import", Path("coordinator/bin/merge_watch.py"), Path("coordinator/bin/core_gh.py")),
            rows,
        )
        findings = design_matrix.violations(rows)
        self.assertNotIn("import coordinator/bin/merge_watch.py -> coordinator/bin/core_gh.py", findings)
        core_gh_violations = [item for item in findings if "core_gh.py" in item]
        self.assertEqual(core_gh_violations, [])


if __name__ == "__main__":
    unittest.main()
