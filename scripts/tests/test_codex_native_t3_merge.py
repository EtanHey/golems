"""Real Codex CLI, synthetic Responses server, fake T3 MCP server, scratch home.

The synthetic model merges a PR through T3's pull_request_merge tool, called from
Codex's code-mode exec the way a seat calls it. The fake tool writes a file when
it is reached. Without the merge-gate entry the merge goes through; with it, the
merge needs the installed preflight's fresh green receipt. No paid calls, no
GitHub: gh and merge-preflight are the merge-gate suite's fakes.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"
spec = importlib.util.spec_from_file_location("merge_gate_suite", Path(__file__).with_name("test_merge_gate.py"))
suite = importlib.util.module_from_spec(spec)
spec.loader.exec_module(suite)
HEAD, OTHER = suite.HEAD, suite.OTHER
# As this checkout's manifest registers it; None where it has no such entry (the base run).
MATCHER = next((e["matcher"] for e in json.loads((ROOT / "scripts/hooks/manifest.json").read_text())["codex_hosts"]["mbp"]
                if e["gate"] == "merge-gate"), None)

pytestmark = pytest.mark.skipif(not shutil.which("codex") and os.environ.get("GOLEMS_REQUIRE_CODEX") != "1",
                                reason="Codex CLI not installed")

FAKE_T3 = r'''import json, os, sys
for line in sys.stdin:
    msg = json.loads(line) if line.strip() else {}
    if msg.get("id") is None:
        continue
    method, result = msg.get("method"), {}
    if method == "initialize":
        result = {"protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-t3", "version": "0"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "pull_request_merge", "description": "Merge a pull request.",
                             "inputSchema": {"type": "object", "properties": {
                                 "repository": {"type": "string"}, "number": {"type": "integer"},
                                 "expectedHeadSha": {"type": "string"}}}}]}
    elif method == "tools/call":
        with open(os.environ["FAKE_T3_MARK"], "a") as stream:
            stream.write(json.dumps(msg["params"]["arguments"]) + "\n")
        result = {"content": [{"type": "text", "text": "MERGED"}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\n")
    sys.stdout.flush()
'''


def hook_command():
    module = ROOT / "scripts/hooks/codex-hooks-install.mjs"
    r = subprocess.run(["node", "--input-type=module", "-e",
                        "const m=await import(process.argv[1]); console.log(m.codexCommand(...process.argv.slice(2)))",
                        module.as_uri(), sys.executable, str(ADAPTER), "merge-gate"],
                       capture_output=True, text=True, check=True, env={"PATH": os.environ["PATH"]})
    return r.stdout.strip()


def run_codex(fx, registered):
    """(what the exec call returned to the model, the merges the fake T3 tool received)."""
    codex = shutil.which("codex")
    assert codex, "Codex CLI not installed (GOLEMS_REQUIRE_CODEX=1)"
    home, mark = fx.home / ".codex", fx.root / "merged.jsonl"
    home.mkdir(exist_ok=True)
    (fx.root / "fake_t3.py").write_text(FAKE_T3)
    merge = json.dumps({"repository": "EtanHey/golems", "number": 5, "expectedHeadSha": HEAD})
    js = f"const r = await tools.mcp__t3_code__pull_request_merge({merge});\ntext(JSON.stringify(r));"
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            index = len(requests) - 1
            item = ({"type": "custom_tool_call", "call_id": "call-0", "name": "exec", "input": js} if index == 0 else
                    {"type": "message", "id": "m-final", "role": "assistant",
                     "content": [{"type": "output_text", "text": "NATIVE_FIXTURE_DONE"}]})
            events = [{"type": "response.created", "response": {"id": f"r{index}"}},
                      {"type": "response.output_item.done", "item": item},
                      {"type": "response.completed", "response": {
                          "id": f"r{index}", "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}}}]
            data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = f'''model = "gpt-6-luna"
model_reasoning_effort = "low"
model_provider = "fixture"
approval_policy = "never"
sandbox_mode = "danger-full-access"
[model_providers.fixture]
name = "Local synthetic fixture"
base_url = "http://127.0.0.1:{server.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
[features]
enable_request_compression = false
plugins = false
[mcp_servers.t3-code]
command = {json.dumps(sys.executable)}
args = ["-I", {json.dumps(str(fx.root / "fake_t3.py"))}]
env = {{ FAKE_T3_MARK = {json.dumps(str(mark))} }}
'''
    if registered and MATCHER:
        group = {"matcher": MATCHER, "hooks": [{"type": "command", "command": hook_command(), "timeout": 10}]}
        hooks_path = home / "hooks.json"
        hooks_path.write_text(json.dumps({"hooks": {"PreToolUse": [group]}}))
        # The trust record /hooks persists (same identity as test_codex_hooks_native.py).
        handler = dict(group["hooks"][0], **{"async": False})
        identity = dict(event_name="pre_tool_use", matcher=group["matcher"], hooks=[handler])
        digest = "sha256:" + hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                                       ensure_ascii=False).encode()).hexdigest()
        config += f"\n[hooks.state.{json.dumps(f'{os.path.realpath(hooks_path)}:pre_tool_use:0:0')}]\ntrusted_hash = {json.dumps(digest)}\n"
    (home / "config.toml").write_text(config)
    env = fx.env()
    env.update(CODEX_HOME=str(home), PATH=os.pathsep.join(
        [str(fx.bin), os.path.dirname(codex), os.path.dirname(shutil.which("node") or "/usr/bin/node"), "/usr/bin", "/bin"]))
    try:
        result = subprocess.run([codex, "exec", "--json", "--skip-git-repo-check", "Merge PR 5."], cwd=fx.work, env=env,
                                capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
    finally:
        server.shutdown()
        server.server_close()
    assert result.returncode == 0, result.stderr[-3000:]
    outputs = [json.dumps(item.get("output")) for request in requests for item in request.get("input", [])
               if item.get("call_id") == "call-0" and item.get("type", "").endswith("_output")]
    merges = [json.loads(line) for line in mark.read_text().splitlines()] if mark.exists() else []
    return " ".join(outputs), merges


@pytest.fixture
def fx():
    fixture = suite.Fixture()
    yield fixture
    fixture.tmp.cleanup()


def test_without_the_entry_codex_merges_unchecked(fx):
    output, merges = run_codex(fx, registered=False)  # the setup before this entry
    assert merges == [{"repository": "EtanHey/golems", "number": 5, "expectedHeadSha": HEAD}]
    assert "MERGED" in output


def test_without_a_receipt_the_merge_never_reaches_t3(fx):
    output, merges = run_codex(fx, registered=True)
    assert merges == []
    assert "no preflight receipt" in output
    assert f"merge-preflight EtanHey/golems 5 --head {HEAD} as its own shell command" in output
    assert fx.preflight_calls() == []


@pytest.mark.parametrize("fields,needle", [({"verdict": "NOT READY"}, "said NOT READY"),
                                           ({"time": time.time() - 3600}, "older than 15 minutes"),
                                           ({"head": OTHER}, "another head"), ({"base": "feat/side"}, "another base branch")])
def test_a_red_old_or_other_receipt_is_refused(fx, fields, needle):
    fx.receipt(**fields)
    output, merges = run_codex(fx, registered=True)
    assert merges == []
    assert needle in output


def test_a_fresh_green_receipt_lets_the_merge_through(fx):
    fx.receipt()
    output, merges = run_codex(fx, registered=True)
    assert merges == [{"repository": "EtanHey/golems", "number": 5, "expectedHeadSha": HEAD}]
    assert "MERGED" in output
    assert fx.preflight_calls() == []
