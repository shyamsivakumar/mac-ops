import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import cache_hit_report as report


class CacheHitReportTest(unittest.TestCase):
    def test_shares_median_skips_and_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.jsonl'
            def entry(timestamp, usage):
                return json.dumps({'timestamp': timestamp, 'message': {'role': 'assistant', 'usage': usage}})
            content = '\n'.join([
                entry('2026-12-01T00:00:00Z', {'input': 3, 'cacheRead': 1}),
                entry('2026-12-01T01:00:00Z', {'input': 1, 'cacheRead': 3}),
                entry('2026-12-02T00:00:00Z', {'input': 1, 'cacheRead': 1}),
                entry('2026-12-02T01:00:00Z', None),
            ]) + '\n'
            path.write_text(content)
            args = ['report', '--start', '2026-12-01T00:00:00Z', '--cutoff',
                    '2026-12-02T00:00:00Z', '--end', '2026-12-03T00:00:00Z',
                    '--limit', '2', str(path), str(path)]
            output = io.StringIO()
            with patch('sys.argv', args), contextlib.redirect_stdout(output):
                self.assertEqual(report.main(), 0)
            self.assertIn('share=25.000000%', output.getvalue())
            self.assertIn('share=75.000000%', output.getvalue())
            self.assertIn('median=50.000000%', output.getvalue())
            self.assertIn('skipped=1', output.getvalue())
            self.assertIn('UNVERIFIED', output.getvalue())
            self.assertEqual(path.read_text(), content)
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_invalid_window_and_missing_file_fail(self):
        args = ['report', '--start', '2026-12-01T00:00:00Z', '--cutoff',
                '2026-12-02T00:00:00Z', '--end', '2026-12-03T00:00:00Z', '/missing']
        with patch('sys.argv', args), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(report.main(), 1)


if __name__ == '__main__':
    unittest.main()
