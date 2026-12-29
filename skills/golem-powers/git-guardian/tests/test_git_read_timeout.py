"""Run the real hook with a deterministic timeout at a selected Git read."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "hooks/pre_tool_use.py"


if __name__ == "__main__":
    original = subprocess.run

    def slow_git(argv, **kwargs):
        if argv[0] == "/usr/bin/git" and sys.argv[1] in argv:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return original(argv, **kwargs)

    subprocess.run = slow_git
    runpy.run_path(str(HOOK), run_name="__main__")


@pytest.fixture
def check(tmp_path):
    environment = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin",
                   "GIT_GUARDIAN_LEDGER": str(tmp_path / "ledger")}

    def git(*args):
        subprocess.run(["/usr/bin/git", *args], cwd=tmp_path, check=True,
                       env=environment, capture_output=True)

    git("init", "-b", "topic")
    for name, body in {"status": "reset --hard", "inspect": "status", "again": "inspect",
                       "loop": "loop", "program": "!echo hello", "moveit": "branch -f topic"}.items():
        git("config", "alias." + name, body)

    def invoke(command, slow=None):
        script = [str(Path(__file__).resolve()), slow] if slow else [str(HOOK)]
        result = subprocess.run([sys.executable, *script], cwd=tmp_path, env=environment,
                                input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
                                text=True, capture_output=True, timeout=10)
        reply = json.loads(result.stdout)
        assert (result.returncode, reply.get("decision")) in [(0, None), (2, "block")], result
        return reply.get("reason")

    return invoke


@pytest.mark.parametrize("command, expected", [
    ("git status", None),
    ("git restore -- .env", "changing secret files"),
    ("git push '--force' origin topic", "force-push"),
])
def test_slow_builtin_list(check, command, expected):
    reason = check(command, "--list-cmds=builtins")
    if expected is None:
        assert reason is None
    else:
        assert expected in reason


@pytest.mark.parametrize("slow", ["--list-cmds=builtins", "--get"])
def test_unknown_command_timeout(check, tmp_path, slow):
    reason = check("git sample", slow)
    assert "settings in time" in reason and "git sample" in reason
    assert "Run the command again, or ask the lead" in reason and "reset --hard" not in reason
    assert recorded_rule(tmp_path) == "gg.git-read-timeout"


def test_non_ascii_command_timeout(check):
    reason = check("git café", "--list-cmds=builtins")
    assert "what this Git command does." in reason and "café" not in reason


def recorded_rule(tmp_path):
    ledger = tmp_path / "ledger"
    deadline = time.monotonic() + 10
    while not (ledger.exists() and ledger.stat().st_size) and time.monotonic() < deadline:
        time.sleep(0.01)
    return json.loads(ledger.read_text())["rule"]


@pytest.mark.parametrize("command, expected", [
    ("git status", None), ("git again", None), ("git -c alias.x=status x", None),
    ("git moveit", "git branch would move branch topic, which is checked out"),
    ("git -c 'alias.x=branch -f topic' x", "git branch would move branch topic, which is checked out"),
    ("git program", "shell command"), ("git loop", "cycle"),
    ('git -c "alias.$UNKNOWN=status" sample', "command name"),
])
def test_alias_decisions(check, command, expected, tmp_path):
    reason = check(command)
    if expected is None:
        assert reason is None
    else:
        assert expected in reason
        assert "in time" not in reason
        assert "reset --hard" not in reason
        rule = "gg.destructive" if expected.startswith("git branch") else "gg.unparseable"
        assert recorded_rule(tmp_path) == rule


@pytest.mark.parametrize("body, invocation, expected", [
    ("git status", "GIT_DIR=.git readit", "the shell alias with these Git settings."),
    ("eval echo", "readit", "the shell alias."),
])
def test_shell_alias_refusal(check, tmp_path, body, invocation, expected):
    reason = check(f"shopt -s expand_aliases\nalias readit='{body}'\n{invocation}")
    assert reason == f"Blocked: the guard cannot inspect {expected} Ask the lead."
    assert recorded_rule(tmp_path) == "gg.unparseable"


@pytest.mark.parametrize("command, slow, expected", [
    ("git branch -f other", "worktree", "checked-out branches in time"),
    ("git branch -f other", "--", "symbolic reference in time"),
    ("git worktree remove other", "worktree", "cannot list worktrees"),
])
def test_other_git_reads(check, command, slow, expected):
    reason = check(command, slow)
    assert expected in reason and "reset --hard" not in reason


def test_common_commands_skip_discovery(check):
    names = ("status log diff show add commit push pull fetch merge rebase reset restore clean "
             "rm mv stash tag remote rev-parse rev-list worktree config ls-files cat-file")
    assert check("; ".join("git " + name for name in names.split()), "--list-cmds=builtins") is None


@pytest.mark.parametrize("git", ["/usr/bin/git", "/opt/homebrew/bin/git"])
def test_common_commands_are_builtins(git, tmp_path, monkeypatch):
    if git == "/opt/homebrew/bin/git" and not Path(git).exists():
        pytest.skip("Homebrew Git unavailable")
    monkeypatch.syspath_prepend(str(ROOT))
    from git_safety_impl.branch_aliases import COMMON_BUILTINS

    result = subprocess.run([git, "-C", "/", "--list-cmds=builtins"], check=True,
                            capture_output=True, text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    assert COMMON_BUILTINS <= set(result.stdout.splitlines())


def test_only_missing_homebrew_git_skips(tmp_path, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(sys, "platform", "darwin")
    with patch.object(Path, "exists", return_value=False) as exists, \
            patch.object(subprocess, "run", side_effect=FileNotFoundError) as run:
        with pytest.raises(pytest.skip.Exception):
            test_common_commands_are_builtins("/opt/homebrew/bin/git", tmp_path, monkeypatch)
        run.assert_not_called()
        for git in ("/usr/bin/git", "/opt/homebrew/bin/git"):
            exists.return_value = git == "/opt/homebrew/bin/git"
            try:
                with pytest.raises(FileNotFoundError):
                    test_common_commands_are_builtins(git, tmp_path, monkeypatch)
            except pytest.skip.Exception:
                pytest.fail(f"Expected a builtin check for {git}")
            assert run.call_args.args[0][0] == git
