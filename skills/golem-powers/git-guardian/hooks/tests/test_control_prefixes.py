"""Classify real-hook payloads only; never execute the commands.

A brace group or `coproc` runs the command after it. The guard used to read
`{` or `coproc` as the command name, so `{ rm -rf ~/; }` and
`{ git reset --hard; }` were allowed while the bare commands were denied.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[5]
GUARD = ROOT / 'skills/golem-powers/git-guardian/hooks/pre_tool_use.py'


def run(command):
    result = subprocess.run([sys.executable, '-I', '-B', str(GUARD)], text=True,
        input=json.dumps({'tool_name': 'Bash', 'cwd': str(ROOT),
                         'tool_input': {'command': command, 'cwd': str(ROOT)},
                         'session_id': 'control-prefix-proof'}),
        capture_output=True, timeout=15, env=dict(os.environ))
    assert not result.stderr, result.stderr
    assert result.returncode in (0, 2), result.stdout
    return result.returncode


@pytest.mark.parametrize('command', [
    pytest.param('{ rm -rf ~/; }', id='brace-rm-home'),
    pytest.param('{ rm -r ~/Gits; }', id='brace-rm-repo-container'),
    pytest.param('if true; then { rm -r ~; }; fi', id='brace-inside-if'),
    pytest.param('coproc rm -r ~', id='coproc-rm'),
    pytest.param('coproc N { rm -r ~; }', id='coproc-named-brace-rm'),
    pytest.param('{ git reset --hard; }', id='brace-git-reset-hard'),
    pytest.param('{ git push --force origin main; }', id='brace-git-force-push'),
    pytest.param('{ git clean -fdx; }', id='brace-git-clean'),
    pytest.param('coproc git reset --hard', id='coproc-git-reset-hard'),
    pytest.param('true; () { rm -r ~; }', id='zsh-anonymous-function-runs'),
    pytest.param('f() { rm -r ~; }; f', id='invoked-function-rm'),
    pytest.param('f() { git reset --hard; }; f', id='invoked-function-git'),
])
def test_brace_group_and_coproc_command_is_inspected(command):
    assert run(command) == 2


@pytest.mark.parametrize('command', [
    pytest.param('{ echo hi; }', id='brace-echo'),
    pytest.param('{ git status; }', id='brace-git-status'),
    pytest.param('coproc git status', id='coproc-git-status'),
    # A definition does not run its body (the existing #460 contract).
    pytest.param('f() { git push --force origin main; }', id='function-definition-git'),
    pytest.param('function f() { rm -r ~; }', id='function-keyword-definition-rm'),
    pytest.param('f() { rm -r ~; }', id='function-definition-rm'),
])
def test_harmless_brace_group_still_allowed(command):
    assert run(command) == 0


def test_brace_group_child_cleanup_still_allowed(tmp_path):
    assert run(f'{{ rm -r "{tmp_path}/deep/child"; }}') == 0
