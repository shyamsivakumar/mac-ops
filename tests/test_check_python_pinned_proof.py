import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / 'scripts/mac_ops_fast_check.py'


class PinnedPythonProof(unittest.TestCase):
    def test_missing_interpreter_stops_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {**os.environ, 'MAC_OPS_CHECK_PYTHON': str(Path(directory) / 'missing')}
            result = subprocess.run(['/usr/bin/python3', str(CHECK), '--plan'], cwd=ROOT,
                                    env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('incomplete; pinned Python not found', result.stderr)

    def test_override_is_invoked(self):
        with tempfile.TemporaryDirectory() as directory:
            wrapper = Path(directory) / 'python'
            marker = Path(directory) / 'called'
            wrapper.write_text('#!/bin/sh\nprintf called > "$PINNED_MARKER"\nexec /usr/bin/python3 "$@"\n')
            wrapper.chmod(0o755)
            env = {**os.environ, 'MAC_OPS_CHECK_PYTHON': str(wrapper), 'PINNED_MARKER': str(marker)}
            result = subprocess.run(['/usr/bin/python3', str(CHECK), '--plan'], cwd=ROOT,
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(marker.read_text(), 'called')


if __name__ == '__main__':
    unittest.main()
