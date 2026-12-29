"""Exercise literal loop boundaries through the hook without running the commands."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


HOOK = Path(__file__).resolve().parents[1] / "hooks/pre_tool_use.py"
QUERY = "git branch -r --contains $s"
LOOP = f"for s in abcd def0; do {QUERY}; done; {QUERY}"
PREFIX = "git status && "
MULTILINE = LOOP.replace("do ", "do\n  ")


def decision(command, root):
    result = subprocess.run(
        [sys.executable, str(HOOK)], cwd=root, text=True, capture_output=True,
        env={"HOME": str(root), "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"},
        input=json.dumps({"tool_name": "Bash", "tool_input": {
            "command": command, "cwd": str(root)}}),
    )
    assert result.returncode in (0, 2) and not result.stderr
    return result.returncode, json.loads(result.stdout)


@pytest.mark.parametrize("command", [PREFIX + LOOP, MULTILINE, PREFIX + MULTILINE],
                         ids=["conditional", "multiline", "both"])
def test_listing_boundaries(command, tmp_path):
    assert decision(command, tmp_path) == (0, {})


@pytest.mark.parametrize("command", [
    LOOP.replace("done;", "done &&"),
    MULTILINE.replace("do\n", "'do'\n"),
    PREFIX + MULTILINE.replace("done;", "done &&"),
    PREFIX + MULTILINE.replace("do\n", "'do'\n"),
    PREFIX + MULTILINE.replace("do\n", "do\n  read s\n"),
], ids=["late-condition", "quoted-do", "both-late", "both-quoted", "extra-command"])
def test_unproven_listing_boundaries(command, tmp_path):
    code, response = decision(command, tmp_path)
    assert code == 2 and response["decision"] == "block"
    assert "write out" in response["reason"]
