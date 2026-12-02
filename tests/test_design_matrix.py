import json
import unittest
from scripts.design_matrix import BASELINE, ROOT, git, measure, violations


def allowances(data):
    for edge, targets in json.loads(data).items():
        kind, source = edge.split(" ", 1)
        for target in targets:
            yield f"writer coordinator/{target} -> {source}" if kind == "writer" else f"{kind} coordinator/{source} -> coordinator/{target}"


class DesignMatrixTests(unittest.TestCase):
    def test_baseline_can_only_shrink(self):
        baseline = set(allowances((ROOT / BASELINE).read_bytes()))
        self.assertSetEqual(violations(measure()), baseline)
        main = git(ROOT, "rev-parse", "origin/main").decode().strip()
        exists = git(ROOT, "ls-tree", main, "--", BASELINE)
        prior = set(allowances(git(ROOT, "show", f"{main}:{BASELINE}"))) if exists else violations(measure(ref=main))
        self.assertFalse(baseline - prior, f"Baseline grew: {sorted(baseline - prior)}")
