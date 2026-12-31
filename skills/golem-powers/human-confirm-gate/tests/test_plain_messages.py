"""Real hook output; command text is never executed."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

HOOK = Path(__file__).resolve().parents[1] / 'hooks/human-confirm-pretooluse.py'
GENERIC_DENIAL = "Blocked: this command couldn't be checked safely. Rewrite it as a plain, literal command."
DROP_PUSH_PREFIX = (
    "Force, lease, mirror, and delete pushes take no PATH or Git environment prefix. "
    "Drop the prefix for those pushes.")
PROTECTED_PUSHES = [
    ('push -f origin topic', 'force-pushing'),
    ('push --force-with-lease origin topic', 'force-pushing'),
    ('push origin +topic', 'force-pushing'),
    ('push origin :topic', 'deleting a remote branch'),
    ('push --delete origin topic', 'deleting a remote branch'),
    ('push --mirror origin', 'force-pushing'),
]


@pytest.mark.parametrize('command,reason', [
    ('cd {repo} && PATH=/opt/homebrew/bin:$PATH git push -u origin fix/speech-dark-goldens-27-3',
     "Blocked: an ordinary push's PATH or other Git environment value must be literal. "
     "Example: PATH=/opt/homebrew/bin:/usr/bin:/bin git push ... " + DROP_PUSH_PREFIX),
    ('cd {repo} && PATH=/opt/homebrew/bin:/usr/bin:/bin git push -u origin fix/speech-dark-goldens-27-3',
     None),
    ('PATH=/opt/homebrew/bin:/usr/bin:/bin git -C {repo} push -u origin topic', None),
    ('GIT_DIR=$HOME/repo/.git git -C {repo} push -u origin topic', GENERIC_DENIAL),
    ('env GIT_DIR=$X git -C {repo} push -u origin topic', GENERIC_DENIAL),
    ("GIT_DIR=$X sh -c 'git -C {repo} push -u origin topic'", GENERIC_DENIAL),
    ('env PATH=$X GIT_DIR=/x/.git git -C {repo} push -u origin topic', GENERIC_DENIAL),
    ('PATH=/opt/homebrew/bin:/usr/bin:/bin git -C {repo} push -f origin topic', GENERIC_DENIAL),
    ('git -C {repo} push -f origin topic',
     "Blocked: force-pushing can't be undone, so Etan has to approve it. Ask the lead to route it to him."),
    *((f'{prefix}git -C {{repo}} {tail}', "Blocked: " + DROP_PUSH_PREFIX if prefix else f"Blocked: {action}")
      for tail, action in PROTECTED_PUSHES
      for prefix in ('PATH=/opt/homebrew/bin:$PATH ', 'GIT_SSH_COMMAND=$X ', '')),
])
def test_push_environment_message(tmp_path, command, reason):
    env = {'HOME': str(tmp_path), 'PATH': '/usr/bin:/bin'}
    repo = tmp_path / 'repo'
    subprocess.run(['git', 'init', '-q', '-b', 'topic', str(repo)], check=True, env=env)
    subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'origin',
                    'git@github.com:o/r.git'], check=True, env=env)
    command = command.format(repo=shlex.quote(str(repo)))
    result = subprocess.run([sys.executable, '-I', '-B', str(HOOK)],
        input=json.dumps(dict(tool_name='Bash', cwd=str(tmp_path), tool_input=dict(command=command))),
        cwd=tmp_path, text=True, capture_output=True, env=env, timeout=10)
    assert not result.stderr
    if reason is None:
        assert result.returncode == 0 and json.loads(result.stdout) == {}
    else:
        assert result.returncode == 2
        output = json.loads(result.stdout)['hookSpecificOutput']
        assert output['permissionDecision'] == 'deny'
        if reason in ("Blocked: force-pushing", "Blocked: deleting a remote branch"):
            assert output['permissionDecisionReason'].startswith(reason + " can't be undone")
        else:
            assert output['permissionDecisionReason'] == reason


@pytest.mark.parametrize('command,action', [
    ('git push -f origin topic', 'force-pushing'),
    ('git push origin :topic', 'deleting a remote branch'),
    ('git filter-branch HEAD', 'rewriting git history'),
    ('gh repo edit o/r --enable-wiki', 'changing repo settings'),
    ('gh api -X PATCH repos/o/r', 'changing repo settings'),
    ('gh api -X POST user/keys', 'changing GitHub secrets or keys'),
    ('gh api -X PUT user/codespaces/secrets/X', 'changing GitHub secrets or keys'),
    ('gh secret set KEY', 'changing GitHub secrets or keys'),
    ('gh workflow disable build', 'disabling a workflow'),
    ('gh api -X PUT repos/o/r/actions/workflows/1/disable', 'disabling a workflow'),
    ('gh variable set KEY', 'changing GitHub variables'),
    ('git push "$FLAGS"', None),
])
def test_plain_denial(tmp_path, command, action):
    env = {'HOME': str(tmp_path), 'PATH': '/usr/bin:/bin'}
    repo = tmp_path / 'repo'
    # Push inspection reads Git config and HEAD; never inherit the host checkout.
    subprocess.run(['git', 'init', '-q', '-b', 'topic', str(repo)], check=True, env=env)
    subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'origin',
                    'git@github.com:o/r.git'], check=True, env=env)
    result = subprocess.run([sys.executable, '-I', '-B', str(HOOK)],
        input=json.dumps(dict(tool_name='Bash', cwd=str(repo), tool_input=dict(command=command))),
        cwd=repo, text=True, capture_output=True, env=env, timeout=10)
    assert result.returncode == 2 and not result.stderr
    reason = json.loads(result.stdout)['hookSpecificOutput']['permissionDecisionReason']
    expected = (f"Blocked: {action} can't be undone, so Etan has to approve it. Ask the lead to route it to him."
                      if action else "Blocked: this command couldn't be checked safely. Rewrite it as a plain, literal command.")
    if action == 'disabling a workflow':
        expected = ("Blocked: Etan has to disable the workflow or approve disabling it. "
                    "Ask the lead to route it to him. The workflow can be enabled again later.")
    if action == 'deleting a remote branch':
        expected += (' To delete a fleet branch: run scripts/fleet/archive-and-delete-branch.sh, '
                     'then the command it prints.')
    assert reason == expected


def assert_account_denial(tmp_path, request_args):
    command = f'gh api -X {request_args}'
    result = subprocess.run([sys.executable, '-I', '-B', str(HOOK)],
        input=json.dumps(dict(tool_name='Bash', cwd=str(tmp_path), tool_input=dict(command=command))),
        cwd=tmp_path, text=True, capture_output=True, env={'HOME': str(tmp_path), 'PATH': '/usr/bin:/bin'}, timeout=10)
    assert result.returncode == 2 and not result.stderr
    output = json.loads(result.stdout)['hookSpecificOutput']
    assert output['permissionDecision'] == 'deny'
    assert output['permissionDecisionReason'] == (
        "Blocked: this changes Etan's own GitHub account, so Etan has to do it or approve it. "
        "Ask the lead to route it to him.")


@pytest.mark.parametrize('request_args', [
    'PUT user/starred/o/r', 'DELETE user/starred/o/r', 'PUT user/starred/o/secrets'])
def test_star_change_denial(tmp_path, request_args):
    assert_account_denial(tmp_path, request_args)


@pytest.mark.parametrize('request_args', ['PATCH user', 'POST user/ssh_signing_keys', 'POST user/gpg_keys'])
def test_account_change_denial(tmp_path, request_args):
    assert_account_denial(tmp_path, request_args)


@pytest.mark.parametrize('tool', ['Bash', 'Monitor'])
@pytest.mark.parametrize('command', [
    'cp -p ~/.config/golems/ratchet-relay.json ~/.config/golems/ratchet-relay.json.bak',
    'echo fake > ~/.config/golems/config.json',
    'rm ~/.config/golems/human-confirm/a.spent',
    'mv source ~/.config/golems/config.json',
    'echo fake | tee -a ~/.config/golems/config.json',
])
def test_policy_write_names_the_rule(tmp_path, tool, command):
    result = subprocess.run([sys.executable, '-I', '-B', str(HOOK)],
        input=json.dumps(dict(tool_name=tool, cwd=str(tmp_path), tool_input=dict(command=command))),
        text=True, capture_output=True, env={**os.environ, 'HOME': str(tmp_path)}, timeout=10)
    assert result.returncode == 2 and not result.stderr
    output = json.loads(result.stdout)['hookSpecificOutput']
    assert output['permissionDecision'] == 'deny'
    assert output['permissionDecisionReason'] == (
        'Blocked: agents never write or delete under ~/.config/golems '
        '(approval settings and tokens live there). Ask the lead; routing or other settings belong elsewhere.')


def test_parse_failure_keeps_generic_message(tmp_path):
    result = subprocess.run([sys.executable, '-I', '-B', str(HOOK)],
        input=json.dumps(dict(tool_name='Bash', cwd=str(tmp_path), tool_input=dict(command="echo 'unterminated"))),
        text=True, capture_output=True, env={**os.environ, 'HOME': str(tmp_path)}, timeout=10)
    assert result.returncode == 2 and not result.stderr
    assert json.loads(result.stdout)['hookSpecificOutput']['permissionDecisionReason'] == (
        "Blocked: this command couldn't be checked safely. Rewrite it as a plain, literal command.")


@pytest.mark.parametrize('tool', ['Bash', 'Monitor'])
@pytest.mark.parametrize('tree', ['human-confirm-gate/hooks', '_shared'])
@pytest.mark.parametrize('command', ['echo fake > {target}', 'rm {target}', 'ln -s source {target}'])
@pytest.mark.parametrize('symlink', [False, True])
def test_pinned_gate_write_names_the_rule(tmp_path, tool, tree, command, symlink):
    directory = HOOK.parents[2] / tree
    if symlink:
        alias = tmp_path / 'gate-alias'
        alias.symlink_to(directory, target_is_directory=True)
        directory = alias
    # These strings are inspected, never executed against the real gate tree.
    command = command.format(target=shlex.quote(str(directory / 'fixture.py')))
    result = subprocess.run([sys.executable, '-I', '-B', str(HOOK)],
        input=json.dumps(dict(tool_name=tool, cwd=str(tmp_path), tool_input=dict(command=command))),
        text=True, capture_output=True, env={**os.environ, 'HOME': str(tmp_path)}, timeout=10)
    assert result.returncode == 2 and not result.stderr
    output = json.loads(result.stdout)['hookSpecificOutput']
    assert output['permissionDecision'] == 'deny'
    assert output['permissionDecisionReason'] == (
        "Blocked: agents never change the approval trust anchor or the installed approval gate's files. Ask the lead.")


@pytest.mark.parametrize('command,reason', [
    ('gh stack alias gst', "Blocked: gh stack alias installs or changes an exec wrapper the gate can't inspect. Use gh stack directly."),
    ('gh stack feedback', "Blocked: gh stack feedback opens an outward feedback form, so Etan has to approve it. Ask the lead to route it to him."),
    ('gh stack merge', "Blocked: gh stack merge merges several PRs outside the per-PR preflight. Merge each PR through the preflight instead; Etan has to approve a stack merge."),
    ('gh extension exec other', "Blocked: unknown gh extension exec extension 'other'. Only stack has an inspected policy."),
    ('gh stack future', "Blocked: unknown gh stack subcommand 'future'. Use a supported, literal subcommand."),
    ('gh stack push', "Blocked: gh stack push force-pushes branches, so Etan has to approve it. Ask the lead to route it to him."),
    ('gh stack sync', "Blocked: gh stack sync force-pushes branches, so Etan has to approve it. Ask the lead to route it to him."),
    ('gh stack submit --auto', "Blocked: gh stack submit force-pushes branches, so Etan has to approve it. Ask the lead to route it to him."),
    ('gh stack rebase', "Blocked: gh stack rebase rewrites branch history, so Etan has to approve it. Ask the lead to route it to him."),
    ('gh stack modify', "Blocked: gh stack modify rewrites branch history, so Etan has to approve it. Ask the lead to route it to him."),
])
@pytest.mark.parametrize('extension_exec', [False, True])
def test_stack_denial_names_the_action(tmp_path, command, reason, extension_exec):
    if extension_exec:
        command = command.replace('gh stack ', 'gh extension exec stack ')
    result = subprocess.run([sys.executable, '-I', '-B', str(HOOK)],
        input=json.dumps(dict(tool_name='Bash', cwd=str(tmp_path), tool_input=dict(command=command))),
        text=True, capture_output=True, env={**os.environ, 'HOME': str(tmp_path)}, timeout=10)
    assert result.returncode == 2 and not result.stderr
    assert json.loads(result.stdout)['hookSpecificOutput']['permissionDecisionReason'] == reason


@pytest.mark.parametrize('command', ['gh stack --help',
    'cd /workspace/example && gh stack link 221 223', 'gh stack view --json',
    'gh stack link topic next', 'gh stack push --help',
    'gh stack alias --help', 'gh stack merge --help',
    'gh extension exec stack view', 'gh extension exec stack link 221 223',
    'gh -R o/r --hostname github.com extension exec stack view'])
def test_stack_allowed_at_hook_boundary(tmp_path, command):
    result = subprocess.run([sys.executable, '-I', '-B', str(HOOK)],
        input=json.dumps(dict(tool_name='Bash', cwd=str(tmp_path), tool_input=dict(command=command))),
        text=True, capture_output=True, env={**os.environ, 'HOME': str(tmp_path)}, timeout=10)
    assert result.returncode == 0 and result.stdout == '{}' and not result.stderr
