"""gh-stack v0.1.0 policy: inspected command strings are never executed."""
import pytest
from test_false_positives import decide


@pytest.mark.parametrize('command', [
    'gh stack --help', 'cd ~/Gits/tokenlayer && gh stack link 221 223',
    'gh stack', 'gh stack --version', 'gh stack help push',
    'gh stack view --json', 'gh stack view -s',
    'gh -R o/r stack link 221 223', 'gh stack rebase --help',
    'gh stack link --base main --open topic next',
    'gh stack link https://github.com/o/r/pull/1 https://github.com/o/r/pull/2',
    *['gh stack ' + sub for sub in ('init', 'add', 'checkout', 'bottom', 'down',
                                   'switch', 'top', 'trunk', 'up', 'unstack',
                                   'delete', 'list', 'status')],
    *['gh stack ' + sub + ' --help' for sub in ('push', 'sync', 'submit', 'modify', 'merge', 'feedback', 'alias')],
])
def test_allowed(command):
    assert decide(command) == 'allow'


@pytest.mark.parametrize('command', [
    'gh stack rebase', 'gh stack push', 'gh stack sync', 'gh stack sync --prune',
    'gh stack submit --auto', 'gh stack modify', 'gh stack alias --remove',
    'gh stack push --help=false', 'gh stack submit --remote --help',
    'gh stack push -- --help', 'gh stack future',
    'gh stack alias', 'gh stack alias gst', 'gh stack alias --remove=false',
    'gh stack feedback', 'gh stack merge 7 --squash',
    'gh stack link topic next --remote=--force',
    'gh stack link topic next --remote --mirror',
    'gh stack view --future', 'gh stack $SUB',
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


@pytest.mark.parametrize('sub,expected', [
    ('view', 'allow'), ('list', 'allow'), ('status', 'allow'),
    ('link 221 223', 'allow'), ('push --help', 'allow'), ('alias --help', 'allow'),
    ('push', 'deny'), ('sync', 'deny'), ('submit', 'deny'),
    ('rebase', 'deny'), ('modify', 'deny'), ('alias gst', 'deny'),
    ('feedback', 'deny'), ('merge', 'deny'), ('future', 'deny'),
])
@pytest.mark.parametrize('prefix', ['gh extension exec stack ',
    'gh -R o/r --hostname github.com extension exec stack '])
def test_extension_exec_uses_stack_policy(sub, expected, prefix):
    assert decide(prefix + sub) == expected


@pytest.mark.parametrize('extension', ['other', 'pr', 'api', '$EXT'])
def test_other_extension_exec_fails_closed(extension):
    assert decide('gh extension exec ' + extension + ' view') == 'deny'


@pytest.mark.parametrize('alias,wrapper', [('', 'gs'), ('gst', 'gst')])
def test_alias_then_wrapper_push_chain_is_cut_at_creation(alias, wrapper):
    # runAlias writes `exec gh stack "$@"`. The gate cannot inspect arbitrary
    # wrapper invocations (`gs push`, or `gst push` after `alias gst`), so its
    # necessary intervention is to refuse the first command. Execute neither.
    assert decide('gh stack alias ' + alias) == 'deny'
    assert decide(wrapper + ' push') == 'allow'
    # `alias gst` is refused as well as the default `alias`; `gs push` remains
    # opaque, which is why creating *any* such wrapper must be blocked.
    assert decide('gs push') == 'allow'
    assert decide('~/.local/bin/' + wrapper + ' sync') == 'allow'


@pytest.mark.parametrize('command,bare', [
    ('uv run gh stack submit', 'gh stack submit'),
    ('npx -y gh stack alias', 'gh stack alias'),
    ('mise exec -- gh extension exec stack rebase', 'gh stack rebase'),
    ('op run -- gh stack merge 7', 'gh stack merge 7'),
    ('uv run gh stack view', 'gh stack view'),
    ('uv run gh stack modify', 'gh stack modify'),
    ('uv run gh stack feedback', 'gh stack feedback'),
    ('npx -y gh extension exec stack submit', 'gh stack submit'),
    ('runner "gh stack alias"', 'gh stack alias'),
])
def test_launchers_match_bare_stack(command, bare):
    # Inspect strings only: in particular never invoke op or a mutating command.
    assert decide(command) == decide(bare)


@pytest.mark.parametrize('binary', ['gh-stack',
    '~/.local/share/gh/extensions/gh-stack/gh-stack'])
@pytest.mark.parametrize('sub', ['push', 'sync', 'submit', 'rebase', 'modify',
    'alias', 'merge 7', 'feedback', 'view', 'link 221 223', '--help', 'alias --help', 'future'])
def test_direct_stack_binary_matches_gh(binary, sub):
    assert decide(binary + ' ' + sub) == decide('gh stack ' + sub)


@pytest.mark.parametrize('sub', ['submit', 'alias', 'rebase', 'merge 7', 'view'])
def test_unknown_launcher_direct_binary_matches_bare(sub):
    assert decide('uv run gh-stack ' + sub) == decide('gh stack ' + sub)
