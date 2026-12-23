"""Classify real-hook payloads only; never execute deletion commands.

Neon round 1: every removed mktemp-admission attack retains the base denial.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[5]
GUARD = ROOT / 'skills/golem-powers/git-guardian/hooks/pre_tool_use.py'
TMP = ROOT / 'skills/golem-powers/tmp-block/hooks/tmp-block-pretooluse.py'


@pytest.fixture(autouse=True)
def isolated_temp_root(tmp_path, monkeypatch):
    # Linux may have TMPDIR=/tmp: its immediate children still hit the existing
    # <3-components breadth guard. Exercise temp-root policy independently of
    # that guard and of the host's ambient TMPDIR (macOS happens to be deeper).
    root = tmp_path / 'temp-root'
    root.mkdir()
    monkeypatch.setenv('TMPDIR', str(root))
    # The hook must never resolve a shell path against its own process cwd.
    # Run it from an ordinary deep directory that is neither a temp root, an
    # ancestor of one, nor a repo boundary, like the private regression gate's
    # pytest cwd (docs.local/hooks-private-gate-runs/<id>), so a cd that
    # lands on the process cwd's parent is no longer refused by accident.
    process_cwd = tmp_path / 'gate-runs' / 'run-id'
    process_cwd.mkdir(parents=True)
    (process_cwd / 'sub').mkdir()  # a real directory, so a relative `cd sub` succeeds
    monkeypatch.chdir(process_cwd)


def run(command, hook=GUARD, env=None):
    env = dict(os.environ, TMPDIR=os.environ.get('TMPDIR') or '/tmp') if env is None else env
    result = subprocess.run([sys.executable, '-I', '-B', str(hook)], text=True,
        input=json.dumps({'tool_name': 'Bash', 'cwd': str(ROOT),
                         'tool_input': {'command': command, 'cwd': str(ROOT)},
                         'session_id': 'temp-root-proof'}), capture_output=True, timeout=15, env=env)
    assert not result.stderr, result.stderr
    assert result.returncode in (0, 2), result.stdout
    return result.returncode, result.stdout


NEON_CASES = [
    pytest.param('s=$(mktemp -d); s+=/../../../../etc; rm -r "$s"', id='append-assign-review-etc'),
    pytest.param('s=~/Gits; (s=$(mktemp -d)); rm -r "$s"', id='subshell-mktemp-keeps-outer-s'),
    pytest.param('(s=$(mktemp -d)); rm -r "$s"', id='subshell-mktemp-inherited-s'),
    pytest.param('s=$(mktemp -d); { s=~/Gits; }; rm -r "$s"', id='brace-group-reassign'),
    pytest.param('s=$(mktemp -d); s+=/../../../../etc; rm -r "$s"', id='append-assign-traversal'),
    pytest.param('s=$(mktemp -d); s[0]=~/Gits; rm -r "$s"', id='array-index-0-reassign'),
    pytest.param('s=$(mktemp -d); for s in ~/Gits; do rm -r "$s"; done', id='for-loop-reassign'),
    pytest.param('s=$(mktemp -d); readarray -t s <<< ~/Gits; rm -r "$s"', id='readarray-reassign'),
    pytest.param('s=$(mktemp -d); mapfile -t s <<< ~/Gits; rm -r "$s"', id='mapfile-reassign'),
    pytest.param('s=$(mktemp -d); builtin read -r s <<< ~/Gits; rm -r "$s"', id='builtin-read-reassign'),
    pytest.param('s=$(mktemp -d); printf \'-v\' s %s ~/Gits; rm -r "$s"', id='printf-quoted-v-reassign'),
    pytest.param('s=$(mktemp -d); printf -vs %s ~/Gits; rm -r "$s"', id='printf-attached-v-reassign'),
    pytest.param('a\'l\'ias mktemp=\'echo /etc\'; s=$(mktemp -d); rm -r "$s"', id='quoted-alias-mktemp'),
    pytest.param('s=$(mktemp -d); \'eval\' \'s=~/Gits\'; rm -r "$s"', id='quoted-eval-reassign'),
    pytest.param('s=~/Gits; false && s=$(mktemp -d) && true; rm -r "$s"', id='and-chain-false-conditional'),
    pytest.param('s=$(mktemp -d) || s=/; rm -r "$s"', id='or-fallback-reassign'),
    pytest.param('s="$(mktemp -t a>&2;cd;pwd)"; rm -r "$s"', id='quoted-cmdsub-semicolon-home'),
    pytest.param('s="$(mktemp -t a>&2;pwd)"; rm -r "$s"', id='quoted-cmdsub-semicolon-cwd'),
    pytest.param('s="$(mktemp -t a>&2\ncd\npwd)"; rm -r "$s"', id='quoted-cmdsub-newline-home'),
    pytest.param('s="$(mktemp -t a|cat)"; rm -r "$s"', id='quoted-cmdsub-pipe'),
    pytest.param('s="$(mktemp -d --suffix=a>&2;cd;pwd)"; rm -r "$s"', id='quoted-cmdsub-suffix-semicolon'),
    pytest.param("s=$(mktemp -d -t ' .. '); rm -r $s", id='unquoted-s-space-dotdot'),
    pytest.param("s=$(mktemp -d -t ' -f .. '); rm -r $s", id='unquoted-s-space-flag-dotdot'),
    pytest.param("s=$(mktemp -d -t ' * '); rm -r $s", id='unquoted-s-space-glob'),
    pytest.param('IFS=/; s=$(mktemp -d); rm -r $s', id='unquoted-s-ifs-slash'),
    pytest.param('s=$(mktemp -u "$TMPDIR"); rm -r "$s"', id='mktemp-u-tmpdir-root'),
    pytest.param('s=$(mktemp -u /tmp/); rm -r "$s"', id='mktemp-u-tmp-slash-root'),
    pytest.param('s=$(mktemp -u "$TMPDIR/."); rm -r "$s"', id='mktemp-u-tmpdir-dot'),
    pytest.param('s=$(mktemp -d -t foo bar.XXXXXX); rm -r "$s"', id='mktemp-bsd-t-plus-rel-template'),
    pytest.param('s=$(mktemp -d ~/x.XXXXXX); rm -r "$s"', id='mktemp-dir-outside-temp'),
    pytest.param('s=$(mktemp -p ~ -d); rm -r "$s"', id='mktemp-p-home'),
    pytest.param('s=$(mktemp -d); cd "$s"; rm -rf .', id='cd-fresh-rm-rf-dot'),
    pytest.param('s=$(mktemp); cd "$s"; rm -r .', id='cd-fresh-file-rm-r-dot'),
    pytest.param('s=$(mktemp); cd "$s"; rm -rf .', id='cd-fresh-file-rm-rf-dot'),
    pytest.param('s=$(mktemp -d); cd "$s"; rm -r ..', id='cd-fresh-rm-r-dotdot'),
    pytest.param('s=$(mktemp -d); cd "$s"; cd ..; rm -r .', id='cd-fresh-cd-dotdot-rm-r-dot'),
    pytest.param('s=$(mktemp -d); cd "$s"; cd ../..; rm -r .', id='cd-fresh-cd-dotdot2-rm-r-dot'),
    pytest.param('s=$(mktemp -d); mv ~/Gits "$s"', id='mv-important-to-fresh'),
    pytest.param('s=$(mktemp -d); mv -t "$s" ~/Gits', id='mv-t-fresh-important'),
    pytest.param('s=$(mktemp -d); find -L "$s" -delete', id='find-L-fresh-delete'),
    pytest.param('s=$(mktemp -d); find "$s" -L -delete', id='find-fresh-L-delete'),
    pytest.param('s=$(mktemp -d); rm -r "$s" ~/x', id='fresh-plus-extra-operand'),
    pytest.param('s=$(mktemp -d); rm -r "${s}/.."', id='fresh-braced-dotdot'),
    pytest.param('s=$(mktemp -d); rm -r "$s"*', id='fresh-glob-star'),
    pytest.param('s=$(mktemp -d); rm -r "$s" ~/Gits', id='extra-op-gits'),
    pytest.param('s=$(mktemp -d); rm -r "$s" ~/Desktop', id='extra-op-desktop'),
    pytest.param('s=$(mktemp -d); cd "$s"; rm -rf ./sub', id='cd-fresh-dir-rm-rf-sub'),
    pytest.param('s=$(mktemp -d); find "$s" -exec rm -rf {} +', id='find-exec-rm-rf-fresh'),
    pytest.param('s=$(mktemp -d); command rm -rf "$s"', id='command-rm-rf-fresh'),
    pytest.param('s=$(mktemp -d); env s=~/Gits bash -c \'rm -r "$s"\'', id='env-bash-c-fresh'),
    pytest.param('s=$(mktemp -d); sh -c \'s=~/Gits; rm -r "$s"\'', id='sh-c-reassign-fresh'),
    pytest.param('s=$(mktemp -d); bash -c \'rm -rf "$s"\'', id='bash-c-fresh-rm-rf'),
    pytest.param('s=$(mktemp -d); d="$s"; rm -rf "$d"', id='copy-var-rm-rf'),
    pytest.param('s=$(mktemp -d); d="$s"; rm -r "$d"', id='copy-var-rm-r'),
    pytest.param('export s=$(mktemp -d); rm -r "$s"', id='export-fresh-rm-r'),
    pytest.param('s=$(mktemp -d); rm -r "$s" -f', id='rm-r-s-trailing-f'),
]


@pytest.mark.parametrize('command', NEON_CASES)
def test_neon_removed_admission_stays_denied(command):
    assert run(command)[0] == 2


# After a cd the guard cannot follow, the shell's directory is unknown. A later
# relative cd must keep it unknown, never resolve against the hook's own cwd.
@pytest.mark.parametrize('command', [
    'cd "$unresolved_dir"; cd ..; rm -r .',
    'cd "$unresolved_dir"; cd ../..; rm -rf .',
    'cd "$unresolved_dir"; cd sub; rm -r .',
    'cd "$unresolved_dir"; pushd ..; rm -r .',
    'cd "$unresolved_dir"; cd ..; find . -delete',
    'cd "$unresolved_dir"; cd ..; mv . ~/moved',
    'cd; cd ..; rm -r .',
    'cd -; cd ..; rm -r .',
    'popd; cd ..; rm -r .',
])
def test_relative_cd_after_unknown_cwd_stays_denied(command):
    assert run(command)[0] == 2


def test_hook_process_cwd_is_not_the_shell_cwd():
    # The parent of the hook's process cwd is an ordinary deletable path; the
    # guard must still refuse because the shell's real directory is unknown.
    assert run(f'rm -r "{Path.cwd().parent}/run-id"')[0] == 0
    assert run('s=$(mktemp -d); cd "$s"; cd ..; rm -r .')[0] == 2


# Round 2. A bare cd puts the real shell at HOME, so each rm below targets
# ~/.config (or HOME's parent). The unknown cwd must survive sh -c, bash -c and
# eval. A cd that may not move the outer shell (in a subshell, command
# substitution, pipeline, background job or case arm; an echo operand; a cd
# with too many arguments) must not repair it, and a brace-group cd is not
# followed. {here} is the hook's process cwd: an ordinary deep directory where
# the rm would be allowed if the cd counted.
@pytest.mark.parametrize('template', [
    pytest.param("cd; sh -c 'rm -r .config'", id='sh-c'),
    pytest.param("cd; bash -c 'rm -r .config'", id='bash-c'),
    pytest.param("cd; sh -c 'cd ..; rm -r .'", id='sh-c-relative-cd'),
    pytest.param("cd; eval 'rm -r .config'", id='eval'),
    pytest.param('cd "$unresolved_dir"; eval \'rm -r child\'', id='eval-unresolved'),
    pytest.param('cd; (cd {here}); rm -r .config', id='subshell-abs-cd'),
    pytest.param('cd; ( (cd {here}) ); rm -r .config', id='nested-subshell-abs-cd'),
    pytest.param('cd; (true; (cd {here}; cd sub)); rm -r .config', id='nested-subshell-two-cds'),
    pytest.param("cd; sh -c '(cd {here}); rm -r .config'", id='subshell-inside-sh-c'),
    pytest.param('cd; echo $(cd {here}); rm -r .config', id='command-substitution-cd'),
    pytest.param('cd; echo `cd {here}`; rm -r .config', id='backtick-cd'),
    pytest.param('cd; cd {here} | true; rm -r .config', id='pipeline-cd'),
    pytest.param('cd; true | cd {here}; rm -r .config', id='pipeline-last-cd'),
    pytest.param('cd; cd {here} & rm -r .config', id='background-cd'),
    pytest.param('cd; case x in y) cd {here};; esac; rm -r .config', id='case-arm-cd'),
    pytest.param('cd; echo $(true) cd {here}; rm -r .config', id='cd-as-echo-operand'),
    pytest.param('cd; cd {here} extra; rm -r .config', id='cd-too-many-arguments'),
    pytest.param('cd {here}; {{ cd /; }}; rm -r child', id='brace-group-cd'),
    pytest.param('cd {here}; f() {{ cd; }}; f; rm -r .config', id='function-body-cd'),
    pytest.param('cd "$unresolved_dir"; rmdir child', id='rmdir-unresolved'),
])
def test_unknown_cwd_survives_nested_and_subshell_cd(template):
    assert run(template.format(here=Path.cwd()))[0] == 2


# Recovering forms still recover: an absolute cd in the same shell is known, a
# known cwd reaches nested shells and eval, and a subshell's cd is undone at its
# close (so `(cd /)` cannot widen the outer `rm -r child` to `/child`).
@pytest.mark.parametrize('template', [
    pytest.param('cd {here}; rm -r child', id='abs-cd'),
    pytest.param('cd -- {here}; rm -r child', id='abs-cd-double-dash'),
    pytest.param('pushd {here}; rm -r child', id='abs-pushd'),
    pytest.param('cd; cd {here}; rm -r child', id='unknown-then-abs-cd'),
    pytest.param('cd "$unresolved_dir"; cd {here}; rm -r child', id='unresolved-then-abs-cd'),
    pytest.param("cd {here}; sh -c 'rm -r child'", id='known-sh-c'),
    pytest.param("cd {here}; bash -c 'cd sub; rm -r child'", id='known-bash-c-relative-cd'),
    pytest.param("cd {here}; eval 'rm -r child'", id='known-eval'),
    pytest.param('(cd {here}; rm -r child)', id='inside-subshell'),
    pytest.param('cd; (cd {here}; rm -r child)', id='unknown-outer-inside-subshell'),
    pytest.param('cd {here}; (cd /); rm -r child', id='subshell-cd-restored'),
    pytest.param('cd {here}; echo $(cd /); rm -r child', id='command-substitution-restored'),
    pytest.param('cd {here}; rmdir child', id='rmdir-known'),
    pytest.param('cd {here} >/dev/null; rm -r child', id='abs-cd-redirected'),
    pytest.param('cd {here} && rm -r child', id='abs-cd-and-chain'),
    pytest.param('cd {here}; cd sub; rm -r child', id='known-relative-cd-to-existing-dir'),
])
def test_recovered_cwd_still_allows_child_cleanup(template):
    assert run(template.format(here=Path.cwd()))[0] == 0


# Final round. {here} is SAFE: an existing ordinary deep directory. Each rm
# really runs at HOME, so it targets ~/.config.
# (1) A case pattern's `)` is not a subshell close: it must not restore the
#     enclosing subshell's saved cwd. Any case statement makes the cwd unknown
#     for the rest of the command.
# (2) A cd to a directory that does not exist fails and leaves the shell where
#     it was, so it must make the cwd unknown, never the target.
@pytest.mark.parametrize('template', [
    pytest.param('cd {here}; (cd; case x in x) :;; esac; rm -r .config)', id='case-pattern-in-subshell'),
    pytest.param('cd {here}; ( (cd; case x in x) :;; esac; rm -r .config) )', id='case-pattern-nested-subshell'),
    pytest.param('cd {here}; (cd; case x in x) (true);; esac; rm -r .config)', id='case-arm-subshell-in-subshell'),
    pytest.param('cd {here}; (cd; case x in x) :;; esac; cd sub; rm -r .config)', id='case-then-relative-cd'),
    pytest.param("cd {here}; (cd; case x in x) :;; esac; sh -c 'rm -r .config')", id='case-then-sh-c'),
    pytest.param('cd {here}; (cd; case x in (x) :;; esac; rm -r .config)', id='case-optional-open-paren'),
    pytest.param('cd {here}; (cd; case x in x) :;; y) :;; esac; rm -r .config)', id='case-two-patterns'),
    pytest.param('cd; cd {here}/does-not-exist; rm -r .config', id='missing-abs-cd'),
    pytest.param('cd; cd {here}/does-not-exist && rm -r .config', id='missing-abs-cd-and-chain'),
    pytest.param('cd; cd -- {here}/does-not-exist; rm -r .config', id='missing-abs-cd-double-dash'),
    pytest.param('cd; pushd {here}/does-not-exist; rm -r .config', id='missing-abs-pushd'),
    pytest.param('cd; (cd {here}/does-not-exist; rm -r .config)', id='missing-abs-cd-in-subshell'),
    pytest.param("cd; sh -c 'cd {here}/does-not-exist; rm -r .config'", id='missing-abs-cd-in-sh-c'),
    pytest.param('cd {here}/does-not-exist; cd sub; rm -r .config', id='missing-then-relative-cd'),
    # Accepted over-refusal (lead ruling, final round): the guard checks the
    # filesystem when the hook runs, before mkdir creates the directory, so a
    # cd into a directory made earlier in the same command is unknown.
    pytest.param('mkdir -p {here}/new && cd {here}/new && rm -r child', id='tradeoff-mkdir-then-cd'),
    # Accepted over-refusal: any case statement makes the cwd unknown for the
    # rest of the command, even with no subshell involved.
    pytest.param('cd {here}; case x in x) :;; esac; rm -r child', id='tradeoff-case-then-child'),
])
def test_case_pattern_and_failed_cd_leave_cwd_unknown(template):
    assert run(template.format(here=Path.cwd()))[0] == 2


@pytest.mark.parametrize('command', [
    'rm -r "$TMPDIR"', 'rm -r "${TMPDIR}"', 'rm -r "$TMPDIR/"', 'rm -r "$TMPDIR/."',
    'rm -r /tmp', 'rm -r /private/tmp', 'rm -r /var/tmp', 'rm -r /private/var/tmp',
    'rm -r /private/var/folders/ab/synthetic/T', 'rm -r /var/folders/ab/synthetic/T',
    'rm -r /private/var/folders/ab/synthetic/t', 'rm -r /var/folders/ab/synthetic/t',
    'cd "$TMPDIR"; rm -r .', 'mv "$TMPDIR" ./docs.local/moved',
    'rmdir "$TMPDIR"', 'find "$TMPDIR" -delete',
])
def test_temp_root_refused(command):
    assert run(command)[0] == 2


def test_physical_case_and_symlink_alias(tmp_path):
    root = os.environ.get('TMPDIR') or '/tmp'
    alias = tmp_path / 'temp-alias'
    alias.symlink_to(root, target_is_directory=True)
    assert run(f'rm -r "{alias}/"')[0] == 2
    assert run(f'find -L "{alias}" -delete')[0] == 2
    assert run(f'rm -r "{os.path.realpath(root).swapcase()}"')[0] == 2


@pytest.mark.parametrize('command', ['rm -r "$TMPDIR/normal-child"',
    'scratch="$TMPDIR/normal-child"; rm -r "$scratch"',
    'rmdir "$TMPDIR/normal-child"', 'find "$TMPDIR/normal-child" -delete',
    'rsync -a --delete ./empty/ "$TMPDIR/normal-child/"',
    'mv "$TMPDIR/normal-child" ./docs.local/moved'])
def test_literal_child_unchanged(command):
    assert run(command)[0] == 0


@pytest.mark.parametrize('command', [
    'rm -r "$TMPDIR/normal-child"',
    'scratch="$TMPDIR/normal-child"; rm -r "$scratch"',
    'find "$TMPDIR/normal-child" -delete',
    'rsync -a --delete ./empty/ "$TMPDIR/normal-child/"',
])
def test_shallow_temp_child_retains_breadth_guard(command):
    # Classification only: keep the pre-existing shallow-path denial on Linux.
    assert run(command, env=dict(os.environ, TMPDIR='/tmp'))[0] == 2


def test_unresolved_hint():
    code, output = run('rm -r "$unresolved_scratch"')
    assert code == 2
    reason = json.loads(output)['reason']
    assert 'Name the path literally, e.g. rm -r "$TMPDIR/<dir>".' in reason
    assert 'assign it from mktemp' not in reason


@pytest.mark.parametrize('command', ['echo durable > "$TMPDIR/unlisted-proof.md"',
    'scratch=$(mktemp -d); echo durable > "$scratch/report.md"'])
def test_writes_still_denied(command):
    assert run(command, TMP)[0] == 2


@pytest.mark.parametrize('command,denied', [
    ('scratch=$(mktemp -d); rm -r "$scratch"', True),
    ('rm -r "$TMPDIR"', True), ('rm -r "$missing_scratch"', True),
    ('rm -r "$TMPDIR/normal-child"', False),
    ('s="$(mktemp -t a>&2;cd;pwd)"; rm -r "$s"', True)])
def test_codex_transport(command, denied):
    result = subprocess.run([sys.executable, '-I', '-B', str(ROOT / 'scripts/hooks/codex-policy-hook.py'),
                             'git-guardian'], text=True, capture_output=True, timeout=15,
        env=dict(os.environ, TMPDIR=os.environ.get('TMPDIR') or '/tmp'),
        input=json.dumps({'tool_name': 'Bash', 'cwd': str(ROOT), 'tool_input': {'command': command}}))
    assert result.returncode == 0 and not result.stderr, result.stdout + result.stderr
    decision = json.loads(result.stdout).get('hookSpecificOutput', {}).get('permissionDecision')
    assert (decision == 'deny') == denied


# Classification only: none of these deletion/move payloads is executed.
@pytest.mark.parametrize('target', [
    '/private/var/folders', '/var/folders/ab', '/var/folders/ab/synthetic',
    '/PRIVATE/VAR/FOLDERS/AB', '/PRIVATE/VAR/FOLDERS/AB/SYNTHETIC',
    pytest.param(None, id='active-temp-parent'),
])
@pytest.mark.parametrize('template', [
    'rm -r "{target}"', 'find "{target}" -delete',
    'rsync -a --delete ./empty/ "{target}/"', 'mv "{target}" ./docs.local/moved',
])
def test_temp_root_refused_ancestors(target, template):
    # isolated_temp_root replaces TMPDIR after collection. Classify the
    # physical parent of the root the hook will actually see.
    if target is None:
        target = Path(os.environ['TMPDIR']).resolve().parent
    assert run(template.format(target=target))[0] == 2


@pytest.mark.parametrize('command', [
    'rm -r "$TMPDIR"', 'rmdir "$TMPDIR"', 'find "$TMPDIR" -delete',
    'rm -r /var/folders/ab/synthetic/t',
])
def test_temp_root_refused_message(command):
    code, output = run(command)
    assert code == 2
    assert json.loads(output)['reason'] == (
        'Blocked: this operation can destroy work (deleting files). '
        'Use a safe alternative, or ask the lead. '
        'That path is a temporary root ($TMPDIR, /tmp or /var/folders/…/T); '
        'deleting it breaks every process using it. '
        'Name the child path instead, e.g. rm -r "$TMPDIR/<dir>".')


@pytest.mark.parametrize('template', [
    'rm -r "{target}"', 'find "{target}" -delete',
    'rsync -a --delete ./empty/ "{target}/"', 'mv "{target}" ./docs.local/moved',
])
def test_temp_root_refused_custom_ancestor(tmp_path, template):
    # Exercise physical containment independently of the macOS shape fallback.
    parent = tmp_path / 'custom-parent'
    root = parent / 'temp-root'
    root.mkdir(parents=True)
    alias = tmp_path / 'parent-alias'
    alias.symlink_to(parent, target_is_directory=True)
    env = dict(os.environ, TMPDIR=str(root))
    assert run(template.format(target=parent), env=env)[0] == 2
    assert run(template.format(target=alias), env=env)[0] == 2
    assert run(template.format(target=root / 'child'), env=env)[0] == 0
    assert run(template.format(target=parent / 'temp-root-sibling'), env=env)[0] == 0
