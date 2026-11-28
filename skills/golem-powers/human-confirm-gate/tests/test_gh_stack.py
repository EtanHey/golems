"""gh-stack v0.1.0 policy: inspected command strings are never executed."""
import pytest
from test_false_positives import decide


@pytest.mark.parametrize('command', [
    'gh stack --help', 'cd ~/Gits/tokenlayer && gh stack link 221 223',
    'gh stack', 'gh stack --version', 'gh stack help push',
    'gh stack view --json', 'gh stack view -s', 'gh stack merge 7 --squash',
    'gh -R o/r stack link 221 223', 'gh stack rebase --help',
    'gh stack link --base main --open topic next',
    'gh stack link https://github.com/o/r/pull/1 https://github.com/o/r/pull/2',
    *['gh stack ' + sub for sub in ('init', 'add', 'checkout', 'bottom', 'down',
                                   'switch', 'top', 'trunk', 'up', 'unstack',
                                   'delete', 'alias', 'feedback')],
    *['gh stack ' + sub + ' --help' for sub in ('push', 'sync', 'submit', 'modify')],
])
def test_allowed(command):
    assert decide(command) == 'allow'


@pytest.mark.parametrize('command', [
    'gh stack rebase', 'gh stack push', 'gh stack sync', 'gh stack sync --prune',
    'gh stack submit --auto', 'gh stack modify', 'gh stack alias --remove',
    'gh stack push --help=false', 'gh stack submit --remote --help',
    'gh stack push -- --help', 'gh stack future', 'gh stack list',
    'gh stack link topic next --remote=--force',
    'gh stack link topic next --remote --mirror',
    'gh stack status', 'gh stack view --future', 'gh stack $SUB',
    'gh stack view $FLAGS', 'gh stack --help future',
])
def test_denied(command):
    assert decide(command) == 'deny'


@pytest.mark.parametrize('command,expected', [
    ('gh pr view 221', 'allow'), ('gh pr list', 'allow'),
    ('gh pr create --title test --body test', 'allow'),
    ('gh pr edit 221 --base master', 'allow'),
    ('gh pr comment 221 --body test', 'allow'),
    ('gh pr review 221 --approve', 'allow'), ('gh pr merge 221 --merge', 'allow'),
    ('gh pr close 221', 'allow'), ('gh pr close 221 --delete-branch', 'deny'),
    ('gh repo edit o/r --enable-wiki', 'deny'),
])
def test_existing_pr_policy_unchanged(command, expected):
    assert decide(command) == expected


@pytest.mark.parametrize('verb,kind', [
    ('push', 'force'), ('sync', 'force'), ('submit', 'force'),
    ('rebase', 'rewrite'), ('modify', 'rewrite'),
])
def test_mutation_uses_existing_confirmation_class(verb, kind):
    from commands import operations
    ops = operations('gh stack ' + verb, '/repo', alias_lookup=lambda *_: None)
    assert len(ops) == 1 and ops[0]['class'] == kind
