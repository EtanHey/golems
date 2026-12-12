"""secret-read-guard: MCP configs and process argument listings (30 Nov leak review).

A live token reached transcripts from two shapes: raw reads of `.mcp.json` /
`~/.claude.json` (inline `env`/headers), and process listings with argument
columns (`ps aux`, `pgrep -fl`). Fixtures hold invented values only
(FAKESYNTH), in a scratch home under docs.local. Shell text is inert data: it
reaches the hook as JSON on stdin and nothing here runs it.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[4]
SKILL = ROOT / "skills/golem-powers/secret-read-guard"
HOOK = SKILL / "hooks/secret-read-guard-pretooluse.py"
READER = SKILL / "scripts/masked-read.py"
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"
FAKE = "FAKESYNTH0mcp0value0000000000000000000"

MCP_JSON = json.dumps({"mcpServers": {"supa": {
    "command": "npx", "args": ["-y", "@supabase/mcp-server-supabase", "--access-token", FAKE],
    "env": {"SUPABASE_ACCESS_TOKEN": FAKE}}}})
CLAUDE_JSON = json.dumps({"numStartups": 3, "mcpServers": {"hub": {"type": "http", "url": "https://h.invalid/mcp",
                                                                   "headers": {"Authorization": "Bearer " + FAKE}}},
                          "projects": {"/w/repo": {"history": [{"display": "pasted " + FAKE}],
                                                   "mcpServers": {"local": {"command": "node", "args": ["s.js"],
                                                                            "env": {"K": FAKE}}}}}})


@pytest.fixture
def world(monkeypatch):
    scratch = ROOT / "docs.local/secret-read-guard-tests"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as base:
        base = Path(base)
        home, repo = base / "home", base / "repo"
        files = {
            repo / ".mcp.json": MCP_JSON,
            repo / ".mcp.json.example": '{"mcpServers": {}}',
            repo / ".mcp.json.bak-1": MCP_JSON,
            repo / "sub/.mcp.json": MCP_JSON,
            repo / "README.md": "hello\n",
            repo / ".env": "DB_PASSWORD=" + FAKE + "\n",
            repo / ".mcp.json.bak-review": MCP_JSON,
            repo / ".claude.json.backup.1700000000": CLAUDE_JSON,
            repo / "db.env": "K=" + FAKE + "\n",
            home / ".claude.json": CLAUDE_JSON,
            home / ".claude/backups/.claude.json.backup.1700000000": CLAUDE_JSON,
        }
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (repo / "linked-config").symlink_to(home / ".claude.json")
        (repo / "links").mkdir()
        (repo / "links/creds.txt").symlink_to(repo / ".env")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("SECRET_READ_GUARD_LEDGER", str(base / "ledger.jsonl"))
        yield {"base": base, "home": home, "repo": repo}


def run(payload, codex=False):
    if codex:
        argv = [sys.executable, str(ADAPTER), "secret-read-guard"]
    else:
        argv = [sys.executable, "-I", "-B", str(LAUNCHER), "--fail-closed", str(HOOK)]
    return subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, timeout=30)


def bash(command, cwd):
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}


def verdict(proc):
    value = json.loads(proc.stdout)
    specific = value.get("hookSpecificOutput", {})
    return "deny" if value.get("decision") == "block" or specific.get("permissionDecision") == "deny" else "allow"


def reason(proc):
    return json.loads(proc.stdout).get("hookSpecificOutput", {}).get("permissionDecisionReason", "")


MCP_DENY = [
    "cat .mcp.json",
    "cat .MCP.JSON",
    "cat sub/.mcp.json",
    "cat .mcp.json.bak-1",
    "grep -n TOKEN .mcp.json",
    "jq . .mcp.json",
    "jq '.mcpServers.supa.env' .mcp.json",
    "head -50 ~/.claude.json",
    "sed -n 1,40p $HOME/.claude.json",
    "cat {home}/.claude.json",
    "cat linked-config",
    "cat ~/.claude/backups/.claude.json.backup.1700000000",
    "jq '.projects[].mcpServers' ~/.claude.json",
    "grep -A3 mcpServers ~/.claude.json",
    "python3 -m json.tool ~/.claude.json",
    "python3 -c \"import json; print(json.load(open('.mcp.json')))\"",
    "python3 -c \"import json,os; print(json.load(open(os.path.expanduser('~/.claude.json'))))\"",
    "cd sub && cat .mcp.json",
]
MCP_ALLOW = [
    "jq '.mcpServers | keys' .mcp.json",
    "ls -la .mcp.json ~/.claude.json",
    "wc -c ~/.claude.json",
    "cat .mcp.json.example",
    f"python3 {READER} .mcp.json ~/.claude.json",
]

PROCESS_DENY = [
    "ps aux",
    "ps auxww | grep node",
    "ps -ef",
    "ps",
    "ps -A",
    "ps -p 123",
    "ps -axo args=",
    "ps -axo command=",
    "ps -o args",
    "ps -oargs",
    "ps -axo pid,command",
    "ps -ww -o pid=,args=",
    "ps -O comm",
    "ps -axo pid,comm -f",
    "ps axo pid,args",
    "ps --format pid,cmd",
    "ps -o \"$FMT\"",
    "sudo ps aux",
    "ls | xargs ps -o pid,comm -p",
    "pgrep -fl node",
    "pgrep -lf node",
    "pgrep -f -l node",
    "pgrep -a node",
    "pgrep --list-full node",
    "pgrep -l --full node",
    "pkill -lf node",
    "cat /proc/1/cmdline",
]
PROCESS_ALLOW = [
    "pgrep -x node",
    "pgrep -f 'mcp-server --stdio'",
    "pgrep -l node",
    "pgrep -fx node",
    "pgrep -u 501 -l node",
    "pgrep -f -d, node",
    "ps -axo pid,ppid,stat,etime,comm",
    "ps -p 123 -o pid=,comm=",
    "ps -axo pid,comm | grep node",
    "ps -Ao pid,ucomm",
    "ps -o pid= -o comm=",
    "ps --format=pid,comm",
    "ps -axo pid,comm=COMMAND",
    f"python3 {READER} --ps",
    f"python3 {READER} --ps node",
]


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", MCP_DENY + PROCESS_DENY)
def test_new_shapes_are_refused(world, command, codex):
    proc = run(bash(command.format(home=world["home"]), world["repo"]), codex=codex)
    assert proc.returncode == (0 if codex else 2), (command, proc.stdout, proc.stderr)
    assert verdict(proc) == "deny", (command, proc.stdout)
    assert "masked-read.py" in reason(proc)
    assert FAKE not in proc.stdout + proc.stderr


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", MCP_ALLOW + PROCESS_ALLOW)
def test_safe_forms_still_run(world, command, codex):
    proc = run(bash(command, world["repo"]), codex=codex)
    assert proc.returncode == 0, (command, proc.stdout, proc.stderr)
    assert verdict(proc) == "allow", (command, proc.stdout)


def test_process_refusal_names_the_safe_forms(world):
    text = reason(run(bash("ps aux", world["repo"])))
    for form in ("pgrep -x", "pgrep -l", "ps -axo pid,ppid,stat,etime,comm", f"{READER} --ps"):
        assert form in text, (form, text)


@pytest.mark.parametrize("path,expected", [
    (".mcp.json", "deny"), ("sub/.mcp.json", "deny"), ("not-created/.Mcp.Json", "deny"),
    ("linked-config", "deny"), ("~/.claude.json", "deny"), ("~/.CLAUDE.JSON", "deny"),
    ("~/.claude/backups/.claude.json.backup.1700000000", "deny"),
    (".mcp.json.example", "allow"), ("README.md", "allow"),
])
def test_read_tool_refuses_mcp_configs(world, path, expected):
    target = path.replace("~", str(world["home"]), 1) if path.startswith("~") else str(world["repo"] / path)
    proc = run({"tool_name": "Read", "tool_input": {"file_path": target}, "cwd": str(world["repo"])})
    assert verdict(proc) == expected, (path, proc.stdout)


# Codex review round 1 on #1434 (each allowed at c69529e8).
PAD = " " * 33000
R1_DENY = [
    # P1-4: find's "can't reach a secret" proof now comes from the policy names.
    "find . -name .mcp.json -exec cat {} +",
    "find . -name '.claude.json' -exec cat {} +",
    "find . -iname '.MCP.JSON' -exec cat {} +",
    "find . -name '.mcp.json.bak*' -exec cat {} +",
    "find ~ -name '.claude.json.backup*' -exec head {} +",
    "find . -name 'db*' -exec cat {} \\;",  # meets the `*.env` name as db.env
    # P1-5: over the 32 KiB policy limit fails closed, whatever it names.
    "cat .mcp.json" + PAD,
    "ps aux" + PAD,
    "cat .env" + PAD,
    "echo hi" + PAD,
    # P2-6: commandless read substitutions, new and old names.
    "echo $(< .mcp.json)",
    "cat <<< $(< .mcp.json)",
    "echo $(< ~/.claude.json)",
    "echo $(< .env)",
    "X=$(< .env); echo ok",
    "< .mcp.json",
    "echo $(< \"$F\")",
    # Non-blocking r1 notes, closed here: procps width syntax, getopt prefixes.
    "ps -axo pid,args:100",
    "ps -axo pid,command:100",
    "pgrep --list-f node",
    "pgrep -l --fu node",
]
R1_ALLOW = [
    "ps -L",
    "find . -name '*.ts' -exec head -2 {} +",
    "find . -name '*.md' -exec cat {} +",
    "echo $(< README.md)",
    "> out.txt",
]


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", R1_DENY, ids=lambda c: c[:60].strip() + (" +pad" if len(c) > 30000 else ""))
def test_review_round1_shapes_are_refused(world, command, codex):
    proc = run(bash(command, world["repo"]), codex=codex)
    assert proc.returncode == (0 if codex else 2), (command[:80], proc.stdout, proc.stderr)
    assert verdict(proc) == "deny", (command[:80], proc.stdout)
    assert FAKE not in proc.stdout + proc.stderr


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", R1_ALLOW)
def test_review_round1_safe_forms_still_run(world, command, codex):
    proc = run(bash(command, world["repo"]), codex=codex)
    assert proc.returncode == 0, (command, proc.stdout, proc.stderr)
    assert verdict(proc) == "allow", (command, proc.stdout)


# Codex review round 2 on #1434 (each allowed at 1f422d41): a wildcard filter
# that meets a protected backup. find's proof now walks the real start folders.
R2_DENY = [
    "find . -name '*.bak-review' -exec cat {} +",
    "find . -name '*.backup.1700000000' -exec cat {} +",
    "find . -iname '*.BAK-REVIEW' -exec cat {} +",
    "find . -name '*review' -exec head {} +",
    "find links -name '*.txt' -exec cat {} +",  # a symlink to .env is judged by its target
    "ps -axo pid,comm oargs",  # r2 non-blocking note: an attached BSD `o` value
]
R2_ALLOW = [
    "find . -name '*.py' -exec cat {} +",
    "find . -name '*.md' -exec cat {} +",
    "find src -name '*.ts' -exec head -2 {} +",
]


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", R2_DENY)
def test_review_round2_find_filters_reaching_backups_are_refused(world, command, codex):
    proc = run(bash(command, world["repo"]), codex=codex)
    assert proc.returncode == (0 if codex else 2), (command, proc.stdout, proc.stderr)
    assert verdict(proc) == "deny", (command, proc.stdout)


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", R2_ALLOW)
def test_review_round2_ordinary_find_filters_still_run(world, command, codex):
    (world["repo"] / "src").mkdir(exist_ok=True)
    (world["repo"] / "src/app.ts").write_text("export const x = 1\n")
    (world["repo"] / "tool.py").write_text("print(1)\n")
    proc = run(bash(command, world["repo"]), codex=codex)
    assert proc.returncode == 0, (command, proc.stdout, proc.stderr)
    assert verdict(proc) == "allow", (command, proc.stdout)


def test_review_round2_find_walk_fails_closed_past_its_bound(world, monkeypatch):
    # monkeypatch restores sys.path; a leaked _shared shadowed later tests (#1527).
    monkeypatch.syspath_prepend(str(ROOT / "skills/golem-powers/_shared"))
    monkeypatch.syspath_prepend(str(SKILL / "hooks"))
    import secret_paths
    import secret_shell
    import shell_parse
    ctx = secret_shell.Context(shell_parse, secret_paths.load(str(world["home"])), str(world["home"]))
    monkeypatch.setattr(secret_shell, "_FIND_ENTRIES", 2)
    assert secret_shell._find_tree_is_clean(ctx, [str(world["repo"])], ["*.py"]) is False
    monkeypatch.setattr(secret_shell, "_FIND_ENTRIES", 200000)
    assert secret_shell._find_tree_is_clean(ctx, [str(world["repo"] / "sub")], ["*.py"]) is True


def test_content_grep_of_an_mcp_config_is_refused(world):
    proc = run({"tool_name": "Grep", "tool_input": {"pattern": "TOKEN", "path": str(world["repo"] / ".mcp.json"),
                                                    "output_mode": "content"}, "cwd": str(world["repo"])})
    assert verdict(proc) == "deny", proc.stdout
