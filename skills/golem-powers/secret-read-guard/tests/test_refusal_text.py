"""A refusal never repeats a credential that is part of a path or a word.

Real hook events through both entry points (the Claude launcher and the Codex
adapter). Credentials are invented and assembled at run time; failure output
names cases only, never a value.
"""
import importlib.util
import io
import json

import pytest

from test_secret_repo_writes import HOOK, KEY, add_file, invented, patch, run, world  # noqa: F401 - fixture

STRIPE = "sk_" + "live_" + invented(24)
JOINED = "-".join((invented(12), "deadbeef", invented(9), invented(10)))  # a key body with separators in it

MIXED = invented(14) + "test" + invented(14)  # looks real, but holds a word the write rule reads as made up


def refusal(w,tool, tool_input, host):
    payload = {"tool_name": tool, "cwd": str(w["repo"]),
               "tool_input": {**tool_input, "cwd": str(w["repo"])} if host == "codex" else tool_input}
    proc = run(payload, host)
    value = json.loads(proc.stdout or "{}")
    reason = value.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")
    denied = value.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"
    return denied, reason, proc.stdout + proc.stderr


def leaks(output, secret):
    return secret in output or secret[:12] in output


# case: (host, tool, input for a repo folder and a credential, text that must still show)
CASES = {
    "write-folder": ("claude", "Write", lambda r, k: {"file_path": f"{r}/src/{k}/.env", "content": "DEMO=1\n"},
                     ("/repo/src/", "/.env", "a secret file by name (.env)")),
    "write-file": ("claude", "Write", lambda r, k: {"file_path": f"{r}/src/.env.{k}", "content": "DEMO=1\n"},
                   ("/repo/src/",)),
    "write-content-rule": ("claude", "Write", lambda r, k: {
        "file_path": f"{r}/src/{k}/config.py", "content": f'API_KEY = "{KEY}"\n'}, ("/repo/src/", "/config.py")),
    "write-assignment-folder": ("claude", "Write", lambda r, k: {
        "file_path": f"{r}/token={k}/.env", "content": "DEMO=1\n"}, ("/repo/", "/.env")),
    "write-wordy-folder": ("claude", "Write", lambda r, k: {
        "file_path": f"{r}/my-very-long-descriptive-folder-name-for-this-{k}/.env", "content": "DEMO=1\n"},
        ("/repo/", "/.env")),
    "edit-folder": ("claude", "Edit", lambda r, k: {"file_path": f"{r}/{k}/.env", "old_string": "a", "new_string": "b"},
                    ("/repo/", "/.env")),
    "shell-redirect": ("claude", "Bash", lambda r, k: {"command": f"echo DEMO=1 > {r}/{k}/.env"}, ("/repo/", "/.env")),
    "read-folder": ("claude", "Read", lambda r, k: {"file_path": f"{r}/{k}/.env"}, ("/repo/", "/.env")),
    "read-file": ("claude", "Read", lambda r, k: {"file_path": f"{r}/.env.{k}"}, ("/repo/",)),
    "grep-content": ("claude", "Grep", lambda r, k: {"path": f"{r}/{k}/.env", "pattern": "x", "output_mode": "content"},
                     ("/repo/", "/.env")),
    "read-session-folder": ("claude", "Read", lambda r, k: {"file_path": f"~/.claude/projects/{k}/a.jsonl"},
                            ("/.claude/projects/", "/a.jsonl")),
    "glob-session-folder": ("claude", "Glob", lambda r, k: {"path": "~/.claude/projects", "pattern": f"{k}/*.jsonl"},
                            ("/.claude/projects/",)),
    "shell-read": ("claude", "Bash", lambda r, k: {"command": f"cat {r}/{k}/.env"}, ("/repo/", "/.env")),
    "shell-copy": ("claude", "Bash", lambda r, k: {"command": f"cp {r}/existing.env /elsewhere/{k}/plain.txt"}, ()),
    "shell-dynamic": ("claude", "Bash", lambda r, k: {"command": f"cat $FOLDER/{k}/x"}, ("$FOLDER/",)),
    "shell-ps": ("claude", "Bash", lambda r, k: {"command": f"ps aux {k}"}, ("ps aux",)),
    # The reason keeps only the first 120 characters: a credential on that edge is cut, not hidden.
    "shell-ps-cut": ("claude", "Bash", lambda r, k: {"command": "ps aux " + "w " * 48 + k}, ("ps aux",)),
    "codex-shell-read": ("codex", "Bash", lambda r, k: {"command": f"cat {r}/{k}/.env"}, ("/repo/", "/.env")),
    "codex-shell-write": ("codex", "Bash", lambda r, k: {"command": f"echo DEMO=1 > {r}/{k}/.env"},
                          ("/repo/", "/.env")),
    "codex-patch-folder": ("codex", "apply_patch", lambda r, k: {
        "command": patch(add_file(f"src/{k}/.env", "DEMO=1"))}, ("/repo/src/", "/.env")),
    "codex-patch-file": ("codex", "apply_patch", lambda r, k: {
        "command": patch(add_file(f"src/.env.{k}", "DEMO=1"))}, ("/repo/src/",)),
}


@pytest.mark.parametrize("secret", [KEY, STRIPE, JOINED, MIXED], ids=["plain", "prefixed", "joined", "mixed"])
@pytest.mark.parametrize("case", CASES)
def test_refusal_hides_a_credential_in_a_path(world, case, secret):  # noqa: F811
    host, tool, build, visible = CASES[case]
    denied, reason, output = refusal(world, tool, build(str(world["repo"]), secret), host)
    assert denied, f"{case}: must stay refused"
    assert not leaks(output, secret), f"{case}: the refusal repeats the credential"
    assert "<redacted>" in reason, case
    for text in visible:
        assert text in reason, f"{case}: {text} must still show"


@pytest.mark.parametrize("host, tool, build", [
    ("claude", "Write", lambda p: {"file_path": p, "content": "DEMO=1\n"}),
    ("claude", "Read", lambda p: {"file_path": p}),
    ("claude", "Bash", lambda p: {"command": f"cat {p}"}),
    ("codex", "Bash", lambda p: {"command": f"cat {p}"}),
    ("codex", "apply_patch", lambda p: {"command": patch(add_file(p, "DEMO=1"))}),
], ids=["write", "read", "shell", "codex-shell", "codex-patch"])
def test_ordinary_paths_still_show_in_full(world, host, tool, build):  # noqa: F811
    for folder in ("src", "packages/my-long-package-name-v2", "2026-12-24-r2-review-notes", "82c05956b6066f23c0cc46b3d1db934908446999",
                   "8f19c7c6-0945-40a4-a586-987677fc1ba2", "t3-1a2b3c4d-5e6f7a8b9c0d1e2f",
                   "test-fixtures-2", "test2-example-fixtures"):
        path = f"{world['repo']}/{folder}/.env"
        denied, reason, _ = refusal(world, tool, build(path), host)
        assert denied and path in reason, folder


@pytest.mark.parametrize("host, fixed", [("claude", "could not check this call (secret values: ValueError)"),
                                         ("codex", "a golems safety check couldn't run")])
def test_failed_check_names_only_the_error_type(world, host, fixed):  # noqa: F811
    proc = run({"tool_name": "Bash", "cwd": f"{KEY}/relative", "tool_input": {"command": f"cat {KEY}"}}, host)
    specific = json.loads(proc.stdout)["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny" and fixed in specific["permissionDecisionReason"]
    assert not leaks(proc.stdout + proc.stderr, KEY)


def test_exception_text_never_reaches_the_refusal(world, monkeypatch, capsys):  # noqa: F811
    """No rule raises with input text today; an exception that carried some must still not print it."""
    spec = importlib.util.spec_from_file_location("refusal_text_hook", HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)

    def broken(*_args):
        raise ValueError(f"invalid literal: {KEY}")
    monkeypatch.setattr(hook, "judge_bash", broken)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": "true"}, "cwd": str(world["repo"])})))
    assert hook.main() == 2
    captured = capsys.readouterr()
    assert "could not check this call" in captured.out
    assert not leaks(captured.out + captured.err, KEY), "the refusal repeats the exception text"
