import json
import unittest
from subprocess import CalledProcessError

from scripts.design_matrix import ROOT, frdp_blocks, frdp_cells, git


POLICY = "policy/fr_dp.json"
BASELINE = "policy/fr_dp_baseline.json"


def measured_graph(ref=None):
    data = git(ROOT, "show", f"{ref}:{POLICY}") if ref else (ROOT / POLICY).read_bytes()
    policy = json.loads(data)
    return sorted(policy), frdp_cells(ROOT, policy, ref)


def above_diagonal(jobs, cells):
    order = [job for block in frdp_blocks(jobs, cells) for job in block]
    return {f"{source} -> {target}": cells[source, target]
            for index, source in enumerate(order) for target in order[index + 1:]
            if (source, target) in cells}


def baseline_cells(data):
    cells = json.loads(data)
    if not isinstance(cells, list) or any(not isinstance(cell, str) for cell in cells):
        raise ValueError(f"{BASELINE} must be a list of cell names")
    unique = set(cells)
    if len(unique) != len(cells):
        raise ValueError(f"{BASELINE} contains duplicate cells")
    return unique


def baseline_findings(baseline, measured, prior, main_edges):
    findings = []
    for cell in sorted(measured.keys() - baseline):
        path, line = measured[cell]
        findings.append(f"New coupled cell: {cell} at {path}:{line}")
    for cell in sorted(baseline - measured.keys()):
        findings.append(f"Stale coupled cell: {cell}")
    if len(baseline) > len(prior):
        findings.append(f"Baseline grew since origin/main: {len(prior)} -> {len(baseline)}")
    known_edges = {f"{source} -> {target}" for source, target in main_edges}
    for cell in sorted(baseline - prior - known_edges):
        findings.append(f"Baseline added a cell since origin/main: {cell}")
    return findings


class FrdpBaselineTests(unittest.TestCase):
    def test_baseline_can_only_shrink(self):
        try:
            baseline = baseline_cells((ROOT / BASELINE).read_bytes())
            main = git(ROOT, "rev-parse", "--verify", "refs/remotes/origin/main").decode().strip()
            main_jobs, main_edges = measured_graph(ref=main)
            if git(ROOT, "ls-tree", main, "--", BASELINE):
                prior = baseline_cells(git(ROOT, "show", f"{main}:{BASELINE}"))
            else:
                prior = set(above_diagonal(main_jobs, main_edges))
            measured = above_diagonal(*measured_graph())
        except (OSError, SyntaxError, ValueError, CalledProcessError) as exc:
            self.fail(f"frdp_baseline: {exc}")

        findings = baseline_findings(baseline, measured, prior, main_edges)
        if findings:
            summary = f"{len(measured)} measured coupled cells, {len(baseline)} in the baseline"
            self.fail("\n".join([summary, *findings]))

    def test_removing_below_diagonal_edge_can_shrink_baseline(self):
        jobs = ("A", "B", "C")
        main_edges = dict.fromkeys(
            (("A", "B"), ("A", "C"), ("B", "A"), ("B", "C"), ("C", "A")), ("fixture.py", 1)
        )
        prior = set(above_diagonal(jobs, main_edges))
        self.assertEqual(prior, {"A -> B", "A -> C"})
        branch_edges = main_edges.copy()
        del branch_edges["B", "A"]
        measured = above_diagonal(jobs, branch_edges)
        self.assertEqual(set(measured), {"C -> A"})
        self.assertEqual(baseline_findings(set(measured), measured, prior, main_edges), [])

    def test_existing_edge_cannot_raise_coupled_cell_count(self):
        jobs = ("A", "B")
        main_edges = {("A", "B"): ("fixture.py", 1)}
        prior = set(above_diagonal(jobs, main_edges))
        measured = above_diagonal(jobs, {**main_edges, ("B", "A"): ("fixture.py", 2)})
        self.assertEqual(prior, set())
        self.assertEqual(set(measured), {"A -> B"})
        self.assertEqual(baseline_findings(set(measured), measured, prior, main_edges),
                         ["Baseline grew since origin/main: 0 -> 1"])

    def test_new_edge_cannot_replace_coupled_cell_at_same_count(self):
        jobs = ("A", "B", "C")
        main_edges = {("A", "B"): ("fixture.py", 1), ("B", "A"): ("fixture.py", 2)}
        branch_edges = {("A", "C"): ("fixture.py", 1), ("C", "A"): ("fixture.py", 2)}
        prior = set(above_diagonal(jobs, main_edges))
        measured = above_diagonal(jobs, branch_edges)
        self.assertEqual(prior, {"A -> B"})
        self.assertEqual(set(measured), {"A -> C"})
        self.assertEqual(baseline_findings(set(measured), measured, prior, main_edges),
                         ["Baseline added a cell since origin/main: A -> C"])

def load_tests(loader, standard_tests, pattern):
    from tests import (
        case_answer_format,
        case_archive_failed_proof,
        case_archive_finished_threads_proof,
        case_core_names_no_backend,
        case_empirical_proof,
        case_frdp_grid_proof,
        case_invariant_check_cli,
        case_manifesto_shipped_proof,
        case_parking_thread_missing_retry,
        case_stable_prefix_proof,
        case_worktree_cleaner_commit_cache,
    )
    from tests._support import domain_load_tests

    return domain_load_tests(
        __name__,
        "MiscDomainTests",
        [
            case_answer_format,
            case_archive_failed_proof,
            case_archive_finished_threads_proof,
            case_core_names_no_backend,
            case_empirical_proof,
            case_frdp_grid_proof,
            case_invariant_check_cli,
            case_manifesto_shipped_proof,
            case_parking_thread_missing_retry,
            case_stable_prefix_proof,
            case_worktree_cleaner_commit_cache,
        ],
        groups=12,
    )(loader, standard_tests, pattern)
