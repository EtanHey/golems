"""The guard tests must distinguish a failed hook from an allow or denial."""
import json
from pathlib import Path
import runpy
import subprocess

import pytest

SKILLS = Path(__file__).resolve().parents[2] / "skills/golem-powers"
CONTINUATIONS = [
    "human-confirm-gate/tests/test_confirm_continued_lines.py",
    "git-guardian/tests/test_guardian_continued_lines.py",
    "secret-read-guard/tests/test_secret_continued_lines.py",
]
MATRICES = ["secret_repo_writes", "skill_bulk_read"]
DENY = {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "fixture"}}


def ask(name, tmp_path, monkeypatch, *, host="claude"):
    if name in CONTINUATIONS:
        verdict = runpy.run_path(str(SKILLS / name))["verdict"]
        return verdict("git status", tmp_path, tmp_path)

    decide = runpy.run_path(str(SKILLS / f"secret-read-guard/tests/test_{name}.py"))["decide"]
    world = {"home": tmp_path, "repo": tmp_path, "ledger": tmp_path / "ledger"}
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SECRET_READ_GUARD_LEDGER", str(world["ledger"]))
    if name == "secret_repo_writes":
        return decide(world, "Bash", {"command": "git status"}, host)
    return decide(world, "git status", host)


@pytest.mark.parametrize("name", CONTINUATIONS + MATRICES)
@pytest.mark.parametrize("code, body", [
    (1, ""), (-9, "{}"), (0, ""), (0, '{"unexpected":true}'), (2, "{}"),
    (0, json.dumps(DENY)),
    (2, '{"hookSpecificOutput":{"permissionDecision":"unknown","permissionDecisionReason":"fixture"}}'),
])
def test_invalid_hook_results_fail_the_helper(name, tmp_path, monkeypatch, code, body):
    result = subprocess.CompletedProcess([], code, body, "")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: result)
    error = json.JSONDecodeError if code == 0 and not body else AssertionError
    with pytest.raises(error):
        ask(name, tmp_path, monkeypatch)


@pytest.mark.parametrize("name", MATRICES)
def test_adapter_denial_requires_exit_zero(name, tmp_path, monkeypatch):
    result = subprocess.CompletedProcess([], 2, json.dumps(DENY), "")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: result)
    with pytest.raises(AssertionError):
        ask(name, tmp_path, monkeypatch, host="codex")


@pytest.mark.parametrize("body", [{"decision": "block"}, DENY])
def test_secret_hook_requires_both_denial_fields(tmp_path, monkeypatch, body):
    result = subprocess.CompletedProcess([], 2, json.dumps(body), "")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: result)
    with pytest.raises(AssertionError):
        ask(CONTINUATIONS[2], tmp_path, monkeypatch)
