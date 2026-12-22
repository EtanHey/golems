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

from test_secret_write_targets import UNCHECKED_TARGET, hook, sandbox  # noqa: F401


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


# Review r1 B1: an in-place edit with a backup suffix writes a second file per
# input whose name the input-glob check never saw. Every input here is an
# ordinary shotN.png; only the backup destination differs. Any suffix keeps
# the glob refusal: separate and attached, sed (BSD and GNU) and perl forms.
GLOB = 'docs.local/evals/run1/*.png'


@pytest.mark.parametrize('command', [
    f"sed -i .bak 's/a/b/' {GLOB}",
    f"sed --in-place=.bak 's/a/b/' {GLOB}",
    f"perl -pi.bak -e 's/a/b/' {GLOB}",
    f"sed -i.bak 's/a/b/' {GLOB}",
    f"sed -I .bak 's/a/b/' {GLOB}",
    f"sed -Ei .bak 's/a/b/' {GLOB}",
    f"sed -i -e 's/a/b/' {GLOB}",
    f"sed 's/a/b/' {GLOB} -i.bak",
    f"perl -i.bak -pe 's/a/b/' {GLOB}",
    f"perl -p -i.bak -e 's/a/b/' {GLOB}",
    f"perl -pie 's/a/b/' {GLOB}",
    f"perl -pi'bak/*' -e 's/a/b/' {GLOB}",
], ids=['sed-separate-bak', 'sed-long-bak', 'perl-cluster-bak', 'sed-attached-bak', 'sed-I-separate-bak',
        'sed-cluster-separate-bak', 'sed-bsd-suffix-is-next-word', 'sed-gnu-permuted-bak',
        'perl-attached-bak', 'perl-separate-switch-bak', 'perl-pie-suffix-e', 'perl-star-directory'])
def test_inplace_backup_suffix_keeps_glob_refusal(sandbox, command):
    populate(sandbox[1])
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('command', [
    f"sed -i .pem 's/a/b/' {GLOB}",
    f"sed -i.key 's/a/b/' {GLOB}",
    f"sed -I.pem 's/a/b/' {GLOB}",
    f"sed --in-place=.key 's/a/b/' {GLOB}",
    f"perl -pi.pem -e 's/a/b/' {GLOB}",
    f"perl -i.key -pe 's/a/b/' {GLOB}",
    f"perl -pi'.env*' -e 's/a/b/' {GLOB}",
    f"perl -pi'.env/*' -e 's/a/b/' {GLOB}",
], ids=['sed-separate-pem', 'sed-attached-key', 'sed-I-attached-pem', 'sed-long-key', 'perl-cluster-pem',
        'perl-attached-key', 'perl-star-env-prefix', 'perl-star-env-directory'])
def test_backup_named_like_a_secret_stays_refused(sandbox, command):
    populate(sandbox[1])
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


# The disk snapshot must be current: nothing earlier on the line may create or
# rename a match, and the line must hold no syntax the snapshot rule distrusts
# (the cases where move_history.snapshot_is_current answers False).
@pytest.mark.parametrize('command', [
    f'touch docs.local/evals/run1/.env.png; rm {GLOB}',
    f"touch docs.local/evals/run1/.env.png && sed -i '' 's/a/b/' {GLOB}",
    f'rm {GLOB} | cat',
    f'rm {GLOB} 2>/dev/null',
    f'X=1 rm {GLOB}',
], ids=['create-then-rm', 'create-then-sed', 'piped', 'redirected', 'prefix-assignment'])
def test_stale_or_uncertain_glob_snapshot_stays_refused(sandbox, command):
    populate(sandbox[1])
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


# BSD sed spells in-place -I and inside clusters; those edits are in-place too.
@pytest.mark.parametrize('command', [
    "sed -I '' 's/a/b/' .env.local",
    "sed -Ei '' 's/a/b/' .env.local",
    "sed -nI .bak 's/a/b/' .env.local",
], ids=['sed-I-empty', 'sed-cluster-i-empty', 'sed-cluster-I-bak'])
def test_bsd_inplace_spellings_on_a_secret_stay_refused(sandbox, command):
    code, decision = hook(command, sandbox)
    assert code == 2 and SECRET_REFUSAL in decision['reason']


@pytest.mark.parametrize('command', [
    f"sed -i \"\" 's/a/b/' {GLOB}",
    f"sed -i '' -e 's/a/b/' {GLOB}",
    f'rm {GLOB}; echo done',
], ids=['sed-double-quoted-empty', 'sed-empty-then-e', 'rm-then-echo'])
# perl -pi / perl -i -pe over a glob passed here until review r2; a perl
# program is unbounded, so they moved to the refusals below.
def test_backup_free_inplace_glob_passes(sandbox, command):
    populate(sandbox[1])
    assert hook(command, sandbox) == (0, {})


# Review r2 B1: an in-place edit over a glob may also write or delete paths
# its program names. The glob allowance holds only for a sed program made
# solely of s/re/replacement/flags commands with flags g, p, I/i and digits;
# perl programs are unbounded, so a perl in-place glob is never admitted.
@pytest.mark.parametrize('command', [
    f"sed -i '' 'w .env.local' {GLOB}",
    f"sed -i '' 's/a/b/w client.key' {GLOB}",
    f"sed --in-place 'w credentials.json' {GLOB}",
    "sed -i '' -e 'w secrets.yaml' docs.local/evals/run1/shot?.png",
    f"perl -pi -e 'unlink q(.env.local)' {GLOB}",
    f"sed -i '' 'W .env.local' {GLOB}",
    f"sed -i '' 's/a/b/W notes.txt' {GLOB}",
    f"sed -i '' 'w notes.txt' {GLOB}",
    f"sed -i '' 'e touch .env.local' {GLOB}",
    f"sed -i '' 's/a/rm .env.local/e' {GLOB}",
    f"sed -i '' 's/a/b/ge' {GLOB}",
    f"sed -i '' 'r .env.local' {GLOB}",
    f"sed -i '' 'R .env.local' {GLOB}",
    f"sed -i '' -f script.sed {GLOB}",
    f"sed -i '' --file=script.sed {GLOB}",
    f"sed -i '' -e 's/a/b/' -e 'w .env.local' {GLOB}",
    f"sed -i '' -e 's/a/b/' -e 's/c/d/w notes.txt' {GLOB}",
    f"sed -i '' 's/a/b' {GLOB}",
    f"sed -i '' 's/a/b/;w .env.local' {GLOB}",
    f"sed -i '' 's/a/b/' -e 'w .env.local' {GLOB}",
    f"sed -i '' 's/[/]/x/w notes.txt' {GLOB}",
    f"sed -i '' '1s/a/b/' {GLOB}",
    f"sed -i '' 's/a/b/$W' {GLOB}",
    f"sed -i '' \"s/a/$W/\" {GLOB}",
    f"sed -i '' --follow-symlinks 's/a/b/' {GLOB}",
    f"perl -pi -e 's/a/b/' {GLOB}",
    f"perl -i -pe 's/a/b/' {GLOB}",
    f"perl -ni -e 'print' {GLOB}",
], ids=['r2-sed-w-env', 'r2-sed-s-wflag-key', 'r2-sed-long-w-credentials', 'r2-sed-e-w-secrets-qmark',
        'r2-perl-unlink', 'sed-W-command', 'sed-s-Wflag', 'sed-w-plain-name', 'sed-e-command',
        'sed-s-eflag', 'sed-s-geflag', 'sed-r-command', 'sed-R-command', 'sed-f-script',
        'sed-long-file-script', 'sed-two-e-one-w', 'sed-two-e-one-wflag', 'sed-unparsable-unterminated',
        'sed-s-then-w', 'sed-gnu-permuted-e', 'sed-bracket-delimiter', 'sed-address', 'sed-flag-expansion',
        'sed-replacement-expansion', 'sed-follow-symlinks', 'perl-pi-substitution', 'perl-i-pe-substitution',
        'perl-ni-print'])
def test_inplace_glob_program_side_writes_stay_refused(sandbox, command):
    populate(sandbox[1])
    code, decision = hook(command, sandbox, {'W': '/w .env.local'})
    assert code == 2 and decision['reason'] == UNCHECKED_TARGET


@pytest.mark.parametrize('command', [
    f"sed -i '' 's/a/b/g; s|c|d|2; s,e,f,Ip' {GLOB}",
    f"sed -i '' -e 's/a/b/' -e 's/[0-9]/x/g' {GLOB}",
    f"sed -i '' 's/a$/os.environ/' {GLOB}",
    f"sed --in-place -E 's/(a|b)/c/' {GLOB}",
    f"sed -i '' 's/a/b/\ns/w/W/i' {GLOB}",
], ids=['sed-multi-s', 'sed-two-e-bracket', 'sed-anchor-dollar', 'sed-long-inplace-E', 'sed-newline-separated'])
def test_substitution_only_inplace_glob_passes(sandbox, command):
    populate(sandbox[1])
    assert hook(command, sandbox) == (0, {})


# A sed s/// replacement and a quoted heredoc are data. A name or a `>` that
# appears only there is not a write. The file operands below are ordinary.
@pytest.mark.parametrize('command', [
    "sed -i '' 's/old wording/new wording about run\\/x.secret.log files/' docs.local/briefs/b.md",
    "sed -i '' 's/old wording/new wording about > secret.log files/' docs.local/briefs/b.md",
    "sed -i '' 's/old wording/new wording about > .env files/' docs.local/briefs/b.md",
    "sed -i '' 's/old wording/new wording about > credentials.json files/' docs.local/briefs/b.md",
    "sed -i '' 's/old wording/new wording about > client.key files/' docs.local/briefs/b.md",
    "sed -i '' 's/old wording/new wording about > client.pem files/' docs.local/briefs/b.md",
    "gsed -i 's/old wording/new wording about > secret.log files/' docs.local/briefs/b.md",
    (
        "cat > docs.local/posts/p.md <<'EOF'\n"
        "The weave redactors are redact-secrets.py and redact-gaps.py.\n"
        "Their stdout is a stem.secret.log beside the copies. STAMP\n"
        "EOF\n"
        "sed -i '' \"s/STAMP/16:00/\" docs.local/posts/p.md\n"
        "ssh somehost 'cat >> /path/collab.md' < docs.local/posts/p.md"
    ),
], ids=['sed-names-secret-log', 'sed-replacement-secret-log', 'sed-replacement-dotenv',
        'sed-replacement-credentials', 'sed-replacement-key', 'sed-replacement-pem',
        'gsed-replacement-secret-log', 'heredoc-names-redactors'])
def test_secret_names_in_sed_replacement_or_quoted_heredoc_pass(sandbox, command):
    assert hook(command, sandbox) == (0, {})


@pytest.mark.parametrize('command', [
    "sed -i '' 's/a/b/' .env",
    "sed -i '' 's/a/b/' secret.log",
    "cat > .env <<'EOF'\nsynthetic\nEOF",
    'cp /dev/null run/secret.log',
    "cat > notes.md <<EOF\n$(cp /dev/null .env)\nEOF",
    "awk '{print > \".env\"}' notes.md",
    "X=$(sed -n p notes.md) perl -e 'system qq(echo a>.env);#yy'",
    "X=$(sed q notes.md) awk 's==s{print > \".env\"}#=' notes.md",
    "sed -i 'svxv>/.env' 's/a/b/' notes.md",
    "./sed -i '' 's/a/b > .env/' notes.md",
    "/tmp/x/sed 's/a/b > .env files/' notes.md",
    "sed -n 's/a/b/' 's/a/b > .env files/'",
    "sed -e 's/a/b > .env files/' 's/a/b > .env files/'",
    "sed -f script.sed 's/a/b > .env files/'",
    "sed --unknown 's/a/b > .env files/' notes.md",
], ids=['sed-dotenv', 'sed-secret-log', 'heredoc-dotenv',
        'cp-secret-log', 'unquoted-heredoc-substitution', 'awk-redirect',
        'perl-after-sed', 'awk-after-sed', 'sed-backup-suffix', 'relative-sed',
        'absolute-sed', 'sed-input', 'sed-input-same-as-script', 'sed-script-file',
        'sed-unknown-option'])
def test_real_secret_targets_stay_refused(sandbox, command):
    code, decision = hook(command, sandbox)
    assert code == 2 and SECRET_REFUSAL in decision['reason']


@pytest.mark.parametrize('command', [
    "sed -Ei.bak -n -e 's/a/b > .env files/' -e 's/c/d/' notes.md",
    "gsed --posix -rsuz --expression 's/a/b > .env files/' notes.md",
    "sed -i '' -e's/a/b > .env files/' notes.md",
    "gsed --expression='s/a/b > .env files/' notes.md",
    "echo '' && sed -i .bak -- 's/a/b > .env files/' notes.md",
], ids=['cluster-backup', 'long-expression', 'attached-e', 'attached-expression',
        'empty-before-command'])
def test_sed_script_options_keep_replacement_as_data(sandbox, command):
    assert hook(command, sandbox) == (0, {})


# `secret.log` is already a sensitive path. A dotted `*.secret.log` write
# keeps the master decision: allowed.
@pytest.mark.parametrize('command', [
    "sed -i '' 's/a/b/' x.secret.log",
    'cp /dev/null run/x.secret.log',
    'echo a > run/x.secret.log',
], ids=['sed-dotted-secret-log', 'cp-dotted-secret-log', 'redirect-dotted-secret-log'])
def test_dotted_secret_log_writes_stay_allowed(sandbox, command):
    assert hook(command, sandbox) == (0, {})
