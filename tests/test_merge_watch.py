from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from tests import BIN

with patch.object(sys, "path", [str(BIN), *sys.path]):
    import merge_watch


class RevertMergeProvided(unittest.TestCase):
    def test_revert_merge_is_available(self):
        self.assertTrue(callable(getattr(merge_watch, "revert_merge", None)))


def load_tests(loader, suite, _pattern):
    proof = Path(__file__).resolve().parents[1] / "evidence/MO-1741/revert_fixture.py"
    suite.addTests(loader.loadTestsFromTestCase(runpy.run_path(str(proof))["RevertMerge"]))
    return suite
