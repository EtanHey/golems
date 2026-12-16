"""Only synthetic command strings reach the real hook. No redactor runs."""
import pytest

from test_secret_write_targets import hook, sandbox  # noqa: F401


@pytest.fixture
def pilot(sandbox):
    _, repo = sandbox
    run = repo / 'docs.local/weave/sample'
    tool = run / 'pilot/tool'
    work = run / 'phase3/B5/work'
    tool.mkdir(parents=True)
    work.mkdir(parents=True)
    for name in ('redact-secrets.py', 'redact-gaps.py', 'other.py'):
        (tool / name).write_text('# synthetic\n')
    (work / 'copy.jsonl').write_text('{}\n')
    return tool, work


@pytest.mark.parametrize('name', ['redact-secrets.py', 'redact-gaps.py'])
def test_weave_log(sandbox, pilot, name):
    tool, work = pilot
    receipt = f' "{work}/receipt.json"' if name == 'redact-gaps.py' else ''
    command = f'python3 -I "{tool / name}" redact{receipt} "{work}/copy.jsonl" > "{work}/secrets.log"'
    assert hook(command, sandbox) == (0, {})


@pytest.mark.parametrize('target', [
    '{work}/.env', '{work}/.env.local', '{work}/credentials.json', '{work}/login.keychain-db',
    '{work}/client.pem', '{work}/client.key', '{work}/secrets.json', '~/.config/x', '~/.ssh/id_ed25519',
    'outside', 'docs.local.evil/copy', 'docs.localfoo/copy', 'docs.local/../outside',
    '{work}/link', '{work}/missing', '$UNKNOWN', '{work}/copy.jsonl outside',
])
def test_weave_unsafe_target(sandbox, pilot, target):
    tool, work = pilot
    _, repo = sandbox
    for name in ('.env', '.env.local', 'credentials.json', 'login.keychain-db', 'client.pem',
                 'client.key', 'secrets.json', 'copy.jsonl'):
        (work / name).touch()
    for name in ('outside', 'docs.local.evil/copy', 'docs.localfoo/copy'):
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).touch()
    (work / 'link').symlink_to(repo / 'outside')
    command = f'python3 -I {tool}/redact-secrets.py redact {target.format(work=work)} > {work}/secrets.log'
    code, decision = hook(command, sandbox)
    assert code == 2 and 'changing secret files' in decision['reason']


@pytest.mark.parametrize('log', [
    'secrets.log', '{work}/.env', '{work}/credentials.json', '{work}/secrets.json',
    '{work}/secrets.log', '{work}/alias/secrets.log',
])
def test_weave_only_fresh_local_log(sandbox, pilot, log):
    tool, work = pilot
    (work / 'secrets.log').touch()
    (work / 'alias').symlink_to(sandbox[1], target_is_directory=True)
    command = f'python3 -I {tool}/redact-secrets.py redact {work}/copy.jsonl > {log.format(work=work)}'
    code, decision = hook(command, sandbox)
    assert code == 2 and 'changing secret files' in decision['reason']


@pytest.mark.parametrize('command', [
    'python3 -I {tool}/other.py redact {copy}',
    'python3 -I {work}/redact-secrets.py redact {copy}',
    'python3 -I {tool}/redact-gaps.py redact outside.json {copy}',
    'python3 -I {tool}/redact-gaps.py redact {work}/.env {copy}',
    'python3 -I {tool}/redact-secrets.py scan {copy}',
    'python3 -I {tool}/redact-secrets.py redact {copy} ; echo hi',
    'echo hi',
])
def test_weave_other_writer(sandbox, pilot, command):
    tool, work = pilot
    (work / 'redact-secrets.py').touch()
    command = command.format(tool=tool, work=work, copy=work / 'copy.jsonl')
    code, decision = hook(f'{command} > {work}/secrets.log', sandbox)
    assert code == 2 and 'changing secret files' in decision['reason']


@pytest.mark.parametrize('link', ['secrets.log', 'copy.jsonl.redact-tmp', 'copy.jsonl.gapredact.tmp',
                                  'receipt.json', 'receipt.json.tmp'])
def test_weave_side_write_link(sandbox, pilot, link):
    tool, work = pilot
    (work / link).symlink_to(sandbox[1] / 'outside')
    args = ('redact-secrets.py redact' if link.endswith('redact-tmp')
            else f'redact-gaps.py redact {work}/receipt.json')
    command = f'python3 -I {tool}/{args} {work}/copy.jsonl > {work}/secrets.log'
    code, decision = hook(command, sandbox)
    assert code == 2 and 'changing secret files' in decision['reason']
