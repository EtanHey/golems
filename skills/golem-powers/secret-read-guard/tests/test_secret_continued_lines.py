"""A command continued over lines (backslash-newline) is judged as the one command it is."""
import json
import subprocess
import sys
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / 'hooks' / 'secret-read-guard-pretooluse.py'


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
    assert out.get('decision') == 'block'
    assert out.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'
    return 'deny'


def test_a_command_name_split_over_lines_is_still_that_command(tmp_path):
    home, work = tmp_path / 'home', tmp_path / 'work'
    home.mkdir()
    work.mkdir()
    for plain, continued in (('printenv', 'print\\\nenv'), ('env | sort', 'en\\\nv | sort')):
        assert verdict(plain, work, home) == 'deny', plain
        assert verdict(continued, work, home) == 'deny', continued
    assert verdict('ec\\\nho hello', work, home) == 'allow'


def test_continued_lines_inside_double_quotes(tmp_path):
    home, work = tmp_path / 'home', tmp_path / 'work'
    home.mkdir()
    work.mkdir()
    for command in ('bash -c "print\\\nenv"', 'sh -c "en\\\nv | sort"'):
        assert verdict(command, work, home) == 'deny', command
