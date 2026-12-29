"""A refusal never repeats a credential that is part of a path or a word, and
a write refusal repeats nothing from the input at all.

Real hook events through both entry points (the Claude launcher and the Codex
adapter). Credentials are invented and assembled at run time; failure output
names cases only, never a value.
"""
import importlib.util
import io
import json

import pytest

from test_secret_repo_writes import HEX40, HOOK, KEY, add_file, invented, patch, run, world  # noqa: F401 - fixture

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


BY_NAME = "Blocked: it writes a secret file by name; the target{where} is inside a Git working tree; a secret never lives"
BY_CONTENT = ("Blocked: it writes a real-looking credential (credential-named value); the target{where} is inside a "
              "Git working tree; a secret never lives")

# A write refusal repeats nothing from the input.
# case: (host, tool, input for a repo folder and a path word, how the refusal starts)
WRITE_CASES = {
    "write-folder": ("claude", "Write", lambda r, k: {"file_path": f"{r}/src/{k}/.env", "content": "DEMO=1\n"},
                     BY_NAME.format(where="")),
    "write-file": ("claude", "Write", lambda r, k: {"file_path": f"{r}/src/.env.{k}", "content": "DEMO=1\n"},
                   BY_NAME.format(where="")),
    "write-content-rule": ("claude", "Write", lambda r, k: {
        "file_path": f"{r}/src/{k}/config.py", "content": f'API_KEY = "{KEY}"\n'}, BY_CONTENT.format(where="")),
    "write-assignment-folder": ("claude", "Write", lambda r, k: {
        "file_path": f"{r}/token={k}/.env", "content": "DEMO=1\n"}, BY_NAME.format(where="")),
    "write-wordy-folder": ("claude", "Write", lambda r, k: {
        "file_path": f"{r}/my-very-long-descriptive-folder-name-for-this-{k}/.env", "content": "DEMO=1\n"},
        BY_NAME.format(where="")),
    "edit-folder": ("claude", "Edit", lambda r, k: {"file_path": f"{r}/{k}/.env", "old_string": "a", "new_string": "b"},
                    BY_NAME.format(where="")),
    "multiedit-content": ("claude", "MultiEdit", lambda r, k: {
        "file_path": f"{r}/{k}/app.ts", "edits": [{"old_string": "a", "new_string": f'authToken = "{KEY}"'}]},
        BY_CONTENT.format(where="")),
    "notebook-content": ("claude", "NotebookEdit", lambda r, k: {
        "notebook_path": f"{r}/{k}/nb.ipynb", "new_source": f"client_secret = '{KEY}'"}, BY_CONTENT.format(where="")),
    "shell-redirect": ("claude", "Bash", lambda r, k: {"command": f"echo DEMO=1 > {r}/{k}/.env"},
                       BY_NAME.format(where="")),
    "shell-redirect-content": ("claude", "Bash", lambda r, k: {
        "command": f"echo 'SERVICE_TOKEN={KEY}' > {r}/{k}/notes.txt"}, BY_CONTENT.format(where="")),
    "shell-tee": ("claude", "Bash", lambda r, k: {"command": f"echo DEMO=1 | tee {r}/{k}/.env"},
                  BY_NAME.format(where="")),
    "shell-copy-in": ("claude", "Bash", lambda r, k: {"command": f"cp ~/.config/tool/prod.env {r}/{k}/.env"},
                      BY_NAME.format(where="")),
    "codex-shell-write": ("codex", "Bash", lambda r, k: {"command": f"echo DEMO=1 > {r}/{k}/.env"},
                          BY_NAME.format(where="")),
    "codex-shell-patch": ("codex", "Bash", lambda r, k: {
        "command": "apply_patch <<'EOF'\n" + patch(add_file(f"{k}/.env", "DEMO=1")) + "\nEOF"},
        BY_NAME.format(where=", file 1 of 1 in this patch,")),
    "codex-patch-folder": ("codex", "apply_patch", lambda r, k: {
        "command": patch(add_file(f"src/{k}/.env", "DEMO=1"))}, BY_NAME.format(where=", file 1 of 1 in this patch,")),
    "codex-patch-file": ("codex", "apply_patch", lambda r, k: {
        "command": patch(add_file(f"src/.env.{k}", "DEMO=1"))}, BY_NAME.format(where=", file 1 of 1 in this patch,")),
    "codex-patch-second-name": ("codex", "apply_patch", lambda r, k: {"command": patch(
        add_file("src/one.txt", "one"), add_file(f"src/.env.{k}", "DEMO=1"), add_file("src/three.txt", "three"))},
        BY_NAME.format(where=", file 2 of 3 in this patch,")),
    "codex-patch-second-content": ("codex", "apply_patch", lambda r, k: {"command": patch(
        "*** Delete File: notes.txt", add_file(f"src/{k}/config.py", f'API_KEY = "{KEY}"'),
        add_file("src/three.txt", "three"))}, BY_CONTENT.format(where=", file 2 of 3 in this patch,")),
    "codex-patch-move": ("codex", "apply_patch", lambda r, k: {"command": patch(
        add_file("src/one.txt", "one"), "*** Update File: notes.txt", f"*** Move to: {k}/.env", "@@", "-notes", "+x")},
        BY_NAME.format(where=", the new place of file 2 of 2 in this patch,")),
}

# The refusals that still show the path or words they are about.
# case: (host, tool, input for a repo folder and a credential, text that must still show)
CASES = {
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
}

ORDINARY = ("src", "packages/my-long-package-name-v2", "2026-12-24-r2-review-notes",
            "82c05956b6066f23c0cc46b3d1db934908446999", "8f19c7c6-0945-40a4-a586-987677fc1ba2",
            "t3-1a2b3c4d-5e6f7a8b9c0d1e2f", "test-fixtures-2", "test2-example-fixtures")


@pytest.mark.parametrize("word", [HEX40, KEY, STRIPE, JOINED, MIXED], ids=["hex", "plain", "prefixed", "joined", "mixed"])
@pytest.mark.parametrize("case", WRITE_CASES)
def test_write_refusal_repeats_nothing_from_the_input(world, case, word):  # noqa: F811
    host, tool, build, start = WRITE_CASES[case]
    denied, reason, output = refusal(world, tool, build(str(world["repo"]), word), host)
    assert denied, f"{case}: must stay refused"
    assert not leaks(output, word), f"{case}: the refusal repeats a path part"
    assert not leaks(output, KEY), f"{case}: the refusal repeats the credential"
    assert str(world["repo"]) not in output, f"{case}: the refusal repeats the path"
    assert reason.startswith(start), f"{case}: the refusal does not say what was found, and where, in fixed words"
    # The whole text is fixed: another path gives the same refusal, byte for byte.
    again, other, _ = refusal(world, tool, build(str(world["repo"]), "other"), host)
    assert again and other == reason, f"{case}: the refusal depends on the path"


@pytest.mark.parametrize("host, tool, build", [
    ("claude", "Write", lambda p: {"file_path": p, "content": "DEMO=1\n"}),
    ("codex", "apply_patch", lambda p: {"command": patch(add_file(p, "DEMO=1"))}),
], ids=["write", "codex-patch"])
def test_write_refusal_leaves_out_ordinary_paths_too(world, host, tool, build):  # noqa: F811
    for folder in ORDINARY:
        denied, reason, _ = refusal(world, tool, build(f"{world['repo']}/{folder}/.env.staging"), host)
        assert denied and f"/{folder}" not in reason and "staging" not in reason, folder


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
    ("claude", "Read", lambda p: {"file_path": p}),
    ("claude", "Bash", lambda p: {"command": f"cat {p}"}),
    ("codex", "Bash", lambda p: {"command": f"cat {p}"}),
], ids=["read", "shell", "codex-shell"])
def test_ordinary_paths_still_show_in_full_when_read(world, host, tool, build):  # noqa: F811
    for folder in ORDINARY:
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
