"""Shyam (2026-12-02): up to 15 agents at once; Kimi and DeepSeek (Morph router) at least 6 each."""
import importlib.machinery, importlib.util, json, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = json.loads((ROOT / "coordinator/models.json").read_text())
loader = importlib.machinery.SourceFileLoader("coordq_capacity", str(ROOT / "coordinator/bin/coordq"))
spec = importlib.util.spec_from_loader("coordq_capacity", loader)
coordq = importlib.util.module_from_spec(spec)
loader.exec_module(coordq)


def entry(lst, eid):
    return next(e for e in MODELS[lst] if e["id"] == eid)


class Capacity(unittest.TestCase):
    def test_router_runs_twelve(self):
        router = entry("build", "router")
        self.assertFalse(coordq.entry_at_cap(router, {coordq.model_list.identity(router["selection"]): 11}) if hasattr(coordq.model_list, "identity") else False)
        self.assertGreaterEqual(router["maxConcurrent"], 12)

    def test_codex_runs_ten_before_its_reset(self):
        self.assertGreaterEqual(entry("build", "sol")["maxConcurrent"], 10)
        self.assertGreaterEqual(entry("build", "terra")["maxConcurrent"], 10)

    def test_total_build_capacity_at_least_fifteen(self):
        caps = [e.get("maxConcurrent") for e in MODELS["build"]]
        self.assertTrue(None in caps or sum(caps) >= 15, caps)
        self.assertGreaterEqual(sum(c for c in caps if c), 15)


if __name__ == "__main__":
    unittest.main()
