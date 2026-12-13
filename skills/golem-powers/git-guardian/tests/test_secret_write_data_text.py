"""Secret-file writes are decided from write targets, not data text (weave q38-c6).

Real hook subprocess decisions; specimen shell commands are never executed.
GUARDIAN_TEST_HOOK selects a baseline hook for fail-first parity runs.

Two false positives, both with no secret file involved:
1. A sed program spelling a variable name ({E} in a Python f-string) made the
   literal E=<dir> binding unknown, and its `os.environ` text then held the
   unresolved $E/mkspec.py target as a secret write.
2. `rm dir/*.png` was refused because every glob target was refused.
"""
import pytest

from test_secret_write_targets import hook, sandbox  # noqa: F401


SECRET_REFUSAL = 'changing secret files'


def populate(repo):
    run = repo / 'docs.local' / 'evals' / 'run1'
    run.mkdir(parents=True)
    for name in ('record.sh', 'mkspec.py', 'shot1.png', 'shot2.png', 'receipt.json', 'run.log'):
        (run / name).write_text('synthetic\n')
    return run


# The refused worker command (wlp-refused.json, trimmed to its second sed).
FSTRING_SED = (
    "sed -i '' 's|f\"{E}/runs/{cid}/r{rep}/smoke-spec.json\"|"
    "f\"{E}/{os.environ.get(\\x27RUNS\\x27,\\x27runs\\x27)}/{cid}/r{rep}/smoke-spec.json\"|' $E/mkspec.py"
)


@pytest.mark.parametrize('command', [
    'E=__RUN__\n' + FSTRING_SED,
    'E=__RUN__; ' + FSTRING_SED,
    "E=__RUN__\nsed -i '' 's/HOME/os.environ[\"E\"]/' \"$E/mkspec.py\"",
    "E=__RUN__\nperl -pi -e 's/{E}/os.environ/' $E/mkspec.py",
    "E=__RUN__\nawk '{print E, \".env\"}' $E/run.log > $E/run.out",
    "E=__RUN__\ngit commit -m 'read E from os.environ' && sed -i '' 's/a/b/' $E/record.sh",
    'rm docs.local/evals/run1/*.png',
    'rm -f docs.local/evals/run1/shot*.png',
    'rm docs.local/evals/run1/*.log docs.local/evals/run1/*.json',
    "sed -i '' 's/a/b/' docs.local/evals/run1/*.sh",
    'rm __RUN__/*.png',
], ids=['fstring-sed-newline', 'fstring-sed-semicolon', 'environ-sed-quoted-target',
        'environ-perl-inplace', 'env-text-awk', 'commit-message-then-sed',
        'rm-glob-png', 'rm-prefix-glob-png', 'rm-two-globs', 'sed-glob-sh', 'rm-abs-glob-png'])
def test_nonsecret_targets_with_secret_text_or_globs_pass(sandbox, command):
    run = populate(sandbox[1])
    assert hook(command.replace('__RUN__', str(run)), sandbox, {'E': None}) == (0, {})


@pytest.mark.parametrize('command', [
    "sed -i '' 's/a/b/' .env.local",
    'rm docs.local/evals/run1/.env*',
    'rm docs.local/evals/run1/*',
    'rm docs.local/evals/run1/*key*',
    'rm docs.local/evals/run1/*.pem',
    'rm docs.local/evals/run1/*.key',
    'rm docs.local/evals/run1/*.env',
    'rm docs.local/evals/run1/credentials*.json',
    'rm docs.local/evals/run1/[a-z]*.png',
    'rm docs.local/evals/run1/*/*.png',
    'rm .env.d/*.png',
    'printf x >> .env.local',
    # The data exemption stops at wrappers, expansions and builtins.
    "E=__RUN__\nenv E=.env.local sed -i '' 's/E/x/' $E/mkspec.py",
    "E=__RUN__\nsed -i '' \"s/${E:=.env.local}/x/\" $E/mkspec.py",
    "E=__RUN__\nread E <<< .env.local; sed -i '' 's/a/os.environ/' $E/mkspec.py",
    "sed -i '' 's/a/os.environ/' $UNSET_TARGET/mkspec.py",
    # Glob admission needs a known cwd and a bare rm.
    'cd docs.local/evals/run1 && rm *.png .env*',
    'cd /nonexistent-synthetic && rm *.png',
    'env -C docs.local rm evals/run1/*.png',
    "bash -c 'rm docs.local/evals/run1/*.png'",
], ids=['sed-env-file', 'rm-dotenv-glob', 'rm-star', 'rm-key-glob', 'rm-pem-glob', 'rm-key-ext-glob',
        'rm-env-ext-glob', 'rm-credentials-glob', 'rm-bracket-glob', 'rm-dir-glob', 'rm-secret-dir',
        'printf-append-env', 'env-wrapper-rebinds', 'assign-default-expansion', 'read-rebinds',
        'unknown-variable-target', 'cd-then-dotenv-glob', 'cd-uncertain-cwd', 'env-chdir-wrapper',
        'nested-payload-glob'])
def test_secret_or_uncertain_targets_stay_refused(sandbox, command):
    run = populate(sandbox[1])
    code, decision = hook(command.replace('__RUN__', str(run)), sandbox, {'E': None, 'UNSET_TARGET': None})
    assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('name', ['credentials.png', '.env.png', 'secrets.json'])
def test_glob_matching_a_real_secret_name_stays_refused(sandbox, name):
    run = populate(sandbox[1])
    (run / name).write_text('synthetic\n')
    pattern = '*.json' if name.endswith('.json') else '*.png'
    code, decision = hook(f'rm docs.local/evals/run1/{pattern}', sandbox)
    assert code == 2 and SECRET_REFUSAL in decision['reason']


def test_glob_matching_a_directory_stays_refused(sandbox):
    run = populate(sandbox[1])
    (run / 'album.png').mkdir()
    code, decision = hook('rm -r docs.local/evals/run1/*.png', sandbox)
    assert code == 2 and decision['decision'] == 'block'


def test_glob_matching_a_symlink_stays_refused(sandbox):
    run = populate(sandbox[1])
    (run / 'link.png').symlink_to(run / 'shot1.png')
    code, decision = hook("sed -i '' 's/a/b/' docs.local/evals/run1/*.png", sandbox)
    assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('command', ['git reset --hard HEAD~1', 'git rm -- "*.png"'])
def test_git_destruction_unchanged(sandbox, command):
    populate(sandbox[1])
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['decision'] == 'block'
