"""Round-one regressions. Runtime-only synthetic values; never dump payloads."""
import importlib.util
import io
import json
import runpy
import subprocess
import sys
import time
import tracemalloc
from contextlib import redirect_stdout

import pytest

from test_secret_values import ROOT, HOOK, body, payload_for, run_hook, sandbox, synthetic


def scanner():
    spec = importlib.util.spec_from_file_location("round1_values", ROOT / "skills/golem-powers/_shared/secret_values.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def walk(module, value):
    fn = getattr(module, "find_input_value_kind", None) or module.find_input_secret
    return fn(value)


def check_denied(proc, value=None, snippet=None):
    output = proc.stdout + proc.stderr
    if value and value in output:
        pytest.fail("denial exposed synthetic value", pytrace=False)
    if json.loads(proc.stdout).get("hookSpecificOutput", {}).get("permissionDecision") != "deny":
        pytest.fail("expected denial", pytrace=False)
    if snippet and snippet.lower() not in output.lower():
        pytest.fail("missing fixed refusal advice", pytrace=False)


@pytest.mark.parametrize("suffix", ["EXAMPLE", "-EXAMPLE", "example", "-example"])
def test_marker_suffix_is_not_placeholder(sandbox, suffix):
    value = synthetic("anthropic")[0] + suffix
    check_denied(run_hook(payload_for("Write", value, sandbox)[0]), value)


def test_lowercase_marker_is_not_placeholder(sandbox):
    value = "sk-" + "ant-" + "example" * 10
    check_denied(run_hook(payload_for("Write", value, sandbox)[0]), value)


def test_dominant_character_is_not_whole_placeholder(sandbox):
    value = "sk-" + "ant-" + "X" * 90 + body(10)
    check_denied(run_hook(payload_for("Write", value, sandbox)[0]), value)


@pytest.mark.parametrize("surface", ["Read", "Grep", "Bash"])
def test_path_denial_masks_placeholder_shaped_values(sandbox, surface):
    # Placeholder-shaped input reaches the path checker; even its reason must mask.
    value = "sk-" + "ant-" + "X" * 50
    path = str(sandbox / (value + ".env"))
    ti = {"Read": {"file_path": path}, "Grep": {"path": path, "output_mode": "content"},
          "Bash": {"command": "cat '" + path + "'"}}[surface]
    (sandbox / (value + ".env")).write_text("standin")
    check_denied(run_hook({"tool_name": surface, "tool_input": ti, "cwd": str(sandbox)}), value)


def test_codex_original_cwd_is_scanned(sandbox):
    value = synthetic("anthropic")[0]
    p = {"tool_name": "Bash", "cwd": str(sandbox), "tool_input": {"command": "true", "cwd": value}}
    check_denied(run_hook(p, codex=True), value, "tool_input.cwd")


def test_codex_missing_cwd_is_fixed_text(sandbox):
    path = str(sandbox / "never-echo-this-directory")
    proc = run_hook({"tool_name": "Bash", "cwd": path, "tool_input": {"command": "true"}}, codex=True)
    check_denied(proc)
    assert "never-echo-this-directory" not in proc.stdout


def test_deep_wide_input_has_bounded_allocations():
    module = scanner()
    tree = {str(i): "ok" for i in range(5000)}
    for _ in range(240):
        tree = {"ordinary": tree}
    tracemalloc.start()
    start = time.monotonic()
    try:
        result = walk(module, tree)
    except ValueError:
        result = "bounded"
    elapsed = time.monotonic() - start
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 3 * 1024 * 1024
    assert elapsed < 1.0
    assert result == "bounded"


def test_depth_3000_refused_by_bound(sandbox):
    raw = '{"tool_name":"Write","tool_input":{"content":' + '[' * 3000 + '"ok"' + ']' * 3000 + '}}'
    # Exercise main with a real byte stream, before json's recursion ceiling.
    namespace = runpy.run_path(str(HOOK))
    old = sys.stdin
    output = io.StringIO()
    try:
        sys.stdin = io.TextIOWrapper(io.BytesIO(raw.encode()))
        with redirect_stdout(output):
            code = namespace["main"]()
    finally:
        sys.stdin = old
    assert code == 2
    assert "depth" in output.getvalue().lower()
    assert "RecursionError" not in output.getvalue()
    assert "split the content" in output.getvalue().lower()


def test_node_count_refused(sandbox):
    check_denied(run_hook({"tool_name": "Write", "tool_input": {"content": [0] * 100001}}), snippet="node limit")


def test_utf8_byte_limit_and_content_advice(sandbox):
    # 2.75 Mi characters, 5.5 MiB, with no ASCII escaping in transport.
    import subprocess
    proc = subprocess.run([sys.executable, "-I", "-B", str(HOOK)],
                          input=json.dumps(payload_for("Write", "é" * (2750 * 1024), sandbox)[0], ensure_ascii=False),
                          text=True, capture_output=True, timeout=4)
    check_denied(proc, snippet="split the content")


SCAN_SIZES = (80 * 1024, 1024 * 1024)
SCAN_SCRIPT = """
import importlib.util, json, sys, time, timeit

spec = importlib.util.spec_from_file_location("v", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

def measure(text):
    return min(timeit.repeat(lambda: list(module.scan_formats(text)),
                             timer=time.process_time_ns, repeat=3, number=1))

print(json.dumps([measure(text) for text in json.load(sys.stdin)]))
"""


def assert_scan_growth(small_ns, large_ns):
    # Allow 3x the cost per byte. Quadratic growth would raise it by 12.8x.
    small, large = SCAN_SIZES
    assert 0 < large_ns * small <= 3 * small_ns * large


def test_slow_linear_scan_passes():
    assert_scan_growth(20_000_000, 256_000_000)


def test_fast_quadratic_scan_fails():
    with pytest.raises(AssertionError):
        assert_scan_growth(100_000, 16_384_000)


@pytest.mark.parametrize("provider", ["aws", "anthropic", "openai-project", "openai-service", "openai-classic", "github-p", "github-pat", "slack-b", "jwt"])
def test_provider_adversarial_linear_time(provider):
    module = scanner()
    prefixes = {"aws": "AK" + "IA", "anthropic": "sk-" + "ant-", "openai-project": "sk-" + "proj-",
                "openai-service": "sk-" + "svcacct-", "openai-classic": "sk-", "github-p": "gh" + "p_",
                "github-pat": "github_" + "pat_", "slack-b": "xox" + "b-", "jwt": "ey" + "J"}
    unit = prefixes[provider]
    suffix = {"github-pat": "-", "slack-b": "_"}.get(provider, "!")
    texts = [(unit * (size // len(unit) + 1))[:size] + suffix for size in SCAN_SIZES]
    try:
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", SCAN_SCRIPT, module.__file__],
                              input=json.dumps(texts), text=True, capture_output=True, timeout=6)
    except subprocess.TimeoutExpired:
        pytest.fail("format scan exceeded bounded deadline", pytrace=False)
    assert proc.returncode == 0, proc.stderr
    assert_scan_growth(*json.loads(proc.stdout))


def test_classic_openai_left_boundary(sandbox):
    value = "task-" + body(48, alphabet="a1b2c3d4e5f6")
    proc = run_hook(payload_for("Write", value, sandbox)[0])
    assert json.loads(proc.stdout) == {}


@pytest.mark.parametrize("provider,separator", [("github-pat", "-"), ("slack-b", "_")])
def test_provider_body_and_boundary_agree(sandbox, provider, separator):
    value = synthetic(provider)[0] + separator
    check_denied(run_hook(payload_for("Write", value, sandbox)[0]), value[:-1])


def test_classification_names_do_not_taint_diagnostics():
    source = (ROOT / "skills/golem-powers/_shared/secret_values.py").read_text()
    hook = HOOK.read_text()
    assert "def find_value_kind(" in source
    assert "def input_value_reason(" in source
    assert "input_secret_reason" not in hook
    assert "find_secret(" not in source


def test_secret_card_advice_omits_value(sandbox):
    value = synthetic("anthropic")[0]
    check_denied(run_hook(payload_for("Write", value, sandbox)[0]), value, "without its `value` field")
