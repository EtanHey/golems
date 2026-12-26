"""Brace limits in script text and file operands. Only the hook sees the commands."""
import sys

import pytest

from test_private_dirs import OTHER, SKILL, payload, run, verdict, why, world  # noqa: F401

sys.path[:0] = [str(SKILL / "hooks"), str(SKILL.parent / "_shared")]
from secret_shell import _brace_expand  # noqa: E402


@pytest.mark.parametrize("runtime,script,read", [
    ("bun", "scan.js", "Bun.file('sessions-link/%s').text()"),
    ("node", "scan.js", "require('fs').readFileSync('sessions-link/%s')"),
    ("python3", "scan.py", "open('sessions-link/%s').read()"),
])
@pytest.mark.parametrize("protected", [False, True])
def test_script_repeats(world, runtime, script, read, protected):
    code = 'pattern = "' + 'a{16,}' * 8 + '"\n'
    if protected:
        code += read % OTHER
    (world["repo"] / script).write_text(code)
    proc = run(payload(world, "Bash", {"command": f"{runtime} {script}"}))
    assert verdict(proc) == ("deny" if protected else "allow"), why(proc)
    if protected:
        assert "session folder" in why(proc), why(proc)


@pytest.mark.parametrize("name", ["README.md", "sessions-link/" + OTHER])
def test_over_limit_operand(world, name):
    word = "{a,}" * 8 + name
    proc = run(payload(world, "Bash", {"command": "cat " + word}))
    assert verdict(proc) == "deny"
    assert "only known when it runs" in why(proc), why(proc)


@pytest.mark.parametrize("count", [64, 65])
@pytest.mark.parametrize("nested", [False, True])
def test_expansion_limit(count, nested):
    # Two groups make the recursive call expand the second group.
    width = (8 if count == 64 else 5) if nested else 1
    left = [str(i) for i in range(width)]
    right = [str(i) for i in range(count // width)]
    prefix = "{" + ",".join(left) + "}-" if nested else ""
    word = prefix + "{" + ",".join(right) + "}"
    expected = [f"{a}-{b}" for a in left for b in right] if nested else right
    assert _brace_expand(word) == (expected if count == 64 else None)


def test_inner_overflow():
    assert _brace_expand("{a,b}" * 8) is None


def alternatives(count):
    return "{" + ",".join(f"item{i}" for i in range(count)) + "}"


@pytest.mark.parametrize("word", ["{a,b}" * 8, alternatives(65)], ids=["nested", "flat"])
@pytest.mark.parametrize("command", [
    "ls %s", "find %s -type f", "cp %s dest/", "tee %s", "echo ok > %s",
    "> %s", "%s README.md", "bash -c 'ls %s'", "bash -c 'cat %s'",
])
def test_more_expansions_than_the_guard_follows(world, command, word):
    proc = run(payload(world, "Bash", {"command": command % word}))
    assert verdict(proc) == "deny", why(proc)
    assert "only known when it runs" in why(proc), why(proc)


@pytest.mark.parametrize("word", ["{1..65}", "{129..1..2}", "{a..z}{1,2,3}", "{x,{1..64}}"])
def test_range_with_more_expansions_than_the_guard_follows(world, word):
    proc = run(payload(world, "Bash", {"command": "ls " + word}))
    assert verdict(proc) == "deny", why(proc)
    assert "only known when it runs" in why(proc), why(proc)


@pytest.mark.parametrize("command", [
    "ls " + alternatives(64), "ls " + "{a,b}" * 6, "ls {1..64}", "ls {1..127..2}",
    "ls {x,{1..63}}", "ls {x," + alternatives(63) + "}", "ls {a..z}{1,2}",
    "ls " + "{name}" * 8, "ls " + "{" * 8,
    "ls '" + alternatives(65) + "'", 'ls "' + "{a,b}" * 8 + '"',
    "ls " + r"\{a,b\}" * 8, "cat " + r"\{a,b\}" * 8,
    'grep -E "[a-z]{16,}" README.md', 'grep -E "' + "[a-z]{16,}" * 8 + '" README.md',
    """bash -c 'ls "%s"'""" % alternatives(65),
    "bash -c 'ls " + r"\{a,b\}" * 8 + "'",
    'bash -c "ls ' + r"\{a,b\}" * 8 + '"',
    "python3 -c 'print(\"%s\")'" % alternatives(65),
    "node -e 'console.log(\"%s\")'" % alternatives(65),
    "bun -e 'console.log(\"%s\")'" % alternatives(65),
])
def test_literal_and_bounded_words(world, command):
    proc = run(payload(world, "Bash", {"command": command}))
    assert verdict(proc) == "allow", why(proc)
