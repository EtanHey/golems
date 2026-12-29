"""A command continued over lines (backslash-newline) is judged as the one command it is."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / 'hooks' / 'human-confirm-pretooluse.py'
C = ' \\\n  '


def verdict(command, work, home):
    event = {'session_id': 't', 'hook_event_name': 'PreToolUse', 'cwd': str(work),
             'tool_name': 'Bash', 'tool_input': {'command': command}}
    proc = subprocess.run([sys.executable, '-I', '-B', str(HOOK)], input=json.dumps(event), capture_output=True,
                          text=True, cwd=work, env={'PATH': '/usr/bin:/bin', 'HOME': str(home)}, timeout=60)
    assert proc.returncode in (0, 2)
    out = json.loads(proc.stdout)
    if proc.returncode == 0:
        assert out == {}
        return 'allow'
    assert out.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'
    return 'deny'


class ContinuedLines(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.work = Path(tmp.name) / 'home', Path(tmp.name) / 'work'
        self.home.mkdir()
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.work)], check=True,
                       env={'PATH': '/usr/bin:/bin', 'HOME': str(self.home)})

    def test_continued_spellings_are_denied_like_the_plain_command(self):
        groups = [
            ['git push -f origin master', 'git' + C + 'push -f origin master', 'git push --for\\\nce origin master'],
            ['gh repo delete octo/x --yes', 'gh repo' + C + 'delete octo/x --yes'],
        ]
        for plain, *continued in groups:
            self.assertEqual(verdict(plain, self.work, self.home), 'deny', plain)
            for command in continued:
                with self.subTest(command=command):
                    self.assertEqual(verdict(command, self.work, self.home), 'deny')

    def test_continued_lines_inside_double_quotes(self):
        for command in ('bash -c "git \\\n  push -f origin master"', 'sh -c "gh repo \\\n  delete octo/x --yes"'):
            with self.subTest(command=command):
                self.assertEqual(verdict(command, self.work, self.home), 'deny')

    def test_a_continued_harmless_command_still_passes(self):
        self.assertEqual(verdict('git status' + C + '--short', self.work, self.home), 'allow')


if __name__ == '__main__':
    unittest.main()
