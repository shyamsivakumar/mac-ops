import importlib.util
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from importlib.machinery import SourceFileLoader
from io import StringIO
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_journal():
    loader = SourceFileLoader("journal_under_test", str(ROOT / "coordinator/tools/journal.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def entry(name, side, names=None):
    row = {"name": name, "side": side, "split": 0.5}
    if names is not None:
        row["names"] = names
    return row


class ValidExperimentsTest(unittest.TestCase):
    def setUp(self):
        self.journal = load_journal()

    def keep(self, entries):
        self.journal._NOTED.clear()
        err = StringIO()
        with redirect_stderr(err):
            return self.journal._valid_experiments(entries), err.getvalue()

    def test_bundle_is_refused_and_one_name_is_kept(self):
        refused, err = self.keep([entry("x", "builder", ["a", "b"])])
        self.assertEqual(refused, [])
        self.assertIn(
            "experiment x refused, it turns on 2 factors (a, b); split it into one run per factor",
            err,
        )
        one = entry("x", "builder", ["a"])
        self.assertEqual(self.keep([one]), ([one], ""))
        dup, note = self.keep([entry("x", "builder", ["a", "a"])])
        self.assertEqual(dup, [])
        self.assertIn("it turns on 2 factors (a, a)", note)
        for row in (entry("x", "builder"), entry("y", "builder", "ab")):
            self.assertEqual(self.keep([row]), ([row], ""))

    def test_bad_input_is_skipped_and_a_refused_bundle_leaves_the_side_open(self):
        good = entry("y", "builder", ["a"])
        kept, err = self.keep([{"side": "builder"}, entry("x", "builder", ["a", "b"]), good])
        self.assertEqual(kept, [good])
        self.assertIn("experiment skipped", err)
        self.assertIn("experiment x refused", err)

    def test_cross_side_keeps_the_builder_and_names_both(self):
        builder, gate = entry("x", "builder", ["a"]), entry("g", "gate", ["b"])
        kept, err = self.keep([gate, builder])
        self.assertEqual(kept, [builder])
        self.assertIn(
            "experiment g refused, x and g turn on 2 factors (a, b); one factor per run",
            err,
        )
        same = entry("g", "gate", ["a"])
        self.assertEqual(self.keep([builder, same]), ([builder, same], ""))
        plain_b, plain_g = entry("x", "builder"), entry("g", "gate")
        kept, err = self.keep([plain_b, plain_g])
        self.assertEqual(kept, [plain_b])
        self.assertIn("x and g turn on 2 factors (x, g)", err)

    def test_a_refused_entry_is_not_written_back(self):
        here = os.path.dirname(os.path.realpath(self.journal.__file__))
        repo_cfg = os.path.abspath(os.path.join(here, "..", "config", "factory.json"))
        repo_path = Path(repo_cfg)
        real_before = repo_path.read_bytes()
        with tempfile.TemporaryDirectory() as home:
            cfg = Path(home) / ".coordinator" / "factory.json"
            cfg.parent.mkdir()
            body = json.dumps({"experiments": [
                {"name": "x", "side": "builder", "split": 0.5, "names": ["a", "b"]},
                {"name": "g", "side": "gate", "split": 0.5, "names": ["a"]},
            ]})
            cfg.write_text(body)
            real_exists = os.path.exists

            def exists(path):
                if os.path.abspath(path) == repo_cfg:
                    return False
                return real_exists(path)

            self.journal._NOTED.clear()
            err = StringIO()
            with mock.patch.object(self.journal.os.path, "exists", exists), \
                    mock.patch.dict(os.environ, {"HOME": home}), redirect_stderr(err):
                kept = self.journal.factory_experiments()
            self.assertEqual([row["name"] for row in kept], ["g"])
            self.assertIn("experiment x refused, it turns on 2 factors (a, b)", err.getvalue())
            self.assertEqual(cfg.read_text(), body)
        self.assertEqual(repo_path.read_bytes(), real_before)

    def test_legacy_job_ended_emit_records_actor_without_spool(self):
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / "journal.jsonl"
            with mock.patch.object(sys, "path", [str(ROOT / "coordinator/tools"), *sys.path]), \
                    mock.patch.dict(os.environ, {"COORD_JOURNAL_PATH": str(jpath), "COORD_JOURNAL_DIR": tmp}):
                self.journal.emit("job_ended", "legacy", job_id="job-1", head="a" * 40, outcome="finished")
                rows = [row for row in self.journal.recent_rows() if row["event"] == "job_ended"]
            self.assertEqual([row["actor"] for row in rows], ["legacy"])
            self.assertFalse(jpath.with_name(jpath.name + ".spool").exists())


if __name__ == "__main__":
    unittest.main()

