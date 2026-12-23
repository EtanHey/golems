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
from pathlib import Path

HOOK = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "block-dangerous-commands.py"


def _repo(tmp_path, branch):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=repo, env=env, check=True)
    return repo


def _run(repo, tool_name, tool_input):
    env = {k: v for k, v in os.environ.items() if k not in ("AUTONOMOUS", "CLAUDE_WORKER")}
    return subprocess.run(
        ["python3", str(HOOK)],
        input=json.dumps({"tool_name": tool_name, "tool_input": tool_input}),
        capture_output=True, text=True, cwd=repo, env=env, check=False,
    )


def test_style_rules_no_longer_block(tmp_path):
    repo = _repo(tmp_path, "feature")
    for command in ("npm run smoke:gate", "npm install", "python script.py", "python", "git status -uall"):
        result = _run(repo, "Bash", {"command": command})
        assert result.returncode == 0, (command, result.stdout)


def test_safety_rules_still_block(tmp_path):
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


def test_feature_branch_push_is_allowed(tmp_path):
    repo = _repo(tmp_path, "feature")
    assert _run(repo, "Bash", {"command": "git push origin feature"}).returncode == 0
    assert _run(repo, "Bash", {"command": "git push -u origin feature"}).returncode == 0
    # The refusal-text parser never changes a decision: these stay allowed.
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


def test_detached_push_to_named_feature(tmp_path):
    repo = _detached(tmp_path)
    for destination in ("refs/heads/topic/sample", "topic/sample"):
        result = _run(repo, "Bash", {"command": f"git push origin HEAD:{destination}"})
        assert result.returncode == 0, result.stdout
        assert json.loads(result.stdout) == {}


def test_detached_push_requires_one_literal_feature_destination(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    detached = _detached(tmp_path / "detached")
    main = _repo(tmp_path / "main", "main")
    master = _repo(tmp_path / "master", "master")
    for repo in (detached, main, master):
        for target in ("main", "master", "refs/heads/main", "refs/heads/master"):
            result = _run(repo, "Bash", {"command": f"git push origin HEAD:{target}"})
            assert result.returncode == 2
            assert json.loads(result.stdout)["decision"] == "block"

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


def test_detached_advice_never_drops_the_detached_commit(tmp_path):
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


def test_empty_quoted_argument_still_blocks(tmp_path):
    # Round 2 #1: "" survived the lexer and word[0] raised IndexError, so the
    # hook exited 1 with no JSON and lost its block decision.
    for repo in (_detached(tmp_path / "detached"), _repo(tmp_path / "main", "main")):
        for command in ('git push origin ""', 'git push ""', 'git push origin main ""'):
            result = _run(repo, "Bash", {"command": command})
            assert result.returncode == 2, (repo.parent.name, command, result.stderr)
            assert json.loads(result.stdout)["decision"] == "block", (command, result.stdout)


def test_push_with_no_branch_named_says_name_the_branch(tmp_path):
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


def test_push_naming_a_branch_keeps_its_main_message(tmp_path):
    main = _repo(tmp_path, "main")
    for command in ("git push origin main", "git push -u origin main", "git push --repo=origin main",
                    "git push origin main 2>&1", "git push origin main; echo pushed",
                    "git push origin main # don't retry"):
        result = _run(main, "Bash", {"command": command})
        assert result.returncode == 2, (command, result.stdout)
        reason = json.loads(result.stdout)["reason"]
        assert reason.startswith("git push blocked on main/master"), (command, reason)
