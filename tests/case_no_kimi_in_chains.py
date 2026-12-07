import unittest
from pathlib import Path


MODELS = Path(__file__).resolve().parents[1] / "tests/fixtures/models_routing.json"


class MorphModelCatalogTests(unittest.TestCase):
    def test_catalog_excludes_kimik31(self):
        self.assertFalse(
            "kimik31" in MODELS.read_text(encoding="utf-8").casefold(),
            "kimik31 remains in coordinator/models.json",
        )
