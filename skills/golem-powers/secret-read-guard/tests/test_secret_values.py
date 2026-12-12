"""Provider-shaped input is inert JSON sent to real hooks, never executed.

All synthetic credentials are assembled at runtime. Failure output deliberately
contains only case names / static assertions, never credentials or payloads.
"""
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[4]
HOOK = ROOT / "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-pretooluse.py"
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"

CASES = [
    ("aws", "AWS access key ID format"),
    ("aws-session", "AWS access key ID format"),
    ("anthropic", "Anthropic API key format"),
    ("openai-project", "OpenAI project API key format"),
    ("openai-service", "OpenAI service account API key format"),
    ("openai-classic", "OpenAI classic API key format"),
    ("openai-admin", "OpenAI admin API key format"),
    *[("github-" + c, "GitHub token format") for c in "pousr"],
    ("github-pat", "GitHub fine-grained token format"),
    *[("slack-" + c, "Slack token format") for c in "abprs"],
    ("slack-app", "Slack token format"),
    ("slack-extended", "Slack token format"),
    ("jwt", "JWT format"),
    ("jwt-padded", "JWT format"),
    ("jwt-installation", "JWT format"),
]


def body(length, marker="", alphabet="aB3cD4eF5gH6jK7mN8pQ9rS2tU0vW1yZ"):
    return (marker + (alphabet * (length // len(alphabet) + 1)))[:length]


def synthetic(case, marker=""):
    if case.startswith("aws"):
        value = body(16, marker, "A1B2C3D4E5F6G7H8")
        return ("AS" if case == "aws-session" else "AK") + "IA" + value, value
    if case == "anthropic":
        value = body(95, marker)
        return "sk-" + "ant-" + value, value
    if case.startswith("openai"):
        prefix = {"openai-project": "proj-", "openai-service": "svcacct-", "openai-classic": "", "openai-admin": "admin-"}[case]
        value = body(48 if not prefix else 120, marker)
        return "sk-" + prefix + value, value
    if case.startswith("github"):
        fine = case == "github-pat"
        value = body(82 if fine else 36, marker)
        return (("github_" + "pat_") if fine else ("gh" + case[-1] + "_")) + value, value
    if case.startswith("slack"):
        value = body(48, marker)
        prefix = {"slack-app": "xapp-", "slack-extended": "xoxe-"}.get(case, "xox" + case[-1] + "-")
        return prefix + value, value
    value = body(24, marker)
    pad = "=" if case == "jwt-padded" else ""
    prefix = "ghs_" if case == "jwt-installation" else ""
    return prefix + ".".join(["ey" + "J" + value + pad, "ey" + "J" + body(36) + pad, body(32) + pad]), value


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    # No live HOME / ledger / credentials are accessed by either hook.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SECRET_READ_GUARD_LEDGER", str(tmp_path / "ledger.jsonl"))
    return tmp_path


def run_hook(payload, codex=False):
    argv = ([sys.executable, "-I", "-B", str(ADAPTER), "secret-read-guard"] if codex else
            [sys.executable, "-I", "-B", str(LAUNCHER), "--fail-closed", "--budget", "4", str(HOOK)])
    return subprocess.run(argv, input=json.dumps(payload), text=True,
                          capture_output=True, timeout=10)


def payload_for(surface, value, cwd):
    tool, ti, path = {
        "Bash": ("Bash", {"command": "printf '%s' '" + value + "'"}, "tool_input.command"),
        "Codex": ("Bash", {"command": "printf '%s' '" + value + "'"}, "tool_input.command"),
        "Monitor": ("Monitor", {"command": "echo '" + value + "'"}, "tool_input.command"),
        "Write": ("Write", {"file_path": "notes.txt", "content": value}, "tool_input.content"),
        "Edit": ("Edit", {"file_path": "notes.txt", "new_string": value}, "tool_input.new_string"),
        "MultiEdit": ("MultiEdit", {"edits": [{"new_string": value}]}, "tool_input.edits[0].new_string"),
        "mcp": ("mcp__x__y", {"arguments": [{"headers": {"token": value}}]},
                "tool_input.arguments[0].headers.token"),
        "key": ("mcp__x__y", {"arguments": {value: "clean"}}, "tool_input.arguments.<key:0>"),
        "unknown-key": ("mcp__x__y", {"arguments": {"private-field": value}}, "tool_input.arguments.<field:0>"),
        "Read": ("Read", {"file_path": value}, "tool_input.file_path"),
        "Grep": ("Grep", {"pattern": value}, "tool_input.pattern"),
    }[surface]
    return {"tool_name": tool, "tool_input": ti, "cwd": str(cwd)}, path


@pytest.mark.parametrize("case,format_name", CASES, ids=[c[0] for c in CASES])
@pytest.mark.parametrize("surface", ["Bash", "Write", "Edit", "mcp", "Codex"])
def test_required_value_denials(sandbox, case, format_name, surface):
    assert_denied(sandbox, case, format_name, surface)


def assert_denied(sandbox, case, format_name, surface):
    value, sensitive_body = synthetic(case)
    payload, field = payload_for(surface, value, sandbox)
    proc = run_hook(payload, codex=surface == "Codex")
    # Avoid pytest introspection printing locals that hold credentials.
    if value in proc.stdout + proc.stderr or sensitive_body in proc.stdout + proc.stderr:
        pytest.fail("hook output exposed synthetic credential", pytrace=False)
    result = json.loads(proc.stdout).get("hookSpecificOutput", {})
    if result.get("permissionDecision") != "deny":
        pytest.fail("expected deny, got allow", pytrace=False)
    reason = result.get("permissionDecisionReason", "")
    if not (format_name in reason and field in reason):
        pytest.fail("denial must name format and field path", pytrace=False)
    assert "~/.config/golems/*.env" in reason
    assert "( set -a; . <file>; set +a; <cmd> )" in reason
    assert "request_secret" in reason
    assert proc.returncode == (0 if surface == "Codex" else 2)
    assert proc.stderr == ""
    ledger = (sandbox / "ledger.jsonl").read_text()
    if value in ledger or sensitive_body in ledger:
        pytest.fail("ledger exposed synthetic credential", pytrace=False)
    assert json.loads(ledger.splitlines()[-1])["rule"] == "secret-value"


@pytest.mark.parametrize("case,format_name", CASES, ids=[c[0] for c in CASES])
@pytest.mark.parametrize("surface", ["Monitor", "MultiEdit", "key", "unknown-key", "Read", "Grep"])
def test_other_strings_and_dictionary_keys(sandbox, case, format_name, surface):
    assert_denied(sandbox, case, format_name, surface)


@pytest.mark.parametrize("case,format_name", CASES, ids=[c[0] for c in CASES])
@pytest.mark.parametrize("marker", ["EXAMPLE", "FAKE", "DUMMY", "PLACEHOLDER", "REDACTED", "repeated"])
def test_placeholder_bodies_allow(sandbox, case, format_name, marker):
    value, original = synthetic(case)
    fill = "X" * len(original) if marker == "repeated" else marker + "X" * (len(original) - len(marker))
    value = value.replace(original, fill)
    if case.startswith("jwt"):
        pad = "=" if case == "jwt-padded" else ""
        prefix = "ghs_" if case == "jwt-installation" else ""
        value = prefix + ".".join(["ey" + "J" + fill + pad, "ey" + "J" + fill + pad, fill + pad])
    proc = run_hook(payload_for("Write", value, sandbox)[0])
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {}


@pytest.mark.parametrize("text", [
    "the sk-ant- prefix; sk-proj- and sk-svcacct- prefixes; sk-; AKIA; ghp_; github_pat_; xoxb-",
    "aB23xY89", "f90e2767df53b8425a9689245a8bb1ac4f0b3d69",
    "01a28d61-15cb-7024-8d22-af21575c42f3",
    "VGhpcyBpcyBhIGJhc2U2NCBibG9iLCBub3QgYSBKV1Q=" * 5,
])
@pytest.mark.parametrize("surface", ["Write", "Codex"])
def test_non_secrets_allow(sandbox, text, surface):
    proc = run_hook(payload_for(surface, text, sandbox)[0], codex=surface == "Codex")
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {}


def test_placeholder_before_a_secret_does_not_hide_it(sandbox):
    placeholder = "sk-" + "ant-" + "EXAMPLE" + "X" * 90
    value, _ = synthetic("anthropic")
    proc = run_hook(payload_for("Write", placeholder + "\n" + value, sandbox)[0])
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_field_name_cannot_echo_the_unprefixed_body(sandbox):
    value, sensitive_body = synthetic("anthropic")
    proc = run_hook({"tool_name": "mcp__x__y", "tool_input": {sensitive_body: value}})
    if sensitive_body in proc.stdout + proc.stderr:
        pytest.fail("field path exposed synthetic credential body", pytrace=False)
    assert "tool_input.<field:0>" in proc.stdout


def test_large_write_scans_the_entire_content(sandbox):
    clean = "ordinary notes\n" * (2 * 1024 * 1024 // 15 + 1)
    clean = clean[:2 * 1024 * 1024]
    proc = run_hook(payload_for("Write", clean, sandbox)[0])
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {}
    value, _ = synthetic("anthropic")
    proc = run_hook(payload_for("Write", clean + value, sandbox)[0])
    assert proc.returncode == 2
    assert "Anthropic API key format in tool_input.content" in proc.stdout


def test_oversized_input_fails_closed(sandbox):
    proc = run_hook(payload_for("Write", "x" * (4 * 1024 * 1024 + 1), sandbox)[0])
    assert proc.returncode == 2
    assert "payload exceeds inspection limit" in proc.stdout


def test_large_base64_blob_with_many_header_prefixes_is_not_a_jwt(sandbox):
    proc = run_hook(payload_for("Write", "ey" + "J" + ("ey" + "J") * 699050, sandbox)[0])
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {}
