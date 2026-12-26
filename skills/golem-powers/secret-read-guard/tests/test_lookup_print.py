"""Synthetic Bash requests only. The hook never runs the submitted command."""
import json
import subprocess
import sys

import pytest

from test_private_dirs import HOOK, LAUNCHER, verdict, why


@pytest.fixture
def check(tmp_path):
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    home.mkdir()
    for name in ("docs/heavy-run.md", "docs/setup.md", "skills/sample/SKILL.md"):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (repo / "linked").symlink_to(repo / "docs", target_is_directory=True)
    (repo / "other").mkdir()
    (repo / "other/page.md").symlink_to(repo / "docs/setup.md")

    def request(command):
        payload = {"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": command}}
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(LAUNCHER), "--fail-closed", str(HOOK)],
            input=json.dumps(payload), text=True, capture_output=True, timeout=10, cwd=repo,
            env={"HOME": str(home), "PATH": "/usr/bin:/bin",
                 "SECRET_READ_GUARD_LEDGER": str(tmp_path / "ledger")})
        assert proc.returncode == (2 if verdict(proc) == "deny" else 0)
        return proc

    return request


@pytest.mark.parametrize("command", [
    'F=$(ls docs/*.md | head -1); sed -n 1,20p "$F"',
    'F=$(find skills -name SKILL.md | head -1); cat $F',
    'page=$(ls docs/*.md | tail -1); cat "$page"',
    'f=$(ls -1 docs/*.md | sort | head -1); head -5 "$f"',
    'f=$(ls docs/*.md | grep setup | head -1); cat $f',
    'f=$(ls docs/setup.md); tail -4 "$f"',
    'doc=$(ls docs/*.md | sort | tail -1); sed -n 2,6p "$doc"',
    'f=$(find skills -type f -name SKILL.md | head -1); cat "$f"',
    'f=$(find skills -maxdepth 2 -name SKILL.md | head -1); head -3 $f',
    'f=$(find skills -name SKILL.md | sort | tail -1); tail -8 "$f"',
    'f=$(find skills -name SKILL.md | grep sample | head -1); cat "$f"',
    'f=$(ls docs/heavy-run.md); head -40 "$f"',
])
def test_document(check, command):
    proc = check(command)
    assert verdict(proc) == "allow", why(proc)


@pytest.mark.parametrize("command", [
    'for f in docs/*.md; do head -3 "$f"; done',
    'F=docs/heavy-run.md; sed -n 1,20p "$F"',
])
def test_known(check, command):
    assert verdict(check(command)) == "allow"


@pytest.mark.parametrize("source", [
    "find . -name '*'", "ls -a", "ls ~/.config/*", "ls docs/.*", "ls linked/*.md",
    "ls docs/*", "find linked -name README.md", "cat list.txt", "sed 1q list.txt",
    "awk 1 list.txt", "xargs ls", "echo docs/setup.md", "ls $D/*.md",
    "ls other/*.md | head -1", "ls docs/*.md", "ls missing/*.md | head -1",
    "ls docs/*.md | sed 1q", "ls docs/*.md | head -1 list.txt",
    *("find skills -name SKILL.md " + option for option in (
        "-exec echo {} +", "-execdir echo {} +", "-ok echo {} \\;", "-delete",
        "-fprint list.txt", "-newer $ref")),
    "find -L skills -name SKILL.md",
])
def test_unresolved(check, source):
    proc = check('F=$(' + source + '); cat "$F"')
    assert verdict(proc) == "deny"
    assert "only known when it runs" in why(proc)


LOOKUP = "F=$(ls docs/*.md | head -1)"


@pytest.mark.parametrize("command", [
    'F=.env; cat "$F"', 'F=$1; cat "$F"', 'F=$other; cat "$F"', 'read F; cat "$F"',
    'cat "$FROM_ENV"', LOOKUP + '; F=docs/setup.md; cat "$F"',
    LOOKUP + '; cat "$F.bak"', LOOKUP + '; cat "$D/$F"',
    'for i in a b; do ' + LOOKUP + '; done; cat "$F"',
    'if true; then ' + LOOKUP + '; fi; cat "$F"',
    LOOKUP + '; ' + LOOKUP + '; cat "$F"',
])
def test_refused(check, command):
    assert verdict(check(command)) == "deny"


def test_remote_unchanged(check):
    assert verdict(check("ssh host '" + LOOKUP + "; cat $F'")) == "allow"


def test_git_directory_unknown(check):
    proc = check('f=$(git ls-files docs | grep heavy | head -1); head -40 "$f"')
    assert verdict(proc) == "deny"
    assert "only known when it runs" in why(proc)
