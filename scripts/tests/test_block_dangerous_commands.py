"""block-dangerous-commands.py (GO-5 E2): the style rules are gone, the safety rules stay.

hooks-audit: `^npm (install|run|…)` blocked `npm run smoke:gate`, which
skill-creator/AGENTS.md instructs; `python`/`-uall` were style, not safety.
Kept: git push/commit on main/master, Supabase DDL via execute_sql, the
Chrome/Brave browser law, and the Kilo directory block.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "block-dangerous-commands.py"


@pytest.mark.parametrize("stage", ["branch", "check-ref-format"])
def test_push_timeout_reason(stage, monkeypatch, capsys):
    import runpy

    check = runpy.run_path(str(HOOK))["check_bash"]
    monkeypatch.setitem(check.__globals__, "AUTONOMOUS", False)
    monkeypatch.setitem(check.__globals__, "_record_refusal", lambda rule: None)

    def lookup(argv, **kwargs):
        if argv[1] == stage:
            raise subprocess.TimeoutExpired(argv, 5)
        return subprocess.CompletedProcess(argv, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", lookup)
    with pytest.raises(SystemExit) as error:
        check("git push origin HEAD:refs/heads/topic")
    assert error.value.code == 2
    message = json.loads(capsys.readouterr().out)["reason"].lower()
    assert "timed out" in message and "retry" in message
    assert "main" not in message and "master" not in message


def _repo(tmp_path, branch):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", branch)
    return repo


@pytest.fixture
def _run(tmp_path):
    def run(repo, tool_name, tool_input):
        return subprocess.run(
            [sys.executable, "-B", str(HOOK)],
            input=json.dumps({"tool_name": tool_name, "tool_input": tool_input}),
            capture_output=True, text=True, cwd=repo, check=False,
            env={"PATH": os.defpath, "HOME": str(tmp_path),
                 "GIT_CONFIG_NOSYSTEM": "1", "GIT_CEILING_DIRECTORIES": str(tmp_path.parent),
                 "BLOCK_DANGEROUS_COMMANDS_LEDGER": str(tmp_path / "refusals.jsonl")},
        )
    return run


def test_refusal_uses_only_the_test_ledger(tmp_path, monkeypatch, _run):
    inherited = tmp_path / "sentinel"
    inherited.write_text("unchanged")
    monkeypatch.setenv("BLOCK_DANGEROUS_COMMANDS_LEDGER", str(inherited))
    result = _run(_repo(tmp_path, "main"), "Bash", {"command": "git push"})
    assert result.returncode == 2

    # The hook flushes its decision before the recording child appends.
    ledger = tmp_path / "refusals.jsonl"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (ledger.exists() and ledger.stat().st_size):
        time.sleep(0.02)
    assert json.loads(ledger.read_text())["rule"] == "bdc.push-unnamed-branch"
    assert inherited.read_text() == "unchanged"


def test_style_rules_no_longer_block(tmp_path, _run):
    repo = _repo(tmp_path, "feature")
    for command in ("npm run smoke:gate", "npm install", "python script.py", "python", "git status -uall"):
        result = _run(repo, "Bash", {"command": command})
        assert result.returncode == 0, (command, result.stdout)


def test_safety_rules_still_block(tmp_path, _run):
    main = _repo(tmp_path, "main")
    for tool_name, tool_input in (
        ("Bash", {"command": "git push origin main"}),
        ("Bash", {"command": "git commit -m x"}),
        ("Bash", {"command": "open -a 'Google Chrome' https://example.com"}),
        ("mcp__supabase__execute_sql", {"sql": "ALTER TABLE t ADD COLUMN c int"}),
    ):
        result = _run(main, tool_name, tool_input)
        assert result.returncode == 2, (tool_input, result.stdout)
        assert json.loads(result.stdout)["decision"] == "block"


def test_feature_branch_push_is_allowed(tmp_path, _run):
    repo = _repo(tmp_path, "feature")
    assert _run(repo, "Bash", {"command": "git push origin feature"}).returncode == 0
    assert _run(repo, "Bash", {"command": "git push -u origin feature"}).returncode == 0
    # None of these names a protected destination.
    for command in ("git push", "git push origin 2>&1", "git push origin; echo pushed",
                    "git push origin feature # don't retry"):
        assert _run(repo, "Bash", {"command": command}).returncode == 0, command


NAME_THE_BRANCH = "Name the branch: git push origin <your-feature-branch>."


def _git(repo, *args):
    # Allow-list only: never hand the parent environment to the child.
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(repo.parent),
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def _detached(tmp_path):
    repo = _repo(tmp_path, "feature")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    _git(repo, "switch", "-q", "--detach")
    return repo


@pytest.mark.parametrize("checkout", ["detached", "feature"])
def test_push_to_named_feature(tmp_path, _run, checkout):
    repo = _detached(tmp_path) if checkout == "detached" else _repo(tmp_path, checkout)
    for destination in ("refs/heads/topic/sample", "topic/sample"):
        result = _run(repo, "Bash", {"command": f"git push origin HEAD:{destination}"})
        assert result.returncode == 0, result.stdout
        assert json.loads(result.stdout) == {}


def test_protected_destinations_are_blocked(tmp_path, _run):
    feature = _repo(tmp_path / "feature", "feature")
    detached = _detached(tmp_path / "detached")
    main = _repo(tmp_path / "main", "main")
    master = _repo(tmp_path / "master", "master")
    protected = ("main", "master", "refs/heads/main", "refs/heads/master",
                 "heads/main", "heads/master", "Main", "refs/heads/MASTER")
    for repo in (feature, detached, main, master):
        targets = protected if repo == feature else protected + ("HEAD", "head")
        for target in targets:
            result = _run(repo, "Bash", {"command": f"git push origin HEAD:{target}"})
            assert result.returncode == 2
            assert json.loads(result.stdout)["decision"] == "block"


def test_detached_push_requires_one_literal_feature_destination(tmp_path, _run):
    detached = _detached(tmp_path / "detached")
    main = _repo(tmp_path / "main", "main")
    master = _repo(tmp_path / "master", "master")
    for ref in ("HEAD", "HEAD:", "HEAD:refs/heads/", "HEAD:refs/tags/sample",
                "HEAD:topic/../sample", "HEAD:topic/sample HEAD:main", 'HEAD:topic/sample ""',
                "HEAD:topic/sample && echo done", "HEAD:topic/sample\necho done"):
        result = _run(detached, "Bash", {"command": f"git push origin {ref}"})
        assert result.returncode == 2
        assert json.loads(result.stdout)["decision"] == "block"

    # A failed branch lookup also produces empty stdout. Only a successful
    # lookup can establish that the checkout is detached.
    for repo in (main, master, tmp_path):
        result = _run(repo, "Bash", {"command": "git push origin HEAD:refs/heads/topic/sample"})
        assert result.returncode == 2
        assert json.loads(result.stdout)["decision"] == "block"
    assert _run(detached, "Bash", {"command": "git commit -m sample"}).returncode == 2


def _detached_at_b(tmp_path):
    # The reviewers' fixture: branch `feature` at A, detach, commit B, and a
    # lightweight tag `feature` at B, so the short name `feature` is ambiguous.
    repo = _detached(tmp_path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "B")
    _git(repo, "tag", "feature")
    return repo, _git(repo, "rev-parse", "HEAD")


def test_detached_advice_never_drops_the_detached_commit(tmp_path, _run):
    # Round 1 #1: `git switch <your-feature-branch>` put HEAD back on A, so a
    # push left B behind. Round 2 #2: "switch only after git rev-parse <branch>
    # matches HEAD" passed on the tag at B, then the switch landed on A.
    repo, _ = _detached_at_b(tmp_path / "probe")
    result = _run(repo, "Bash", {"command": "git push"})
    assert result.returncode == 2, result.stdout
    reason = json.loads(result.stdout)["reason"]
    names = {"<your-feature-branch>": "feature", "<new-feature-branch>": "rescue"}
    routes = [[names.get(w, "feature") if w.startswith("<") else w for w in c.split()[1:]]
              for c in re.findall(r"git switch (?:-c )?<[a-z-]+>", reason)]
    if "git rev-parse <branch>" in reason:
        routes.append("check, then switch to feature")
    assert routes, reason
    for n, route in enumerate(routes):  # follow every route the message offers
        repo, b = _detached_at_b(tmp_path / f"route{n}")
        if isinstance(route, list):
            _git(repo, *route)
        elif _git(repo, "rev-parse", "feature") == _git(repo, "rev-parse", "HEAD"):
            _git(repo, "switch", "-q", "feature")
        assert _git(repo, "rev-parse", "HEAD") == b, (route, reason)
        assert _git(repo, "branch", "--contains", b), (route, reason)  # B is on a branch


def test_empty_quoted_argument_still_blocks(tmp_path, _run):
    # Round 2 #1: "" survived the lexer and word[0] raised IndexError, so the
    # hook exited 1 with no JSON and lost its block decision.
    for repo in (_detached(tmp_path / "detached"), _repo(tmp_path / "main", "main")):
        for command in ('git push origin ""', 'git push ""', 'git push origin main ""'):
            result = _run(repo, "Bash", {"command": command})
            assert result.returncode == 2, (repo.parent.name, command, result.stderr)
            assert json.loads(result.stdout)["decision"] == "block", (command, result.stdout)


def test_feature_destinations_with_redirect(tmp_path, _run):
    repo = _repo(tmp_path, "feature")
    for target, code in (("123", 0), ("main", 2), ('"master"', 2), ("topic && echo main", 0)):
        command = f"git push origin {target} 2>&1"
        result = _run(repo, "Bash", {"command": command})
        assert result.returncode == code, (command, result.stdout)


def test_only_the_push_line_names_destinations(tmp_path, _run):
    repo = _repo(tmp_path, "feature")
    for command, code in (
        ("git push -u origin feature\ngh pr create --base main --fill", 0),
        ("git push origin feature # note\ngit checkout main", 0),
        ("git push origin feature # don't retry\necho main", 0),
        ("git push origin feature # not main", 0),
        ("git push origin main # don't retry", 2),
        ("git push -u \\\n  origin feature", 0),
        ("git push origin \\\n  main", 2),
        ("git push origin main\necho don't", 2),
        ("git push origin '#12' main", 2),
    ):
        result = _run(repo, "Bash", {"command": command})
        assert result.returncode == code, (command, result.stdout)


def test_feature_push_to_main_timeout_and_retry(tmp_path, _run, monkeypatch, capsys):
    import runpy

    repo = _repo(tmp_path, "feature")
    command = "git push origin main"
    hook = runpy.run_path(str(HOOK))["check_bash"]
    monkeypatch.setitem(hook.__globals__, "AUTONOMOUS", False)
    monkeypatch.setitem(hook.__globals__, "_record_refusal", lambda rule: None)

    def timeout(argv, **kwargs):
        assert argv == ["git", "branch", "--show-current"] and kwargs["cwd"] == repo
        raise subprocess.TimeoutExpired(argv, 5)

    with monkeypatch.context() as patch, pytest.raises(SystemExit) as error:
        patch.setattr(subprocess, "run", timeout)
        hook(command, repo)
    assert error.value.code == 2
    reason = json.loads(capsys.readouterr().out)["reason"].lower()
    assert "timed out" in reason and "retry" in reason
    retry = _run(repo, "Bash", {"command": command})
    assert retry.returncode == 2
    assert json.loads(retry.stdout)["reason"].startswith("git push blocked on main/master")


def test_verified_cleanup_after_branch_timeout(tmp_path, monkeypatch):
    import runpy

    repo = _repo(tmp_path, "feature")
    command = "git push origin --delete topic"
    hook = runpy.run_path(str(HOOK))["check_bash"]
    monkeypatch.setitem(hook.__globals__, "AUTONOMOUS", False)
    monkeypatch.setitem(hook.__globals__, "_record_refusal", lambda rule: None)

    def timeout(cwd):
        raise subprocess.TimeoutExpired("git branch", 5)

    monkeypatch.setitem(hook.__globals__, "_current_branch", timeout)
    monkeypatch.setitem(hook.__globals__, "_verified_branch_cleanup",
                        lambda cmd, cwd: (cmd, cwd) == (command, repo))
    hook(command, repo)


def test_numeric_branch_before_redirection(tmp_path, _run):
    main = _repo(tmp_path, "main")
    for tail, named in (("123 >out", True), ("2\t>>out", True), ("2>out", False), ("123>>out", False)):
        result = _run(main, "Bash", {"command": f"git push origin {tail}"})
        assert result.returncode == 2
        reason = json.loads(result.stdout)["reason"]
        assert reason.startswith(NAME_THE_BRANCH) == (not named), (tail, reason)


def test_push_with_no_branch_named_says_name_the_branch(tmp_path, _run):
    # W67, 20 Dec: a bare push from a detached HEAD was refused with a message
    # about main/master and AUTONOMOUS=1. Keep the refusal; say what to type.
    detached = _detached(tmp_path / "detached")
    main = _repo(tmp_path / "main", "main")
    for repo in (detached, main):
        for command in ("git push", "git push origin", "git push -u origin",
                        "git push --set-upstream origin", "git push -o ci.skip origin",
                        "git push origin && echo pushed", "git push origin 2>&1",
                        "git push origin; echo pushed", "git push origin >/dev/null",
                        "git push origin | cat", "git push origin # retry later"):
            result = _run(repo, "Bash", {"command": command})
            assert result.returncode == 2, (repo.name, command, result.stdout)
            reason = json.loads(result.stdout)["reason"]
            assert reason.startswith(NAME_THE_BRANCH + " "), (command, reason)
            assert "git switch -c <new-feature-branch>" in reason, (command, reason)
            assert "AUTONOMOUS" not in reason, (command, reason)


@pytest.mark.parametrize("checkout", ["main", "feature"])
def test_push_naming_a_branch_keeps_its_main_message(tmp_path, _run, checkout):
    repo = _repo(tmp_path, checkout)
    for command in ("git push origin main", "git push -u origin main", "git push --repo=origin main",
                    "git push origin main 2>&1", "git push origin main; echo pushed",
                    "git push origin main # don't retry"):
        result = _run(repo, "Bash", {"command": command})
        assert result.returncode == 2, (command, result.stdout)
        reason = json.loads(result.stdout)["reason"]
        assert reason.startswith("git push blocked on main/master"), (command, reason)
