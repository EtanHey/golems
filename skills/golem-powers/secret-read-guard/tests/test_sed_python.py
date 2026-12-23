"""Run synthetic Bash payloads through the guard without executing their text."""
import json
import subprocess
import sys

import pytest

from test_secret_read_guard import HOOK, bash, decision, world  # noqa: F401


def check(world, command, expected):
    proc = subprocess.run(
        [sys.executable, "-I", "-B", str(HOOK)],
        input=json.dumps(bash(command, world["repo"])), text=True, capture_output=True,
        env={"HOME": str(world["home"]), "PATH": "/usr/bin:/bin"}, timeout=30,
    )
    assert proc.returncode == (2 if expected == "deny" else 0), proc.stdout + proc.stderr
    assert decision(proc) == expected


EDITS = [
    "sed -i '' 's/a$/b/'",
    "sed -i .bak 's/end$/done/'",
    "sed -I '' 's/`/quote/g'",
    "sed -Ei '' 's/(a)$/b/'",
    "sed -n -i '' -E '/end$/p'",
    "sed -i '' -e 's/a$/b/'",
    "sed -f edits.sed -I .bak",
    "sed -i 's/a$/b/'",
    "gsed -i.bak 's/a$/b/'",
    "gsed --in-place -n -e '/a$/p'",
    "sed --in-place=.bak -f edits.sed",
]


@pytest.mark.parametrize("edit", EDITS)
def test_edit(world, edit):
    check(world, edit + " notes.md", "allow")


@pytest.mark.parametrize("edit", EDITS)
@pytest.mark.parametrize("files", [".env", "notes.md .env", '"$input"'])
def test_edit_inputs(world, edit, files):
    check(world, edit + " " + files, "deny")


@pytest.mark.parametrize("command", [
    "sed -i '' 'w /dev/stdout' .env",
    "gsed -i 'e' .env",
    "sed -i x .env notes.md",
    "sed -i '' -f .env notes.md",
    "sed -e p -i .env notes.md",
    "sed -i '' -n 's/a$/b/' .env",
])
def test_edit_protected(world, command):
    check(world, command, "deny")


PYTHON = [
    "# Merge using `set().union(...)`\nprint(set.union(*groups.values()))",
    "print(set().union(*groups.values()))  # empty `set`",
    "# Start with an empty `set()`\nseen = set()",
    "# Compare `set(a)` and `set(b)`\nprint(set(a) == set(b))",
    "# Deduplicate with `set(items)`\nprint(sorted(set(items)))",
]


@pytest.mark.parametrize("code", PYTHON)
def test_python_text(world, code):
    check(world, f"python3 - <<'PY'\n{code}\nPY", "allow")


@pytest.mark.parametrize("code", PYTHON)
def test_python_shell(world, code):
    check(world, f"python3 - <<'PY'\n{code}\nimport os\nos.system('set')\nPY", "deny")


@pytest.mark.parametrize("command", [
    "set", "sh -c set", "bash <<EOF\nset\nEOF",
    "python3 <<PY\n# `set`\nPY",
    "python3 <<'PY'\nimport subprocess\nsubprocess.run(['sh', '-c', 'set'])\nPY",
    "python3 <<'PY'\nimport subprocess\nsubprocess.run('set', shell=True)\nPY",
    "python3 <<'PY'\nimport os\nprint(os.environ)\nPY",
    "ruby -e 'puts `set`'",
])
def test_shell_and_environment(world, command):
    check(world, command, "deny")


@pytest.mark.parametrize("call", [
    'session.run("cat", ".env")',
    'x.system("cat", ".env")',
    'session.run("cat", "notes.md", ".env")',
    'runner.call("cat", quiet=True, ".env")',
])
def test_python_positional_arguments(world, call):
    check(world, f"python3 - <<'PY'\n{call}\nPY", "deny")


@pytest.mark.parametrize("call", [
    'subprocess.run(args="set", shell=True)',
    'subprocess.run("set", shell = True, cwd=base)',
])
def test_python_command_keywords(world, call):
    check(world, f"python3 - <<'PY'\n{call}\nPY", "deny")


def test_python_runtime_positional(world):
    check(world, "python3 - <<'PY'\nsession.run('set', option)\nPY", "allow")
