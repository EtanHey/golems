"""Exercise the hook with command text only. No GitHub command runs."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

HOOK = Path(__file__).resolve().parents[1] / 'hooks/human-confirm-pretooluse.py'
ROUTE = 'repos/team-1/Repo_2.x/stacks/12/unstack'


def check(tmp_path, command, allowed):
    payload = dict(tool_name='Bash', cwd=str(tmp_path), tool_input=dict(command=command))
    result = subprocess.run(
        [sys.executable, '-I', '-B', str(HOOK)], input=json.dumps(payload),
        env={'HOME': str(tmp_path), 'PATH': '/usr/bin:/bin'}, text=True, capture_output=True)
    assert not result.stderr
    assert result.returncode == (0 if allowed else 2), result.stdout
    output = json.loads(result.stdout)
    if allowed:
        assert output == {}
    else:
        assert output['hookSpecificOutput']['permissionDecision'] == 'deny'


@pytest.mark.parametrize('command', [
    'gh api -X POST ' + ROUTE, 'gh stack unstack 12', 'gh stack view',
    'gh api -X GET ' + ROUTE,
])
def test_plain_unstack_and_reads(tmp_path, command):
    check(tmp_path, command, True)


@pytest.mark.parametrize('route', [
    'repos/o/r/stacks', 'repos/o/r/stacks/12', 'repos/o/r/stacks/12/link',
    'repos/o/r/stacks/12x/unstack', 'repos/o/r/stacks/１２/unstack',
    'repos/o/r/stacks//unstack', 'repos/{owner}/r/stacks/12/unstack',
    'repos/o/{repo}/stacks/12/unstack', 'repos/{owner}/{repo}/stacks/12/unstack',
    'repos/o/r/Stacks/12/unstack', 'repos/o/r/stacks/12/UNSTACK',
    'repositories/1/stacks/12/unstack', '/' + ROUTE, 'https://api.github.com/' + ROUTE,
    ROUTE + '/', ROUTE + '/more', ROUTE + '?page=1', ROUTE + '#part',
])
def test_other_stack_routes_still_deny(tmp_path, route):
    check(tmp_path, f"gh api -X POST '{route}'", False)


@pytest.mark.parametrize('command', [
    'gh api -X DELETE ' + ROUTE, 'gh api -X PUT ' + ROUTE, 'gh api -X PATCH ' + ROUTE,
    'gh api -X POST ' + ROUTE + ' -f key=value', 'gh api -X POST -F key=value ' + ROUTE,
    'gh api -X POST --input body.json ' + ROUTE, 'gh api ' + ROUTE + ' -f key=value',
    'gh --hostname github.com api -X POST ' + ROUTE,
    'gh api --hostname github.com -X POST ' + ROUTE,
    'gh stack merge 12', 'gh stack push',
])
def test_other_stack_writes_still_deny(tmp_path, command):
    check(tmp_path, command, False)
