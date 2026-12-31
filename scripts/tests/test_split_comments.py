"""Exercise the split ledger against real Git objects without refreshing it."""
import contextlib
import io
import json
import runpy
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
checker = runpy.run_path(str(ROOT / 'scripts/ci/check-split-comments.py'))
LEDGER = ROOT / 'scripts/tests/fixtures/split-comments.json'


class SplitCommentsTest(unittest.TestCase):
    def check(self, ledger):
        read = Path.read_text
        output = io.StringIO()
        with patch.object(Path, 'read_text', lambda path: json.dumps(ledger) if path == LEDGER else read(path)):
            with contextlib.redirect_stdout(output):
                code = checker['main'](ROOT)
        return code, output.getvalue()

    def test_late_assignment_is_still_checked(self):
        ledger = json.loads(LEDGER.read_text())
        split = ledger['transitions'][-1]
        part = next(p for p in reversed(split['parts']) if split['assignments'][p])
        split['assignments'][part][-1][2] += 1
        code, output = self.check(ledger)
        self.assertEqual(code, 1)
        self.assertIn(f'transition FAIL {part}: comment_sha256=', output)
        self.assertIn('split-comments: FAIL', output)

    def test_missing_part_preserves_git_show_failure(self):
        ledger = json.loads(LEDGER.read_text())
        split = ledger['transitions'][-1]
        split['parts'].append('absent-split-part.py')
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self.check(ledger)
        self.assertEqual(caught.exception.cmd, ['git', 'show', split['split_sha'] + ':absent-split-part.py'])
        self.assertEqual(caught.exception.returncode, 128)

    def test_truncated_batch_is_fatal(self):
        with patch.object(subprocess, 'check_output', return_value=b'abc blob 5\n# x'):
            with self.assertRaisesRegex(ValueError, 'incomplete git batch response'):
                self.check(json.loads(LEDGER.read_text()))

    def test_batch_failure_is_fatal(self):
        error = subprocess.CalledProcessError(42, ['git', 'cat-file', '--batch'])
        with patch.object(subprocess, 'check_output', side_effect=error):
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                self.check(json.loads(LEDGER.read_text()))
        self.assertIs(caught.exception, error)


if __name__ == '__main__':
    unittest.main()
