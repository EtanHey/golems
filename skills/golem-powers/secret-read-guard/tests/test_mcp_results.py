"""Real PostToolUse subprocesses; fixtures never print synthetic values."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from test_secret_values import CASES, synthetic

ROOT = Path(__file__).resolve().parents[4]
HOOK = ROOT / "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-posttooluse.py"
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"
CAP = 4 * 1024 * 1024


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SECRET_READ_GUARD_LEDGER", str(tmp_path / "ledger.jsonl"))
    return tmp_path


def envelope(response, tool="mcp__web__fetch"):
    return {"hook_event_name": "PostToolUse", "tool_name": tool,
            "tool_input": {"url": "https://example.test"},
            "tool_response": response, "tool_use_id": "toolu_synthetic"}


def run(payload, codex=False, failure_entry=False):
    # The override points the same tests at the actual master tree for RED.
    root = Path(os.environ.get("MCP_RESULT_TEST_ROOT", ROOT))
    target = root / HOOK.relative_to(ROOT)
    if failure_entry:
        target = target.with_name("secret-read-guard-posttoolusefailure.py")
    argv = (["sh", str(root / "scripts/hooks/codex-gate.sh"), "secret-result-guard",
             sys.executable, "codex-policy-hook.py"] if codex else
            [sys.executable, "-I", "-B", str(root / LAUNCHER.relative_to(ROOT)), str(target)])
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    proc = subprocess.run(argv, input=raw.encode(), capture_output=True, timeout=6)
    # Preserve line endings for exact comparisons of the empty answer.
    proc.stdout, proc.stderr = proc.stdout.decode(), proc.stderr.decode()
    return proc, raw


def rows(sandbox):
    ledger = sandbox / "ledger.jsonl"
    return [json.loads(line) for line in ledger.read_text().splitlines()] if ledger.exists() else []


def assert_detected(proc, sandbox, value, kind, event="PostToolUse", tool="mcp__web__fetch"):
    ledger = (sandbox / "ledger.jsonl").read_text() if (sandbox / "ledger.jsonl").exists() else ""
    if value in proc.stdout + proc.stderr + ledger or "private_result_marker" in proc.stdout + proc.stderr + ledger:
        pytest.fail("output or ledger exposed response text", pytrace=False)
    if kind not in proc.stdout:
        pytest.fail("expected format-only PostToolUse warning; absent on master", pytrace=False)
    assert proc.returncode == 0
    assert proc.stderr == ""
    output = json.loads(proc.stdout)
    assert set(output) == {"hookSpecificOutput"}
    assert set(output["hookSpecificOutput"]) == {"hookEventName", "additionalContext"}
    assert output["hookSpecificOutput"]["hookEventName"] == event
    assert "do not reuse or repeat it; tell the lead so the owner can rotate it" in proc.stdout
    detected = [row for row in rows(sandbox) if row["rule"] == "mcp-result-value"]
    assert len(detected) == 1
    assert set(detected[0]) == {"ts", "tool", "kind", "input_sha256", "rule"}
    assert detected[0]["kind"] == kind
    assert detected[0]["tool"] == tool
    assert (sandbox / "ledger.jsonl").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("launcher", ["claude", "codex", "claude-failure"])
@pytest.mark.parametrize("event_case", ["missing", "after-cap", "invalid"])
def test_unconfirmed_event_retains_detection(sandbox, launcher, event_case):
    failure = launcher == "claude-failure"
    event = "PostToolUseFailure" if failure else "PostToolUse"
    value, _ = synthetic("anthropic")
    result = "private_result_marker " + value
    if event_case == "after-cap":
        result += " " + "z" * CAP
    payload = {"tool_name": "mcp__web__fetch", "error" if failure else "tool_response": result}
    if event_case != "missing":
        payload["hook_event_name"] = event if event_case == "after-cap" else "OtherEvent"
    proc, raw = run(payload, codex=launcher == "codex", failure_entry=failure)
    assert_detected(proc, sandbox, value, "Anthropic API key format", event=event)
    entries = rows(sandbox)
    assert [r["rule"] for r in entries] == ["parse-error", "mcp-result-value"]
    assert all(r["input_sha256"] == hashlib.sha256(raw.encode()[:CAP]).hexdigest() for r in entries)


def test_failure_launcher_prefers_recognized_event(sandbox):
    value, _ = synthetic("anthropic")
    proc, _ = run(envelope(value), failure_entry=True)
    assert_detected(proc, sandbox, value, "Anthropic API key format", event="PostToolUse")
    assert [r["rule"] for r in rows(sandbox)] == ["mcp-result-value"]


@pytest.mark.parametrize("error_shape", ["text", "serialized-result", "structured-result", "oversized"])
def test_claude_failure_error_result(sandbox, error_shape):
    value, _ = synthetic("anthropic")
    result = {"isError": True, "content": [{"type": "text", "text": "invalid key " + value}]}
    error = {"text": result["content"][0]["text"], "serialized-result": json.dumps(result),
             "structured-result": result, "oversized": "invalid key " + value + " " + "z" * CAP}[error_shape]
    payload = {"hook_event_name": "PostToolUseFailure", "tool_name": "mcp__web__fetch", "error": error}
    proc, raw = run(payload)
    assert_detected(proc, sandbox, value, "Anthropic API key format", event="PostToolUseFailure")
    expected = {"mcp-result-value", "parse-error"} if error_shape == "oversized" else {"mcp-result-value"}
    assert {r["rule"] for r in rows(sandbox)} == expected
    assert all(r["input_sha256"] == hashlib.sha256(raw.encode()[:CAP]).hexdigest() for r in rows(sandbox))
    # Exercise the distinct Claude manifest entry as well as the shared script.
    wrapped, _ = run(payload, failure_entry=True)
    if wrapped.returncode != 0 or wrapped.stderr or wrapped.stdout != proc.stdout:
        pytest.fail("Claude failure-event entry must emit the same context-only warning", pytrace=False)


@pytest.mark.parametrize("codex", [False, True])
@pytest.mark.parametrize("unconfirmed", ["space", "long", "after-cap"])
def test_unconfirmed_tool_retains_detection(sandbox, codex, unconfirmed):
    value, _ = synthetic("anthropic")
    tool = "mcp__web__fetch with space" if unconfirmed == "space" else "mcp__web__" + "x" * 257
    payload = envelope(value, tool)
    if unconfirmed == "after-cap":
        payload = {"hook_event_name": "PostToolUse", "tool_response": value + " " + "z" * CAP,
                   "tool_name": "mcp__web__fetch"}
    proc, raw = run(payload, codex)
    assert_detected(proc, sandbox, value, "Anthropic API key format", tool="<unknown MCP tool>")
    assert {r["rule"] for r in rows(sandbox)} == {"mcp-result-value", "parse-error"}
    assert all(r["input_sha256"] == hashlib.sha256(raw.encode()[:CAP]).hexdigest() for r in rows(sandbox))


@pytest.mark.parametrize("case,kind", CASES, ids=[c[0] for c in CASES])
def test_detect_each_format(sandbox, case, kind):
    value, _ = synthetic(case)
    proc, raw = run(envelope({"content": [{"type": "text", "text": "private_result_marker " + value}]}))
    assert_detected(proc, sandbox, value, kind)
    assert rows(sandbox)[0]["input_sha256"] == hashlib.sha256(raw.encode()).hexdigest()


@pytest.mark.parametrize("codex", [False, True])
def test_nested_json_string(sandbox, codex):
    value, _ = synthetic("anthropic")
    # Extra JSON escaping ensures this owes decoding, not a raw regex match.
    inner = json.dumps({"private_result_marker": value}).replace("sk-", "\\u0073k-")
    proc, _ = run(envelope({"content": [{"type": "text", "text": inner}]}), codex)
    assert_detected(proc, sandbox, value, "Anthropic API key format")


@pytest.mark.parametrize("response", ["clean result", {"content": [{"type": "text", "text": "no keys"}]},
                                      "sk-" + "ant-" + "EXAMPLE" + "X" * 80])
def test_clean_and_placeholder(sandbox, response):
    proc, _ = run(envelope(response))
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert proc.stdout == "{}\n"
    assert rows(sandbox) == []


def test_only_mcp_response_is_scanned(sandbox):
    value, _ = synthetic("anthropic")
    for tool in ["Bash", "Read", "not_mcp__web__fetch"]:
        proc, _ = run(envelope(value, tool))
        assert proc.stdout == "{}\n"
    payload = envelope("clean")
    payload["tool_input"] = {"private_result_marker": value}
    proc, _ = run(payload)
    assert proc.stdout == "{}\n"
    assert rows(sandbox) == []


def test_response_keys_never_echo(sandbox):
    value, _ = synthetic("anthropic")
    proc, _ = run(envelope({"private_result_marker": {value: "clean"}}))
    assert_detected(proc, sandbox, value, "Anthropic API key format")


def test_tool_name_is_masked(sandbox):
    value, _ = synthetic("anthropic")
    proc, _ = run(envelope(value, "mcp__" + value + "__fetch"))
    ledger = (sandbox / "ledger.jsonl").read_text()
    if value in proc.stdout + proc.stderr + ledger:
        pytest.fail("tool name exposed synthetic credential", pytrace=False)
    assert "<redacted>" in proc.stdout
    assert rows(sandbox)[0]["tool"].startswith("mcp__<redacted>")


def test_oversized_prefix_is_scanned_and_tail_is_out_of_scope(sandbox):
    value, _ = synthetic("anthropic")
    proc, raw = run(envelope(value + " " + "z" * (CAP + 4096)))
    assert_detected(proc, sandbox, value, "Anthropic API key format")
    assert {r["rule"] for r in rows(sandbox)} == {"mcp-result-value", "parse-error"}
    assert all(r["input_sha256"] == hashlib.sha256(raw.encode()[:CAP]).hexdigest() for r in rows(sandbox))


def test_oversized_tail_is_not_scanned(sandbox):
    value, _ = synthetic("anthropic")
    proc, _ = run(envelope("z" * (CAP + 4096) + " " + value))
    assert proc.stdout == "{}\n"
    assert [r["rule"] for r in rows(sandbox)] == ["parse-error"]


def test_cap_through_utf8_preserves_prefix_detection(sandbox):
    value, _ = synthetic("anthropic")
    raw = json.dumps(envelope(value + " "), ensure_ascii=False)
    start = raw.index('"tool_response": ') + len('"tool_response": ')
    # Rebuild the envelope so the first byte of a multi-byte codepoint lands
    # at the final inspected byte, after the key in the same string.
    prefix = raw[:start] + json.dumps(value + " ")[:-1]
    raw = prefix + "z" * (CAP - len(prefix.encode()) - 1) + "é" + '"}'
    proc, _ = run(raw)
    assert_detected(proc, sandbox, value, "Anthropic API key format")
    assert {r["rule"] for r in rows(sandbox)} == {"mcp-result-value", "parse-error"}


def test_existing_ledger_mode_is_restricted(sandbox):
    target = sandbox / "ledger.jsonl"
    target.touch(mode=0o644)
    value, _ = synthetic("anthropic")
    proc, _ = run(envelope(value))
    assert_detected(proc, sandbox, value, "Anthropic API key format")


@pytest.mark.parametrize("raw", ['{"tool_name":"mcp__web__fetch","tool_response":', "{broken", "[]",
                                 json.dumps(envelope([[["x"]]]))[:-1]])
def test_malformed_is_value_free_and_fail_open(sandbox, raw):
    proc, _ = run(raw)
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert proc.stdout == "{}\n"
    assert [r["rule"] for r in rows(sandbox)] == ["parse-error"]


@pytest.mark.parametrize("response", ["[" * 65 + "0" + "]" * 65, [0] * 100001])
def test_depth_and_node_caps(sandbox, response):
    proc, _ = run(envelope(response))
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert proc.stdout == "{}\n"
    assert [r["rule"] for r in rows(sandbox)] == ["parse-error"]


def test_ledger_symlink_never_followed(sandbox):
    victim = sandbox / "victim"
    victim.write_text("unchanged")
    (sandbox / "ledger.jsonl").symlink_to(victim)
    value, _ = synthetic("anthropic")
    proc, _ = run(envelope(value))
    assert proc.returncode == 0
    assert "Anthropic API key format" in proc.stdout
    assert victim.read_text() == "unchanged"


@pytest.mark.parametrize("codex", [False, True])
def test_four_mib_timing(sandbox, codex):
    raw = json.dumps(envelope(""))
    raw = json.dumps(envelope("z" * (CAP - len(raw.encode()))))
    assert len(raw.encode()) == CAP
    started = time.monotonic()
    proc, _ = run(raw, codex)
    elapsed = time.monotonic() - started
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert proc.stdout == "{}\n"
    assert rows(sandbox) == []
    assert elapsed < 4
    print(f"4 MiB {'Codex' if codex else 'Claude launcher'} hook subprocess: {elapsed:.3f}s")
