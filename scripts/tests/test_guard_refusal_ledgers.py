"""Each of git-guardian, human-confirm-gate and block-dangerous-commands keeps its own refusal ledger.

Every case runs the real hook the way the manifest registers it
(`python3 -I -B fail-open.py [--fail-closed] <hook>`, payload on stdin), or
through the real Codex adapter. The ledger is written after the refusal is
printed and flushed; with the ledger on, off, unwritable or cut short, the
hook's stdout, stderr and exit code are byte-identical. Scratch folders live
under docs.local/, never /tmp.
"""
import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
CODEX = ROOT / "scripts/hooks/codex-policy-hook.py"
SHIM = ROOT / "scripts/tests/fixtures/ledger_write_shim.py"
SECRET = "sk-ant-api03-" + "Q" * 40
DROP = ("AUTONOMOUS", "CLAUDE_WORKER", "GOLEM_ROLE", "GOLEMS_WORKER", "GIT_GUARDIAN_LIB", "PYTHONPATH",
        "PYTHONHOME", "WEAVE_ALLOW_TMP", "GOLEMS_GUARD_LEDGER_OFF", "GIT_GUARDIAN_LEDGER",
        "HUMAN_CONFIRM_GATE_LEDGER", "BLOCK_DANGEROUS_COMMANDS_LEDGER")

GUARDS = {
    "block-dangerous-commands": dict(
        hook=ROOT / ".claude/hooks/block-dangerous-commands.py", closed=False,
        env="BLOCK_DANGEROUS_COMMANDS_LEDGER", rule="bdc.browser", tool="shell",
        deny=lambda home: {"tool_name": "Bash", "tool_input": {
            "command": f'open -a "Google Chrome" {home}/private/notes.txt --args {SECRET}'}}),
    "git-guardian": dict(
        hook=ROOT / "skills/golem-powers/git-guardian/hooks/pre_tool_use.py", closed=True,
        env="GIT_GUARDIAN_LEDGER", rule="gg.reset-hard", tool="shell",
        deny=lambda home: {"tool_name": "Bash", "tool_input": {
            "command": f"git reset --hard HEAD~1 && echo {SECRET} > {home}/private/notes.txt"}}),
    "human-confirm-gate": dict(
        hook=ROOT / "skills/golem-powers/human-confirm-gate/hooks/human-confirm-pretooluse.py", closed=True,
        env="HUMAN_CONFIRM_GATE_LEDGER", rule="hc.policy-file", tool="write",
        deny=lambda home: {"tool_name": "Write", "tool_input": {
            "file_path": f"{home}/.config/golems/human-confirm/token.json", "content": SECRET}}),
}
ALLOW = {"tool_name": "Bash", "tool_input": {"command": "ls"}}


@pytest.fixture
def home():
    base = ROOT / "docs.local" / "guard-ledger-tests"
    base.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="home-", dir=base))
    (path / "private").mkdir()
    yield path
    for sub in path.rglob("*"):
        if sub.is_dir():
            sub.chmod(0o700)
    shutil.rmtree(path, ignore_errors=True)


def environment(home, **extra):
    # A named allow-list: the hooks see only PATH, the scratch HOME and the case's own variables.
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), **extra}


def payload(home, body, **extra):
    return {**body, "cwd": str(home), "session_id": "ledger-test", "hook_event_name": "PreToolUse", **extra}


def run_hook(guard, home, body, env, shim=None):
    g = GUARDS[guard]
    launcher = [str(LAUNCHER), *(["--fail-closed"] if g["closed"] else []), str(g["hook"])]
    argv = [sys.executable, "-I", "-B", *([str(SHIM), shim] if shim else []), *launcher]
    run = subprocess.run(argv, input=json.dumps(payload(home, body)), capture_output=True, text=True,
                         cwd=home, env=env, timeout=60)
    return run.stdout, run.stderr, run.returncode


def lines(path):
    if not path.exists():
        return []
    return [line for line in path.read_text().split("\n") if line.strip()]


@pytest.mark.parametrize("guard", sorted(GUARDS))
def test_same_bytes_and_exit_with_ledger_on_off_unwritable_or_short(guard, home):
    g = GUARDS[guard]
    ledger = home / "logs" / f"{guard}.jsonl"
    locked = home / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    states = {
        "on": (environment(home, **{g["env"]: str(ledger)}), None),
        "off": (environment(home, **{g["env"]: str(ledger)}, GOLEMS_GUARD_LEDGER_OFF="1"), None),
        "unwritable": (environment(home, **{g["env"]: str(locked / "ledger.jsonl")}), None),
        "short": (environment(home, **{g["env"]: str(home / "short.jsonl")}), "short"),
    }
    for body, code in ((g["deny"](home), 2), (ALLOW, 0)):
        results = {name: run_hook(guard, home, body, env, shim) for name, (env, shim) in states.items()}
        assert results["on"][2] == code, results["on"]
        if code == 2:
            assert '"block"' in results["on"][0] or '"deny"' in results["on"][0]
        assert len(set(results.values())) == 1, results
    # One refusal and one allow ran with the ledger on: exactly one line.
    assert len(lines(ledger)) == 1
    assert not (locked / "ledger.jsonl").exists()


@pytest.mark.parametrize("guard", sorted(GUARDS))
def test_one_line_per_refusal_none_per_allow_and_no_command_text(guard, home):
    g = GUARDS[guard]
    ledger = home / "logs" / f"{guard}.jsonl"
    env = environment(home, **{g["env"]: str(ledger)})
    for body in (g["deny"](home), ALLOW, g["deny"](home), ALLOW):
        run_hook(guard, home, body, env)
    text = ledger.read_text()
    records = [json.loads(line) for line in lines(ledger)]
    assert len(records) == 2
    for record in records:
        assert sorted(record) == ["guard", "harness", "rule", "tool", "ts", "v"]
        assert (record["v"], record["guard"], record["rule"], record["harness"], record["tool"]) == (
            1, guard, g["rule"], "claude", g["tool"])
    # Neither the secret-looking value nor any part of the path reaches the ledger.
    for leaked in (SECRET[:16], "sk-ant", str(home), "private", "notes.txt", "token.json", "Chrome"):
        assert leaked not in text
    assert text.startswith("\n")  # every append begins with a newline
    assert stat.S_IMODE(ledger.stat().st_mode) == 0o600


@pytest.mark.parametrize("guard", sorted(GUARDS))
def test_a_cut_short_line_does_not_swallow_the_next(guard, home):
    g = GUARDS[guard]
    ledger = home / "ledger.jsonl"
    env = environment(home, **{g["env"]: str(ledger)})
    run_hook(guard, home, g["deny"](home), env, "short")
    run_hook(guard, home, g["deny"](home), env)
    parsed = []
    for line in lines(ledger):
        try:
            parsed.append(json.loads(line))
        except ValueError:
            parsed.append(None)
    assert parsed[0] is None and parsed[1]["rule"] == g["rule"] and len(parsed) == 2


@pytest.mark.parametrize("gate,guard,body,rule", [
    ("git-guardian", "git-guardian", {"tool_name": "Bash", "tool_input": {"command": "git reset --hard HEAD~1"}},
     "gg.reset-hard"),
    ("human-confirm", "human-confirm-gate", {"tool_name": "Bash", "tool_input": {
        "command": "git push --force origin HEAD:refs/heads/ledger-test"}}, "hc.force"),
])
def test_codex_adapter_refusals_are_recorded_once_as_codex(gate, guard, body, rule, home):
    ledger = home / "ledger.jsonl"
    env = environment(home, **{GUARDS[guard]["env"]: str(ledger)})
    data = json.dumps(payload(home, body, turn_id="turn-1", model="gpt-test", permission_mode="default"))
    run = subprocess.run([sys.executable, "-I", "-B", str(CODEX), gate], input=data, capture_output=True,
                         text=True, cwd=home, env=env, timeout=60)
    assert run.returncode == 0 and json.loads(run.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    records = [json.loads(line) for line in lines(ledger)]
    assert [(r["guard"], r["rule"], r["harness"], r["tool"]) for r in records] == [(guard, rule, "codex", "shell")]


def registered(guard):
    # The owner install's launcher arguments: manifest timeout 10 s -> --budget 9 for the
    # fail-closed gates; block-dangerous-commands (timeout 12 s) runs plain.
    return ["--fail-closed", "--budget", "9"] if GUARDS[guard]["closed"] else []


@pytest.mark.parametrize("guard", sorted(GUARDS))
def test_a_hanging_ledger_write_is_cut_at_the_limit_and_the_refusal_stands(guard, home):
    g = GUARDS[guard]
    ledger = home / "logs" / "ledger.jsonl"
    body = json.dumps(payload(home, g["deny"](home)))
    argv = [sys.executable, "-I", "-B", str(LAUNCHER), *registered(guard), str(g["hook"])]
    off = subprocess.run(argv, input=body, capture_output=True, text=True, cwd=home, timeout=60,
                         env=environment(home, **{g["env"]: str(ledger)}, GOLEMS_GUARD_LEDGER_OFF="1"))
    started = time.monotonic()
    hung = subprocess.run([sys.executable, "-I", "-B", str(SHIM), "slow:5", *argv[3:]], input=body,
                          capture_output=True, text=True, cwd=home, timeout=60,
                          env=environment(home, **{g["env"]: str(ledger)}))
    took = time.monotonic() - started
    # Its own refusal text and exit code (not the launcher's repair denial), long before
    # the 5 s write, the 9 s watchdog or the harness timeout; the cut write leaves no line.
    assert (hung.stdout, hung.stderr, hung.returncode) == (off.stdout, off.stderr, 2)
    assert "reinstall the hooks" not in hung.stdout
    assert took < 2.5, took
    assert lines(ledger) == []


def test_refusal_reaches_the_reader_before_a_slow_ledger_write_ends(home):
    # block-dangerous-commands runs without --fail-closed, so the launcher passes
    # stdout straight through. (Under --fail-closed the launcher holds a hook's
    # output until the hook exits; the write's 1 s limit bounds that wait.)
    g = GUARDS["block-dangerous-commands"]
    env = environment(home, **{g["env"]: str(home / "ledger.jsonl")})
    argv = [sys.executable, "-I", "-B", str(SHIM), "slow:5", str(LAUNCHER), str(g["hook"])]
    started = time.monotonic()
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=home, env=env)
    first = {}

    def read():
        first["byte"] = proc.stdout.read(1)
        first["at"] = time.monotonic() - started
        first["rest"] = proc.stdout.read()

    reader = threading.Thread(target=read)
    reader.start()
    proc.stdin.write(json.dumps(payload(home, g["deny"](home))).encode())
    proc.stdin.close()
    proc.wait(timeout=30)
    ended = time.monotonic() - started
    reader.join(timeout=5)
    assert proc.returncode == 2
    assert first["byte"] == b"{" and b'"block"' in first["byte"] + first["rest"]
    assert 1.0 <= ended < 2.5 and first["at"] < ended - 0.8, (first["at"], ended)
    assert lines(home / "ledger.jsonl") == []


def load_ledger_module():
    spec = importlib.util.spec_from_file_location(
        "refusal_ledger_test", ROOT / "skills/golem-powers/_shared/refusal_ledger.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RELEASE = ".golems/releases/2026.12.21-abc1234"
TREE_FILES = ("skills/golem-powers/git-guardian", "skills/golem-powers/human-confirm-gate",
              "skills/golem-powers/_shared", ".claude/hooks/block-dangerous-commands.py")


def copy_tree(dest):
    """A release-shaped copy of the three guards (regular files, no tests)."""
    for part in TREE_FILES:
        source, target = ROOT / part, dest / part
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("tests", "evals", "__pycache__"))
        else:
            shutil.copy2(source, target)


def link(at, to):
    at.parent.mkdir(parents=True, exist_ok=True)
    at.symlink_to(to)


def hook_paths(home, tree):
    """Where the registered commands point: ~/.claude/hooks links into the tree."""
    hooks = home / ".claude/hooks"
    link(hooks / "pre_tool_use.py", tree / "skills/golem-powers/git-guardian/hooks/pre_tool_use.py")
    link(hooks / "human-confirm-gate", tree / "skills/golem-powers/human-confirm-gate")
    link(hooks / "block-dangerous-commands.py", tree / ".claude/hooks/block-dangerous-commands.py")
    return {"git-guardian": hooks / "pre_tool_use.py",
            "human-confirm-gate": hooks / "human-confirm-gate/hooks/human-confirm-pretooluse.py",
            "block-dangerous-commands": hooks / "block-dangerous-commands.py"}


def owner(home):
    tree = home / "Gits/golems/.worktrees/hooks-live"
    copy_tree(tree)
    return hook_paths(home, tree)


def client_current(home):
    copy_tree(home / RELEASE)
    link(home / ".golems/current", home / RELEASE)
    return hook_paths(home, home / ".golems/current")


def client_alias(home):
    copy_tree(home / RELEASE)
    link(home / ".golems/current", home / RELEASE)
    link(home / "Gits/golems/.worktrees/hooks-live", home / ".golems/current")
    return hook_paths(home, home / "Gits/golems/.worktrees/hooks-live")


def checkout(home):
    copy_tree(home / "Gits/golems")
    return hook_paths(home, home / "Gits/golems")


def other_worktree(home):
    copy_tree(home / "Gits/golems/.worktrees/feature-x")
    return hook_paths(home, home / "Gits/golems/.worktrees/feature-x")


def scratch_copy(home):
    copy_tree(home / "scratch/golems-copy")
    return {g: home / "scratch/golems-copy" / str(GUARDS[g]["hook"].relative_to(ROOT)) for g in GUARDS}


@pytest.mark.parametrize("layout,records", [
    (owner, True), (client_current, True), (client_alias, True),
    (checkout, False), (other_worktree, False), (scratch_copy, False),
])
def test_both_installed_layouts_record_and_other_copies_stay_silent(layout, records, home):
    paths = layout(home)
    for guard, hook in sorted(paths.items()):
        argv = [sys.executable, "-I", "-B", str(LAUNCHER), *registered(guard), str(hook)]
        run = subprocess.run(argv, input=json.dumps(payload(home, GUARDS[guard]["deny"](home))),
                             capture_output=True, text=True, cwd=home, env=environment(home), timeout=60)
        assert run.returncode == 2 and "reinstall the hooks" not in run.stdout, (guard, run.stdout, run.stderr)
        written = home / ".claude/logs" / f"{guard}-ledger.jsonl"
        got = [json.loads(line)["rule"] for line in lines(written)]
        assert got == ([GUARDS[guard]["rule"]] if records else []), (guard, layout.__name__)


def test_the_off_switch_silences_an_installed_tree(home, monkeypatch):
    ledger = load_ledger_module()
    for variable in DROP:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HOME", str(home))
    hook = client_current(home)["git-guardian"]
    deny = payload(home, GUARDS["git-guardian"]["deny"](home))
    ledger.record("git-guardian", "gg.reset-hard", deny, str(hook))
    written = home / ".claude/logs/git-guardian-ledger.jsonl"
    assert len(lines(written)) == 1
    monkeypatch.setenv("GOLEMS_GUARD_LEDGER_OFF", "1")
    ledger.record("git-guardian", "gg.reset-hard", deny, str(hook))
    assert len(lines(written)) == 1


def test_the_limit_puts_back_the_callers_handler_and_timer(home, monkeypatch):
    ledger = load_ledger_module()
    monkeypatch.delenv("GOLEMS_GUARD_LEDGER_OFF", raising=False)
    monkeypatch.setenv("GIT_GUARDIAN_LEDGER", str(home / "ledger.jsonl"))
    monkeypatch.setattr(ledger, "_append", lambda path, line: time.sleep(5))
    fired = []

    def caller(_signum, _frame):
        fired.append(time.monotonic())

    previous = signal.signal(signal.SIGALRM, caller)
    try:
        # A longer caller timer: the write is cut at LIMIT_SECONDS, the timer keeps its time left.
        signal.setitimer(signal.ITIMER_REAL, 30)
        started = time.monotonic()
        ledger.record("git-guardian", "gg.reset-hard", None, "")
        took = time.monotonic() - started
        assert 0.9 <= took < 1.5, took
        assert signal.getsignal(signal.SIGALRM) is caller
        assert 28 < signal.getitimer(signal.ITIMER_REAL)[0] <= 29.1
        assert fired == []
        # A shorter caller timer bounds the write instead and still reaches the caller.
        signal.setitimer(signal.ITIMER_REAL, 0.3)
        started = time.monotonic()
        ledger.record("git-guardian", "gg.reset-hard", None, "")
        time.sleep(0.05)
        assert time.monotonic() - started < 0.8 and len(fired) == 1
        assert signal.getsignal(signal.SIGALRM) is caller
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert not (home / "ledger.jsonl").exists()


LEASE_SHA = "90a038f736e9134c7c93bc938a8e8a1eda0f15d4"


@pytest.mark.parametrize("guard,command,rule", [
    # Parser refusals keep their displayed text; only the recorded rule says why.
    ("git-guardian", "env -S 'rm -rf x", "gg.unparseable"),
    ("git-guardian", "rm -rf 'unterminated", "gg.unparseable"),
    # Shared branch names refuse before any GitHub read, so these run offline.
    ("human-confirm-gate", f"git push --force-with-lease=refs/heads/main:{LEASE_SHA} fork HEAD:refs/heads/main",
     "hc.lease-scope"),
    ("human-confirm-gate", f"git push --force-with-lease=refs/heads/main:{LEASE_SHA} fork :refs/heads/main",
     "hc.delete-remote"),
])
def test_parser_lease_and_archived_delete_refusals_get_their_own_rule(guard, command, rule, home):
    repo = home / "repo"
    git_env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(["git", "init", "-q", "-b", "topic", str(repo)], check=True, env=environment(home, **git_env))
    subprocess.run(["git", "-C", str(repo), "remote", "add", "fork", "https://github.com/EtanHey/t3code.git"],
                   check=True, env=environment(home, **git_env))
    g, ledger = GUARDS[guard], home / "ledger.jsonl"
    body = json.dumps({**payload(home, {"tool_name": "Bash", "tool_input": {"command": command}}), "cwd": str(repo)})
    argv = [sys.executable, "-I", "-B", str(LAUNCHER), *registered(guard), str(g["hook"])]
    on, off = (subprocess.run(argv, input=body, capture_output=True, text=True, cwd=repo, timeout=60,
                              env=environment(home, **git_env, **{g["env"]: str(ledger)}, **extra))
               for extra in ({}, {"GOLEMS_GUARD_LEDGER_OFF": "1"}))
    assert on.returncode == 2 and (on.stdout, on.stderr) == (off.stdout, off.stderr)
    assert [json.loads(line)["rule"] for line in lines(ledger)] == [rule]


def test_fixed_values_only(home, monkeypatch):
    ledger = load_ledger_module()
    target = home / "ledger.jsonl"
    monkeypatch.delenv("GOLEMS_GUARD_LEDGER_OFF", raising=False)
    monkeypatch.setenv("BLOCK_DANGEROUS_COMMANDS_LEDGER", str(target))
    ledger.record("block-dangerous-commands", "rm -rf /secret", {"tool_name": "mcp__x__y", "session_id": "s"}, "")
    ledger.record("block-dangerous-commands", "bdc.browser", None, "")
    ledger.record("block-dangerous-commands", "bdc.browser", {"tool_name": "Frobnicate", "turn_id": "t"}, "")
    ledger.record("not-a-guard", "bdc.browser", None, "")
    got = [(r["rule"], r["harness"], r["tool"]) for r in map(json.loads, lines(target))]
    assert got == [("other", "claude", "mcp"), ("bdc.browser", "other", "other"), ("bdc.browser", "codex", "other")]


def test_counter_rule_lists_match_the_writer():
    ledger = load_ledger_module()
    script = ("import('./scripts/guards/refusal-count.mjs').then(m => console.log(JSON.stringify("
              "Object.fromEntries(m.LEDGERS.filter(l => l.schema === 1).map(l => [l.guard, l.rules])))))")
    run = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True,
                         text=True, check=True, env={"PATH": os.environ.get("PATH", "")})
    assert {k: sorted(v) for k, v in json.loads(run.stdout).items()} == {
        k: sorted(v) for k, v in ledger.RULES.items()}
