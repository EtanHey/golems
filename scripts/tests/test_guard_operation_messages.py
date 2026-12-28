"""Send synthetic requests to the hooks. No specimen command runs."""
import json
from pathlib import Path
import subprocess
import sys

import pytest


SKILLS = Path(__file__).resolve().parents[2] / "skills/golem-powers"
GUARD = SKILLS / "git-guardian/hooks/pre_tool_use.py"
APPROVAL = SKILLS / "human-confirm-gate/hooks/human-confirm-pretooluse.py"


def refusal(tmp_path, hook, command):
    payload = {"tool_name": "Bash", "cwd": str(tmp_path), "tool_input": {"command": command}}
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(hook)], cwd=tmp_path, input=json.dumps(payload),
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}, timeout=15, text=True, capture_output=True)
    assert result.returncode == 2 and not result.stderr, (result.stdout, result.stderr)
    reply = json.loads(result.stdout)
    if hook == GUARD:
        assert reply["decision"] == "block"
        return reply["reason"]
    output = reply["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"
    return output["permissionDecisionReason"]


@pytest.mark.parametrize("command, operation, advice", [
    ("git commit --no-verify -m specimen", "skipping Git verification", "Remove the verification skip flag"),
    ("git push --no-verify", "skipping Git verification", "Remove the verification skip flag"),
    ("mv missing ~/.Trash/entry", "move to Trash", "unused name"),
    ("cp -t", "copy, move or link", "option value"),
    ("ln -s original link && find -L link -delete", "deletion", "Inspect the new path"),
])
def test_names_operation_and_next_step(tmp_path, command, operation, advice):
    reason = refusal(tmp_path, GUARD, command)
    assert operation in reason and advice in reason and "a destructive operation" not in reason, reason
    assert "specimen" not in reason


@pytest.mark.parametrize("route", ["repos/o/r", "/repositories/5"])
def test_alert_owner_message(tmp_path, route):
    command = f"gh api -X PATCH {route}/code-scanning/alerts/4 -f state=dismissed"
    reason = refusal(tmp_path, APPROVAL, command)
    assert "Only the owner may dismiss a code-scanning alert" in reason, reason


# Controls. Other destructive actions and settings changes retain their own messages.
@pytest.mark.parametrize("hook,command,expected", [
    (GUARD, "git reset --hard", "reset --hard"),
    (GUARD, "git push --force origin topic", "force-push"),
    (GUARD, "git clean -f", "(clean)"),
    (APPROVAL, "gh api -X PATCH repos/o/r/code-scanning/default-setup", "changing repo settings"),
    (APPROVAL, "gh api -X PATCH repos/o/r/secret-scanning/alerts/4", "changing GitHub secrets"),
    (APPROVAL, "gh api -X PATCH repos/o/r", "changing repo settings"),
])
def test_neighboring_denials(tmp_path, hook, command, expected):
    reason = refusal(tmp_path, hook, command)
    assert expected in reason and "dismiss" not in reason, reason
