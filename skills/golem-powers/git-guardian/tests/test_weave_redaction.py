"""The pilot command is data for the real hook. No redactor runs."""
from pathlib import Path

import pytest

from test_secret_write_targets import UNCHECKED_TARGET, hook, sandbox  # noqa: F401


@pytest.fixture
def pilot(sandbox):
    home, repo = sandbox
    golems = home / 'Gits/golems'
    (golems / '.git').mkdir(parents=True)
    (golems / 'skills/golem-powers/weave').mkdir(parents=True)
    (repo / 'docs.local/plans/sample').mkdir(parents=True)
    run = repo / 'docs.local/weave/sample'
    tool = run / 'pilot/tool'
    work = run / 'phase3/B5/work'
    tool.mkdir(parents=True)
    gates = run / 'phase2/synthesis/_work/det/gates.sh'
    gates.parent.mkdir(parents=True)
    gates.touch()
    (work / 'm4asafe').mkdir(parents=True)
    for name in ('redact-secrets.py', 'redact-gaps.py', 'other.py'):
        (tool / name).write_text('# synthetic\n')
    (work / 'm4asafe/copy.txt').write_text('synthetic\n')
    command = (
        f'umask 077; b={run}/phase3/B5; p={run}/phase3/../phase2; '
        f's={repo}/docs.local/plans/sample; g={run}/phase3/../phase2/synthesis/_work/det/gates.sh; '
        f'w={golems}/skills/golem-powers/weave; cd "$b/work"; t="$p/../pilot/tool"; '
        'c="$p/claude-stages/tool"; m=m4a\n'
        'gtimeout 600 python3 -I "$t/redact-secrets.py" redact "$m"safe/*.txt > "$m".secret.log 2>&1 && '
        'gtimeout 600 python3 -I "$t/redact-gaps.py" redact "$m".gaps.json "$m"safe/*.txt '
        '> "$m".gaps.log 2>&1; echo redact=$?'
    )
    return command, work


@pytest.mark.parametrize('pair', [False, True], ids=['secrets', 'secrets-and-gaps'])
def test_weave_redaction(sandbox, pilot, pair):
    command, _ = pilot
    assert hook(command if pair else command.split(' && ')[0], sandbox) == (0, {})


@pytest.mark.parametrize('folder', ['.aws', '.claude', '.config', 'nested/.hidden'])
def test_weave_hidden_repo(sandbox, pilot, folder):
    home, repo = sandbox
    command, _ = pilot
    hidden = home / folder / 'project'
    hidden.parent.mkdir(parents=True)
    repo.rename(hidden)
    code, decision = hook(command.replace(str(repo), str(hidden)), (home, hidden))
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('which', ['run', 'skill'])
def test_weave_missing_repo_marker(sandbox, pilot, which):
    home, repo = sandbox
    command, _ = pilot
    root = repo if which == 'run' else home / 'Gits/golems'
    (root / '.git').rename(root / 'no-marker')
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('slot', ['s', 'g', 'w'])
def test_weave_outside_binding(sandbox, pilot, slot):
    home, _ = sandbox
    command, _ = pilot
    outside = home / 'Gits/golems/docs.local/other'
    outside.mkdir(parents=True)
    if slot == 'g':
        outside = outside / 'gates.sh'
        outside.touch()
    before = command.split(f'; {slot}=')[1].split(';')[0]
    code, decision = hook(command.replace(before, str(outside)), sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('slot', ['s', 'g', 'w'])
def test_weave_binding_link(sandbox, pilot, slot):
    command, _ = pilot
    path = Path(command.split(f'; {slot}=')[1].split(';')[0]).resolve()
    target = path.with_name('target')
    path.rename(target)
    path.symlink_to(target, target_is_directory=target.is_dir())
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('name', ['plans/../plans/sample', 'credentials.json', '.ssh/key'])
def test_weave_untrusted_plan(sandbox, pilot, name):
    command, _ = pilot
    (sandbox[1] / 'docs.local' / name).mkdir(parents=True, exist_ok=True)
    code, decision = hook(command.replace('plans/sample', name), sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('before,after', [
    ('redact-secrets.py', 'other.py'), ('redact-gaps.py', 'other.py'),
    ('$p/../pilot/tool', '$p/../other/tool'), ('/docs.local/', '/docs.local.evil/'),
    ('/docs.local/', '/docs.localfoo/'), ('/docs.local/', '/docs.local/../'),
    ('cd "$b/work"', 'cd "$b/../../../../../outside"'),
    ('m=m4a', 'm=$UNKNOWN'), ('m=m4a', 'm=../../../../../outside'),
    ('"$m"safe/*.txt', '"$m"safe/*'), ('"$m"safe/*.txt', '~/.config/x'),
    ('"$m".gaps.json', 'outside.json'), ('"$m".gaps.json', '~/.ssh/key'),
    ('"$m".secret.log', '.env'), ('"$m".secret.log', '.env.local'),
    ('"$m".secret.log', 'credentials.json'), ('"$m".secret.log', 'secrets.log'),
    ('"$m".secret.log', '~/.config/x'), ('"$m".secret.log', 'login.keychain-db'),
    ('"$m".gaps.log', '/outside/log'), ('"$m".gaps.log', '"$unknown".log'),
    ('2>&1 &&', '2>&1; echo hi &&'), ('echo redact=$?', 'echo hi > .env'),
])
def test_weave_unproven_command(sandbox, pilot, before, after):
    command, _ = pilot
    assert before in command
    code, decision = hook(command.replace(before, after), sandbox)
    assert code == 2
    if after in {'.env', '.env.local', 'credentials.json', 'secrets.log', 'echo hi > .env'}:
        assert 'changing secret files' in decision['reason']
    else:
        assert decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('link', [
    'm4a.secret.log', 'm4a.gaps.log', 'm4a.gaps.json', 'm4a.gaps.json.tmp',
    'm4asafe/other.txt', 'm4asafe/copy.txt.redact-tmp', 'm4asafe/copy.txt.gapredact.tmp',
])
def test_weave_link(sandbox, pilot, link):
    command, work = pilot
    outside = sandbox[1] / 'outside'
    outside.touch()
    (work / link).symlink_to(outside)
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('name', ['.env.txt', 'credentials.txt', 'secrets.txt'])
def test_weave_sensitive_match(sandbox, pilot, name):
    command, work = pilot
    (work / 'm4asafe' / name).touch()
    code, decision = hook(command, sandbox)
    assert code == 2 and 'changing secret files' in decision['reason']


def test_weave_keychain_match(sandbox, pilot):
    command, work = pilot
    (work / 'm4asafe/login.keychain.txt').touch()
    code, decision = hook(command, sandbox)
    assert code == 2 and 'changing secret files' in decision['reason']


def test_weave_no_matches(sandbox, pilot):
    command, work = pilot
    (work / 'm4asafe').rename(work / 'other')
    (work / 'm4asafe').mkdir()
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('directory', ['phase2', 'pilot/tool', 'phase3/B5/work', 'phase3/B5/work/m4asafe'])
def test_weave_directory_link(sandbox, pilot, directory):
    command, work = pilot
    original = work.parents[2] / directory
    outside = sandbox[1] / 'outside'
    original.rename(outside)
    original.symlink_to(outside, target_is_directory=True)
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


def test_shell_edit_stays_refused(sandbox, pilot):
    _, work = pilot
    code, decision = hook(f"sed -i '' 's/a/b/' {work}/secrets.log", sandbox)
    assert code == 2 and 'changing secret files' in decision['reason']
