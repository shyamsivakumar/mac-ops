from __future__ import annotations

import json
import unittest
from typing import Iterable, List, Mapping, Sequence, Set, Tuple

from scripts.design_matrix import ROOT, git
from tests import test_frdp_baseline
from tests.test_frdp_baseline import (
    BASELINE,
    above_diagonal,
    baseline_findings,
    measured_graph,
)

PR_2081_MERGE_BASE = "a65e2d7b8817caf93ca3d0732e8671607e443560"
PR_2081_COMMIT = "f7fc8a61f1807946f427a18beb5cba9ce37b6ff9"
RELOCATED_FILES = frozenset(
    {
        "coordinator/bin/history_store.py",
        "coordinator/bin/journal_coverage.py",
    }
)


def parse_baseline(raw: bytes | str) -> Set[str]:
    try:
        cells = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{BASELINE} is not valid JSON: {exc}") from None
    if not isinstance(cells, list):
        raise ValueError(f"{BASELINE} must be a JSON list")
    seen: Set[str] = set()
    for item in cells:
        if not isinstance(item, str):
            raise ValueError(f"{BASELINE} entries must be strings")
        source, sep, target = item.partition(" -> ")
        if not sep or not source.strip() or not target.strip() or " -> " in target:
            raise ValueError(f"{BASELINE} contains malformed edge {item!r}")
        if item in seen:
            raise ValueError(f"{BASELINE} contains duplicate cell {item!r}")
        seen.add(item)
    return seen


def edge_names(edges: Mapping[Tuple[str, str], object]) -> Set[str]:
    return {f"{source} -> {target}" for source, target in edges}


def find_unneeded_allowances(
    baseline: Iterable[str],
    merge_base_baseline: Iterable[str],
    merge_base_edges: Mapping[Tuple[str, str], object],
    needed_after_relocation: Iterable[str],
) -> List[str]:
    base_set = set(baseline)
    prior_set = set(merge_base_baseline)
    known = edge_names(merge_base_edges)
    needed = set(needed_after_relocation)
    return [
        cell
        for cell in sorted(base_set - prior_set)
        if cell not in known or cell not in needed
    ]


def audit_baseline_against_merge_base(
    baseline: Iterable[str],
    merge_base_baseline: Iterable[str],
    merge_base_edges: Mapping[Tuple[str, str], object],
    head_above: Mapping[str, object],
    needed_after_relocation: Iterable[str],
) -> List[str]:
    base_set = set(baseline)
    prior_set = set(merge_base_baseline)
    findings: List[str] = []
    for cell in find_unneeded_allowances(
        base_set, prior_set, merge_base_edges, needed_after_relocation
    ):
        findings.append(f"Unneeded allowance beyond #2081 merge base: {cell}")
    for cell in sorted(head_above.keys() - base_set):
        findings.append(f"Missing live coupled cell: {cell}")
    for cell in sorted(base_set - head_above.keys()):
        findings.append(f"Stale baseline cell: {cell}")
    if len(base_set) > len(prior_set):
        findings.append(
            f"Baseline grew beyond #2081 merge base: {len(prior_set)} -> {len(base_set)}"
        )
    return findings


def _relocation_only_needed(
    merge_base_jobs: Sequence[str],
    merge_base_edges: Mapping[Tuple[str, str], Tuple[object, int]],
    pr_2081_edges: Mapping[Tuple[str, str], Tuple[object, int]],
) -> Set[str]:
    removed = set(merge_base_edges) - set(pr_2081_edges)
    relocated_edges = {
        edge: loc for edge, loc in merge_base_edges.items() if edge not in removed
    }
    return set(above_diagonal(merge_base_jobs, relocated_edges))


class FrdpBaselineShrunkProofTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.merge_base_jobs, cls.merge_base_edges = measured_graph(ref=PR_2081_MERGE_BASE)
        cls.pr_2081_jobs, cls.pr_2081_edges = measured_graph(ref=PR_2081_COMMIT)
        cls.head_jobs, cls.head_edges = measured_graph()
        cls.merge_base_baseline = parse_baseline(
            git(ROOT, "show", f"{PR_2081_MERGE_BASE}:{BASELINE}")
        )
        cls.head_baseline = parse_baseline((ROOT / BASELINE).read_bytes())
        cls.head_above = above_diagonal(cls.head_jobs, cls.head_edges)
        cls.needed_after_relocation = _relocation_only_needed(
            cls.merge_base_jobs, cls.merge_base_edges, cls.pr_2081_edges
        )

    def test_pr_2081_only_removed_relocated_edge_and_added_zero_edges(self) -> None:
        added_in_2081 = set(self.pr_2081_edges) - set(self.merge_base_edges)
        removed_in_2081 = set(self.merge_base_edges) - set(self.pr_2081_edges)
        self.assertEqual(added_in_2081, set())
        self.assertEqual(removed_in_2081, {("Report", "Close")})
        removed_path, _ = self.merge_base_edges[("Report", "Close")]
        self.assertIn(str(removed_path), RELOCATED_FILES)

    def test_baseline_diff_against_2081_merge_base_has_zero_unneeded_allowances(self) -> None:
        findings = audit_baseline_against_merge_base(
            self.head_baseline,
            self.merge_base_baseline,
            self.merge_base_edges,
            self.head_above,
            self.needed_after_relocation,
        )
        self.assertEqual(findings, [])
        self.assertLessEqual(len(self.head_baseline), len(self.merge_base_baseline))

    def test_each_kept_extra_allowance_is_required_by_live_code(self) -> None:
        relocation_extras = sorted(self.needed_after_relocation - self.merge_base_baseline)
        self.assertGreater(len(relocation_extras), 0)
        extras = sorted(self.head_baseline - self.merge_base_baseline)
        merge_base_names = edge_names(self.merge_base_edges)
        for cell in extras:
            self.assertIn(cell, merge_base_names)
            self.assertIn(cell, self.needed_after_relocation)
            source, target = cell.split(" -> ", 1)
            self.assertIn((source, target), self.head_edges)
            path, _ = self.head_edges[(source, target)]
            self.assertTrue(str(path).startswith("coordinator/"), str(path))
            findings = baseline_findings(
                self.head_baseline - {cell},
                self.head_above,
                self.merge_base_baseline,
                self.merge_base_edges,
            )
            self.assertTrue(
                any(f"New coupled cell: {cell} " in line for line in findings),
                f"Dropping {cell} did not fail frdp check: {findings}",
            )
        reverted_findings = baseline_findings(
            self.merge_base_baseline,
            self.head_above,
            self.merge_base_baseline,
            self.merge_base_edges,
        )
        for cell in extras:
            self.assertTrue(
                any(f"New coupled cell: {cell} " in line for line in reverted_findings),
                reverted_findings,
            )

    def test_live_frdp_baseline_check_passes_on_head(self) -> None:
        suite = unittest.TestSuite(
            [test_frdp_baseline.FrdpBaselineTests("test_baseline_can_only_shrink")]
        )
        result = unittest.TestResult()
        suite.run(result)
        self.assertEqual(result.testsRun, 1)
        self.assertTrue(
            result.wasSuccessful(),
            f"errors={result.errors} failures={result.failures}",
        )

    def test_rejects_unneeded_allowance_that_merge_base_lacked(self) -> None:
        new_edge = "Model -> Schedule"
        self.assertNotIn(("Model", "Schedule"), self.merge_base_edges)
        self.assertEqual(
            find_unneeded_allowances(
                self.head_baseline | {new_edge},
                self.merge_base_baseline,
                self.merge_base_edges,
                self.needed_after_relocation,
            ),
            [new_edge],
        )

        below_diag_candidates = sorted(
            edge_names(self.merge_base_edges)
            - self.merge_base_baseline
            - self.needed_after_relocation
        )
        self.assertGreater(len(below_diag_candidates), 0)
        unneeded_existing = below_diag_candidates[0]
        self.assertEqual(
            find_unneeded_allowances(
                self.head_baseline | {unneeded_existing},
                self.merge_base_baseline,
                self.merge_base_edges,
                self.needed_after_relocation,
            ),
            [unneeded_existing],
        )

    def test_rejects_unneeded_allowance_even_when_head_graph_drifts(self) -> None:
        below_diag_candidates = sorted(
            edge_names(self.merge_base_edges)
            - self.merge_base_baseline
            - self.needed_after_relocation
        )
        self.assertGreater(len(below_diag_candidates), 0)
        reordered_edge = below_diag_candidates[0]
        extras = sorted(self.head_baseline - self.merge_base_baseline)
        dropped = extras[0] if extras else sorted(self.head_baseline)[0]
        drifted_above = dict(self.head_above)
        drifted_above.pop(dropped, None)
        drifted_above[reordered_edge] = ("coordinator/bin/drifted.py", 1)
        drifted_baseline = set(drifted_above)
        self.assertLessEqual(len(drifted_baseline), len(self.merge_base_baseline))
        findings = audit_baseline_against_merge_base(
            drifted_baseline,
            self.merge_base_baseline,
            self.merge_base_edges,
            drifted_above,
            self.needed_after_relocation,
        )
        self.assertEqual(
            findings,
            [f"Unneeded allowance beyond #2081 merge base: {reordered_edge}"],
        )

    def test_bad_input_raises_value_error(self) -> None:
        for bad in (
            b"{}",
            b"[123]",
            b'["A -> B", "A -> B"]',
            b'["A => B"]',
            b'[" -> B"]',
            b'["A -> "]',
            b'["A -> B -> C"]',
            b"not-json",
        ):
            with self.assertRaises(ValueError):
                parse_baseline(bad)

    def test_partial_swap_concealed_at_same_count_is_caught(self) -> None:
        extras = sorted(self.head_baseline - self.merge_base_baseline)
        dropped = extras[0] if extras else sorted(self.head_baseline)[0]
        swapped = (self.head_baseline - {dropped}) | {"Model -> Schedule"}
        self.assertEqual(len(swapped), len(self.head_baseline))
        swap_findings = audit_baseline_against_merge_base(
            swapped,
            self.merge_base_baseline,
            self.merge_base_edges,
            self.head_above,
            self.needed_after_relocation,
        )
        self.assertIn(
            "Unneeded allowance beyond #2081 merge base: Model -> Schedule",
            swap_findings,
        )
        self.assertIn(f"Missing live coupled cell: {dropped}", swap_findings)

    def test_multi_value_unneeded_allowances_all_reported(self) -> None:
        multi_bad = {"Claims -> Close", "Gate -> Report", "Model -> Schedule"}
        self.assertEqual(
            find_unneeded_allowances(
                self.head_baseline | multi_bad,
                self.merge_base_baseline,
                self.merge_base_edges,
                self.needed_after_relocation,
            ),
            sorted(multi_bad),
        )

    def test_mid_wait_baseline_mutation_caught(self) -> None:
        before_snapshot = set(self.head_baseline)
        mutated_snapshot = set(before_snapshot) | {"Gate -> Report"}
        self.assertEqual(
            audit_baseline_against_merge_base(
                before_snapshot,
                self.merge_base_baseline,
                self.merge_base_edges,
                self.head_above,
                self.needed_after_relocation,
            ),
            [],
        )
        mid_wait_findings = audit_baseline_against_merge_base(
            mutated_snapshot,
            self.merge_base_baseline,
            self.merge_base_edges,
            self.head_above,
            self.needed_after_relocation,
        )
        self.assertTrue(
            any("Gate -> Report" in line for line in mid_wait_findings),
            mid_wait_findings,
        )


if __name__ == "__main__":
    unittest.main()
