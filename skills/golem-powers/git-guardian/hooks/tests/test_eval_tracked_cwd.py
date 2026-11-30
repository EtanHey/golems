"""Classify real-hook payloads only; never execute the commands.

#1375 CI: `cd N; eval 'rm -r child'` was refused on hosted Linux but allowed on
a nested worktree checkout. The executed-payload layer re-scanned the eval
argument from the payload cwd, so `child` was measured against the payload
repo (1 path component) instead of the tracked cwd N. The same layer used the
payload cwd for `$()` bodies, invoked functions and printed text fed to a shell,
so `cd; x="$(rm -r .config)"` was allowed although it deletes ~/.config.

HOME is a fixture home, so the repo walk stops there and the fixture repo is a
top-level repo whether or not this checkout is nested inside another one.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[5]
GUARD = ROOT / 'skills/golem-powers/git-guardian/hooks/pre_tool_use.py'


@pytest.fixture
def layout(tmp_path):
    home = tmp_path / 'home'
    repo = home / 'repo'
    (repo / '.git').mkdir(parents=True)
    (repo / 'src').mkdir()
    here = home / 'neutral' / 'deep' / 'run'
    here.mkdir(parents=True)
    (home / '.config').mkdir()
    return {'home': home, 'repo': repo, 'here': here}


def run(layout, template, payload):
    env = {key: value for key, value in os.environ.items()
           if key not in {'CLAUDE_WORKER', 'GIT_GUARDIAN_LIB', 'AUTONOMOUS'}}
    env['HOME'] = str(layout['home'])
    cwd = str(layout[payload])
    command = template.format(**{name: str(path) for name, path in layout.items()})
    result = subprocess.run([sys.executable, '-I', '-B', str(GUARD)], text=True, cwd=layout['here'],
        input=json.dumps({'tool_name': 'Bash', 'cwd': cwd,
                          'tool_input': {'command': command, 'cwd': cwd},
                          'session_id': 'eval-tracked-cwd'}),
        capture_output=True, timeout=15, env=env)
    assert not result.stderr, result.stderr
    assert result.returncode in (0, 2), result.stdout
    return result.returncode


PAYLOADS = ['repo', 'here']


# eval classifies exactly as sh -c with the same tracked cwd, from either
# payload cwd (a top-level repo root, or a neutral directory).
@pytest.mark.parametrize('payload', PAYLOADS)
@pytest.mark.parametrize('template,expected', [
    pytest.param("cd {here}; eval 'rm -r child'", 0, id='eval-child'),
    pytest.param("cd {here}; sh -c 'rm -r child'", 0, id='sh-c-child'),
    pytest.param("cd {here}; eval 'rm -r src'", 0, id='eval-src-outside-repo'),
    pytest.param("cd {here}; sh -c 'rm -r src'", 0, id='sh-c-src-outside-repo'),
    # The other direction: the tracked cwd makes the target protected.
    pytest.param("cd {repo}; eval 'rm -r src'", 2, id='eval-repo-top-level-child'),
    pytest.param("cd {repo}; sh -c 'rm -r src'", 2, id='sh-c-repo-top-level-child'),
    pytest.param("cd {home}; eval 'rm -r .config'", 2, id='eval-home-config'),
])
def test_eval_matches_sh_c(layout, payload, template, expected):
    assert run(layout, template, payload) == expected


# Payloads only the executed-payload layer sees start from an unknown cwd once
# the command may change directory. Each really deletes ~/.config.
@pytest.mark.parametrize('payload', PAYLOADS)
@pytest.mark.parametrize('template', [
    pytest.param('cd; x="$(rm -r .config)"', id='quoted-assignment-substitution'),
    pytest.param('cd; echo "$(rm -r .config)"', id='quoted-substitution'),
    pytest.param('cd; f() {{ rm -r .config; }}; f', id='invoked-function'),
    pytest.param("cd {home}; eval \"$(echo 'rm -r .config')\"", id='eval-printed-output'),
    pytest.param("cd {home}; eval \"$(printf 'rm -r .config')\"", id='eval-printf-output'),
    pytest.param("cd {home}; bash <(echo 'rm -r .config')", id='process-substitution-script'),
    pytest.param("cd {home}; echo 'rm -r .config' | sh", id='echo-piped-to-sh'),
    pytest.param("cd {home}; printf 'rm -r .config' | bash", id='printf-piped-to-bash'),
    pytest.param("cd {home}; sh <<< 'rm -r .config'", id='here-string-to-sh'),
    pytest.param("cd {home}; eval 'x=\"$(rm -r .config)\"'", id='substitution-inside-eval'),
    pytest.param("eval 'cd {home}'; x=\"$(rm -r .config)\"", id='cd-inside-eval'),
    pytest.param("cd {home}; eval 'x=`rm -r .config`'", id='backtick-inside-eval'),
    pytest.param("cd {home}; eval \"eval 'x=\\\"\\$(rm -r .config)\\\"'\"", id='substitution-inside-nested-eval'),
    pytest.param("cd {home}; eval 'y=1 x=\"$(rm -r .config)\"'", id='second-assignment-inside-eval'),
    pytest.param("cd {home}; eval 'echo \"$(rm -r .config)\"'", id='quoted-substitution-argument-inside-eval'),
    # Accepted over-refusal: this layer does not follow cd, so a relative
    # target in such a payload is unknown even when the cd was harmless.
    pytest.param('cd {here}; x="$(rm -r child)"', id='tradeoff-substitution-after-cd'),
    # Accepted over-refusal: eval, source and `.` may run a cd this layer
    # cannot see, so their nested payloads start unknown even without a cd.
    pytest.param("eval 'x=\"$(rm -r child)\"'", id='tradeoff-substitution-inside-eval-no-cd'),
    # An unparseable eval is refused (bash would not run it either).
    pytest.param('cd {here}; eval "rm -r child', id='unparseable-eval'),
])
def test_executed_payload_after_cd_starts_unknown(layout, payload, template):
    assert run(layout, template, payload) == 2


# Without a directory change the payload cwd is the shell's cwd.
@pytest.mark.parametrize('template', [
    pytest.param('x="$(rm -r child)"', id='substitution-no-cd'),
    pytest.param("echo 'rm -r child' | sh", id='piped-no-cd'),
    pytest.param("eval 'rm -r child'", id='eval-no-cd'),
    pytest.param("cd {home}; x=\"$(cd {here}; rm -r .config)\"", id='substitution-with-its-own-abs-cd'),
])
def test_payload_without_directory_change_keeps_payload_cwd(layout, template):
    assert run(layout, template, 'here') == 0
