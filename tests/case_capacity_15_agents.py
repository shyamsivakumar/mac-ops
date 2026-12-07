"""The live route learns capacity instead of reading catalog caps."""
import importlib.machinery, importlib.util, json, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = json.loads((ROOT / "tests/fixtures/models_routing.json").read_text())
loader = importlib.machinery.SourceFileLoader("coordq_capacity", str(ROOT / "coordinator/bin/coordq"))
spec = importlib.util.spec_from_loader("coordq_capacity", loader)
coordq = importlib.util.module_from_spec(spec)
loader.exec_module(coordq)


def entry(lst, eid):
    return next(e for e in MODELS[lst] if e["id"] == eid)


class Capacity(unittest.TestCase):
    def test_catalog_declares_no_capacity_limits(self):
        for group in ("build", "fix", "review", "panel"):
            self.assertTrue(MODELS[group])
            for candidate in MODELS[group]:
                self.assertNotIn("maxConcurrent", candidate)

    def test_success_extends_observed_capacity(self):
        rows = [{"event": "route_observed", "data": {"provider": "router", "demand": count, "success": True}}
                for count in (3, 5, 12)]
        capacity, _, _ = coordq.route.evidence("standard", rows, 0)
        self.assertEqual(capacity["router"], 12)

    def test_refusal_reduces_observed_capacity(self):
        rows = [{"event": "route_observed", "data": {"provider": "codex", "demand": 10, "success": success}}
                for success in (True, False)]
        capacity, _, _ = coordq.route.evidence("standard", rows, 0)
        self.assertEqual(capacity["codex"], 9)


if __name__ == "__main__":
    unittest.main()
