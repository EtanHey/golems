"""Real hook subprocess decisions; specimen shell commands are never executed."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


SKILL = Path(__file__).resolve().parents[1]
HOOK = Path(os.environ.get('GUARDIAN_TEST_HOOK', SKILL / 'hooks/pre_tool_use.py'))


@pytest.fixture
def sandbox(tmp_path):
    home = tmp_path / 'owner'
    repo = home / 'Gits' / 'project'
    (repo / '.git').mkdir(parents=True)
    (repo / 'reports').mkdir()
    (repo / 'packet').mkdir()
    (repo / 'dest').mkdir()
    return home, repo


def hook(command, sandbox, variables=None, *, env=None):
    home, repo = sandbox
    environment = dict(env) if env is not None else {key: value for key, value in os.environ.items()
                   if key not in {'GIT_GUARDIAN_LIB', 'CLAUDE_WORKER', 'AUTONOMOUS'}
                   and not key.startswith('GIT_')}
    environment['HOME'] = str(home)
    environment['TARGET'] = str(repo / '.env.local')
    for name, value in (variables or {}).items():
        if value is None:
            environment.pop(name, None)
        else:
            environment[name] = value
    result = subprocess.run(
        [sys.executable, str(HOOK)], cwd=repo, env=environment,
        input=json.dumps({'tool_name': 'Bash', 'cwd': str(repo),
                          'tool_input': {'command': command}, 'session_id': 'synthetic-wg1'}),
        capture_output=True, text=True, timeout=10)
    assert result.stderr == ''
    decision = json.loads(result.stdout)
    print(f'rc={result.returncode} decision={json.dumps(decision)}')
    return result.returncode, decision


UNCHECKED_TARGET = (
    "Blocked: the guard can't check a wildcard or other expanded path for secret files. "
    "Name the paths explicitly, or ask the lead."
)


@pytest.mark.parametrize('command', [
    'rm -f docs.local/2.4.20/*-small.png',
    'rm -f author/cards/*.md',
    'rm -f docs.local/2.4.20/*-small.png docs.local/2.4.20/notch-t0-top.png',
    'rm -f "$UNKNOWN_DELETE_TARGET"; printf "%s" .env.local',
])
def test_unchecked_delete_targets_explain_the_hold(sandbox, command):
    code, decision = hook(command, sandbox, {'UNKNOWN_DELETE_TARGET': None})
    assert code == 2
    assert decision == {'decision': 'block', 'reason': UNCHECKED_TARGET}


@pytest.mark.parametrize('command', [
    'rm -f .env.local',
    'rm -f author/cards/*.md .env.local',
    'printf x > .env.local',
])
def test_confirmed_delete_or_write_keeps_secret_warning(sandbox, command):
    code, decision = hook(command, sandbox)
    assert code == 2
    assert 'changing secret files' in decision['reason']


def test_glob_matching_a_real_secret_keeps_secret_warning(sandbox):
    _, repo = sandbox
    (repo / 'reports/.env.local.md').touch()
    code, decision = hook('rm -f reports/*.md', sandbox)
    assert code == 2
    assert 'changing secret files' in decision['reason']


@pytest.mark.parametrize('path', [
    'docs.local/2.4.20/notch-t0-top.png',
    'author/cards/example.md',
])
def test_literal_nonsecret_deletes_stay_allowed(sandbox, path):
    _, repo = sandbox
    target = repo / path
    target.parent.mkdir(parents=True)
    target.touch()
    assert hook(f'rm -f {path}', sandbox) == (0, {})


@pytest.mark.parametrize('command', [
    'cp -R packet dest; python3 tools/redact-secrets.py scan dest',
    'printf \'%s\\n\' "### seat -> @lead DONE: .env.local checked" >> reports/orc-inbox.md',
    "cat >> reports/orc-inbox.md <<'EOF'\nkeys and secrets, .env.local checked\nEOF",
], ids=['packet-copy-scan', 'printf-report', 'heredoc-report'])
def test_reported_nonsecret_targets(sandbox, command):
    assert hook(command, sandbox) == (0, {})


@pytest.mark.parametrize('command', [
    'cp -R packet dest; python3 tools/redact-secrets.py scan dest/*',
    'printf \'%s\\n\' "Proof: printf x > .env.local" >> reports/orc-inbox.md',
    "cat >> reports/orc-inbox.md <<'EOF'\nProof: printf x > .env.local\nEOF",
], ids=['scanner-glob-data', 'quoted-redirect-data', 'heredoc-redirect-data'])
def test_data_is_not_a_write_target(sandbox, command):
    assert hook(command, sandbox) == (0, {})


@pytest.mark.parametrize('dirty', [False, True], ids=['clean', 'dirty'])
def test_forced_worktree_removal_names_lost_work(sandbox, dirty):
    _, repo = sandbox
    target = repo / '.worktrees' / 'skills-w12b-base'
    target.mkdir(parents=True)
    if dirty:
        (target / 'unfinished.txt').write_text('synthetic uncommitted work')
    code, decision = hook('git worktree remove --force .worktrees/skills-w12b-base', sandbox)
    assert code == 2
    assert 'uncommitted work' in decision['reason']
    assert 'secret' not in decision['reason']


@pytest.mark.parametrize('name', ['.env', '.env.local', 'credentials.json', 'secrets.yaml', 'client.pem', 'client.key'])
@pytest.mark.parametrize('shape', ['printf x > {name}', 'printf x >> {name}', 'printf x | tee {name}',
                                   'cp plain {name}', 'mv plain {name}',
                                   "cat > {name} <<'EOF'\nsynthetic\nEOF"])
def test_literal_secret_targets_stay_refused(sandbox, name, shape):
    code, decision = hook(shape.format(name=name), sandbox)
    assert code == 2
    assert 'changing secret files' in decision['reason']
    assert 'git command' not in decision['reason']


@pytest.mark.parametrize('command', [
    'printf x > .e*', 'printf x >> "$TARGET"', 'printf x | tee "$TARGET"',
    'cp plain "$TARGET"', 'mv plain "$TARGET"',
    'TARGET=.env.local; printf x > "$TARGET"',
    'OUT=notes.md; TARGET=.env.local; printf x > "$TARGET"',
    "cat > .e* <<'EOF'\nsynthetic\nEOF",
    "bash -c 'printf x > .env.local'", "eval 'printf x > .env.local'",
])
def test_dynamic_or_executed_secret_targets_stay_refused(sandbox, command):
    code, decision = hook(command, sandbox)
    assert code == 2
    assert decision['decision'] == 'block'


@pytest.mark.parametrize('target', ['.env', '.env.local', 'client.key'])
@pytest.mark.parametrize('shape', ['printf x > {target}', 'git checkout -- {target}',
                                   'git restore -- {target}', 'git rm -- {target}'])
def test_local_policy_and_git_secret_targets_are_refused(sandbox, target, shape):
    code, decision = hook(shape.format(target=target), sandbox)
    assert code == 2
    assert 'changing secret files' in decision['reason']


@pytest.mark.parametrize('command', ['git checkout topic', 'git checkout -b new-topic',
                                    'git restore notes.md', 'git rm notes.md',
                                    "echo 'git restore .env.local' >> reports/orc-inbox.md",
                                    'git worktree remove .worktrees/skills-w12b-base',
                                    'git worktree remove -- --force'])
def test_safe_git_and_report_controls(sandbox, command):
    subprocess.run(['git', 'init', '-q'], cwd=sandbox[1], check=True,
                   env={'HOME': str(sandbox[0]), 'PATH': os.defpath})
    assert hook(command, sandbox) == (0, {})


@pytest.fixture
def worktree_repo(sandbox):
    home, repo = sandbox
    env = {'HOME': str(home), 'PATH': os.defpath, 'GIT_CONFIG_NOSYSTEM': '1'}

    def git(*args):
        subprocess.run(['git', *args], cwd=repo, env=env, check=True)

    git('init', '-q')
    (repo / '.gitignore').write_text('.worktrees/\n')
    git('add', '.gitignore')
    git('-c', 'user.name=Fixture', '-c', 'user.email=test@example.org', 'commit', '-qm', 'base')
    return home, repo, git, lambda command: hook(command, sandbox, env=env)


def test_missing_locked_worktree(worktree_repo):
    home, repo, git, check = worktree_repo
    for name in ('locked', 'other'):
        git('worktree', 'add', '-q', '--detach', name)
    git('worktree', 'lock', '--reason', 'disk', 'locked')
    (repo / 'locked').rename(home / 'offline')
    assert check('git worktree remove other') == (0, {})


def test_sibling_cleanup_loop(worktree_repo):
    _, _, git, check = worktree_repo
    for name in ('x', 'y'):
        git('worktree', 'add', '-q', '--detach', '.worktrees/' + name)
    loop = 'for w in .worktrees/*; do git worktree remove "$w"; done'
    assert check(loop) == (0, {})
    assert check('git worktree remove .') == (0, {})
    git('worktree', 'add', '-q', '--detach', '.worktrees/x/.worktrees/child')
    assert check(loop)[0] == 2


def test_separate_branch_format(worktree_repo):
    _, _, git, check = worktree_repo
    git('branch', '-m', 'current')
    assert check("git branch --format '[x]'") == (0, {})
    assert check("git branch --format '[%(refname)]'") == (0, {})
    for args in ("'[x]' -M other current", "'[x]' -f current", '"$(echo x)"', '*'):
        assert check('git branch --format ' + args)[0] == 2, args


def test_nested_worktree_hook(worktree_repo):
    home, _, git, check = worktree_repo
    parent = home / 'wt-a'
    child = parent / '.worktrees' / 'child'
    for path in (parent, home / 'wt-a2', child, child.parent / 'second'):
        git('worktree', 'add', '-q', '--detach', str(path))
    note = child / 'unfinished'
    note.write_text('work')
    (home / 'alias').symlink_to(parent)

    code, decision = check('git worktree remove ../../wt-a')
    if code == 0:
        git('worktree', 'remove', '../../wt-a')
    assert note.exists(), 'hook allowed removal and Git deleted uncommitted nested work'
    assert code == 2 and str(child) in decision['reason'] and 'second' in decision['reason']
    for command in ('git worktree remove ../../alias', 'git worktree remove wt-a',
                    'git worktree remove "$TARGET_DIR"', 'git worktree remove "$(echo wt-a)"',
                    'git status; git -C reports worktree remove ../../../wt-a',
                    'cd reports && git worktree remove ../../../wt-a'):
        assert check(command)[0] == 2, command
    if (home / 'WT-A').exists():
        assert check('git worktree remove ../../WT-A')[0] == 2
    assert check('git worktree remove ../../wt-a2') == (0, {})
    assert check('git worktree remove ../../wt-a/.worktrees/child') == (0, {})
    child.rename(home / 'gone')
    git('worktree', 'remove', str(child.parent / 'second'))
    assert check('git worktree remove ../../wt-a') == (0, {})
    assert check('git worktree remove "$TARGET_DIR"') == (0, {})
    assert 'list worktrees' in check('git -C missing worktree remove wt-a')[1]['reason']
    assert check("git branch --format='[%(refname)]'; git reset --hard")[0] == 2
    assert check("git branch --format='[%(refname)]'; git update-ref HEAD HEAD")[0] == 2


@pytest.mark.parametrize('command', [
    "cat > one <<'EOF'\ngit reset --hard\nEOF\ncat > two <<'EOF'\n`git reset --hard`\nEOF",
    "git branch -a --format='%(refname:short) [%(upstream:track)]'",
    "git branch --list 'fix/*' && git status",
])
def test_read_only_reset_controls(sandbox, command):
    assert hook(command, sandbox, env={'PATH': os.defpath}) == (0, {})


def test_inherited_safe_value_cannot_hide_a_guarded_assignment(sandbox, monkeypatch):
    monkeypatch.setenv('OUT', 'notes.md')
    code, _ = hook('OUT=.env.local; printf x > "$OUT"', sandbox)
    assert code == 2


def test_known_report_variable_is_not_changed_by_secret_prose(sandbox, monkeypatch):
    monkeypatch.setenv('OUT', 'reports/orc-inbox.md')
    assert hook('printf \'%s\\n\' "checked .env.local" >> "$OUT"', sandbox) == (0, {})


def test_copy_into_variable_directory_keeps_the_source_basename(sandbox, monkeypatch):
    monkeypatch.setenv('OUT', str(sandbox[1] / 'dest'))
    code, _ = hook('cp .env.local "$OUT"', sandbox)
    assert code == 2
    assert hook('cp plain "$OUT"', sandbox) == (0, {})


def test_scanner_name_does_not_taint_variable_copy_target(sandbox, monkeypatch):
    monkeypatch.setenv('PACKET', str(sandbox[1] / 'packet'))
    monkeypatch.setenv('DEST', str(sandbox[1] / 'dest'))
    command = 'cp -R "$PACKET" "$DEST"; python3 tools/redact-secrets.py scan "$DEST"'
    assert hook(command, sandbox) == (0, {})


def test_heredoc_secret_prose_does_not_taint_known_report_target(sandbox, monkeypatch):
    monkeypatch.setenv('OUT', str(sandbox[1] / 'reports/orc-inbox.md'))
    command = "cat >> \"$OUT\" <<'EOF'\nkeys and secrets, .env.local checked\nEOF"
    assert hook(command, sandbox) == (0, {})


@pytest.mark.parametrize('binding', [None, 'notes.md'], ids=['absent', 'ordinary'])
@pytest.mark.parametrize(('variable', 'command'), [
    ('HOME', '(HOME=.env.local; printf x > "$HOME")'),
    ('HOME', 'true&&HOME=.env.local&&printf x > "$HOME"'),
    ('HOME', 'for HOME in .env.local; do printf x > "$HOME"; done'),
    ('TMPDIR', 'read -r TMPDIR <<< .env.local; printf x > "$TMPDIR"'),
    ('HOME', 'printf -v HOME %s .env.local; printf x > "$HOME"'),
    ('RV_OUT', 'for RV_OUT in .env.local; do cp plain "$RV_OUT"; done'),
    ('RV_OUT', 'mapfile RV_OUT < .env.local; printf x > "$RV_OUT"'),
    ('RV_OUT', 'declare RV_OUT=.env.local; printf x > "$RV_OUT"'),
    ('RV_OUT', 'export RV_OUT=.env.local; printf x > "$RV_OUT"'),
    ('RV_OUT', 'local RV_OUT=.env.local; printf x > "$RV_OUT"'),
    ('RV_OUT', 'typeset RV_OUT=.env.local; printf x > "$RV_OUT"'),
    ('RV_OUT', 'false||RV_OUT=.env.local; printf x > "$RV_OUT"'),
    ('RV_OUT', 'true|RV_OUT=.env.local; printf x > "$RV_OUT"'),
    ('RV_OUT', '{ RV_OUT=.env.local; printf x > "$RV_OUT"; }'),
    ('RV_OUT', '! RV_OUT=.env.local; printf x > "$RV_OUT"'),
    ('RV_OUT', 'if true; then RV_OUT=.env.local; fi; printf x > "$RV_OUT"'),
    ('RV_OUT', 'while false; do RV_OUT=.env.local; done; printf x > "$RV_OUT"'),
    ('RV_OUT', 'RV_OUT=.env.local\nprintf x > "$RV_OUT"'),
    ('RV_OUT', 'read -r RV_OUT <<< .env.local; printf x > "${RV_OUT}"'),
    ('RV_OUT', 'printf -v RV_OUT %s .env.local; printf x > "${RV_OUT:-notes.md}"'),
    ('HOME', 'read -r HOM\\E <<< .env.local; printf x > "$HOME"'),
    ('HOME', "printf -v $'HOM\\x45' %s .env.local; printf x > \"$HOME\""),
    ('HOME', 'export HOME=.env.local; bash -c \'printf x > "$HOME"\''),
    ('HOME', 'printf -v ${V:-HOME} %s .env.local; printf x > "$HOME"'),
])
def test_rebound_variables_never_reuse_inherited_values(sandbox, variable, command, binding):
    code, decision = hook(command, sandbox, {variable: binding})
    assert code == 2
    assert decision['decision'] == 'block'


@pytest.mark.parametrize('separator', ['; ', '&&', '\n'], ids=['semicolon', 'and', 'newline'])
@pytest.mark.parametrize('target', ['ordinary', 'guarded'])
@pytest.mark.parametrize('shape', ['packet', 'printf', 'heredoc'])
def test_same_command_literal_report_targets(sandbox, shape, target, separator):
    ordinary = target == 'ordinary'
    if shape == 'packet':
        destination = 'docs.local/pkt' if ordinary else '.env.local'
        command = (f'D={destination}{separator}cp -R "$P" "$D" && '
                   'python3 tools/redact-secrets.py scan "$D"')
    elif shape == 'printf':
        destination = 'reports/orc-inbox.md' if ordinary else '.env.local'
        command = f'INBOX={destination}{separator}printf "checked .env.local" >> "$INBOX"'
    else:
        destination = 'reports' if ordinary else '.env.local'
        command = (f'C={destination}{separator}cat >> "$C/orc-inbox.md" <<\'EOF\'\n'
                   'checked .env.local\nEOF') if ordinary else (
                       f'C={destination}{separator}cat >> "$C" <<\'EOF\'\nchecked .env.local\nEOF')
    code, decision = hook(command, sandbox, {'D': None, 'P': 'packet', 'INBOX': None, 'C': None})
    if ordinary:
        assert (code, decision) == (0, {})
    else:
        assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('command', [
    'if true; then OUT=reports/log.md; fi; printf "checked .env.local" >> "$OUT"',
    '(OUT=reports/log.md); printf "checked .env.local" >> "$OUT"',
    'true | OUT=reports/log.md; printf "checked .env.local" >> "$OUT"',
    'false || OUT=reports/log.md; printf "checked .env.local" >> "$OUT"',
    'OUT=reports/first.md; OUT=reports/log.md; printf "checked .env.local" >> "$OUT"',
    'OUT=$(printf reports/log.md); printf "checked .env.local" >> "$OUT"',
    'OUT=reports/*; printf "checked .env.local" >> "$OUT"',
    'OUT=reports/log.md printf "checked .env.local" >> "$OUT"',
    'printf "checked .env.local" >> "$OUT"; OUT=reports/log.md',
    'for OUT in reports/log.md; do printf "checked .env.local" >> "$OUT"; done',
    'f() { OUT=reports/log.md; }; f; printf "checked .env.local" >> "$OUT"',
    'OUT=reports/log.md; read OUT; printf "checked .env.local" >> "$OUT"',
    "OUT=reports/log.md; read $'\\117UT'; printf 'checked .env.local' >> \"$OUT\"",
    'printf \'lookalike; OUT=reports/log.md;\'; printf "checked .env.local" >> "$OUT"',
    'false && OUT=reports/log.md; printf "checked .env.local" >> "$OUT"',
    'false && OUT=reports/log.md\nprintf "checked .env.local" >> "$OUT"',
    '# ; OUT=reports/log.md;\nprintf "OUT=reports/log.md"; printf "checked .env.local" >> "$OUT"',
    'printf "lookalike; OUT=reports/log.md;"; printf "checked .env.local" >> "$OUT"',
])
@pytest.mark.parametrize('binding', [None, 'notes.md'], ids=['absent', 'ordinary'])
def test_uncertain_assignments_stay_unknown(sandbox, command, binding):
    code, decision = hook(command, sandbox, {'OUT': binding})
    assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('command', [
    'true; OUT="reports/log.md"; printf "checked .env.local" >> "$OUT"',
    "OUT='reports/log.md'; printf 'checked .env.local' >> \"${OUT}\"",
    'OUT=reports; printf "checked .env.local" >> "${OUT}/log.md"',
    'true && OUT=reports/log.md && printf "checked .env.local" >> "$OUT"',
])
def test_literal_assignments_and_braced_paths(sandbox, command):
    assert hook(command, sandbox, {'OUT': None}) == (0, {})
