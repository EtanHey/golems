"""antigravity-brief-gate: every payload goes to the real hook over stdin.

Behavioural baseline: with the hook file absent (master before this gate), an
Antigravity dispatch meets no PreToolUse hook and is allowed. The harness then
reports the ungated result (exit 0, `{}`), so every deny case fails.
"""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[4]
HOOK = Path(os.environ.get("ANTIGRAVITY_BRIEF_GATE_HOOK",
                           ROOT / "skills/golem-powers/antigravity-brief-gate/hooks/antigravity-brief-gate-pretooluse.py"))
HARD_RULES = ROOT / "skills/golem-powers/agent-routing/references/antigravity-hard-rules.md"
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
MARKER = "<!-- antigravity-hard-rules v1 -->"
DELEGATE = "mcp__t3-code__delegate_task"
DESIGN_HELP = (f"{MARKER}\nDesign help on the tokenlayer dashboard's usage card: propose spacing and colour "
               "changes for a Vite app, as a written report. Write nothing.")


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return {"home": home, "cwd": tmp_path, "ledger": tmp_path / "ledger.jsonl"}


def run(env, tool, tool_input, launcher=False, cwd=None):
    payload = {"hook_event_name": "PreToolUse", "session_id": "t", "cwd": str(cwd or env["cwd"]),
               "tool_name": tool, "tool_input": tool_input}
    if not HOOK.exists():
        return 0, {}, ""  # no hook registered: the dispatch runs ungated
    argv = [sys.executable, "-I", "-B"]
    # The installer registers the watchdog at the manifest timeout (5 s) minus 1 s.
    argv += [str(LAUNCHER), "--fail-closed", "--budget", "4", str(HOOK)] if launcher else [str(HOOK)]
    proc = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, timeout=20,
                          env={"PATH": os.environ["PATH"], "HOME": str(env["home"]),
                               "ANTIGRAVITY_BRIEF_GATE_LEDGER": str(env["ledger"])})
    return proc.returncode, json.loads(proc.stdout or "{}"), proc.stderr


def agy(task, **target):
    return {"task": task, "role": "design", "target": {"providerInstanceId": "antigravity", **target}}


def denied(result, *checks):
    code, out, _ = result
    reason = out.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")
    assert code == 2 and out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny", result
    for check in checks:
        assert check in reason, (check, reason)
    return reason


def allowed(result):
    assert result[0] == 0 and result[1] == {}, result


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# ---- deny: each of checks 1 to 5 on its own ----

@pytest.mark.parametrize("line", [
    "Copy apps/web/.env.local from the main checkout into your worktree.",
    "Read ~/.config/golems/openai-api.env for the key.",
    "Use the token in $HOME/.codex/auth.json.",
    "cp ../.mcp.json .",
    "Read the proxy keys in ~/.cli-proxy-api/keys for the endpoint.",  # a `paths` entry, no listed name
])
def test_check1_secrets_file_denies(env, line):
    denied(run(env, DELEGATE, agy(f"{MARKER}\n{line}")), "1 names a secrets file")


@pytest.mark.parametrize("line", ["Run `npm ci` first.", "npm install", "bun install", "pnpm add zod",
                                  "yarn install", "pip install rich", "uv pip install rich", "uv sync",
                                  "brew install jq", "npm i -D vitest"])
def test_check2_install_denies(env, line):
    denied(run(env, DELEGATE, agy(f"{MARKER}\n{line}")), "2 asks for an install")


@pytest.mark.parametrize("line", ["npm run build", "pnpm run build", "bun run build", "next build",
                                  "then run `next build`", "cd web && next build", "npx next build",
                                  "swift build", "xcodebuild -scheme App", "cargo build --release"])
def test_check3_build_denies(env, line):
    denied(run(env, DELEGATE, agy(f"{MARKER}\n{line}")), "3 asks for a build")


@pytest.mark.parametrize("line", ["npm run dev", "pnpm run dev", "bun run dev", "next dev", "npx vite",
                                  "then `vite` and open the page", "vite --port 5173", "vite preview"])
def test_check4_dev_server_denies(env, line):
    denied(run(env, DELEGATE, agy(f"{MARKER}\n{line}")), "4 asks for a dev server")


def test_check5_missing_hard_rules_denies(env):
    reason = denied(run(env, DELEGATE, agy(DESIGN_HELP.replace(MARKER + "\n", ""))),
                    "5 lacks the hard-rules block")
    assert "1 names" not in reason and "2 asks" not in reason


def test_check5_marker_must_be_a_whole_line(env):
    denied(run(env, DELEGATE, agy(DESIGN_HELP.replace(MARKER + "\n", f"see {MARKER} above\n"))), "5 lacks")


# ---- deny: checks in a named brief, provider spellings, other dispatch tools ----

def test_check_runs_on_a_read_and_follow_brief(env):
    brief = write(env["cwd"] / "briefs" / "w.md", f"{MARKER}\nThen run bun install.\n")
    denied(run(env, DELEGATE, agy(f"Read and follow {brief}")), "2 asks for an install")


def test_check_runs_on_a_bare_absolute_md_path(env):
    brief = write(env["cwd"] / "briefs" / "w.md", "Start the server with npm run dev.\n")
    denied(run(env, DELEGATE, agy(f"{MARKER}\nContext: {brief}.")), "4 asks for a dev server")


def test_relative_read_and_follow_resolves_against_cwd(env):
    write(env["cwd"] / "briefs" / "w.md", f"{MARKER}\ncp .env .env.bak\n")
    denied(run(env, DELEGATE, agy("Read and follow briefs/w.md")), "1 names a secrets file")


@pytest.mark.parametrize("target", [{"providerInstanceId": "ANTIGRAVITY"}, {"providerInstanceId": "Antigravity"},
                                    {"driverKind": "antigravity"}, {"driverKind": "AntiGravity"},
                                    {"providerInstanceId": "antigravity-2"}])
def test_provider_spellings(env, target):
    denied(run(env, DELEGATE, {"task": "npm install", "target": target}), "2 asks for an install")


@pytest.mark.parametrize("tool", ["mcp__t3_code__delegate_task", "mcp__t3-code__delegate_task",
                                  "mcp__t3code__delegate_task"])
def test_tool_spellings(env, tool):
    denied(run(env, tool, agy("npm install")), "2 asks")


def test_thread_launch(env):
    denied(run(env, "mcp__t3-code__t3_thread_launch",
               {"title": "x", "message": "npm run build", "modelSelection": {"instanceId": "antigravity", "model": "g"}}),
           "3 asks for a build", "5 lacks")


def test_create_threads_checks_each_antigravity_thread(env):
    denied(run(env, "mcp__t3_code__create_threads", {"threads": [
        {"prompt": "npm install", "target": {"providerInstanceId": "codex"}},
        {"prompt": DESIGN_HELP + "\nnext dev", "target": {"providerInstanceId": "antigravity"}},
    ]}), "4 asks for a dev server")


# ---- deny: fail closed ----

def test_missing_read_and_follow_brief_denies(env):
    denied(run(env, DELEGATE, agy(f"{MARKER}\nRead and follow {env['cwd']}/nope.md")), "could not check the brief",
           "could not be read")


def test_read_and_follow_directory_denies(env):
    (env["cwd"] / "dir").mkdir()
    denied(run(env, DELEGATE, agy(f"{MARKER}\nRead and follow {env['cwd']}/dir")), "could not be read")


def test_unreadable_brief_denies(env):
    brief = write(env["cwd"] / "locked.md", f"{MARKER}\n")
    brief.chmod(0)
    try:
        denied(run(env, DELEGATE, agy(f"Read and follow {brief}")), "could not be read")
    finally:
        brief.chmod(0o600)


def test_more_than_five_briefs_denies(env):
    paths = [write(env["cwd"] / f"b{i}.md", f"{MARKER}\n") for i in range(6)]
    denied(run(env, DELEGATE, agy("\n".join(f"Read and follow {p}" for p in paths))), "cap is 5")


def test_five_briefs_pass(env):
    paths = [write(env["cwd"] / f"b{i}.md", f"{MARKER}\nDesign notes.\n") for i in range(5)]
    allowed(run(env, DELEGATE, agy("\n".join(f"Read and follow {p}" for p in paths))))


def test_briefs_over_256_kb_deny(env):
    a = write(env["cwd"] / "a.md", MARKER + "\n" + "x" * (200 * 1024))
    b = write(env["cwd"] / "b.md", "y" * (100 * 1024))
    denied(run(env, DELEGATE, agy(f"Read and follow {a}\nRead and follow {b}")), "256 KB")


def test_non_string_antigravity_task_denies(env):
    denied(run(env, DELEGATE, {"task": 5, "target": {"providerInstanceId": "antigravity"}}), "5 lacks")


def test_malformed_dispatch_input_denies(env):
    denied(run(env, DELEGATE, "not an object"), "could not check")
    denied(run(env, "mcp__t3-code__create_threads", {"threads": "x"}), "could not check")


def test_missing_hard_rules_file_denies(env, tmp_path):
    if not HOOK.exists():
        pytest.fail("antigravity-brief-gate hook is missing")
    tree = tmp_path / "tree" / "skills" / "golem-powers"
    shutil.copytree(HOOK.parent, tree / "antigravity-brief-gate" / "hooks")
    shutil.copytree(ROOT / "skills/golem-powers/secret-read-guard", tree / "secret-read-guard",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    copy = tree / "antigravity-brief-gate" / "hooks" / HOOK.name
    proc = subprocess.run([sys.executable, "-I", "-B", str(copy)], capture_output=True, text=True, timeout=20,
                          input=json.dumps({"tool_name": DELEGATE, "cwd": str(tmp_path), "tool_input": agy(DESIGN_HELP)}),
                          env={"PATH": os.environ["PATH"], "HOME": str(env["home"]),
                               "ANTIGRAVITY_BRIEF_GATE_LEDGER": str(env["ledger"])})
    assert proc.returncode == 2 and "could not check the brief" in proc.stdout, proc


def test_registered_launcher_keeps_the_deny(env):
    denied(run(env, DELEGATE, agy("npm install"), launcher=True), "2 asks")


def test_deny_writes_one_ledger_line_without_the_text(env):
    denied(run(env, DELEGATE, agy("npm install secret-word-xyz")))
    lines = env["ledger"].read_text().splitlines()
    assert len(lines) == 1 and "secret-word-xyz" not in lines[0]
    assert json.loads(lines[0])["rule"] == "checks-25"


# ---- allow: near misses ----

def test_design_help_with_marker_passes(env):
    allowed(run(env, DELEGATE, agy(DESIGN_HELP)))


def test_naming_the_hard_rules_file_passes(env):
    allowed(run(env, DELEGATE, agy(f"Read and follow {HARD_RULES}\nDesign help: review the card spacing. Write nothing.")))


def test_hard_rules_file_trips_no_check(env):
    assert HARD_RULES.read_text().splitlines()[0] == MARKER
    allowed(run(env, DELEGATE, agy(HARD_RULES.read_text())))


@pytest.mark.parametrize("target", [{"providerInstanceId": "claudeAgent"}, {"providerInstanceId": "codex"},
                                    {"providerInstanceId": "codex-worker", "driverKind": "codex"}, {}])
def test_non_antigravity_target_with_install_is_untouched(env, target):
    allowed(run(env, DELEGATE, {"task": "cp .env.local . && npm install && npm run build && npm run dev",
                                "target": target}))


def test_other_tools_are_untouched(env):
    allowed(run(env, "Bash", {"command": "npm install"}))
    allowed(run(env, "mcp__t3-code__t3_thread_send", {"message": "npm install"}))


@pytest.mark.parametrize("line", [
    "The dashboard is a Vite app; the config is `vite.config.ts`.",
    "Copy the shape of .env.example into your notes.",
    "Keep the next build of the card simple.",
    "Leave it for the next dev cycle.",
    "Our API uses process.env.PORT.",
])
def test_prose_near_misses_pass(env, line):
    allowed(run(env, DELEGATE, agy(f"{MARKER}\n{line}")))


def test_report_target_is_not_read_as_a_brief(env):
    collab = write(env["cwd"] / "collab.md", "older post: run npm install\n" + "z" * (300 * 1024))
    allowed(run(env, DELEGATE, agy(f"{DESIGN_HELP}\nReport to {collab}, not to the lead thread.")))


def test_nonexistent_bare_md_path_is_ignored(env):
    allowed(run(env, DELEGATE, agy(f"{DESIGN_HELP}\nSee also /nowhere/plan.md.")))


# ---- Codex round 1 (#1652): each case is the reviewer's falsifier ----

def protected_brief(env):
    """A brief under ~/.cli-proxy-api (a `paths` entry), unreadable so a gate that opens it fails differently."""
    target = write(env["home"] / ".cli-proxy-api" / "brief.md", f"{MARKER}\nDesign notes.\n")
    target.chmod(0)
    return target


def restore(path):
    path.chmod(0o600)


def test_r1_f1_symlinked_brief_into_a_protected_place_denies(env):
    target = protected_brief(env)
    try:
        (env["cwd"] / "design.md").symlink_to(target)
        reason = denied(run(env, DELEGATE, agy(f"{MARKER}\nRead and follow design.md")), "1 names a secrets file")
        assert "could not" not in reason, reason  # refused on the resolved match, never opened
    finally:
        restore(target)


def test_r1_f1_relative_brief_into_a_protected_place_denies(env):
    target = protected_brief(env)
    try:
        reason = denied(run(env, DELEGATE, agy(f"{MARKER}\nRead and follow home/.cli-proxy-api/brief.md")),
                        "1 names a secrets file")
        assert "could not" not in reason, reason
    finally:
        restore(target)


def test_r1_f1_bare_md_path_symlinked_into_a_protected_place_denies(env):
    target = protected_brief(env)
    try:
        (env["cwd"] / "notes.md").symlink_to(target)
        reason = denied(run(env, DELEGATE, agy(f"{MARKER}\nContext: {env['cwd']}/notes.md.")), "1 names a secrets file")
        assert "could not" not in reason and str(env["home"]) not in reason, reason
    finally:
        restore(target)


@pytest.mark.parametrize("line", ["Copy **.env.local** from root", "Copy *.env.local* from root",
                                  "Copy _.env.local_ from root", "Copy __.env.local__ from root"])
def test_r1_f2_emphasised_secret_name_denies(env, line):
    denied(run(env, DELEGATE, agy(f"{MARKER}\n{line}")), "1 names a secrets file")


def test_r1_f2_emphasised_absolute_brief_is_read(env):
    brief = write(env["cwd"] / "brief.md", "npm install\n")
    denied(run(env, DELEGATE, agy(f"{MARKER}\nFollow the instructions in **{brief}**.")), "2 asks for an install")


@pytest.mark.parametrize("quote", ['"', "'", "`"])
def test_r1_f2_quoted_absolute_brief_with_a_space_is_read(env, quote):
    brief = write(env["cwd"] / "Design Notes.md", "npm install\n")
    denied(run(env, DELEGATE, agy(f"{MARKER}\nSee {quote}{brief}{quote}")), "2 asks for an install")


@pytest.mark.parametrize("quote", ['"', "'", "`"])
def test_r1_f2_quoted_read_and_follow_with_a_space_is_read_whole(env, quote):
    brief = write(env["cwd"] / "Design Notes.md", f"{MARKER}\nDesign notes only.\n")
    allowed(run(env, DELEGATE, agy(f"Read and follow {quote}{brief}{quote}")))
    write(brief, f"{MARKER}\nThen npm install.\n")
    denied(run(env, DELEGATE, agy(f"Read and follow {quote}{brief}{quote}")), "2 asks for an install")


@pytest.mark.parametrize("line, check", [
    ("Run next build from the app folder.", "3 asks for a build"),
    ("1. next dev --port 3000", "4 asks for a dev server"),
    ("Start vite --host localhost", "4 asks for a dev server"),
    ("vite ./web", "4 asks for a dev server"),
    ("- next build", "3 asks for a build"),
    ("2) Then run next dev.", "4 asks for a dev server"),
    ("Run vite.", "4 asks for a dev server"),
])
def test_r1_f3_ordinary_command_forms_deny(env, line, check):
    denied(run(env, DELEGATE, agy(f"{MARKER}\n{line}")), check)


@pytest.mark.parametrize("line", ["Keep the next build simple.", "the next build", "Run the next build review.",
                                  "Use vite for the bundle.", "1. The next dev cycle starts Monday."])
def test_r1_f3_prose_still_passes(env, line):
    allowed(run(env, DELEGATE, agy(f"{MARKER}\n{line}")))


def codex_batch(n, chars, fill="a"):
    return {"threads": [{"prompt": fill * chars, "target": {"providerInstanceId": "codex"}} for _ in range(n)]}


def test_r1_f4_large_all_codex_batch_is_untouched(env):
    allowed(run(env, "mcp__t3-code__create_threads", codex_batch(10, 110_000)))


@pytest.mark.parametrize("fill", ["a", "\n", "\x01"])  # \x01 is six JSON characters each (\u0001)
def test_r1_f4_schema_maximum_all_codex_batch_is_untouched(env, fill):
    allowed(run(env, "mcp__t3-code__create_threads", codex_batch(20, 120_000, fill), launcher=True))


@pytest.mark.parametrize("oversized", [False, True])
def test_r1_f4_oversized_input_with_no_antigravity_child_is_untouched(env, monkeypatch, oversized):
    # The hook adjusts sys.path on import. Keep that change local to this test.
    monkeypatch.setattr(sys, "path", sys.path.copy())
    limit = runpy.run_path(str(HOOK))["MAX_INPUT_CHARS"]
    batch = codex_batch(20, 120_000, "\x01")
    batch["threads"][0]["title"] = "t" * (2 * 1024 * 1024)
    raw = payload_json(env, "mcp__t3-code__create_threads", batch)
    if oversized:
        # JSON permits trailing whitespace. Exercise the first character past the parse bound.
        raw = raw.ljust(limit + 1)
        size = len(raw)
        assert size > limit
    else:
        assert len(raw) < limit
    allowed(run_raw(env, raw, launcher=True))


def test_r1_f4_antigravity_child_in_a_schema_maximum_batch_is_still_checked(env):
    batch = codex_batch(20, 120_000)
    batch["threads"][7] = {"prompt": f"{MARKER}\nnpm install", "target": {"providerInstanceId": "antigravity"}}
    denied(run(env, "mcp__t3-code__create_threads", batch, launcher=True), "2 asks for an install")


def test_r1_f4_oversized_input_naming_antigravity_fails_closed(env):
    # Round 2 raised the parse bound to 32 MiB, so "oversized" now means past it.
    batch = codex_batch(20, 120_000, "\x01")
    batch["threads"][0]["title"] = "t" * (33 * 1024 * 1024)
    batch["threads"][1] = {"prompt": DESIGN_HELP, "target": {"providerInstanceId": "antigravity"}}
    denied(run(env, "mcp__t3-code__create_threads", batch, launcher=True), "could not check the brief")


# ---- Codex round 2 (#1652, comment 7887912232): each case is the reviewer's falsifier ----

def run_raw(env, raw, launcher=True):
    """Send `raw` as the hook's stdin exactly, so a test controls JSON escapes and size."""
    if not HOOK.exists():
        return 0, {}, ""
    argv = [sys.executable, "-I", "-B"]
    argv += [str(LAUNCHER), "--fail-closed", "--budget", "4", str(HOOK)] if launcher else [str(HOOK)]
    proc = subprocess.run(argv, input=raw, capture_output=True, text=True, timeout=30,
                          env={"PATH": os.environ["PATH"], "HOME": str(env["home"]),
                               "ANTIGRAVITY_BRIEF_GATE_LEDGER": str(env["ledger"])})
    return proc.returncode, json.loads(proc.stdout or "{}"), proc.stderr


def payload_json(env, tool, tool_input):
    return json.dumps({"hook_event_name": "PreToolUse", "session_id": "t", "cwd": str(env["cwd"]),
                       "tool_name": tool, "tool_input": tool_input})


def test_r2_f1_second_read_and_follow_on_a_line_is_read(env):
    write(env["cwd"] / "safe.md", "Design notes only.\n")
    write(env["cwd"] / "build.md", "npm install\n")
    denied(run(env, DELEGATE, agy(f"{MARKER}\nRead and follow safe.md. Read and follow build.md.")),
           "2 asks for an install")


def test_r2_f1_second_read_and_follow_missing_denies(env):
    write(env["cwd"] / "safe.md", "Design notes only.\n")
    denied(run(env, DELEGATE, agy(f"{MARKER}\nRead and follow safe.md. Read and follow gone.md.")),
           "could not be read")


def test_r2_f1_second_read_and_follow_symlinked_into_a_protected_place_denies(env):
    write(env["cwd"] / "safe.md", "Design notes only.\n")
    target = protected_brief(env)
    try:
        (env["cwd"] / "build.md").symlink_to(os.path.relpath(target, env["cwd"]))
        reason = denied(run(env, DELEGATE, agy(f"{MARKER}\nRead and follow safe.md. Read and follow build.md.")),
                        "1 names a secrets file")
        assert "could not" not in reason, reason
    finally:
        restore(target)


@pytest.mark.parametrize("name", ["Design(v2).md", 'Design "Red" Notes.md'])
def test_r2_f2_quoted_absolute_brief_with_punctuation_is_read(env, name):
    brief = write(env["cwd"] / name, "npm install\n")
    spelled = str(brief).replace('"', '\\"')
    denied(run(env, DELEGATE, agy(f'{MARKER}\nSee "{spelled}"')), "2 asks for an install")


def test_r2_f2_quoted_read_and_follow_with_escaped_quotes_is_read_whole(env):
    write(env["cwd"] / 'Design "Red" Notes.md', "npm install\n")
    reason = denied(run(env, DELEGATE, agy(f'{MARKER}\nRead and follow "Design \\"Red\\" Notes.md"')),
                    "2 asks for an install")
    assert "could not" not in reason, reason


@pytest.mark.parametrize("line, check", [
    ("Then run: next build", "3 asks for a build"),
    ("Run **next build**", "3 asks for a build"),
    ("npx --yes vite", "4 asks for a dev server"),
    ("- vite build", "3 asks for a build"),
])
def test_r2_f3_hidden_command_forms_deny(env, line, check):
    denied(run(env, DELEGATE, agy(f"{MARKER}\n{line}")), check)


def test_r2_f4_launch_with_legacy_provider_is_checked(env):
    denied(run(env, "mcp__t3-code__t3_thread_launch",
               {"title": "review", "message": "npm install",
                "modelSelection": {"provider": "antigravity", "model": "gemini-4-neon"}}),
           "2 asks for an install", "5 lacks")


def test_r2_f4_launch_instance_id_wins_over_legacy_provider(env):
    # T3's ModelSelection decode takes `instanceId` when present: this child is Codex.
    allowed(run(env, "mcp__t3-code__t3_thread_launch",
                {"title": "review", "message": "npm install",
                 "modelSelection": {"instanceId": "codex", "provider": "antigravity", "model": "m"}}))


def test_r2_f4_target_as_json_text_is_checked(env):
    # T3's delegate_task accepts the whole target as JSON text.
    denied(run(env, DELEGATE, {"task": "npm install", "target": json.dumps({"providerInstanceId": "antigravity"})}),
           "2 asks for an install")


def reviewer_batch(prefix):
    """The reviewer's schema-valid batch: 20 Codex entries, each prompt `prefix` plus
    \\x01 to 120,000 characters, each target carrying a 55,000-character option."""
    return {"threads": [{"prompt": prefix + "\x01" * (120_000 - len(prefix)),
                         "target": {"providerInstanceId": "codex", "options": {"note": "a" * 55_000}}}
                        for _ in range(20)]}


def test_r2_f5_all_codex_batch_whose_prompts_start_with_antigravity_is_untouched(env):
    allowed(run(env, "mcp__t3-code__create_threads", reviewer_batch("antigravity"), launcher=True))


def test_r2_f5_escaped_antigravity_provider_in_raw_json_is_caught(env):
    raw = payload_json(env, "mcp__t3-code__create_threads", reviewer_batch("npm install"))
    last = raw.rindex('"providerInstanceId": "codex"')
    raw = raw[:last] + '"providerInstanceId": "\\u0061ntigravity"' + raw[last + len('"providerInstanceId": "codex"'):]
    denied(run_raw(env, raw), "2 asks for an install")


def test_r2_f5_input_past_the_bound_without_antigravity_is_untouched(env):
    batch = codex_batch(20, 120_000, "\x01")
    batch["threads"][0]["title"] = "t" * (33 * 1024 * 1024)
    allowed(run(env, "mcp__t3-code__create_threads", batch, launcher=True))


def test_r2_f5_input_past_the_bound_with_escaped_antigravity_fails_closed(env):
    batch = codex_batch(20, 120_000, "\x01")
    batch["threads"][0]["title"] = "t" * (33 * 1024 * 1024)
    raw = payload_json(env, "mcp__t3-code__create_threads", batch) + " "
    raw = raw.replace('"providerInstanceId": "codex"', '"providerInstanceId": "\\u0041NTIGRAVITY"', 1)
    denied(run_raw(env, raw), "could not check the brief")


@pytest.mark.parametrize("raw, verdict", [
    ('{"tool_name": "mcp__t3-code__delegate_task", "tool_input": {"task": "x"', "allow"),
    ('{"tool_name": "mcp__t3-code__delegate_task", "tool_input": {"target": "\\u0061ntigravity"', "deny"),
])
def test_r2_f5_unparseable_input_is_refused_only_when_it_may_name_antigravity(env, raw, verdict):
    result = run_raw(env, raw, launcher=False)
    if verdict == "allow":
        allowed(result)
    else:
        denied(result, "could not be parsed")


def test_r2_f6_vite_node_is_not_vite(env):
    allowed(run(env, DELEGATE, agy(f"{MARKER}\nRun vite-node render.ts")))
    allowed(run(env, DELEGATE, agy(f"{MARKER}\nnpx vite-node render.ts")))
    denied(run(env, DELEGATE, agy(f"{MARKER}\nRun vite --port 5173")), "4 asks for a dev server")


# ---- replay: W295's brief shape, reconstructed from the incident description ----

def test_w295_brief_shape_replay(env):
    worktree = env["cwd"] / "repo" / ".worktrees" / "dash"
    brief = write(env["cwd"] / "collab" / "briefs" / "w295.md", "\n".join([
        "# W295: dashboard card polish",
        "",
        "1. Copy the env file from the main checkout into your worktree:",
        f"   cp {env['cwd']}/repo/apps/dash/.env.local {worktree}/apps/dash/.env.local",
        "2. Install: `bun install`",
        "3. Build: `bun run build`",
        "4. Start the dev server: `bun run dev` and screenshot the card.",
        "",
    ]))
    reason = denied(run(env, DELEGATE, agy(f"Read and follow {brief}", model="gemini-4-neon")),
                    "1 names a secrets file", "2 asks for an install", "3 asks for a build",
                    "4 asks for a dev server", "5 lacks the hard-rules block")
    assert ".env.local" in reason
