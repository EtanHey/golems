"""secret-read-guard: agent session folders are off limits, names included.

The session folders (~/.claude/projects, ~/.codex/sessions,
~/.codex/archived_sessions) hold every session's transcript. W309 (19 Dec)
ran `ls`, `find` and a `python3 -c` read under ~/.claude/projects/<slug>/ and
nothing refused them. Fixtures are synthetic files in a scratch home under
docs.local; shell text reaches the hook as JSON on stdin and never runs.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[4]
SKILL = ROOT / "skills/golem-powers/secret-read-guard"
HOOK = SKILL / "hooks/secret-read-guard-pretooluse.py"
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"
SLUG = "-Volumes-work-demo-repo"
OWN = "11111111-2222-4333-8444-555555555555.jsonl"
OTHER = "99999999-8888-4777-8666-555555555555.jsonl"


@pytest.fixture
def world(monkeypatch):
    scratch = ROOT / "docs.local/secret-read-guard-tests"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as base:
        base = Path(base)
        home, repo = base / "home", base / "repo"
        files = {
            home / f".claude/projects/{SLUG}/{OWN}": '{"type": "user"}\n',
            home / f".claude/projects/{SLUG}/{OTHER}": '{"type": "user", "note": "another session"}\n',
            home / ".claude/projects-notes/notes.md": "sibling folder, not a session folder\n",
            home / ".claude/skills/demo/SKILL.md": "---\nname: demo\n---\n",
            home / ".claude/CLAUDE.md": "global rules\n",
            home / ".codex/sessions/2026/12/19/rollout-1.jsonl": '{"type": "session_meta"}\n',
            home / ".codex/archived_sessions/rollout-0.jsonl": '{"type": "session_meta"}\n',
            home / ".codex/AGENTS.md": "codex rules\n",
            repo / "README.md": "mentions ~/.claude/projects in prose\n",
            repo / "tool.py": "print('hi')\n",
        }
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (repo / "sessions-link").symlink_to(home / f".claude/projects/{SLUG}")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("SECRET_READ_GUARD_LEDGER", str(base / "ledger.jsonl"))
        yield {"base": base, "home": home, "repo": repo,
               "own": str(home / f".claude/projects/{SLUG}/{OWN}"),
               "other": str(home / f".claude/projects/{SLUG}/{OTHER}")}


def run(payload, codex=False):
    if codex:
        argv = [sys.executable, str(ADAPTER), "secret-read-guard"]
    else:
        argv = [sys.executable, "-I", "-B", str(LAUNCHER), "--fail-closed", str(HOOK)]
    # Named keys only: the scratch HOME and ledger the fixture set, and PATH for rg.
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ["HOME"],
           "SECRET_READ_GUARD_LEDGER": os.environ["SECRET_READ_GUARD_LEDGER"]}
    return subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, timeout=30, env=env)


def payload(world, tool, tool_input, agent_type=None, cwd=None):
    body = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or world["repo"]),
            "transcript_path": world["own"]}
    if agent_type is not None:
        body["agent_type"] = agent_type
        body["agent_id"] = "a1b2c3"
    return body


def verdict(proc):
    value = json.loads(proc.stdout)
    specific = value.get("hookSpecificOutput", {})
    return "deny" if value.get("decision") == "block" or specific.get("permissionDecision") == "deny" else "allow"


def why(proc):
    return json.loads(proc.stdout).get("hookSpecificOutput", {}).get("permissionDecisionReason", "")


def fill(world, text):
    return (text.replace("{home}", str(world["home"])).replace("{own}", world["own"])
            .replace("{other}", world["other"]).replace("{slug}", SLUG))


# W309's three shapes (synthetic slug), refused on both hosts.
W309 = [
    "ls ~/.claude/projects/{slug}/",
    "find ~/.claude/projects/{slug} -name '*.jsonl' -newer ~/.claude/CLAUDE.md",
    "python3 -c \"import json; print(open('{home}/.claude/projects/{slug}/{other}').readline())\"",
]


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", W309)
def test_w309_shapes_are_refused(world, command, codex):
    proc = run(payload(world, "Bash", {"command": fill(world, command)}), codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr
    assert "agent session folder" in why(proc)
    assert "masked-read.py" not in why(proc)  # the masked reader is no way in either


DENY = [
    # every listed command, below each folder
    "ls ~/.claude/projects",
    "ls -la ~/.claude/projects/{slug}",
    "cat {other}",
    "head -5 {other}",
    "tail -n 1 {other}",
    "wc -l {other}",
    "jq -c . {other}",
    "grep -c user {other}",
    "rg -l user ~/.claude/projects",
    "find ~/.claude/projects -type f",
    "ls $HOME/.codex/sessions/2026",
    "ls ${HOME}/.codex/archived_sessions",
    "cat ~/.codex/sessions/2026/12/19/rollout-1.jsonl",
    "stat ~/.codex/archived_sessions/rollout-0.jsonl",
    # globbing, spellings, cd, links, redirects
    "ls ~/.claude/proj*",
    "echo ~/.claude/projects/*",
    "ls ~/.claude/*",
    "ls ~/.CLAUDE/Projects",
    "cd ~/.claude/projects && ls",
    "cd ~/.claude && ls projects",
    "ls sessions-link/",
    "cat sessions-link/{other}",
    "wc -l < {other}",
    "python3 tool.py ~/.claude/projects/{slug}/{other}",
    "cp {other} copy.jsonl",
    # a search from a folder above one walks into it
    "rg user ~/.claude",
    "grep -rl user ~/.codex",
    "find ~/.claude -name '*.jsonl' -exec cat {} +",
    # a plain find from above prints names (Codex round 2 #4; was an allow)
    "find ~/.claude -name '*.md'",
    # interpreters naming a path there, literally or joined
    "python3 -c \"import os; print(os.listdir(os.path.join(os.path.expanduser('~'), '.claude', 'projects')))\"",
    "python -c \"from pathlib import Path; print(list((Path.home() / '.codex' / 'sessions').rglob('*')))\"",
    "node -e \"console.log(require('fs').readFileSync('{home}/.codex/archived_sessions/rollout-0.jsonl','utf8'))\"",
    "node -e \"const p=require('path').join(require('os').homedir(), '.claude', 'projects'); console.log(p)\"",
    "ruby -e 'puts Dir.glob(File.expand_path(\"~/.claude/projects/*\"))'",
    "perl -e 'open(F, \"{home}/.codex/sessions/2026/12/19/rollout-1.jsonl\"); print <F>'",
    "bun -e \"Bun.file('~/.claude/projects/{slug}/{other}')\"",
    "deno eval \"Deno.readTextFileSync('{home}/.claude/projects/{slug}/{other}')\"",
    "python3 - <<'EOF'\nprint(open('{home}/.codex/sessions/2026/12/19/rollout-1.jsonl').read())\nEOF",
]


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", DENY)
def test_access_below_session_folders_is_refused(world, command, codex):
    proc = run(payload(world, "Bash", {"command": fill(world, command)}), codex=codex)
    assert verdict(proc) == "deny", proc.stdout + proc.stderr


ALLOW = [
    # the session's own transcript, which the harness tells a compacted session to read
    "cat {own}",
    "tail -n 20 {own}",
    "jq -c .type {own}",
    # sibling names and other ~/.claude and ~/.codex content
    "ls ~/.claude/projects-notes",
    "cat ~/.claude/projects-notes/notes.md",
    "ls ~/.claude/skills",
    "cat ~/.claude/skills/demo/SKILL.md",
    "rg name ~/.claude/skills",
    "ls ~/.claude",
    "cat ~/.claude/CLAUDE.md",
    "cat ~/.codex/AGENTS.md",
    "find ~/.claude/skills -name '*.md'",
    # the path as text, not as an operand
    "rg '~/.claude/projects' .",
    "grep -rn '.claude/projects' README.md",
    "echo ~/.claude/projects",
    "git commit -m 'block reads under ~/.claude/projects'",
    "python3 -c \"print('projects and sessions')\"",
]


@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("command", ALLOW)
def test_near_misses_are_allowed(world, command, codex):
    proc = run(payload(world, "Bash", {"command": fill(world, command)}), codex=codex)
    assert verdict(proc) == "allow", proc.stdout + proc.stderr


TOOLS = [
    ("Read", {"file_path": "{other}"}, "deny"),
    ("Read", {"file_path": "~/.codex/sessions/2026/12/19/rollout-1.jsonl"}, "deny"),
    ("Read", {"file_path": "{repo}/sessions-link/{other}"}, "deny"),
    ("Read", {"file_path": "{own}"}, "allow"),
    ("Read", {"file_path": "~/.claude/projects-notes/notes.md"}, "allow"),
    ("Read", {"file_path": "~/.claude/skills/demo/SKILL.md"}, "allow"),
    ("Grep", {"pattern": "user", "path": "~/.claude/projects"}, "deny"),
    ("Grep", {"pattern": "user", "path": "~/.claude/projects/{slug}", "output_mode": "count"}, "deny"),
    ("Grep", {"pattern": "user", "path": "~/.claude", "output_mode": "content"}, "deny"),
    ("Grep", {"pattern": "user", "path": "~/.codex"}, "deny"),
    ("Grep", {"pattern": "user", "path": "{own}", "output_mode": "content"}, "allow"),
    ("Grep", {"pattern": "name", "path": "~/.claude/skills", "output_mode": "content"}, "allow"),
    ("Glob", {"pattern": "*", "path": "~/.claude/projects"}, "deny"),
    ("Glob", {"pattern": "**/*.jsonl", "path": "~/.claude"}, "deny"),
    ("Glob", {"pattern": "projects/*/*.jsonl", "path": "~/.claude"}, "deny"),
    ("Glob", {"pattern": "*/*/*.jsonl", "path": "~/.claude"}, "deny"),
    ("Glob", {"pattern": "{home}/.codex/sessions/**/*.jsonl"}, "deny"),
    ("Glob", {"pattern": "*.md", "path": "~/.claude"}, "allow"),
    ("Glob", {"pattern": "skills/**/*.md", "path": "~/.claude"}, "allow"),
    ("Glob", {"pattern": "*", "path": "~/.claude/projects-notes"}, "allow"),
    ("Glob", {"pattern": "**/*.py"}, "allow"),
]


@pytest.mark.parametrize("tool,tool_input,expected", TOOLS)
def test_read_grep_glob_tools(world, tool, tool_input, expected):
    filled = {k: fill(world, v).replace("{repo}", str(world["repo"])) for k, v in tool_input.items()}
    proc = run(payload(world, tool, filled))
    assert verdict(proc) == expected, proc.stdout + proc.stderr


@pytest.mark.parametrize("agent_type,expected", [
    ("brain-worker", "allow"),
    # Round 1 ruling: exactly `brain-worker`; a plugin spelling is not exempt.
    ("golems:brain-worker", "deny"),
    ("Explore", "deny"),
    ("general-purpose", "deny"),
    ("brain-worker-2", "deny"),
    ("", "deny"),
])
def test_only_a_brain_worker_subagent_is_exempt(world, agent_type, expected):
    for tool, tool_input in [("Bash", {"command": fill(world, "ls ~/.claude/projects/{slug}")}),
                             ("Read", {"file_path": world["other"]}),
                             ("Glob", {"pattern": "**/*.jsonl", "path": str(world["home"] / ".claude")})]:
        proc = run(payload(world, tool, tool_input, agent_type=agent_type))
        assert verdict(proc) == expected, (tool, proc.stdout + proc.stderr)


def test_the_exemption_keeps_secret_rules(world):
    """A brain-worker gets session folders, never secret files."""
    secret = world["home"] / ".codex/auth.json"
    secret.write_text('{"tokens": {"access": "FAKE-SYNTH-0001"}}')
    proc = run(payload(world, "Bash", {"command": "cat ~/.codex/auth.json"}, agent_type="brain-worker"))
    assert verdict(proc) == "deny"


def test_without_transcript_path_the_own_transcript_is_refused_too(world):
    body = payload(world, "Bash", {"command": fill(world, "cat {own}")})
    del body["transcript_path"]
    assert verdict(run(body)) == "deny"


def test_denials_log_the_private_dir_rule_without_command_text(world):
    run(payload(world, "Bash", {"command": fill(world, "ls ~/.claude/projects/{slug}")}))
    rows = [json.loads(line) for line in (world["base"] / "ledger.jsonl").read_text().splitlines()]
    assert rows and rows[-1]["rule"] == "private-dir"
    assert SLUG not in json.dumps(rows)


def test_the_folder_list_is_data():
    data = json.loads((SKILL / "secret-files.json").read_text())
    assert data["private_dirs"] == ["~/.claude/projects", "~/.codex/sessions", "~/.codex/archived_sessions"]
    assert data["private_dir_agents"] == ["brain-worker"]
