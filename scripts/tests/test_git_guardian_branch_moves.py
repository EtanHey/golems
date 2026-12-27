"""Checked-out-branch moves: policy inputs only.

No specimen command is executed; the scratch repos exist so the guard can
read which branch is checked out.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SKILL = Path(__file__).resolve().parents[2] / 'skills/golem-powers/git-guardian'
spec = importlib.util.spec_from_file_location('guardian_branch_moves', SKILL / 'git_safety.py')
guardian = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guardian)

RESET_HARD_MESSAGE = ('Blocked: this git command can destroy work (reset --hard). '
                      'Use a safe alternative, or ask the lead.')
SYMREF_MESSAGE = (
    'Blocked: git symbolic-ref can repoint HEAD or alias a checked-out branch without '
    'updating the index or working tree, so a later commit can record an unintended tree. '
    'Use git checkout -b <name> / git switch -c <name> for a new branch from HEAD, '
    'git init -b <name> for a new repo, or git branch -M <name> to rename the current branch.'
)


def assert_move_blocked(result):
    code, decision = result
    assert code == 2 and decision['decision'] == 'block'
    assert 'reset --hard' not in decision['reason']
    assert 'checked-out branch' in decision['reason'] or 'which is checked out' in decision['reason']


def hook(command, cwd, home):
    env = {'PATH': os.environ['PATH'], 'HOME': str(home)}
    result = subprocess.run([sys.executable, str(SKILL / 'hooks/pre_tool_use.py')], cwd=cwd,
                            env=env, text=True, capture_output=True,
                            input=json.dumps({'tool_name': 'Bash', 'cwd': str(cwd),
                                              'tool_input': {'command': command}}))
    assert result.stderr == ''
    return result.returncode, json.loads(result.stdout)


def git(cwd, *args):
    env = {'PATH': os.environ['PATH']}
    env.update(GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
               GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid',
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
    return subprocess.run(['git', '-C', str(cwd), *args], env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


LISTING = 'git branch -r --contains $s'
LOOP = 'for s in abc123456 def123456; do ' + LISTING + '; done'


def loop_hook(command, home):
    result = subprocess.run(
        [sys.executable, str(SKILL / 'hooks/pre_tool_use.py')], cwd=home,
        env={'HOME': str(home), 'PATH': '/usr/bin:/bin'}, text=True, capture_output=True,
        input=json.dumps({'tool_name': 'Bash', 'tool_input': {'cwd': str(home), 'command': command}}))
    assert result.returncode in (0, 2) and not result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize('command', [
    LOOP, LOOP + '; echo x', 'echo x; ' + LOOP,
    "ssh host 'echo x'; " + LOOP.replace('git branch', 'git -C /r branch'),
    LOOP.replace(LISTING, 'echo "$s: $(git -C /r branch -r --contains $s | tr \'\\n\' \' \')"') + '; gh pr list',
    LOOP + '; ' + LISTING,
])
def test_loop_listing(command, tmp_path):
    assert loop_hook(command, tmp_path) == {}


@pytest.mark.parametrize("separator", [" ", "\n  "])
def test_listing_after_literal_loop(tmp_path, separator):
    listing = LISTING.replace('$s', '"$s"')
    loop = LOOP.replace(LISTING, listing).replace("do ", "do" + separator)
    assert loop_hook(loop + "; " + listing, tmp_path) == {}


@pytest.mark.parametrize("change", ["nonliteral", "extra", "earlier", "later", "other", "quoted", "echo"])
def test_multiline_listing_neighbours(tmp_path, change):
    command = LOOP.replace("do ", "do\n  ") + "; " + LISTING
    changed = {
        "nonliteral": command.replace("def123456", "topic"),
        "extra": command.replace("do\n", "do\n  read s\n"),
        "earlier": LISTING + "; " + command,
        "later": command.replace("done;", "done; unset s;"),
        "other": command.replace("$s", "$other", 1),
        "quoted": command.replace("do\n", "'do'\n"),
        "echo": command.replace(LISTING, 'echo "$(' + LISTING + ')"', 1),
    }[change]
    result = loop_hook(changed, tmp_path)
    assert result["decision"] == "block" and "write out" in result["reason"]


@pytest.mark.parametrize('command, expected', [
    (LOOP + '; echo x', None),
    (LOOP.replace('abc123456 def123456', 'main dev') + '; echo x', 'write out'),
    (LISTING, 'write out'),
    (LOOP + '; git reset --hard $s', 'reset --hard'),
    ('git reset --hard $s; ' + LOOP, 'reset --hard'),
    (LOOP + '; git branch -D $s', 'deleting a local branch'),
    ('git branch -D $s; ' + LOOP, 'deleting a local branch'),
    ('echo x; ' + LOOP.replace(LISTING, 'echo $(git branch -r --contains $s | tr a b) $(git reset --hard)'),
     'reset --hard'),
])
def test_loop_diagnostic(command, expected, tmp_path):
    result = loop_hook(command, tmp_path)
    if expected is None:
        assert result == {}
    else:
        assert result['decision'] == 'block'
        assert expected in result['reason']


@pytest.mark.parametrize('command', [
    LISTING, LISTING + '; ' + LOOP,
    *(LOOP.replace('abc123456 def123456', value) + '; echo x'
      for value in ("'-f main'", 'abc*', '{abc,def}', '$ids', '$(echo abc123456)')),
    *(LOOP.replace(LISTING, change + '; ' + LISTING) + '; echo x'
      for change in ('s=abc123456', 'read s', 'unset s', 'for s in abc123456; do echo x; done')),
    *(LOOP.replace('for s in abc123456 def123456', header) + '; echo x'
      for header in ('for s', 'while read s')),
    "alias git='echo'; " + LOOP, 'branch() { echo x; }; ' + LOOP,
])
def test_loop_unresolved(command, tmp_path):
    result = loop_hook(command, tmp_path)
    assert result['decision'] == 'block'
    if command == LISTING:
        assert 'git branch' in result['reason'] and 'write out' in result['reason']
        assert 'reset --hard' not in result['reason']


@pytest.mark.parametrize('action', ['git branch -D', 'git branch -f', 'git branch -M',
                                    'git branch -C', 'git reset --hard'])
@pytest.mark.parametrize('body', ['{}', 'echo "$({})"', '{}; echo x', 'echo x; {}'])
def test_loop_actions(action, body, tmp_path):
    assert loop_hook(LOOP.replace(LISTING, body.format(action + ' $s')), tmp_path)['decision'] == 'block'


@pytest.mark.parametrize('flag', ['-d', '-m'])
def test_loop_existing_verdict(flag, tmp_path):
    assert loop_hook(LOOP.replace(LISTING, 'git branch ' + flag + ' $s'), tmp_path) == {}


@pytest.mark.parametrize('wrapper', ['ssh host', 'eval', 'bash -c'])
def test_loop_wrapper(wrapper, tmp_path):
    command = wrapper + " '" + LOOP + "; echo x'"
    assert (loop_hook(command, tmp_path) == {}) == (wrapper == 'ssh host')


# ── 2. moving the checked-out branch ────────────────────────────────────────

@pytest.fixture(scope='module')
def repo_seed(tmp_path_factory):
    root = tmp_path_factory.mktemp('history')
    git(root, 'init', '-q', '-b', 'main')
    for message in ('one', 'two'):
        (root / 'f').write_text(message)
        git(root, 'add', 'f')
        git(root, 'commit', '-q', '-m', message)
    git(root, 'branch', 'other', 'HEAD~1')
    return root


def make_repo(tmp_path, repo_seed):
    home = tmp_path / 'owner'
    root = home / 'Gits' / 'scratch'
    shutil.copytree(repo_seed, root)
    # Git records absolute paths in both directions when linking a worktree.
    git(root, 'worktree', 'add', '-q', str(home / 'Gits' / 'scratch-wt'), '-b', 'feat')
    return home, root


@pytest.fixture
def repo(tmp_path, repo_seed):
    return make_repo(tmp_path, repo_seed)


def test_repo_copies_keep_local_changes_private(tmp_path, repo_seed):
    _, first = make_repo(tmp_path / 'first', repo_seed)
    git(first, 'branch', 'local-only')
    git(first, 'config', 'test.marker', 'first')
    git(first, 'worktree', 'add', '-q', '--detach', str(first.parent / 'extra'))

    home, second = make_repo(tmp_path / 'second', repo_seed)
    assert git(second, 'branch', '--list', 'local-only') == ''
    assert 'test.marker=' not in git(second, 'config', '--local', '--list')
    paths = [line for line in git(second, 'worktree', 'list', '--porcelain').splitlines()
             if line.startswith('worktree ')]
    assert paths == [f'worktree {second.resolve()}', f'worktree {(second.parent / "scratch-wt").resolve()}']
    assert_move_blocked(hook('git update-ref refs/heads/feat HEAD~1', second, home))


CHECKED_OUT_MOVES = [
    'git branch -f main HEAD~1',
    'git branch --force main HEAD~1',
    'git branch -fq main HEAD~1',
    'git checkout -B main HEAD~1',
    'git checkout -Bmain HEAD~1',
    'git switch -C main HEAD~1',
    'git switch --force-create main HEAD~1',
    'git switch --force-create=main HEAD~1',
    'git update-ref refs/heads/main HEAD~1',
    'git update-ref -m msg refs/heads/main HEAD~1',
    'git update-ref HEAD HEAD~1',
    'git update-ref -d refs/heads/main',
    'git switch --detach && git branch -f main HEAD~1 && git switch main',
    'git update-ref refs/heads/feat HEAD~1',  # checked out in a linked worktree
    'git-branch -f main HEAD~1',
]


@pytest.mark.parametrize('command', CHECKED_OUT_MOVES)
def test_moving_the_checked_out_branch_is_refused_like_reset_hard(repo, command):
    home, root = repo
    assert guardian.dangerous_shell_reason(command, cwd=str(root), env={'HOME': str(home)})
    assert_move_blocked(hook(command, root, home))


@pytest.mark.parametrize('command', [
    'git -C scratch branch -f main scratch~1',
    'cd scratch && git switch -C main HEAD~1',
    'cd scratch; git update-ref refs/heads/main HEAD~1',
    'bash -c "cd scratch && git checkout -B main HEAD~1"',
])
def test_repo_is_found_through_cd_and_dash_c(repo, command):
    home, root = repo
    assert_move_blocked(hook(command, root.parent, home))


@pytest.mark.parametrize('command', [
    'git branch -f other HEAD',
    'git branch -f brand-new HEAD',
    'git checkout -B other HEAD',
    'git switch -C other HEAD',
    'git update-ref refs/heads/other HEAD',
    'git update-ref --no-deref HEAD HEAD~1',
    'git update-ref refs/remotes/origin/main HEAD',
    'git branch -f',
    'git branch other-two',
    'git switch -c fresh',
    'OPT=-B; git checkout "$OPT" other HEAD',
    'OPT=-C; git switch "$OPT" other HEAD',
    'OPT=-f; git branch "$OPT" other HEAD',
    'BRANCH=other; git checkout -B "$BRANCH" HEAD',
    'REF=refs/heads/other; git update-ref "$REF" HEAD',
])
def test_moving_a_branch_that_is_not_checked_out_keeps_todays_behaviour(repo, command):
    home, root = repo
    assert guardian.dangerous_shell_reason(command, cwd=str(root), env={'HOME': str(home)}) is None
    assert hook(command, root, home) == (0, {})


def test_reset_hard_is_unchanged(repo):
    home, root = repo
    assert hook('git reset --hard HEAD~1', root, home) == (2, {'decision': 'block', 'reason': RESET_HARD_MESSAGE})


@pytest.mark.parametrize('command', [
    'git symbolic-ref HEAD refs/heads/topic',
    'git symbolic-ref -m rename HEAD refs/heads/topic',
    'git -c alias.repoint=symbolic-ref repoint HEAD refs/heads/topic',
    'git-symbolic-ref HEAD refs/heads/topic',
    'git symbolic-ref HEAD "$UNKNOWN"',
    'git -C "$UNKNOWN" symbolic-ref HEAD refs/heads/topic',
])
def test_symbolic_ref_refusal_names_command_and_safe_alternatives(repo, command):
    home, root = repo
    assert hook(command, root, home) == (2, {'decision': 'block', 'reason': SYMREF_MESSAGE})


def test_symbolic_ref_on_unborn_head_stays_refused(tmp_path):
    root = tmp_path / 'unborn'
    root.mkdir()
    git(root, 'init', '-q', '-b', 'main')
    assert hook('git symbolic-ref HEAD refs/heads/topic', root, tmp_path) == (
        2, {'decision': 'block', 'reason': SYMREF_MESSAGE})


@pytest.mark.parametrize('command', ['git symbolic-ref HEAD', 'git symbolic-ref -q HEAD'])
def test_symbolic_ref_reads_stay_allowed(repo, command):
    home, root = repo
    assert hook(command, root, home) == (0, {})


def test_unknown_directory_fails_closed(repo):
    home, root = repo
    code, decision = hook('cd "$UNKNOWN" && git branch -f main HEAD~1', root, home)
    assert_move_blocked((code, decision))


# ── 3. `git update-ref --stdin` ─────────────────────────────────────────────

STDIN_UNSEEN_MESSAGE = ('Blocked: git update-ref --stdin may move a checked-out branch because the input '
                        'is not visible. Put the lines in a heredoc or printf.')

STDIN_VISIBLE_MOVES = [
    "printf 'update refs/heads/main HEAD~1\\n' | git update-ref --stdin",
    "echo 'update refs/heads/main HEAD~1' | git update-ref --stdin",
    "git update-ref --stdin <<'EOF'\nupdate refs/heads/main HEAD~1\nEOF",
    "git update-ref --stdin <<EOF\nverify refs/heads/other HEAD\nupdate refs/heads/main HEAD~1\nEOF",
    "git update-ref --stdin <<-EOF\n\tupdate refs/heads/main HEAD~1\n\tEOF",
    "git update-ref --stdin <<< 'update refs/heads/main HEAD~1'",
    "cat <<'EOF' | git update-ref --stdin\nupdate refs/heads/main HEAD~1\nEOF",
    "printf 'create refs/heads/new HEAD\\ndelete refs/heads/feat\\n' | git update-ref --stdin",
    "printf 'update HEAD HEAD~1\\n' | git update-ref --stdin",
    "printf 'update refs/heads/main\\0HEAD~1\\0\\0' | git update-ref -z --stdin",
    "printf 'option no-deref\\nupdate HEAD HEAD~1\\nupdate refs/heads/main HEAD~1\\n' | git update-ref --stdin",
    "printf 'start\\nupdate \"refs/heads/main\" HEAD~1\\ncommit\\n' | git update-ref --stdin",
    "printf 'update %s HEAD~1\\n' refs/heads/main | git update-ref -m msg --stdin",
    "printf 'update %s HEAD~1\\n' \"$REF\" | git update-ref --stdin",
    "git update-ref --stdin <<EOF\nupdate $REF HEAD~1\nEOF",
    "bash -c \"printf 'update refs/heads/main HEAD~1\\n' | git update-ref --stdin\"",
    "git update-ref --stdin <<< $'update refs/heads/main HEAD~1'",
    "printf '%b' 'verify refs/heads/other HEAD\\nupdate refs/heads/main HEAD~1' | git update-ref --stdin",
    "cat <<A\nupdate refs/heads/other HEAD\nA\ngit update-ref --stdin <<B\nupdate refs/heads/main HEAD~1\nB",
]

STDIN_UNSEEN = [
    'git update-ref --stdin < moves.txt',
    'git update-ref --stdin',
    'git update-ref -z --stdin 0<moves.txt',
    'make-moves | git update-ref --stdin',
    "git update-ref --stdin 3<<'EOF'\nupdate refs/heads/other HEAD\nEOF",
    "git update-ref --stdin < <(printf 'update refs/heads/other HEAD\\n')",
    "printf 'update refs/heads/other HEAD\\n' | tee /dev/null | git update-ref --stdin",
]


@pytest.mark.parametrize('command', STDIN_VISIBLE_MOVES)
def test_update_ref_stdin_that_moves_the_checked_out_branch_is_refused(repo, command):
    home, root = repo
    assert guardian.dangerous_shell_reason(command, cwd=str(root), env={'HOME': str(home)})
    assert_move_blocked(hook(command, root, home))


def test_update_ref_stdin_finds_the_repo_through_cd(repo):
    home, root = repo
    command = "cd scratch && git update-ref --stdin <<'EOF'\nupdate refs/heads/main HEAD~1\nEOF"
    assert_move_blocked(hook(command, root.parent, home))


@pytest.mark.parametrize('command', STDIN_UNSEEN)
def test_update_ref_stdin_with_unseen_input_fails_closed_and_says_why(repo, command):
    home, root = repo
    assert guardian.dangerous_shell_reason(command, cwd=str(root), env={'HOME': str(home)})
    assert hook(command, root, home) == (2, {'decision': 'block', 'reason': STDIN_UNSEEN_MESSAGE})


@pytest.mark.parametrize('command', [
    "printf 'update refs/heads/other HEAD\\n' | git update-ref --stdin",
    "echo 'create refs/heads/brand-new HEAD' | git update-ref --stdin",
    "git update-ref --stdin <<'EOF'\nupdate refs/heads/other HEAD\ncreate refs/heads/brand-new HEAD\nEOF",
    "git update-ref --stdin <<< 'delete refs/heads/other'",
    "cat <<'EOF' | git update-ref --stdin\nupdate refs/remotes/origin/main HEAD\nEOF",
    "printf 'verify refs/heads/main HEAD\\n' | git update-ref --stdin",
    "printf 'option no-deref\\nupdate HEAD HEAD~1\\n' | git update-ref --stdin",
    "git update-ref --no-deref --stdin <<< 'update HEAD HEAD~1'",
    "printf 'update refs/heads/other\\0HEAD\\0\\0' | git update-ref -z --stdin",
    "cat <<A\nupdate refs/heads/main HEAD~1\nA\ngit update-ref --stdin <<B\nupdate refs/heads/other HEAD\nB",
])
def test_update_ref_stdin_on_a_branch_that_is_not_checked_out_stays_allowed(repo, command):
    home, root = repo
    assert guardian.dangerous_shell_reason(command, cwd=str(root), env={'HOME': str(home)}) is None
    assert hook(command, root, home) == (0, {})


# Sol round 2: specimens are policy input, never executed.
@pytest.mark.parametrize('body', [
    'upda\\\nte refs/heads/main HEAD~1',
    'update refs/hea\\\nds/main HEAD~1',
    'option no-deref\\\nX\nupdate HEAD HEAD~1',
])
def test_heredoc_continuations_fail_closed(repo, body):
    home, root = repo
    code, decision = hook('git update-ref --stdin <<EOF\n' + body + '\nEOF', root, home)
    assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('command', [
    'git update-ref refs/remotes/local/alias HEAD~1',
    "printf 'update refs/remotes/local/alias HEAD~1\\n' | git update-ref --stdin",
])
@pytest.mark.parametrize('existing', [False, True])
def test_symbolic_refs_cannot_hide_checked_out_branch(repo, command, existing):
    home, root = repo
    if existing:
        git(root, 'symbolic-ref', 'refs/remotes/local/alias', 'refs/heads/main')
    else:
        command = 'git symbolic-ref refs/remotes/local/alias refs/heads/main; ' + command
    if existing:
        assert_move_blocked(hook(command, root, home))
    else:
        assert hook(command, root, home) == (2, {'decision': 'block', 'reason': SYMREF_MESSAGE})


@pytest.mark.parametrize('command', [
    'REF=refs/heads/main; git update-ref "$REF" HEAD~1',
    'BRANCH=main; git checkout -B "$BRANCH" HEAD~1',
    'BRANCH=main; git switch -C "$BRANCH" HEAD~1',
    'BRANCH=feat; git branch -f "$BRANCH" HEAD~1',
    'git update-ref "$UNKNOWN" HEAD~1',
    'git checkout -B "$UNKNOWN" HEAD~1',
    'git switch --force-create="$UNKNOWN" HEAD~1',
    'git branch -M other "$UNKNOWN"',
])
def test_variable_targets_fail_closed(repo, command):
    home, root = repo
    assert_move_blocked(hook(command, root, home))


@pytest.mark.parametrize('command', [
    'OPT=-B; git checkout "$OPT" main HEAD~1',
    'OPT=-C; git switch "$OPT" main HEAD~1',
    'args=(-B main HEAD~1); git checkout $args',
    'args=(-C main HEAD~1); git switch $args',
    'OPT=-f; git branch "$OPT" main HEAD~1',
    'git checkout "$UNKNOWN" main HEAD~1',
    'git switch "$UNKNOWN" main HEAD~1',
])
def test_expanded_options_cannot_hide_branch_moves(repo, command):
    home, root = repo
    assert_move_blocked(hook(command, root, home))


def test_literal_dollar_ref_is_checked_before_assignment_expansion(repo):
    home, root = repo
    git(root, 'symbolic-ref', 'refs/remotes/local/$ALIAS', 'refs/heads/main')
    command = "ALIAS=other; git update-ref 'refs/remotes/local/$ALIAS' HEAD~1"
    assert_move_blocked(hook(command, root, home))


def test_no_deref_known_non_checked_out_ref_stays_allowed(repo):
    home, root = repo
    command = 'REF=refs/heads/other; git update-ref --no-deref "$REF" HEAD'
    assert hook(command, root, home) == (0, {})


# PR #1325, Sol round 1: clustered options, executable aliases, read-only lists.
@pytest.mark.parametrize('command', [
    'git checkout -qB main HEAD~1',
    'git switch -qC main HEAD~1',
    'git checkout -qBmain HEAD~1',
    'git switch -qCmain HEAD~1',
    'OPT=-qB; git checkout "$OPT" main HEAD~1',
    'OPT=-qCmain; git switch "$OPT" HEAD~1',
])
def test_r1_clustered_force_create_is_refused(repo, command):
    home, root = repo
    assert_move_blocked(hook(command, root, home))


@pytest.mark.parametrize('command', [
    "git -c 'alias.back=update-ref refs/heads/main HEAD~1' back",
    "git -c 'alias.back=checkout -B' back main HEAD~1",
    "git -calias.back='switch -qC' back main HEAD~1",
    "git -c 'alias.back=next' -c 'alias.next=update-ref refs/heads/feat HEAD~1' back",
    "shopt -s expand_aliases\nalias back='git update-ref refs/heads/main HEAD~1'\nback",
    "shopt -s expand_aliases\nalias back='git checkout -B'\nback main HEAD~1",
])
def test_r1_alias_branch_moves_are_refused(repo, command):
    home, root = repo
    assert_move_blocked(hook(command, root, home))


def test_r1_stored_git_alias_is_refused(repo):
    home, root = repo
    git(root, 'config', 'alias.back', 'update-ref refs/heads/main HEAD~1')
    assert_move_blocked(hook('git back', root, home))


def test_r1_shell_alias_uses_invocation_directory(repo):
    home, root = repo
    command = "cd scratch\nshopt -s expand_aliases\nalias back='git update-ref refs/heads/main HEAD~1'\nback"
    assert_move_blocked(hook(command, root.parent, home))


@pytest.mark.parametrize('command', [
    "git branch --list 'feat*'",
    "git branch --list 'feat*' --format='%(refname:short)'",
    'git checkout -qB other HEAD',
    'git switch -qCother HEAD',
    "git -c 'alias.peek=status --short' peek",
    "git -c 'alias.peek=branch --list' peek 'feat*'",
    "git -c 'alias.back=checkout -qB' back other HEAD",
    "shopt -s expand_aliases\nalias peek='git branch --list'\npeek 'feat*'",
    "shopt -s expand_aliases\nalias back='git update-ref refs/heads/other HEAD'\nback",
    "alias back='git update-ref refs/heads/main HEAD~1'",
])
def test_r1_read_only_and_unchecked_controls_stay_allowed(repo, command):
    home, root = repo
    assert hook(command, root, home) == (0, {})


@pytest.mark.parametrize('command', [
    "shopt -s expand_aliases\nalias back='git update-ref --stdin'\nback <<< 'update refs/heads/main HEAD~1'",
    "shopt -s expand_aliases\nalias setbranch='BRANCH=main'\nBRANCH=other\nsetbranch\ngit checkout -B \"$BRANCH\" HEAD~1",
])
def test_r1_alias_input_and_state_uncertainty_fail_closed(repo, command):
    home, root = repo
    code, decision = hook(command, root, home)
    assert code == 2 and decision['decision'] == 'block'


def test_r1_alias_directory_effect_is_not_lost(repo):
    home, root = repo
    command = "shopt -s expand_aliases\nalias enter='cd scratch'\nenter\ngit update-ref refs/heads/main HEAD~1"
    code, decision = hook(command, root.parent, home)
    assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('command', [
    "git -c 'alias.status=update-ref refs/heads/main HEAD~1' status --short",
    'git checkout -qb topicB HEAD',
    'git switch -qc topicC HEAD',
])
def test_r1_builtin_and_non_forced_create_controls(repo, command):
    home, root = repo
    assert hook(command, root, home) == (0, {})


@pytest.mark.parametrize('command', [
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.back GIT_CONFIG_VALUE_0='update-ref refs/heads/main HEAD~1' git back",
    "shopt -s expand_aliases\nalias back='git next'\nGIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.next GIT_CONFIG_VALUE_0='update-ref refs/heads/main HEAD~1' back",
])
def test_r1_environment_defined_aliases_fail_closed(repo, command):
    home, root = repo
    code, decision = hook(command, root, home)
    assert code == 2 and decision['decision'] == 'block'



def test_r1_listing_token_after_separator_cannot_waive_dynamic_options(repo):
    home, root = repo
    code, decision = hook('git branch * -- --list', root, home)
    assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('command', [
    "git branch -l 'feat*'",
    "git branch -vl --format='%(refname:short)' 'feat*'",
])
def test_r1_short_listing_patterns_stay_allowed(repo, command):
    home, root = repo
    assert hook(command, root, home) == (0, {})


@pytest.mark.parametrize('command', [
    'git branch --list * HEAD~1',
    'git branch --list --no-list * HEAD~1',
])
def test_r1_unquoted_globs_cannot_cancel_listing_mode(repo, command):
    home, root = repo
    code, decision = hook(command, root, home)
    assert code == 2 and decision['decision'] == 'block'



def test_r1_alias_quote_proof_does_not_cross_shell_execution(repo):
    home, root = repo
    command = "shopt -s expand_aliases\nalias peek='bash -c \"git branch --list * HEAD~1\"'\npeek"
    code, decision = hook(command, root, home)
    assert code == 2 and decision['decision'] == 'block'



def test_r1_comment_quotes_cannot_hide_unquoted_listing_globs(repo):
    home, root = repo
    code, decision = hook("# '\ngit branch --list * HEAD~1", root, home)
    assert code == 2 and decision['decision'] == 'block'



def test_r1_unknown_listing_options_do_not_get_the_pattern_waiver(repo):
    home, root = repo
    command = "git branch --list --no-lis --forc main HEAD~1 --format '*'"
    code, decision = hook(command, root, home)
    assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('args', [
    "--list --no-lis --forc main HEAD~1 --format='*'",
    "--forc main HEAD~1 --format='*'",
    "--forc main HEAD~1 --format '*'",
])
def test_unknown_options_prevent_format_waiver(repo, args):
    home, root = repo
    code, decision = hook('git branch ' + args, root, home)
    assert code == 2 and decision['decision'] == 'block'


# A list beside a word that only looks like an alias definition. The guard read
# every word with `=` as one, so `x=[1]` in inline Python made the list a reset.
@pytest.mark.parametrize('command', [
    "python3 -c 'x=[1]\nprint(1)'\ngit branch --list 'train/*'",
    "python3 -c 'x=[1]'; git branch -l 'train/*'",
    "f=notes.txt; grep -c 'a=*' \"$f\"; git branch --list 'train/*'",
    "n=$(wc -l < f)\npython3 -c 'x=[n for n in (1, 2)]'\ngit branch --list 'train/*'",
    "if true; then rg 'x=[1]' f; fi; git branch --list 'train/*'",
    "f=notes.txt; cat \"$f\"; python3 -c 'import json\nr=[1]; r[0]=[2]'\ngit branch --list 'train/*'",
])
def test_a_list_beside_an_equals_word_is_allowed(repo, command):
    home, root = repo
    assert hook(command, root, home) == (0, {})


_LIST = "\ngit branch --list 'train/*'"
_PEEK = "peek='git branch --list * HEAD~1'"
_ON = 'shopt -s expand_aliases\n'


@pytest.mark.parametrize('command', [
    f"{_ON}alias {_PEEK}\npeek{_LIST}",
    f"{_ON}builtin alias {_PEEK}\npeek{_LIST}",
    f"{_ON}command alias {_PEEK}\npeek{_LIST}",
    f"{_ON}\\alias {_PEEK}\npeek{_LIST}",
    f"{_ON}al''ias {_PEEK}\npeek{_LIST}",
    f"{_ON}$'\\x61lias' {_PEEK}\npeek{_LIST}",
    f"{_ON}alias \\\n {_PEEK}\npeek{_LIST}",
    f"{_ON}alias >/dev/null {_PEEK}\npeek{_LIST}",
    f"{_ON}if true; then alias {_PEEK}; fi\npeek{_LIST}",
    f"{_ON}A=alias; $A {_PEEK}\npeek{_LIST}",
    # No word spells `alias` in the next seven.
    f"A=al; ${{A}}ias {_PEEK}\npeek{_LIST}",
    f"$(printf 'al%s' ias) {_PEEK}\npeek{_LIST}",
    f"x=1 `printf 'al%s' ias` {_PEEK}\npeek{_LIST}",
    f"A=al; builtin ${{A}}ias {_PEEK}\npeek{_LIST}",
    f"A=al; eval ${{A}}ias {_PEEK}\npeek{_LIST}",
    f"define() {{ $1 \"$2\"; }}\ndefine ${{A}}ias {_PEEK}\npeek{_LIST}",
    f". ./names {_PEEK}\npeek{_LIST}",
    f"{_ON}define() {{ alias \"$1\"; }}\ndefine {_PEEK}\npeek{_LIST}",
    f"{_ON}d='peek=git branch --list * HEAD~1'\nalias \"$d\"\npeek{_LIST}",
    f"{_ON}for d in {_PEEK}; do alias \"$d\"; done\npeek{_LIST}",
    f"{_ON}eval 'al''ias' {_PEEK}\npeek{_LIST}",
    f"{_ON}eval \"a\\\"li\\\"as\" {_PEEK}\npeek{_LIST}",
    f"{_ON}{{alias,{_PEEK}}}\npeek{_LIST}",
    f"{_ON}alias a=alias\na {_PEEK}\npeek{_LIST}",
    f"{_ON}BASH_ALIASES[peek]='git branch --list * HEAD~1'\npeek{_LIST}",
    f"{_ON}alias {_PEEK}\npython3 -c 'x=[1]'\npeek{_LIST}",
    # zsh expands an alias without shopt; the other word must not free it.
    f"python3 -c 'x=[1]'\nalias back='git branch -f main HEAD~1'\nback{_LIST}",
    f"git -c 'alias.peek=branch --list * HEAD~1' peek{_LIST}",
    f"{_ON}alias back='git update-ref refs/heads/main HEAD~1'\nback{_LIST}",
    f"python3 -c 'x=[1]'{_LIST}\ngit branch -f main HEAD~1",
    f"python3 -c 'x=[1]'\ngit branch --list train/* HEAD~1",
])
def test_an_alias_beside_a_list_stays_refused(repo, command):
    home, root = repo
    assert_move_blocked(hook(command, root, home))


# An alias is also an entry of a table. No word spells the table's name here: a
# part of it is only known once the command runs.
_ENTRY = "[peek]=git branch --list * HEAD~1"
_LATE = [
    f"T=ases; typeset \"ali${{T}}{_ENTRY}\"",
    f"H=ali; T=ases; typeset \"$H$T{_ENTRY}\"",
    f"T=ases; typeset 'ali'$T'{_ENTRY}'",
    f"set -- ases; typeset \"ali$1{_ENTRY}\"",
    f"typeset \"`printf 'ali%s' ases`{_ENTRY}\"",
    f"typeset \"$(printf 'ali%s' ases){_ENTRY}\"",
    f"T=ases; shopt -s \"expand_ali$T\"\nU=IASES; declare \"BASH_AL${{U}}{_ENTRY}\"",
    f"T=ases; b='{_ENTRY}'; typeset \"ali$T$b\"",
    f"T=ases; command typeset -g \"ali$T\"'{_ENTRY}'",
    "T=ases; typeset -A ali$T=(peek 'git branch --list --format=* HEAD~1')",
    f"python3() {{ typeset \"$2\"; }}\nT=ases; python3 -c \"ali$T{_ENTRY}\"",
    f"T=ases; python3() {{ typeset \"ali$T$2\"; }}\npython3 -c '{_ENTRY}'",
    "r[peek]='git branch --list * HEAD~1'",
    # `add` is not defined here, so it may be a function that assigns its word.
    f"T=ases; add \"ali$T{_ENTRY}\"",
    f"x=1 `cat names` {_PEEK}",
]


@pytest.mark.parametrize('command', [
    *(f"{late}\npeek{_LIST}" for late in _LATE),
    f"x=$({_LATE[0]}\npeek{_LIST})",
    # The program of a shell is judged as its own command.
    f"zsh -c '{_LATE[0]}\npeek\ngit branch --list \"train/*\"'",
])
def test_an_alias_table_named_at_run_time_beside_a_list_stays_refused(repo, command):
    home, root = repo
    assert_move_blocked(hook(command, root, home))


# A glob or an option that belongs to another command. The guard read the whole
# line, so `--include=*.py` of a grep made the list after it a reset.
_SEARCH = "grep -rn 'colour' --include=*.py --include=*.md . | cut -c1-80 | head -20"


@pytest.mark.parametrize('command', [
    f"cd notes; {_SEARCH}\necho ---B; grep -rniE \"red|blue\" --include=LIST.md box/{{one,two}} | head -50\n"
    "echo ---C; ls -d ~/.paint/tins/* ~/Paint/t3* 2>/dev/null\ncat ../tins.json >/dev/null 2>&1; "
    "git log --oneline -5 -- box/one; git branch -a --list '*pin*' '*red*' '*56*' | head",
    f"{_SEARCH}{_LIST}",
    f"{_SEARCH} && git branch --list 'train/*'",
    f"grep -rn 'colour' --include='*.py' .{_LIST}",
    f"ls -d tins/* 2>&1{_LIST}",
    f"D=tins; ls $D/*.md{_LIST}",
    f"grep -n git *.md{_LIST}",
    f"git log --oneline -- *.md{_LIST}",
    f"wc -l tins/*.md; if git branch --list 'train/*'; then echo y; fi",
    f"tar -cf t.tar tins/*{_LIST}",
])
def test_a_list_beside_another_commands_glob_is_allowed(repo, command):
    home, root = repo
    assert hook(command, root, home) == (0, {})


_MOVE = 'git branch -f main HEAD~1'


@pytest.mark.parametrize('command', [
    # The same line with a real move, one per place.
    f"{_SEARCH}{_LIST}; {_MOVE}",
    f"{_SEARCH}{_LIST} && {_MOVE}",
    f"{_SEARCH}{_LIST}\necho $({_MOVE})",
    f"{_SEARCH}{_LIST}\nsh -c '{_MOVE}'",
    f"{_SEARCH}{_LIST}\necho HEAD~1 | xargs {_MOVE}",
    f"{_SEARCH}{_LIST}\nalias back='{_MOVE}'\nback",
    f"{_SEARCH}{_LIST}; git reset --hard HEAD~1",
    # The glob is the list's own word, or may become one.
    f"{_SEARCH}\ngit branch --list train/* HEAD~1",
    "git branch --list 'train/*' 2>&1 *",
    "git branch --list 'train/*' &>|f *",
    "git branch --list 'train/*' x\\; *",
    f"(ls; ls) *{_LIST}",
    f"ls * | xargs git branch --list 'train/*'",
    f"timeout 5 git branch --list *{_LIST}",
    f"timeout 5 g{{it,}} branch --list *{_LIST}",
    f"G=git; timeout 5 $G branch --list *{_LIST}",
    f"timeout 5 \"`echo git`\" branch --list *{_LIST}",
    f"g() {{\ngit \"$@\"\n}}\ng branch --list *{_LIST}",
    f"function g {{\ngit \"$@\"\n}}\ng branch --list *{_LIST}",
    # Not an option: the name is only known once the command runs.
    f"T=ases; add \"--ali$T{_ENTRY}\"\npeek{_LIST}",
    f"typeset --ali{_PEEK}\npeek{_LIST}",
])
def test_a_move_beside_another_commands_glob_stays_refused(repo, command):
    home, root = repo
    if 'git reset --hard' in command:
        assert hook(command, root, home) == (2, {'decision': 'block', 'reason': RESET_HARD_MESSAGE})
    else:
        assert_move_blocked(hook(command, root, home))
