"""Each of git-guardian, human-confirm-gate and block-dangerous-commands keeps its own refusal ledger.

Every case runs the real hook the way the manifest registers it
(`python3 -I -B fail-open.py [--fail-closed --budget 9] <hook>`, payload on
stdin), or through the real Codex adapter. Each guard prints and flushes its
refusal, then a short-lived forked child writes the line while the guard goes
on without waiting, so the tests wait for lines with a short bounded poll. With
the ledger on, off, unwritable, cut short, slow or hung, the hook's stdout,
stderr and exit code are byte-identical. Scratch folders live under docs.local/,
never /tmp.
"""
import ast
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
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
CODEX_GATES = {"git-guardian": "git-guardian", "human-confirm-gate": "human-confirm"}
# The adapter takes Bash and apply_patch only, so its cases refuse a Bash command.
CODEX_DENY = {"git-guardian": ("git reset --hard HEAD~1", "gg.reset-hard"),
              "human-confirm-gate": ("git push --force origin HEAD:refs/heads/ledger-test", "hc.force")}


@pytest.fixture
def home():
    base = ROOT / "docs.local" / "guard-ledger-tests"
    base.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="home-", dir=base))
    (path / "private").mkdir()
    yield path
    for sub in path.rglob("*"):
        if sub.is_dir() and not sub.is_symlink():
            sub.chmod(0o700)
    shutil.rmtree(path, ignore_errors=True)


def environment(home, **extra):
    # A named allow-list: the hooks see only PATH, the scratch HOME and the case's own variables.
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), **extra}


def payload(home, body, **extra):
    return {**body, "cwd": str(home), "session_id": "ledger-test", "hook_event_name": "PreToolUse", **extra}


def registered(guard):
    # The installed launcher arguments: manifest timeout 10 s -> --budget 9 for the
    # fail-closed gates; block-dangerous-commands (timeout 12 s) runs plain.
    return ["--fail-closed", "--budget", "9"] if GUARDS[guard]["closed"] else []


def run_hook(guard, home, body, env, shim=None, hook=None, launcher=LAUNCHER):
    argv = [sys.executable, "-I", "-B", *([str(SHIM), shim] if shim else []), str(launcher), *registered(guard),
            str(hook or GUARDS[guard]["hook"])]
    run = subprocess.run(argv, input=json.dumps(payload(home, body)), capture_output=True, text=True,
                         cwd=home, env=env, timeout=60)
    return run.stdout, run.stderr, run.returncode


def run_codex(gate, home, body, env, adapter=CODEX):
    data = json.dumps(payload(home, body, turn_id="turn-1", model="gpt-test", permission_mode="default"))
    run = subprocess.run([sys.executable, "-I", "-B", str(adapter), gate], input=data, capture_output=True,
                         text=True, cwd=home, env=env, timeout=60)
    return run.stdout, run.stderr, run.returncode


def lines(path):
    if not path.exists():
        return []
    return [line for line in path.read_text().split("\n") if line.strip()]


def wait_lines(path, count, timeout=5.0, settle=0.3):
    """The recording child writes after the hook has returned: poll, then give a late extra line time to show."""
    end = time.monotonic() + timeout
    while len(lines(path)) < count and time.monotonic() < end:
        time.sleep(0.02)
    time.sleep(settle)
    return lines(path)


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
    assert len(wait_lines(ledger, 1)) == 1
    assert not (locked / "ledger.jsonl").exists()


@pytest.mark.parametrize("guard", sorted(GUARDS))
def test_one_line_per_refusal_none_per_allow_and_no_command_text(guard, home):
    g = GUARDS[guard]
    ledger = home / "logs" / f"{guard}.jsonl"
    env = environment(home, **{g["env"]: str(ledger)})
    for body in (g["deny"](home), ALLOW, g["deny"](home), ALLOW):
        run_hook(guard, home, body, env)
    records = [json.loads(line) for line in wait_lines(ledger, 2)]
    text = ledger.read_text()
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
    wait_lines(ledger, 1, settle=0)
    run_hook(guard, home, g["deny"](home), env)
    parsed = []
    for line in wait_lines(ledger, 2):
        try:
            parsed.append(json.loads(line))
        except ValueError:
            parsed.append(None)
    assert parsed[0] is None and parsed[1]["rule"] == g["rule"] and len(parsed) == 2


def test_forty_refusals_at_once_give_forty_lines(home):
    g = GUARDS["git-guardian"]
    ledger = home / "ledger.jsonl"
    argv = [sys.executable, "-I", "-B", str(LAUNCHER), *registered("git-guardian"), str(g["hook"])]
    procs = [subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              cwd=home, env=environment(home, **{g["env"]: str(ledger)})) for _ in range(40)]
    body = json.dumps(payload(home, g["deny"](home))).encode()
    for proc in procs:
        proc.communicate(body, timeout=60)
    assert {proc.returncode for proc in procs} == {2}
    assert [json.loads(line)["rule"] for line in wait_lines(ledger, 40, timeout=15)] == ["gg.reset-hard"] * 40


@pytest.mark.parametrize("gate,guard,body,rule", [
    ("git-guardian", "git-guardian", {"tool_name": "Bash", "tool_input": {"command": "git reset --hard HEAD~1"}},
     "gg.reset-hard"),
    ("human-confirm", "human-confirm-gate", {"tool_name": "Bash", "tool_input": {
        "command": "git push --force origin HEAD:refs/heads/ledger-test"}}, "hc.force"),
])
def test_codex_adapter_refusals_are_recorded_once_as_codex(gate, guard, body, rule, home):
    ledger = home / "ledger.jsonl"
    stdout, _, code = run_codex(gate, home, body, environment(home, **{GUARDS[guard]["env"]: str(ledger)}))
    assert code == 0 and json.loads(stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    records = [json.loads(line) for line in wait_lines(ledger, 1)]
    assert [(r["guard"], r["rule"], r["harness"], r["tool"]) for r in records] == [(guard, rule, "codex", "shell")]


def test_codex_apply_patch_batch_records_one_line_with_unchanged_bytes(home):
    # git-guardian judges a patch in-process (--guardian-batch) and stops at its first refusal.
    patch = ("*** Begin Patch\n*** Add File: notes.txt\n+x\n*** Add File: credentials.json\n+x\n"
             "*** Add File: .env\n+x\n*** End Patch")
    body = {"tool_name": "apply_patch", "tool_input": {"command": patch}}
    ledger = home / "ledger.jsonl"
    on = run_codex("git-guardian", home, body, environment(home, GIT_GUARDIAN_LEDGER=str(ledger)))
    off = run_codex("git-guardian", home, body,
                    environment(home, GIT_GUARDIAN_LEDGER=str(ledger), GOLEMS_GUARD_LEDGER_OFF="1"))
    assert on == off and on[2] == 0
    assert json.loads(on[0])["hookSpecificOutput"]["permissionDecision"] == "deny"
    records = [json.loads(line) for line in wait_lines(ledger, 1)]
    assert [(r["rule"], r["harness"], r["tool"]) for r in records] == [("gg.secret-file-write", "codex", "write")]


@pytest.mark.parametrize("guard", sorted(GUARDS))
def test_a_slow_write_never_changes_the_answer(guard, home):
    # A write that straddles the old 1 s limit: the guard no longer waits for it at all.
    g = GUARDS[guard]
    ledger = home / "ledger.jsonl"
    want = run_hook(guard, home, g["deny"](home), environment(home, GOLEMS_GUARD_LEDGER_OFF="1",
                                                                **{g["env"]: str(ledger)}))
    runs = 8
    for index, delay in enumerate(("0.98", "1.0", "1.02", "1.05") * (runs // 4)):
        release = home / f"release-{index}"
        env = environment(home, WRITE_RELEASE=str(release), **{g["env"]: str(ledger)})
        got = run_hook(guard, home, g["deny"](home), env, f"slow:{delay}")
        release.touch()
        assert got == want
    assert len(wait_lines(ledger, runs, timeout=8)) == runs
    assert not list(home.glob("release-*.waited"))


def hung_tree(home, mode, seconds=30):
    """A copy of the three guards, the launcher and the Codex adapter whose ledger helper hangs for
    `seconds`, either while it loads or just before it writes. The hanging child leaves its pid in <home>/pids."""
    tree = home / "tree"
    copy_tree(tree)
    # Give the other hooks and adapters time to start before checking all five children.
    if mode in ("load", "write"):
        for guard in GUARDS.values():
            hook = tree / guard["hook"].relative_to(ROOT)
            source = hook.read_text()
            assert source.count("signal.alarm(5)") == 1
            hook.write_text(source.replace("signal.alarm(5)", "signal.alarm(12)"))
    shutil.copytree(ROOT / "scripts/hooks", tree / "scripts/hooks", ignore=shutil.ignore_patterns("__pycache__"))
    for extra in ("skills/golem-powers/tmp-block",):
        shutil.copytree(ROOT / extra, tree / extra, ignore=shutil.ignore_patterns("tests", "evals", "__pycache__"))
    (home / "pids").mkdir()
    helper = tree / "skills/golem-powers/_shared/refusal_ledger.py"
    hang = ("import os as _os, time as _time\n"
            "def _hang():\n"
            f"    open({str(home / 'pids')!r} + '/' + str(_os.getpid()), 'w').close()\n"
            f"    _time.sleep({seconds})\n")
    text = helper.read_text()
    if mode == "until-answer":
        hang += (f"    while not _os.path.exists({str(home / 'answered')!r}):\n"
                 "        _time.sleep(0.01)\n")
    if mode in ("load", "until-answer"):
        text = hang + "_hang()\n" + text
    else:
        assert "        os.write(fd, line)\n" in text
        text = hang + text.replace("        os.write(fd, line)\n", "        _hang()\n        os.write(fd, line)\n")
    helper.write_text(text)
    return tree


def pids(home):
    return sorted(int(p.name) for p in (home / "pids").iterdir())


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_hung_helper_never_holds_the_refusal_and_its_child_ends_itself(home):
    # Overlap the two 12 s alarms. Each mode has its own hooks, pids and ledger.
    with ThreadPoolExecutor(max_workers=2) as pool:
        checks = [pool.submit(check_hung_helper, mode, home / mode) for mode in ("load", "write")]
        for check in checks:
            check.result()


def check_hung_helper(mode, home):
    (home / "private").mkdir(parents=True)
    tree = hung_tree(home, mode)
    ledger = home / "ledger.jsonl"
    for guard, g in sorted(GUARDS.items()):
        off = run_hook(guard, home, g["deny"](home), environment(home, GOLEMS_GUARD_LEDGER_OFF="1"))
        # subprocess.run returns only once the hook has exited AND its pipes have closed.
        got = run_hook(guard, home, g["deny"](home), environment(home, **{g["env"]: str(ledger)}),
                       hook=tree / g["hook"].relative_to(ROOT), launcher=tree / "scripts/hooks/fail-open.py")
        assert got == off, (guard, got)
    # All three recorders must still be alive after the answers. Joining even
    # one would wait for its alarm and leave a dead child here.
    end = time.monotonic() + 3
    while len(pids(home)) < 3 and time.monotonic() < end:
        time.sleep(0.02)
    assert len(pids(home)) == 3 and all(alive(pid) for pid in pids(home)), pids(home)
    for guard, gate in sorted(CODEX_GATES.items()):
        g, body = GUARDS[guard], {"tool_name": "Bash", "tool_input": {"command": CODEX_DENY[guard][0]}}
        want = run_codex(gate, home, body, environment(home, GOLEMS_GUARD_LEDGER_OFF="1"))
        started = time.monotonic()
        got = run_codex(gate, home, body, environment(home, **{g["env"]: str(ledger)}),
                        adapter=tree / "scripts/hooks/codex-policy-hook.py")
        assert got == want and time.monotonic() - started < 3.0, (guard, got)
        assert json.loads(got[0])["hookSpecificOutput"]["permissionDecision"] == "deny"
    # The adapter kills each gate's process group as soon as the gate returns; the recording child
    # is in its own group, so it still gets this far.
    end = time.monotonic() + 3
    while len(pids(home)) < 5 and time.monotonic() < end:
        time.sleep(0.02)
    children = pids(home)
    assert len(children) == 5 and all(alive(pid) for pid in children), children
    # Allow 16s for the fixture's 12s alarm to end each child before the 30s hang finishes.
    end = time.monotonic() + 16
    while any(alive(pid) for pid in children) and time.monotonic() < end:
        time.sleep(0.1)
    assert not any(alive(pid) for pid in children), [pid for pid in children if alive(pid)]
    assert lines(ledger) == []


@pytest.mark.parametrize("guard", sorted(CODEX_DENY))
def test_a_codex_record_outlives_the_adapters_group_kill(guard, home):
    # The adapter kills the gate's process group as soon as the gate answers. A recorder whose helper
    # takes 1 s to load is still working then; it must be outside that group to write its line.
    command, rule = CODEX_DENY[guard]
    tree = hung_tree(home, "until-answer", seconds=1)
    ledger = home / "ledger.jsonl"
    got = run_codex(CODEX_GATES[guard], home, {"tool_name": "Bash", "tool_input": {"command": command}},
                    environment(home, **{GUARDS[guard]["env"]: str(ledger)}),
                    adapter=tree / "scripts/hooks/codex-policy-hook.py")
    # Hold the load through the group kill even if the adapter takes over 1s.
    (home / "answered").touch()
    assert json.loads(got[0])["hookSpecificOutput"]["permissionDecision"] == "deny" and got[2] == 0
    assert [json.loads(line)["rule"] for line in wait_lines(ledger, 1)] == [rule]
    assert len(pids(home)) == 1


def load_ledger_module():
    spec = importlib.util.spec_from_file_location(
        "refusal_ledger_test", ROOT / "skills/golem-powers/_shared/refusal_ledger.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_three_guards_carry_the_same_recording_function():
    sources = {}
    for guard, g in GUARDS.items():
        text = g["hook"].read_text()
        found = [n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == "_record_in_child"]
        assert len(found) == 1, guard
        sources[guard] = ast.get_source_segment(text, found[0])
    assert len(set(sources.values())) == 1
    body = next(iter(sources.values()))
    for needed in ("os.fork()", "os.dup2(null, fd)", "signal.alarm(5)", "os._exit(0)"):
        assert needed in body
    # The guard process itself never touches alarm state for recording, and nothing starts a new session.
    for g in GUARDS.values():
        assert "setsid" not in g["hook"].read_text()
    helper = (ROOT / "skills/golem-powers/_shared/refusal_ledger.py").read_text()
    assert "import signal" not in helper and "signal." not in helper


RELEASE = "releases/2026.12.21-abc1234"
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


def release(prefix, receipt=True):
    """scripts/release/install.sh's layout: <prefix>/releases/<version>/ with MANIFEST.json,
    <prefix>/current -> that version, <prefix>/release.json."""
    copy_tree(prefix / RELEASE)
    (prefix / RELEASE / "MANIFEST.json").write_text("{}\n")
    if receipt:
        (prefix / "release.json").write_text("{}\n")
    link(prefix / "current", prefix / RELEASE)
    return prefix / "current"


def owner(home):
    tree = home / "Gits/golems/.worktrees/hooks-live"
    copy_tree(tree)
    return hook_paths(home, tree)


def client_default(home):
    return hook_paths(home, release(home / ".golems"))


def client_custom_prefix(home):
    return hook_paths(home, release(home / "opt/golems-client"))


def client_alias(home):
    release(home / ".golems")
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


def unpacked_release(home):
    # Extracted into the default prefix but never installed: no release.json.
    return hook_paths(home, release(home / ".golems", receipt=False))


@pytest.mark.parametrize("layout,records", [
    (owner, True), (client_default, True), (client_custom_prefix, True), (client_alias, True),
    (checkout, False), (other_worktree, False), (scratch_copy, False), (unpacked_release, False),
])
def test_installed_layouts_record_and_other_copies_stay_silent(layout, records, home):
    paths = layout(home)
    for guard, hook in sorted(paths.items()):
        argv = [sys.executable, "-I", "-B", str(LAUNCHER), *registered(guard), str(hook)]
        run = subprocess.run(argv, input=json.dumps(payload(home, GUARDS[guard]["deny"](home))),
                             capture_output=True, text=True, cwd=home, env=environment(home), timeout=60)
        assert run.returncode == 2 and "reinstall the hooks" not in run.stdout, (guard, run.stdout, run.stderr)
    for guard in sorted(paths):
        written = home / ".claude/logs" / f"{guard}-ledger.jsonl"
        got = [json.loads(line)["rule"] for line in wait_lines(written, 1 if records else 0)]
        assert got == ([GUARDS[guard]["rule"]] if records else []), (guard, layout.__name__)


def test_installed_needs_a_release_receipt_and_manifest_under_any_prefix(home):
    ledger = load_ledger_module()
    hook = "skills/golem-powers/git-guardian/hooks/pre_tool_use.py"
    custom = release(home / "srv/tools")
    assert ledger.installed(str(custom / hook))
    assert ledger.installed(str(home / "srv/tools" / RELEASE / hook))
    (home / "srv/tools/release.json").unlink()
    (home / "srv/tools/release.json").symlink_to(home / "private")
    assert not ledger.installed(str(custom / hook))  # a linked receipt is not a regular file
    (home / "srv/tools/release.json").unlink()
    (home / "srv/tools/release.json").write_text("{}\n")
    (home / "srv/tools" / RELEASE / "MANIFEST.json").unlink()
    assert not ledger.installed(str(custom / hook))  # no manifest in the version folder
    copy_tree(home / "srv/tools/releases")  # a "releases" folder that is itself the tree, not a version
    assert not ledger.installed(str(home / "srv/tools/releases" / hook))


def test_the_off_switch_silences_an_installed_tree(home, monkeypatch):
    ledger = load_ledger_module()
    for variable in DROP:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HOME", str(home))
    hook = client_default(home)["git-guardian"]
    deny = payload(home, GUARDS["git-guardian"]["deny"](home))
    ledger.record("git-guardian", "gg.reset-hard", deny, str(hook))
    written = home / ".claude/logs/git-guardian-ledger.jsonl"
    assert len(lines(written)) == 1
    monkeypatch.setenv("GOLEMS_GUARD_LEDGER_OFF", "1")
    ledger.record("git-guardian", "gg.reset-hard", deny, str(hook))
    assert len(lines(written)) == 1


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
    assert [json.loads(line)["rule"] for line in wait_lines(ledger, 1)] == [rule]


def test_basename_override_creates_ledger(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GOLEMS_GUARD_LEDGER_OFF", raising=False)
    monkeypatch.setenv("GIT_GUARDIAN_LEDGER", "counts.jsonl")
    load_ledger_module().record("git-guardian", "gg.deadline", None, "")
    assert [json.loads(line)["rule"] for line in lines(tmp_path / "counts.jsonl")] == ["gg.deadline"]


def test_basename_override_appends_to_existing_ledger(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GOLEMS_GUARD_LEDGER_OFF", raising=False)
    monkeypatch.setenv("HUMAN_CONFIRM_GATE_LEDGER", "counts.jsonl")
    target = tmp_path / "counts.jsonl"
    target.write_text('{"rule":"hc.force"}\n')
    load_ledger_module().record("human-confirm-gate", "hc.lease", None, "")
    assert [json.loads(line)["rule"] for line in lines(target)] == ["hc.force", "hc.lease"]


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


@pytest.fixture(scope="module")
def counter_total():
    # Resolve PATH shims before any test changes HOME so they don't install Node in each fixture.
    node = subprocess.run(["node", "-p", "process.execPath"], cwd=ROOT, env=environment(Path.home()),
                          capture_output=True, text=True, check=True, timeout=60).stdout.strip()

    def total(cwd, env, *args):
        run = subprocess.run([node, str(ROOT / "scripts/guards/refusal-count.mjs"), "--total", *args],
                             cwd=cwd, env=env, capture_output=True, text=True, check=True)
        return run.stdout

    return total


@pytest.mark.parametrize("guard", sorted(GUARDS))
def test_counter_reads_home_override(guard, tmp_path, monkeypatch, counter_total):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GOLEMS_GUARD_LEDGER_OFF", raising=False)
    g = GUARDS[guard]
    env = environment(home, **{g["env"]: "~/counts.jsonl"})
    monkeypatch.setenv("HOME", env["HOME"])
    monkeypatch.setenv(g["env"], env[g["env"]])
    load_ledger_module().record(guard, g["rule"], None, "")
    assert [json.loads(line)["rule"] for line in lines(home / "counts.jsonl")] == [g["rule"]]

    assert counter_total(tmp_path, env) == "1 incomplete\n"


def test_counter_keeps_legacy_home_override_literal(tmp_path, counter_total):
    literal = tmp_path / "~"
    literal.mkdir()
    (literal / "counts.jsonl").write_text('{"ts":"2026-12-22","rule":"parse-error"}\n')
    env = environment(tmp_path, HEREDOC_GUARD_LEDGER="~/counts.jsonl")
    assert counter_total(tmp_path, env) == "1 incomplete\n"


def test_counter_keeps_explicit_home_override_dir_literal(tmp_path, counter_total):
    literal = tmp_path / "~" / "logs"
    literal.mkdir(parents=True)
    (literal / "git-guardian-ledger.jsonl").touch()
    env = environment(tmp_path, GIT_GUARDIAN_LEDGER="~/counts.jsonl")
    assert counter_total(tmp_path, env, "--dir", "~/logs") == "0 incomplete\n"


def test_counter_keeps_tilde_filename_literal(tmp_path, counter_total):
    (tmp_path / "~counts.jsonl").touch()
    env = environment(tmp_path, GIT_GUARDIAN_LEDGER="~counts.jsonl")
    assert counter_total(tmp_path, env) == "0 incomplete\n"


def test_counter_rule_lists_match_the_writer():
    ledger = load_ledger_module()
    script = ("import('./scripts/guards/refusal-count.mjs').then(m => console.log(JSON.stringify("
              "Object.fromEntries(m.LEDGERS.filter(l => l.schema === 1).map(l => [l.guard, l.rules])))))")
    run = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True,
                         text=True, check=True, env={"PATH": os.environ.get("PATH", "")})
    assert {k: sorted(v) for k, v in json.loads(run.stdout).items()} == {
        k: sorted(v) for k, v in ledger.RULES.items()}
