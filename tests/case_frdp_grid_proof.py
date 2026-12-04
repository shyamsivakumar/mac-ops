from itertools import permutations
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path("scripts/design_matrix.py")
POLICY = Path("policy/fr_dp.json")
COUNT = "coupled cells above the diagonal: "


def grid_order(order, edges):
    return sum((left, right) in edges for i, left in enumerate(order) for right in order[i + 1:])


class FrdpGridProof(unittest.TestCase):
    def run_grid(self, root, *args, ok=True):
        result = subprocess.run([sys.executable, str(root / SCRIPT), "--frdp", *args],
                                cwd=root, text=True, capture_output=True, timeout=30)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(result.stdout.startswith("FR / DP\t"), "--frdp did not print a grid")
        else:
            self.assertNotEqual(result.returncode, 0, "--frdp reported success for bad input")
            self.assertFalse(result.stdout, "--frdp emitted a partial grid")
            self.assertTrue(result.stderr.startswith("frdp: "), result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        return result.stdout if ok else result.stderr

    def parse_grid(self, output):
        lines = output.splitlines()
        jobs = lines[0].split("\t")[1:]
        rows = [line.split("\t") for line in lines[1:len(jobs) + 1]]
        self.assertEqual([row[0] for row in rows], jobs)
        self.assertTrue(all(len(row) == len(jobs) + 1 for row in rows))
        self.assertEqual(lines[len(jobs) + 1], "Blocks:")
        first_count = next(i for i, line in enumerate(lines) if line.startswith(COUNT))
        blocks = [line.split(", ") for line in lines[len(jobs) + 2:first_count]]
        self.assertEqual([job for block in blocks for job in block], jobs)
        edges = set()
        for index, (source, *marks) in enumerate(rows):
            self.assertEqual(marks[index], "X")
            self.assertLessEqual(set(marks), {"X", "."})
            edges.update((source, jobs[i]) for i, mark in enumerate(marks) if mark == "X" and i != index)
        count = int(lines[first_count].removeprefix(COUNT))
        self.assertEqual(count, grid_order(jobs, edges))
        witnessed = {tuple(line.split(": ", 1)[0].split(" -> ")) for line in lines[first_count + 1:]}
        self.assertEqual(witnessed, edges)
        return jobs, blocks, edges, count

    def fixture(self, jobs, **modules):
        directory = tempfile.TemporaryDirectory(prefix="frdp-proof-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for path in (SCRIPT, POLICY, Path("coordinator/bin")):
            (root / (path.parent if path.suffix else path)).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / SCRIPT, root / SCRIPT)
        (root / POLICY).write_text(json.dumps(jobs))
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True, timeout=10)
        for name, source in modules.items():
            (root / "coordinator/bin" / f"{name}.py").write_text(source)
        return root

    def test_frdp_repository_grid_is_reproducible(self):
        output = self.run_grid(ROOT)
        self.assertEqual(output, self.run_grid(ROOT))
        jobs, _, _, _ = self.parse_grid(output)
        policy = json.loads((ROOT / POLICY).read_bytes())
        self.assertEqual(set(jobs), set(policy))
        self.assertTrue(all(entry["fr"] and entry["units"] for entry in policy.values()))

    def test_frdp_planted_call_adds_one_at_the_optimal_order(self):
        policy = {job: {"fr": job, "units": [f"shared:{job.lower()}"]} for job in ("A", "B", "C", "D")}
        root = self.fixture(policy, shared="""def a():
    b()

def b():
    a()
    c()

def c():
    a()
    b()

def d():
    a()
""")
        before, blocks, edges, minimum = self.parse_grid(self.run_grid(root))
        self.assertEqual(blocks, [["A", "B", "C"], ["D"]])
        self.assertEqual(minimum, 2)
        self.assertEqual(minimum, min(grid_order(order, edges) for order in permutations(before)))

        source = root / "coordinator/bin/shared.py"
        source.write_text(source.read_text().replace("def a():\n    b()", "def a():\n    b()\n    c()"))
        output = self.run_grid(root)
        jobs, blocks, updated, count = self.parse_grid(output)
        self.assertEqual(updated - edges, {("A", "C")})
        self.assertEqual(count, minimum + 1)
        self.assertEqual(count, min(grid_order(order, updated) for order in permutations(jobs)))
        (root / POLICY).write_text(json.dumps(dict(reversed(list(policy.items())))))
        self.assertEqual(self.run_grid(root), output)

    def test_frdp_finds_import_calls_globals_and_state(self):
        root = self.fixture({
            "Loader": {"units": ["alpha"]},
            "Reader": {"units": ["alpha:reader"]},
            "Setter": {"units": ["alpha:setter"]},
            "Writer": {"units": ["alpha:writer"]},
            "Shadow": {"units": ["alpha:shadow"]},
            "Runner": {"units": ["alpha:runner"]},
            "Default": {"units": ["beta"]},
            "Target": {"units": ["beta:touch"]},
            "Queue": {"units": ["queue_owner"], "state": ["queue.json"]},
        }, alpha="""import beta as peer
import subprocess
from beta import touch as action
from pathlib import Path

def reader():
    action()
    return Path("queue.json").read_text()

def setter():
    peer.setting = 3

def writer():
    Path("queue.json").write_text("{}")

def shadow(peer):
    peer.setting = 3
    action = lambda: None
    action()

def runner():
    subprocess.run(["python3", "beta.py"])
""", beta="setting = 1\ndef touch(): pass\n", queue_owner="def load(): pass\n")
        output = self.run_grid(root)
        _, _, edges, count = self.parse_grid(output)
        self.assertEqual(edges, {
            ("Loader", "Default"), ("Loader", "Target"), ("Reader", "Target"),
            ("Reader", "Queue"), ("Setter", "Default"), ("Writer", "Queue"),
            ("Runner", "Default"),
        })
        self.assertIn("Setter -> Default: coordinator/bin/alpha.py:11", output)
        self.assertEqual(count, 0)

    def test_frdp_bad_module_fails_even_after_valid_module(self):
        root = self.fixture({"Readable": {"units": ["alpha"]}, "Broken": {"units": ["beta"]}},
                            alpha="def ready(): pass\n", beta="def fail(\n")
        error = self.run_grid(root, ok=False)
        self.assertIn("beta.py", error)

    def test_frdp_missing_code_names_the_job_and_unit(self):
        for unit in ("missing", "present:absent", "empty", None):
            with self.subTest(unit=unit):
                root = self.fixture({"Broken": {"units": [unit] if unit else []}},
                                    present="def ready(): pass\n", empty="# no code\n")
                error = self.run_grid(root, ok=False)
                self.assertIn("Broken", error)
                self.assertIn(unit or "no code units", error)


if __name__ == "__main__":
    unittest.main()
