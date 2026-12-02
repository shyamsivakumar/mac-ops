import json
import unittest
from subprocess import CalledProcessError

from scripts.design_matrix import ROOT, frdp_blocks, frdp_cells, git


POLICY = "policy/fr_dp.json"
BASELINE = "policy/fr_dp_baseline.json"


def measured_cells(ref=None):
    data = git(ROOT, "show", f"{ref}:{POLICY}") if ref else (ROOT / POLICY).read_bytes()
    policy = json.loads(data)
    cells = frdp_cells(ROOT, policy, ref)
    order = [job for block in frdp_blocks(sorted(policy), cells) for job in block]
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


class FrdpBaselineTests(unittest.TestCase):
    def test_baseline_can_only_shrink(self):
        try:
            baseline = baseline_cells((ROOT / BASELINE).read_bytes())
            main = git(ROOT, "rev-parse", "--verify", "refs/remotes/origin/main").decode().strip()
            if git(ROOT, "ls-tree", main, "--", BASELINE):
                prior = baseline_cells(git(ROOT, "show", f"{main}:{BASELINE}"))
            else:
                prior = measured_cells(ref=main).keys()
            measured = measured_cells()
        except (OSError, SyntaxError, ValueError, CalledProcessError) as exc:
            self.fail(f"frdp_baseline: {exc}")

        findings = []
        for cell in sorted(measured.keys() - baseline):
            path, line = measured[cell]
            findings.append(f"New coupled cell: {cell} at {path}:{line}")
        for cell in sorted(baseline - measured.keys()):
            findings.append(f"Stale coupled cell: {cell}")
        for cell in sorted(baseline - prior):
            findings.append(f"Baseline added a cell since origin/main: {cell}")
        if findings:
            summary = f"{len(measured)} measured coupled cells, {len(baseline)} in the baseline"
            self.fail("\n".join([summary, *findings]))
