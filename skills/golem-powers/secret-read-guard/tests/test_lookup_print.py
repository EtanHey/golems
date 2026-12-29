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

    def request(command, *, fake_home=home):
        payload = {"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": command}}
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(LAUNCHER), "--fail-closed", str(HOOK)],
            input=json.dumps(payload), text=True, capture_output=True, timeout=10, cwd=repo,
            env={"HOME": str(fake_home), "PATH": "/usr/bin:/bin",
                 "SECRET_READ_GUARD_LEDGER": str(tmp_path / "ledger")})
        assert proc.returncode == (2 if verdict(proc) == "deny" else 0)
        return proc

    return request


@pytest.mark.parametrize("lookup", ["command -v", "command -V", "type", "which", "whence"])
@pytest.mark.parametrize("names", ["bun {tool}", "{tool} bun", "{tool}", "bun node head", ""])
def test_lookup_names_are_not_scripts(check, tmp_path, lookup, names):
    tool = tmp_path / "repo/tool"
    # A binary name after an interpreter must never be opened as its script.
    tool.write_bytes(b"binary\x00data/*")
    proc = check(f"{lookup} {names.format(tool=tool)}".rstrip())
    assert verdict(proc) == "allow", why(proc)


@pytest.mark.parametrize("command", [
    "command cat .env", "command -p cat .env", "command -v bun < .env",
    "command -V node; command cat .env",
])
def test_lookup_keeps_execution_and_redirect_checks(check, command):
    proc = check(command)
    assert verdict(proc) == "deny"
    assert "could not check" not in why(proc)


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


# Existing variable: the harness supplies no F and a prior assignment adds a third command.
# Changed IFS: setting it adds a command or another assignment to the two-command form.
# Per-match paths: ordinary .md names pass policy and the reader checks resolved paths again.
@pytest.mark.parametrize("command", [
    'F=$(ls linked/*.md | head -1); cat "$F"',
    'F=$(find linked -name setup.md | head -1); cat "$F"',
    'F=$(ls  docs/*.md | head -1); cat "$F"',
    'F=$(ls "docs/*.md" | head -1); cat "$F"',
    r'F=$(ls docs/\*.md | head -1); cat "$F"',
    LOOKUP + "; cat '$F'",
])
def test_unbound_lookup(check, command):
    proc = check(command)
    assert verdict(proc) == "deny", why(proc)
    assert "only known when it runs" in why(proc)


def test_hidden_skill_directory(check, tmp_path):
    hidden = tmp_path / "repo/skills/.hidden"
    hidden.mkdir()
    (hidden / "SKILL.md").touch()
    proc = check('F=$(find skills -name SKILL.md | head -1); cat "$F"')
    assert verdict(proc) == "deny", why(proc)
    assert "only known when it runs" in why(proc)


def test_lookup_contains_protected_root(check, tmp_path):
    home = tmp_path / "repo/home"
    (home / ".config/golems").mkdir(parents=True)
    (home / "setup.md").touch()
    proc = check('F=$(ls home/*.md | head -1); cat "$F"', fake_home=home)
    assert verdict(proc) == "deny", why(proc)
    assert "only known when it runs" in why(proc)


@pytest.mark.parametrize("depth, expected", [(1, "allow"), (2, "deny")])
def test_find_depth_limits_the_match_count(check, tmp_path, depth, expected):
    docs = tmp_path / "repo/docs"
    for index in range(64):
        child = docs / f"sub{index}"
        child.mkdir()
        (child / "setup.md").touch()
    proc = check(f'f=$(find docs -maxdepth {depth} -type f -name setup.md | head -1); cat "$f"')
    assert verdict(proc) == expected, why(proc)


@pytest.mark.parametrize("options", [
    "", "-maxdepth 2", "-maxdepth 0", "-maxdepth 1 -maxdepth 2",
    "-maxdepth 1x", "-maxdepth 0000000001", "-maxdepth 1 -mindepth 1", "-mindepth 1 -maxdepth 1",
])
def test_find_keeps_uncertain_or_reachable_matches_unbound(check, tmp_path, options):
    child = tmp_path / "repo/docs/sub"
    child.mkdir()
    (child / "setup.md").symlink_to(child.parent / "setup.md")
    source = "find docs " + (options + " " if options else "") + "-type f -name setup.md"
    proc = check('f=$(' + source + ' | head -1); cat "$f"')
    assert verdict(proc) == "deny", why(proc)


def test_find_keeps_a_matching_start_directory_unbound(check, tmp_path):
    folder = tmp_path / "repo/page.md"
    (folder / "sub").mkdir(parents=True)
    (folder / "page.md").touch()
    (folder / "sub/page.md").symlink_to(folder / "page.md")
    proc = check('f=$(find page.md -maxdepth 1 -name page.md | head -1); cat "$f"')
    assert verdict(proc) == "deny", why(proc)


@pytest.mark.parametrize("depth", [1, 2])
def test_find_checks_matches_at_the_depth_limit(check, tmp_path, depth):
    docs = tmp_path / "repo/docs"
    (docs / "sub").mkdir()
    if depth == 2:
        (docs / "page.md").touch()
    folder = docs if depth == 1 else docs / "sub"
    (folder / "page.md").symlink_to(docs / "setup.md")
    proc = check(f'f=$(find docs -maxdepth {depth} -name page.md | head -1); cat "$f"')
    assert verdict(proc) == "deny", why(proc)


def test_lookup_entry_limit(check, tmp_path):
    folder = tmp_path / "repo/large"
    folder.mkdir()
    (folder / "setup.md").touch()
    for index in range(10_000):
        (folder / f"item{index}.txt").touch()
    proc = check('F=$(ls large/*.md | head -1); cat "$F"')
    assert verdict(proc) == "deny", why(proc)
    assert "only known when it runs" in why(proc)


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
