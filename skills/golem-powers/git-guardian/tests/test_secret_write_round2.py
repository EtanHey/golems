"""Round-2 fail-first guards: real hook JSON; no specimen is executed.

GUARDIAN_TEST_HOOK selects an immutable baseline hook for parity checks.
"""
import pytest

from test_secret_write_targets import hook, sandbox  # noqa: F401


MUTATORS = [
    'printf -v "${P}T" %s .env',
    'read "${P}T" <<< .env',
    'read -r "${P}T" <<< .env',
    'mapfile "${P}T" < .env',
    'readarray "${P}T" < .env',
    'getopts x "${P}T" .env',
    'declare "${P}T=.env"',
    'export "${P}T=.env"',
    'typeset "${P}T=.env"',
    'readonly "${P}T=.env"',
    'local "${P}T=.env"',
    'declare -n "${P}T=REF"; REF=.env',
    "trap 'OUT=.env' DEBUG",
    "C=ev; ${C}al 'OUT=.env'",
    "eval 'OUT=.env'",
    'source .env',
    '. .env',
    'unset OUT; echo "${OUT:=.env}"',
    'unset "${P}T"; echo "${OUT=.env}"',
    'echo "${OTHER:=.env}"',
    'echo "${OTHER=.env}"',
    'C=read; "$C" "${P}T" <<< .env',
    'C=read; ${C} "${P}T" <<< .env',
    'C=read; $(printf %s "$C") "${P}T" <<< .env',
    'C=read; `printf %s "$C"` "${P}T" <<< .env',
    'printf -v "${P}T" %s .env; bash -c \'echo x > "$OUT"\'',
    'printf -v"${P}T" %s .env',
    'printf -vOUT %s .env',
    'builtin printf -v "${P}T" %s .env',
    'builtin read "${P}T" <<< .env',
]

WRITES = [
    'echo x > "$OUT"',
    'cp plain "$OUT"',
    'echo x | tee "$OUT"',
    'git checkout -- "$OUT"',
    'git rm -- "$OUT"',
]


@pytest.mark.parametrize('write', WRITES)
@pytest.mark.parametrize('mutator', MUTATORS)
@pytest.mark.parametrize('same_command', [False, True], ids=['inherited', 'same-command'])
def test_uncertain_binding_refusal(sandbox, mutator, write, same_command):
    prefix = 'P=OU; OUT=report.md; ' if same_command else 'P=OU; '
    code, decision = hook(prefix + mutator + '; ' + write, sandbox, {'OUT': 'report.md'})
    assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('command', [
    "timeout 5 sh -c 'echo x > .env'",
    "find . -exec sh -c 'echo x > .env' \\;",
    'python3 -c "import os; os.system(\'echo x > .env\')"',
    "watch -n 1 'echo x > .env'",
    "script -c 'echo x > .env'",
    "su -c 'echo x > .env' owner",
    "flock lock sh -c 'echo x > .env'",
    "parallel 'echo x > .env' ::: one",
    "tmux new-window 'echo x > .env'",
    "busybox sh -c 'echo x > .env'",
    "docker exec box sh -c 'echo x > .env'",
    "ssh host 'echo x > .env'",
    "git -c 'core.pager=echo x > .env' log",
    "make 'SHELL=echo x > .env'",
    'node -e "require(\'child_process\').execSync(\'echo x > .env\')"',
    'ruby -e "system(\'echo x > .env\')"',
    'osascript -e \'do shell script "echo x > .env"\'',
    "unknown-runner 'echo x > .env'",
    "printf '%s' 'echo x > .env' | sh",
    "echo 'echo x > .env' | sh",
    "printf '%s' 'echo x > .env' >&3",
    "printf '%s' 'echo x > .env' > .env.local",
    "printf '%s' 'echo x > .env' > reports/out.md | sh",
])
def test_whole_word_redirect_refusal(sandbox, command):
    code, decision = hook(command, sandbox)
    assert code == 2 and decision['decision'] == 'block'


@pytest.mark.parametrize('command', [
    'OUT=report.md; echo x > "$OUT"',
    'printf \'%s\\n\' "text with > .env.local inside" >> reports/out.md',
    'echo "text with > .env.local inside" >> reports/out.md',
])
def test_required_report_allows(sandbox, command):
    assert hook(command, sandbox, {'OUT': None}) == (0, {})
