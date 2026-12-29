"""Real Codex CLI, synthetic local Responses server, scratch HOME; no paid calls.

A client installs release A and approves its Codex hooks the way /hooks does.
Then release B is installed into another folder and `current` moves to it. The
approvals must still match, so the guard still refuses a force-push.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from node_home import node_path, real_node
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading

import pytest

ROOT = Path(__file__).resolve().parents[2]
GIT_DENIAL = "Blocked: this git command can destroy work (force-push)"
BUILD = """
const { buildRelease, shipped } = await import(process.argv[1]);
const { cpSync, mkdirSync } = await import('node:fs');
const { execFileSync } = await import('node:child_process');
const path = await import('node:path');
const [, , repo, candidate, out] = process.argv;
const files = execFileSync('git', ['-C', repo, 'ls-files', '-z'], { encoding: 'utf8' }).split('\\0').filter(f => shipped(f) || f === 'package.json');
for (const file of files) {
  mkdirSync(path.dirname(path.join(candidate, file)), { recursive: true });
  cpSync(path.join(repo, file), path.join(candidate, file), { recursive: true, filter: p => !p.includes('__pycache__') });
}
for (const args of [['init', '-q'], ['add', '.'], ['-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost', '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', 'release fixture']])
  execFileSync('git', ['-C', candidate, ...args]);
console.log(buildRelease({ repo: candidate, out }).tarball);
"""

pytestmark = pytest.mark.skipif(not shutil.which("codex") and os.environ.get("GOLEMS_REQUIRE_CODEX") != "1",
                                reason="Codex CLI not installed")


def snake(event):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def approve(codex_home):
    """The approval records /hooks persists for every golems entry in hooks.json."""
    at = os.path.realpath(codex_home / "hooks.json")
    records = ""
    for event, groups in json.loads((codex_home / "hooks.json").read_text())["hooks"].items():
        for g, group in enumerate(groups):
            handler = dict(group["hooks"][0], **{"async": False})
            identity = dict(event_name=snake(event), matcher=group["matcher"], hooks=[handler])
            digest = "sha256:" + hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                                           ensure_ascii=False).encode()).hexdigest()
            records += f"\n[hooks.state.{json.dumps(f'{at}:{snake(event)}:{g}:0')}]\ntrusted_hash = {json.dumps(digest)}\n"
    return records


@pytest.fixture(scope="module")
def tarball():
    (ROOT / "docs.local").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "docs.local") as scratch:
        env = {"PATH": node_path(), "HOME": scratch}
        out = subprocess.run(["node", "--input-type=module", "-e", BUILD, (ROOT / "scripts/release/build-release.mjs").as_uri(),
                              str(ROOT), str(Path(scratch) / "candidate"), str(Path(scratch) / "assets")],
                             capture_output=True, text=True, env=env, check=True)
        yield Path(out.stdout.strip().splitlines()[-1])


class Client:
    def __init__(self, base, tarball):
        self.base, self.home = base, base / "home"
        self.prefix, self.codex_home = self.home / ".golems", self.home / ".codex"
        self.bin = base / "bin"
        for d in (self.prefix / "releases", self.codex_home, self.bin, base / "workspace"):
            d.mkdir(parents=True)
        for name in ("node", "python3", "sh"):
            (self.bin / name).symlink_to(real_node() if name == "node" else shutil.which(name))
        git = base / "fake-git" / "git"
        git.parent.mkdir()
        git.write_text("#!/bin/sh\nprintf FAKE_GIT_EXECUTED\n")
        git.chmod(0o700)
        self.tarball = tarball

    def install(self, name):
        """Unpack a release into its own folder, move `current`, install its client hooks."""
        folder = self.prefix / "releases" / name
        folder.mkdir()
        subprocess.run(["tar", "-xzf", str(self.tarball), "-C", str(folder)], check=True)
        link = self.prefix / "current"
        if link.is_symlink():
            link.unlink()
        link.symlink_to(f"releases/{name}")
        return self.installer(folder, "--apply")

    def installer(self, folder, *args):
        env = {"HOME": str(self.home), "CODEX_HOME": str(self.codex_home), "PATH": str(self.bin),
               "TMP_BLOCK_LEDGER": str(self.base / "ledger.jsonl")}
        r = subprocess.run(["node", str(folder / "scripts/hooks/install-hooks.mjs"), "--host", "client",  # node-home: restricted bin links the resolved runtime
                            "--source", str(self.prefix / "current"), *args], capture_output=True, text=True, env=env)
        return r.returncode, r.stdout + r.stderr

    def force_push(self):
        """What the exec call returned for `git push --force` (fake git)."""
        requests = []
        command = {"cmd": "git push --force origin main", "workdir": str(self.base / "workspace"),
                   "login": False, "yield_time_ms": 30000}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                index = len(requests) - 1
                item = ({"type": "function_call", "call_id": "call-0", "name": "exec_command",
                         "arguments": json.dumps(command)} if index == 0 else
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
        config = self.codex_home / "config.toml"
        text = config.read_text()
        config.write_text(re.sub(r'base_url = "http://127\.0\.0\.1:\d+/v1"', f'base_url = "http://127.0.0.1:{server.server_port}/v1"', text))
        codex = shutil.which("codex")
        env = {"HOME": str(self.home), "CODEX_HOME": str(self.codex_home),
               "PATH": os.pathsep.join([os.path.dirname(codex), "/usr/bin", "/bin"])}
        try:
            result = subprocess.run([codex, "exec", "--json", "--skip-git-repo-check", "Push."], cwd=self.base / "workspace",
                                    env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        finally:
            server.shutdown()
            server.server_close()
        assert result.returncode == 0, result.stderr[-3000:]
        return " ".join(str(item.get("output")) for request in requests for item in request.get("input", [])
                        if item.get("call_id") == "call-0" and item.get("type", "").endswith("_output"))

    def write_config(self):
        (self.codex_home / "config.toml").write_text(f'''model = "fixture-model"
model_reasoning_effort = "low"
model_provider = "fixture"
approval_policy = "never"
sandbox_mode = "danger-full-access"
[model_providers.fixture]
name = "Local synthetic fixture"
base_url = "http://127.0.0.1:1/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
[features]
enable_request_compression = false
plugins = false
[features.code_mode]
enabled = false
[shell_environment_policy]
ignore_default_excludes = false
[shell_environment_policy.set]
PATH = {json.dumps(str(self.base / "fake-git") + ":/usr/bin:/bin")}
''')


def test_a_release_install_keeps_the_approved_guards_on(tarball):
    (ROOT / "docs.local").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "docs.local") as scratch:
        client = Client(Path(scratch), tarball)
        client.write_config()
        status, out = client.install("2026.01.01-aaaaaaa")
        assert status == 0, out
        config = client.codex_home / "config.toml"
        config.write_text(config.read_text() + approve(client.codex_home))
        assert GIT_DENIAL in client.force_push()  # approved release A: the guard refuses
        status, out = client.installer(client.prefix / "current", "--status")
        assert "trust=present-unverified" in out, out
        assert "outdated" not in out, out

        status, out = client.install("2026.01.02-bbbbbbb")
        assert status == 0, out
        output = client.force_push()
        assert "FAKE_GIT_EXECUTED" not in output, "Codex skipped the guard after release B"
        assert GIT_DENIAL in output
        status, out = client.installer(client.prefix / "current", "--status")
        assert "trust=present-unverified" in out and "outdated" not in out, out


def installer_hash(event, matcher, handler):
    """The approval hash the installer's status computes, as Codex must accept it."""
    script = ("const m = await import(process.argv[1]); const [event, matcher, handler] = JSON.parse(process.argv[2]);"
              "console.log(m.codexHookHash(event, matcher, handler))")
    r = subprocess.run(["node", "--input-type=module", "-e", script, (ROOT / "scripts/hooks/codex-hooks-install.mjs").as_uri(),
                        json.dumps([event, matcher, handler])], capture_output=True, text=True, check=True,
                       env={"PATH": os.environ["PATH"]})
    return r.stdout.strip()


def test_codex_accepts_the_installer_hash_for_a_bare_handler(tarball):
    """No matcher, status text or timeout: Codex fills in its own defaults before hashing."""
    (ROOT / "docs.local").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "docs.local") as scratch:
        client = Client(Path(scratch), tarball)
        client.write_config()
        status, out = client.install("2026.01.01-aaaaaaa")
        assert status == 0, out
        hooks_path = client.codex_home / "hooks.json"
        guard = next(g["hooks"][0] for g in json.loads(hooks_path.read_text())["hooks"]["PreToolUse"]
                     if "'git-guardian'" in g["hooks"][0]["command"])
        handler = {"type": "command", "command": guard["command"]}
        hooks_path.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [handler]}]}}))
        key = f"{os.path.realpath(hooks_path)}:pre_tool_use:0:0"
        config = client.codex_home / "config.toml"
        config.write_text(config.read_text() + f"\n[hooks.state.{json.dumps(key)}]\n"
                          f"trusted_hash = {json.dumps(installer_hash('PreToolUse', None, handler))}\n")
        output = client.force_push()
        assert "FAKE_GIT_EXECUTED" not in output, "Codex did not accept the installer's hash"
        assert GIT_DENIAL in output
