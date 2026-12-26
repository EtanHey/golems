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
