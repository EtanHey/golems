"""A command continued over lines (backslash-newline) is judged as the one command it is."""
import json
import subprocess
import sys
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / 'hooks' / 'pre_tool_use.py'
C = ' \\\n  '


def verdict(command, work, home):
    event = {'session_id': 't', 'hook_event_name': 'PreToolUse', 'cwd': str(work),
             'tool_name': 'Bash', 'tool_input': {'command': command}}
    proc = subprocess.run([sys.executable, '-I', '-B', str(HOOK)], input=json.dumps(event), capture_output=True,
                          text=True, cwd=work, env={'PATH': '/usr/bin:/bin', 'HOME': str(home)}, timeout=60)
    out = json.loads(proc.stdout or '{}')
    denied = proc.returncode == 2 or out.get('decision') == 'block' or \
        out.get('hookSpecificOutput', {}).get('permissionDecision') == 'deny'
    return 'deny' if denied else 'allow'


def git_init(work, home):
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(work)], check=True,
                   env={'PATH': '/usr/bin:/bin', 'HOME': str(home)})


def test_continued_clean_is_denied_like_the_plain_command(tmp_path):
    home, work = tmp_path / 'home', tmp_path / 'work'
    home.mkdir()
    git_init(work, home)
    assert verdict('git clean -fdx', work, home) == 'deny'
    for command in ('git' + C + 'clean -fdx', 'git clean' + C + '-fdx'):
        assert verdict(command, work, home) == 'deny', command
    assert verdict('git' + C + 'status --short', work, home) == 'allow'


def test_continued_lines_inside_double_quotes(tmp_path):
    home, work = tmp_path / 'home', tmp_path / 'work'
    home.mkdir()
    git_init(work, home)
    for command in ('bash -c "git clean' + C + '-fdx"', 'bash -c "git' + C + 'clean -fdx"'):
        assert verdict(command, work, home) == 'deny', command
