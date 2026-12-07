"""Neon has no concurrency cap (Shyam, 2026-12-02: 'there's no neon cap. do as many as needed')."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class NeonUncapped(unittest.TestCase):
    def test_no_neon_entry_has_a_cap(self):
        models = json.loads((ROOT / "tests/fixtures/models_routing.json").read_text())
        neon = [e for entries in models.values() if isinstance(entries, list) for e in entries
                if isinstance(e, dict) and e.get("id") == "neon"]
        self.assertTrue(neon)
        self.assertEqual([e.get("maxConcurrent") for e in neon], [None] * len(neon))


if __name__ == "__main__":
    unittest.main()
