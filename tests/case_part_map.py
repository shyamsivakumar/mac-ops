from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import part_map_check as check


class PartMapTest(unittest.TestCase):
    def test_checkout_map_matches_source(self):
        self.assertEqual(check.main([]), 0)

    def test_unowned_and_double_owned(self):
        file = Path("coordinator/bin/a.py")
        policy = {"A": {"units": ["a"]}, "B": {"units": ["a:work"]}}
        cases = [({}, {file, file.with_name("new.py")}, "no part owns"),
                 ({"B": [str(file)]}, {file}, "assigned more than once")]
        for extras, files, reason in cases:
            with self.subTest(reason=reason), patch.object(check, "ADDITIONAL_FILES", extras):
                with self.assertRaisesRegex(ValueError, reason):
                    check.ownership(files, policy)

    def test_stale_caller_fails(self):
        with patch.object(check, "measure", return_value=set()), redirect_stderr(StringIO()) as stderr:
            self.assertEqual(check.main([]), 1)
        self.assertIn("differs from source", stderr.getvalue())
