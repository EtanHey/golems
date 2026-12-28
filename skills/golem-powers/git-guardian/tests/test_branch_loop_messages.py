"""Only the hook reads the specimen commands."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

HOOK = Path(__file__).resolve().parents[1] / 'hooks/pre_tool_use.py'
SHA = 'a' * 40
IDS = SHA + ' ' + 'b' * 40
QUERY = 'git branch -a --contains $s'
LOOP = f'for s in {IDS}; do {QUERY}; done'


@pytest.fixture(scope='module')
def repo(tmp_path_factory):
    return make_repo(tmp_path_factory, nested=True)


def make_repo(tmp_path_factory, *, nested):
    root = tmp_path_factory.mktemp('project')
    env = {'HOME': str(root), 'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1'}
    for args in (['init', '-b', 'master'],
                 ['-c', 'user.name=test', '-c', 'user.email=test@example.invalid',
                  'commit', '--allow-empty', '-m', 'initial'],
                 ['worktree', 'add', '--detach', 'outer'],
                 ['worktree', 'add', '--detach', 'outer/child' if nested else 'other']):
        subprocess.run(['git', *args], cwd=root, env=env, capture_output=True, check=True)
    return root, env


def check(repo, command):
    root, env = repo
    result = subprocess.run([sys.executable, str(HOOK)], cwd=root, env=env, text=True,
                            capture_output=True, timeout=10, input=json.dumps({
                                'tool_name': 'Bash', 'tool_input': {'command': command, 'cwd': str(root)}}))
    assert result.returncode in (0, 2) and not result.stderr
    response = json.loads(result.stdout)
    print(command.replace(IDS, 'IDs'), result.returncode, response)
    if result.returncode:
        assert response['decision'] == 'block'
        return response['reason']
    assert response == {}
    return ''


@pytest.mark.parametrize('command', [
    LOOP, 'echo start; ' + LOOP, LOOP + '; gh pr view 1', 'ls x/*; ' + LOOP,
    "ssh m1 'ls x'; " + LOOP, 'git status && ' + LOOP,
    'echo a; ' + LOOP.replace(IDS, 'abcd cdef').replace('-a', '-r'),
    'echo a; ' + LOOP.replace('--contains', '--merged'),
])
def test_literal_query(repo, command):
    assert not check(repo, command)


@pytest.mark.parametrize('command', [
    LOOP + '; ' + LOOP.replace(IDS, 'abcd cdef'),
    LOOP + f'; while true; do {QUERY}; done',
    LOOP + f'; until false; do {QUERY}; done',
    LOOP.replace(QUERY, LOOP.replace(IDS, 'abcd cdef')),
    'echo $s; ' + LOOP,
    LOOP + ' && echo done',
    LOOP + ' || echo done',
])
def test_unresolved_listing(repo, command):
    assert 'listing value' in check(repo, command)


# Incomplete shell input can expose just one boundary word. No single
# boundary should let the outer loop supply a value to the lookup.
@pytest.mark.parametrize('boundary', ['do', 'done', 'for', 'while', 'until', 'select'])
def test_incomplete_loop_boundary(repo, boundary):
    assert 'listing value' in check(repo, LOOP.replace(QUERY, f'{QUERY}; {boundary}'))


@pytest.mark.parametrize('command, needle', [
    *(('echo a; ' + LOOP.replace(QUERY, body), needle) for body, needle in [
        ('git reset --hard $s', 'reset --hard'), ('git branch -D $s', 'deleting a local branch'),
        ('git branch -f master $s', 'git branch'), ('git checkout -B master $s', 'git checkout'),
        ('git update-ref refs/heads/master $s', 'git update-ref')]),
    ('echo a; for s in one two; do git branch -D $s; done', 'deleting a local branch'),
    ('echo a; for s in -f -D; do git branch $s master; done', 'git branch'),
    *(('echo a; ' + LOOP.replace(IDS, values), 'git branch')
      for values in ('$(cat list)', 'abc*', '$missing', '-abc def0')),
    ('echo a; ' + LOOP.replace(QUERY, 's=abcd; ' + QUERY), 'git branch'),
    ('echo a; ' + LOOP.replace('-a', '-f'), 'git branch'),
    ('echo a; ' + LOOP.replace('--contains', '--sort'), 'git branch'),
    ('echo a; ' + LOOP.replace('$s', '$other'), 'git branch'),
    ('echo a; ' + LOOP.replace('-a', 'other'), 'git branch'),
    (LOOP + ' && echo end', 'git branch'),
    ('echo a; ' + LOOP + '; ' + LOOP.replace(IDS, 'abcd cdef'), 'git branch'),
    ("c=$(git commit-tree abc -m x); git update-ref refs/heads/pictures/new-one $c ''", 'git update-ref'),
    (f"git update-ref refs/heads/$b {SHA} ''", 'git update-ref'),
])
def test_refusal_names_operation(repo, command, needle):
    reason = check(repo, command)
    assert needle in reason
    if needle.startswith('git '):
        assert 'reset --hard' not in reason and 'write out' in reason


def test_checked_out_name(repo):
    reason = check(repo, f'git update-ref refs/heads/master {SHA}')
    assert 'git update-ref' in reason and 'master' in reason and 'checked out' in reason


@pytest.mark.parametrize('command', ['W=other; git worktree remove "$W"', 'git worktree remove one two'])
def test_unclear_removal(repo, command):
    reason = check(repo, command)
    assert 'write the one path out in full, one removal per call' in reason
    assert 'outer' not in reason


@pytest.mark.parametrize('command', ['W=other; git worktree remove "$W"', 'git worktree remove one two'])
def test_unclear_removal_without_nested_worktrees(tmp_path_factory, command):
    assert not check(make_repo(tmp_path_factory, nested=False), command)


def test_known_parent(repo):
    assert 'outer/child' in check(repo, 'git worktree remove outer')


def test_explicit_checkout_with_same_basename(tmp_path_factory):
    project = make_repo(tmp_path_factory, nested=True)
    root, env = project
    for name in ('A/topic', 'B/topic', 'B/topic/child'):
        subprocess.run(['git', 'worktree', 'add', '--detach', name], cwd=root, env=env,
                       capture_output=True, check=True)
    assert not check(project, 'git -C A worktree remove ./topic')
    assert 'B/topic/child' in check(project, 'git -C B worktree remove ./topic')
    assert 'B/topic/child' in check(project, 'git worktree remove B/topic')
