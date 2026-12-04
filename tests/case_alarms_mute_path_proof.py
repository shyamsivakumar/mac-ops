import io
import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from importlib import import_module
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

OVERNIGHT = Path(__file__).resolve().parents[1] / "coordinator" / "overnight"
sys.path.insert(0, str(OVERNIGHT))
alarms = import_module("alarms")
stall = import_module("stall")


class AlarmMutePathProof(unittest.TestCase):
    def test_fixture_and_default_shift_use_separate_mutes(self):
        loader = SourceFileLoader("overnight_alarms_mute_proof", str(OVERNIGHT / "overnight"))
        spec = spec_from_loader(loader.name, loader)
        runner = module_from_spec(spec)
        loader.exec_module(runner)
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            custom = root / "custom"
            custom_mute = custom / "proof-mute.json"
            default = root / "default"
            board = default / "decisions.json"
            (default / "run").mkdir(parents=True)
            (default / "run" / "STOP").touch()
            board.write_text('{"items":[]}')
            fixture = root / "stall.json"
            fixture.write_text(json.dumps({
                "items": [{"repo": "a/one", "number": 1}],
                "ticks": [{"a/one#1": "same|1"}] * 4,
            }))
            env = {
                "COORD_JOURNAL_DIR": str(root / "journal"),
                "COORD_INBOX_HOOK": "off",
                "COORDINATOR_OWNER_BOARD": "",
                "OVERNIGHT_ROOT": str(default),
            }
            resolve = alarms.default_mute_path

            def fixture_path(shift_root):
                return custom_mute if shift_root == custom else resolve(shift_root)

            with patch.dict(os.environ, env), patch.object(alarms, "MUTE_PATH", str(root / "unselected.json")), \
                 patch.object(alarms, "default_mute_path", side_effect=fixture_path), \
                 redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(runner.run_stall_fixture(Namespace(root=str(custom), fixture=str(fixture))), 0)
                self.assertEqual(alarms.state_path(), custom_mute)
                [first] = json.loads((custom / "mac-ops-owner.json").read_text())["items"]
                self.assertEqual(first["id"], stall.ALERT_ID)
                cause = first["cause"]
                ack = ["ack", stall.ALERT_ID, cause]
                self.assertEqual(alarms.main(ack), 0)
                self.assertEqual(stall.alert(cause, path=custom / "decisions.json")[1], "quiet")
                custom_state = custom_mute.read_bytes()

                self.assertEqual(runner.shift_cycle(Namespace(root=None, report=False, dry_run=True)), 0)
                default_mute = default / "run" / "mute-state.json"
                self.assertEqual(alarms.state_path(), default_mute)
                self.assertEqual(stall.alert(cause, path=board)[1], "wrote")
                [second] = json.loads((default / "mac-ops-owner.json").read_text())["items"]
                self.assertEqual((second["id"], second["cause"]), (stall.ALERT_ID, cause))
                self.assertEqual(alarms.main(ack), 0)
                self.assertEqual(stall.alert(cause, path=board)[1], "quiet")
                self.assertEqual(custom_mute.read_bytes(), custom_state)
                for mute in (custom_mute, default_mute):
                    self.assertTrue(mute.with_suffix(".json.lock").is_file())
