"""masked-read.py prints structure, never a value. Invented tokens only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[4]
READER = ROOT / "skills/golem-powers/secret-read-guard/scripts/masked-read.py"
TOKEN = "FAKE-SYNTH-7f3a9c"


@pytest.fixture
def scratch():
    base = ROOT / "docs.local/secret-read-guard-tests"
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as d:
        yield Path(d)


def read(path):
    proc = subprocess.run([sys.executable, str(READER), str(path)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def tag(value):
    return f"<redacted len={len(value)} sha={hashlib.sha256(value.encode()).hexdigest()[:8]}>"


CASES = {
    "settings.json": (json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": TOKEN, "PORT": 8317},
                                  "permissions": {"allow": ["Bash(ls)"]}}),
                      ["\"ANTHROPIC_AUTH_TOKEN\"", "\"permissions\"", tag(TOKEN)]),
    "hub.env": (f"# key: {TOKEN}\nexport OPENAI_API_KEY='{TOKEN}'\nEMPTY=\n",
                ["OPENAI_API_KEY=", "# <comment redacted>", tag(TOKEN)]),
    "cliproxyapi.conf": (f"port: 8317\napi-keys:\n  - {TOKEN}\nauth:\n  secret: \"{TOKEN}\"  \n",
                         ["port: <redacted", "api-keys:", "- " + tag(TOKEN), "secret: " + tag(TOKEN)]),
    "config.toml": (f"[provider]\nkey = \"{TOKEN}\"\n# {TOKEN}\n",
                    ["[provider]", "key = " + tag(TOKEN)]),
    "auth.json.bak-rotate-1": (json.dumps({"tokens": [TOKEN]}), ["\"tokens\"", tag(TOKEN)]),
    "mystery.bin": (f"{TOKEN}\nsome_key = whatever {TOKEN}\n<<{TOKEN}>>\n",
                    ["key names only", "some_key"]),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_structure_without_values(scratch, name):
    text, expected = CASES[name]
    path = scratch / name
    path.write_text(text)
    out = read(path)
    assert TOKEN not in out
    for fragment in expected:
        assert fragment in out, (name, fragment, out)


def test_equal_values_share_a_sha_across_files(scratch):
    (scratch / "a.env").write_text(f"K={TOKEN}\n")
    (scratch / "b.json").write_text(json.dumps({"k": TOKEN}))
    a, b = read(scratch / "a.env"), read(scratch / "b.json")
    assert tag(TOKEN) in a and tag(TOKEN) in b


def test_missing_file_reports_without_crashing(scratch):
    proc = subprocess.run([sys.executable, str(READER), str(scratch / "nope.env")], capture_output=True, text=True)
    assert proc.returncode == 1 and "cannot read" in proc.stdout


# Invented credential shapes for the readable MCP and --ps views.
SHAPED = {
    "sbp": "sbp_" + "0FAKESYNTH" * 4,
    "jwt": "eyJFAKESYNTHhdr.eyJFAKESYNTHbody.FAKESYNTHsig",
    "ghp": "ghp_" + "FAKESYNTH0" * 3,
    "long": "FAKESYNTH" + "0a1b2c3d" * 4,
}


def test_mcp_config_keeps_servers_readable_and_masks_credentials(scratch):
    config = {"mcpServers": {
        "supabase": {"command": "npx",
                     "args": ["-y", "@supabase/mcp-server-supabase@latest", "--read-only",
                              "--access-token", SHAPED["sbp"], f"--api-key={TOKEN}"],
                     "env": {"SUPABASE_URL": "https://example.invalid", "SUPABASE_KEY": SHAPED["jwt"]}},
        "remote": {"type": "http", "url": f"https://mcp.example.invalid/sse/{SHAPED['long']}?apiKey={TOKEN}&v=2",
                   "headers": {"Authorization": f"Bearer {SHAPED['ghp']}"}},
        "db": {"command": "pg-mcp", "args": [f"postgres://admin:{TOKEN}@db.invalid:5432/app"],
               "clientSecret": TOKEN, "timeout": 30}}}
    path = scratch / ".mcp.json"
    path.write_text(json.dumps(config))
    out = read(path)
    for value in [TOKEN, *SHAPED.values()]:
        assert value not in out, value
    for readable in ('"supabase"', '"remote"', '"db"', '"npx"', '"@supabase/mcp-server-supabase@latest"',
                     '"--read-only"', '"--access-token"', '"--api-key=<redacted', '"pg-mcp"', '"http"',
                     "https://mcp.example.invalid/sse/<redacted", "apiKey=<redacted", "&v=2",
                     "postgres://admin:<redacted", "@db.invalid:5432/app", '"SUPABASE_URL"', '"timeout": 30'):
        assert readable in out, (readable, out)
    assert '"SUPABASE_URL": "<redacted' in out  # env values are redacted whatever they look like
    assert tag(SHAPED["sbp"]) in out and tag(SHAPED["jwt"]) in out


def test_claude_json_prints_only_mcp_servers(scratch):
    data = {"numStartups": 7, "oauthAccount": {"emailAddress": "x@example.invalid"},
            "mcpServers": {"hub": {"command": "hub-mcp", "env": {"HUB_TOKEN": TOKEN}}},
            "projects": {"/w/repo": {"history": [{"display": f"pasted {TOKEN}"}], "mcpServers": {},
                                     "allowedTools": []},
                         "/w/other": {"mcpServers": {"local": {"command": "node", "args": ["server.js"]}}}}}
    for name in (".claude.json", ".claude.json.backup.1700000000"):
        path = scratch / name
        path.write_text(json.dumps(data))
        out = read(path)
        assert TOKEN not in out and "example.invalid" not in out
        assert '"history"' not in out and '"oauthAccount"' not in out and '"numStartups"' not in out
        assert '"hub-mcp"' in out and '"server.js"' in out and "projects > /w/other > mcpServers" in out
        assert "/w/repo" not in out  # an empty mcpServers is not listed


# Codex review round 1 on #1434: each printed part of a value at c69529e8.
R1_SERVERS = {
    "dash_value": {"args": ["--api-key", "-FAKESYNTHdash"]},                      # P1-1
    "spaced_assignment": {"args": ["--api-key=FAKESYNTHfirst FAKESYNTHsecond"]},  # P1-1
    "spaced_header": {"args": ["--header", "Authorization: Bearer FAKESYNTHhdr FAKESYNTHtail"]},
    "nested_in_env": {"env": {"mcpServers": {"n": {"command": "FAKESYNTHenvcmd"}}}},  # P2-2
    "nested_in_headers": {"headers": {"mcpServers": {"n": {"args": ["FAKESYNTHhdrarg"]}}}},
    "nested_in_credential": {"password": {"mcpServers": {"n": {"type": "FAKESYNTHpwtype"}}}},
    "encoded_query": {"url": "https://example.invalid/mcp?api%5Fkey=FAKESYNTHenc&v=2"},  # P2-3
    "short_bearer": {"args": ["Authorization: Bearer abc12"], "note": "Bearer xy9"},
}
R1_HIDDEN = ["FAKESYNTHdash", "FAKESYNTHfirst", "FAKESYNTHsecond", "FAKESYNTHhdr", "FAKESYNTHtail",
             "FAKESYNTHenvcmd", "FAKESYNTHhdrarg", "FAKESYNTHpwtype", "FAKESYNTHenc", "abc12", "xy9"]


@pytest.mark.parametrize("name", sorted(R1_SERVERS))
def test_review_round1_values_are_redacted_whole(scratch, name):
    path = scratch / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {name: R1_SERVERS[name]}}))
    out = read(path)
    for value in R1_HIDDEN:
        assert value not in out, (name, value, out)
    assert f'"{name}"' in out


def test_review_round1_readable_parts_survive(scratch):
    path = scratch / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": R1_SERVERS}))
    out = read(path)
    for readable in ('"--api-key"', '"--api-key=<redacted', '"--header"', '"Authorization: <redacted',
                     "https://example.invalid/mcp?api%5Fkey=<redacted", "&v=2", "Bearer <redacted"):
        assert readable in out, (readable, out)


def test_review_round1_claude_json_skips_servers_inside_secrets(scratch):
    path = scratch / ".claude.json"
    path.write_text(json.dumps({"projects": {"/w": {"env": {"mcpServers": {"n": {"command": "FAKESYNTHenvcmd"}}},
                                                    "mcpServers": {"ok": {"command": "node"}}}}}))
    out = read(path)
    assert "FAKESYNTHenvcmd" not in out and '"node"' in out


def test_ps_listing_masks_credential_shapes(scratch):
    marker = "masked-ps-marker-" + hashlib.sha256(str(scratch).encode()).hexdigest()[:10]
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", marker,
                              "--token", TOKEN, f"--key={SHAPED['sbp']}", SHAPED["jwt"],
                              "--password", "-FAKESYNTHpsdash", "Authorization: Bearer q1"])
    try:
        proc = subprocess.run([sys.executable, str(READER), "--ps", marker], capture_output=True, text=True,
                              timeout=30)
    finally:
        child.kill()
        child.wait()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = [line for line in proc.stdout.splitlines() if marker in line]
    assert lines, proc.stdout
    for value in [TOKEN, *SHAPED.values(), "-FAKESYNTHpsdash", "Bearer q1"]:
        assert value not in proc.stdout, value
    assert "--token <redacted" in lines[0] and str(child.pid) in lines[0]


# Codex review round 2 on #1434: flattened ps text printed these at 1f422d41.
# A stub `ps` on PATH prints invented lines; the real reader CLI runs.
R2_PS_LINES = {
    "dash_value": ("worker r2-marker --api-key --FAKESYNTHdashdash", ["--FAKESYNTHdashdash"]),
    "spaced_assignment": ("worker r2-marker --api-key=FAKESYNTHone FAKESYNTHtwo", ["FAKESYNTHone", "FAKESYNTHtwo"]),
    "quoted_assignment": ('worker r2-marker --api-key="FAKESYNTHq1 FAKESYNTHq2"', ["FAKESYNTHq1", "FAKESYNTHq2"]),
    "quoted_flag_value": ('worker r2-marker --password "FAKESYNTHp1 FAKESYNTHp2"', ["FAKESYNTHp1", "FAKESYNTHp2"]),
    # The filter word sits before the credential: everything after it is redacted, filter text included.
    "env_assignment": ("env r2-marker API_TOKEN=FAKESYNTHenv1 FAKESYNTHenv2 node", ["FAKESYNTHenv1", "FAKESYNTHenv2"]),
    "header": ("curl r2-marker -H Authorization: Bearer ab1 FAKESYNTHh2", ["ab1", "FAKESYNTHh2"]),
}


def _stub_ps(scratch, lines):
    bindir = scratch / "bin"
    bindir.mkdir(exist_ok=True)
    body = "\n".join(f"{123400 + i} 1 {line}" for i, line in enumerate(lines))
    stub = bindir / "ps"
    stub.write_text(f"#!/bin/sh\ncat <<'STUBEOF'\n{body}\nSTUBEOF\n")
    stub.chmod(0o755)
    return {**os.environ, "PATH": f"{bindir}:/usr/bin:/bin"}


@pytest.mark.parametrize("name", sorted(R2_PS_LINES))
def test_review_round2_ps_redacts_the_rest_after_a_credential_marker(scratch, name):
    line, hidden = R2_PS_LINES[name]
    env = _stub_ps(scratch, [line, "node server.js r2-marker --port 3000 --verbose"])
    proc = subprocess.run([sys.executable, str(READER), "--ps", "r2-marker"], capture_output=True, text=True,
                          timeout=30, env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for value in hidden:
        assert value not in proc.stdout, (name, value, proc.stdout)
    assert "<redacted" in proc.stdout and "r2-marker" in proc.stdout
    # A line with no credential marker stays fully readable.
    assert "node server.js r2-marker --port 3000 --verbose" in proc.stdout


def test_ps_filter_cannot_probe_a_hidden_value(scratch):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--token", TOKEN])
    try:
        proc = subprocess.run([sys.executable, str(READER), "--ps", TOKEN], capture_output=True, text=True,
                              timeout=30)
    finally:
        child.kill()
        child.wait()
    assert TOKEN not in proc.stdout and str(child.pid) not in proc.stdout.split("\n", 1)[-1]
