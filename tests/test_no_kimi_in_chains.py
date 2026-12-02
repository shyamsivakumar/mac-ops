import json
import unittest
from pathlib import Path


MODELS = Path(__file__).resolve().parents[1] / "coordinator/models.json"


class MorphModelCatalogTests(unittest.TestCase):
    def test_kimik31_is_only_a_router_fallback(self):
        catalog = json.loads(MODELS.read_text(encoding="utf-8"))
        for list_name in ("build", "fix"):
            for entry in catalog[list_name]:
                self.assertNotIn("kimik31", entry["selection"]["model"])
                for route, chain in entry.get("chains", {}).items():
                    with self.subTest(list_name=list_name, route=route):
                        self.assertEqual(chain[2], "morph/morph-kimik31")
                        self.assertEqual(sum("kimik31" in model for model in chain), 1)
        for entry in catalog["review"]:
            self.assertNotIn("kimik31", entry["selection"]["model"])
