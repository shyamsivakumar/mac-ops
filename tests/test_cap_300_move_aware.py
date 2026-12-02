"""mac-ops rebuild PRs: 300 counted lines (Shyam, 2026-12-02); counted lines are new lines only, so a pure move is ~free."""
import importlib.machinery, importlib.util, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "coordinator/bin"))
import gate_policy  # noqa: E402

loader = importlib.machinery.SourceFileLoader("coordq_cap", str(ROOT / "coordinator/bin/coordq"))
spec = importlib.util.spec_from_loader("coordq_cap", loader)
coordq = importlib.util.module_from_spec(spec)
loader.exec_module(coordq)


def f(name, plus, minus, status="modified"):
    patch = "\n".join(["@@ -1 +1 @@"] + ["+" + x for x in plus] + ["-" + x for x in minus])
    return {"filename": name, "status": status, "additions": len(plus), "deletions": len(minus), "patch": patch}


class Cap300(unittest.TestCase):
    def test_cap_is_300_for_mac_ops_and_150_guidance_for_products(self):
        self.assertEqual(coordq.size_class_counts(290, 3), "ok")
        self.assertEqual(coordq.size_class_counts(310, 3), "recut")
        self.assertEqual(coordq.size_class_counts(290, 4), "over_cap")
        self.assertEqual(coordq.size_class_counts(200, 3, strict=False), "over_cap")

    def test_gate_brief_keeps_mac_ops_file_cap_strict(self):
        brief = gate_policy.build_gate_brief(
            {"key": "MO"}, "shyamsivakumar/mac-ops", 1504, 1529, "a" * 40, False
        )
        self.assertIn("The strict cap for `mac-ops` is 300 counted lines and 3 code files", brief)
        self.assertIn("Lines moved between files are free.", brief)
        self.assertIn("for product repositories, the 150-line and 3-file PR cap is guidance", brief)

    def test_replacing_lines_counts_only_the_new_ones(self):
        files = [f("coordinator/bin/x.py", [f"new {i}" for i in range(160)], [f"old {i}" for i in range(160)])]
        self.assertEqual(gate_policy.code_size(files), (160, 1))

    def test_blank_lines_in_a_moved_module_are_free(self):
        body = [f"line {i}" if i % 3 else "" for i in range(453)]
        files = [f("coordinator/overnight/lane_driver.py", ["from lane_x import *"], body),
                 f("coordinator/overnight/lane_x.py", body, [], status="added")]
        self.assertEqual(gate_policy.code_size(files), (1, 2))

    def test_pure_move_counts_only_new_lines(self):
        body = [f"line {i} = {i}" for i in range(400)]
        files = [f("coordinator/overnight/lane_driver.py", ["from lane_merge import *"], body),
                 f("coordinator/overnight/lane_merge.py", body, [], status="added")]
        lines, count = gate_policy.code_size(files)
        self.assertEqual((lines, count), (1, 2))

    def test_new_code_still_counts_in_full(self):
        lines, _ = gate_policy.code_size([f("coordinator/bin/x.py", [f"a{i}" for i in range(200)], [], status="added")])
        self.assertEqual(lines, 200)


if __name__ == "__main__":
    unittest.main()
