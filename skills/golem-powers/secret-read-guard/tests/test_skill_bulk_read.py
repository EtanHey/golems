"""One shell call may not print two or more whole SKILL.md files over 30,000 bytes.

Real hook events through both entry points (the Claude launcher and the Codex
adapter), with invented skill files in a scratch home.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[4]
HOOK = ROOT / "skills/golem-powers/secret-read-guard/hooks/secret-read-guard-pretooluse.py"
LAUNCHER = ROOT / "scripts/hooks/fail-open.py"
ADAPTER = ROOT / "scripts/hooks/codex-policy-hook.py"
LINE = "x" * 99 + "\n"


@pytest.fixture
def world():
    base = ROOT / "docs.local/secret-read-guard-tests"
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as d:
        home = Path(d) / "home"
        skills = home / "skills"
        for name, lines in (("big-a", 200), ("big-b", 200), ("small-c", 5), ("small-d", 5), ("huge", 400)):
            (skills / name).mkdir(parents=True)
            (skills / name / "SKILL.md").write_text(LINE * lines)  # 200 lines = 20,000 bytes
        (skills / "big-a" / "notes.md").write_text(LINE * 200)
        for name in ("vast-a", "vast-b"):
            (skills / name).mkdir()
            (skills / name / "SKILL.md").write_bytes(b"x" * 4194306)
        (home / "linked").mkdir()
        (home / "linked" / "big-b").symlink_to(skills / "big-b")
        (home / "repo").mkdir()
        yield {"home": home, "skills": skills, "ledger": Path(d) / "ledger.jsonl"}


def decide(w, command, host):
    cwd = str(w["home"] / "repo")
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}
    if host == "claude":
        argv = [sys.executable, "-I", "-B", str(LAUNCHER), "--fail-closed", str(HOOK)]
    else:
        payload["tool_input"]["cwd"] = cwd
        argv = [sys.executable, str(ADAPTER), "secret-read-guard"]
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(w["home"]), "SECRET_READ_GUARD_LEDGER": str(w["ledger"])}
    proc = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, timeout=30, env=env)
    assert proc.returncode in (0, 2)
    value = json.loads(proc.stdout)
    # The adapter reports both decisions at exit zero.
    assert (proc.returncode == 2) == (host == "claude" and value != {})
    if value == {}:
        return "allow", "", proc
    specific = value.get("hookSpecificOutput", {})
    assert specific.get("permissionDecision") == "deny"
    return "deny", specific["permissionDecisionReason"], proc


A = "~/skills/big-a/SKILL.md"
B = "~/skills/big-b/SKILL.md"

REFUSED = {
    "cat-home": f"cat {A} {B}",
    "cat-absolute": "cat {skills}/big-a/SKILL.md {skills}/big-b/SKILL.md",
    "cd-relative": "cd ~/skills && cat big-a/SKILL.md big-b/SKILL.md",
    "symlinked-folder": f"cat {A} ~/linked/big-b/SKILL.md",
    "two-calls-one-command": f"cat {A}; echo ---; cat {B}",
    "and-chain": f"cat {A} && cat {B}",
    "glob": "cat ~/skills/big-*/SKILL.md",
    "head-covering": f"head -n 500 {A} {B}",
    "head-dash-count": f"head -1000 {A} {B}",
    "tail-from-one": f"tail -n +1 {A} {B}",
    "head-bytes-covering": f"head -c 20000 {A} {B}",
    "sed-separate-after-other-file": f"sed -s -n '1,200p' ~/skills/big-a/notes.md {A} {B}",
    "sed-p-very-large": "sed -n p ~/skills/vast-a/SKILL.md ~/skills/vast-b/SKILL.md",
    "sed-dollar-very-large": "sed -n '1,$p' ~/skills/vast-a/SKILL.md ~/skills/vast-b/SKILL.md",
    "tail-from-one-very-large": "tail -n +1 ~/skills/vast-a/SKILL.md ~/skills/vast-b/SKILL.md",
    "sed-whole": f"sed -n '1,400p' {A} {B}",
    "sed-p": f"sed -n p {A} {B}",
    "sed-dollar": f"sed -n '1,$p' {A} {B}",
    "stdout-redirect-to-stdout": f"cat {A} {B} > /dev/stdout",
    "stderr-to-null": f"cat {A} {B} 2>/dev/null",
    "stderr-appended-to-null": f"cat {A} {B} 2>> /dev/null",
    "group-stderr-to-null": f"{{{{ cat {A}; cat {B}; }}}} 2>/dev/null",
    "pipe-in-earlier-segment": f"echo hi | wc -l; cat {A} {B}",
}

ALLOWED = {
    "one-whole-file": f"cat {A}",
    "one-file-over-limit": "cat ~/skills/huge/SKILL.md",
    "two-small": "cat ~/skills/small-c/SKILL.md ~/skills/small-d/SKILL.md",
    "big-plus-small": f"cat {A} ~/skills/small-c/SKILL.md",
    "same-file-twice": f"cat {A} {A}",
    "not-skill-named": f"cat ~/skills/big-a/notes.md {B}",
    "head-range": f"head -n 50 {A} {B}",
    "head-default": f"head {A} {B}",
    "tail-range": f"tail -n 20 {A} {B}",
    "sed-range": f"sed -n '1,120p' {A} {B}",
    "sed-range-cut-second": f"sed -n '1,300p' {A} {B}",
    "sed-other-start": f"sed -n '5,400p' {A} {B}",
    "grep": f"grep -n Rule {A} {B}",
    "wc": f"wc -c {A} {B}",
    "ls": "ls ~/skills/big-a ~/skills/big-b",
    "git-diff": f"git diff -- {A} {B}",
    "redirect": f"cat {A} {B} > ~/repo/out.txt",
    "append-redirect": f"cat {A} {B} >> ~/repo/out.txt",
    "stdout-to-null": f"cat {A} {B} >/dev/null",
    "quoted-stdout-to-null": f"cat {A} {B} >\"/dev/null\" 2>/dev/null",
    "file-named-dash": f"cat {A} {B} > -",
    "sed-range-other-file-first": f"sed -n '1,400p' ~/skills/big-a/notes.md {A} {B}",
    "sed-range-stdin-first": f"echo hi | sed -n '1,400p' - {A} {B}",
    "head-bytes-one-short": "head -c 4194304 ~/skills/vast-a/SKILL.md ~/skills/vast-b/SKILL.md",
    "both-to-null": f"cat {A} {B} >/dev/null 2>&1",
    "stdout-to-null-beside-stderr": f"cat {A} {B} >/dev/null; ls 2>/dev/null",
    "pipe-head": f"cat {A} {B} | head -50",
    "pipe-wc": f"cat {A} {B} | wc -c",
    "group-pipe": f"{{ cat {A}; cat {B}; }} | head -40",
    "loop-redirect": f"for f in {A} {B}; do cat $f; done > ~/repo/out.txt",
    "substitution": f"x=$(cat {A} {B}); echo ${{#x}}",
    "commit-message": f"git commit -m 'cat {A} {B}'",
    "echo-mention": f"echo cat {A} {B}",
    "heredoc-mention": f"cat > ~/repo/note.md <<'EOF'\ncat {A} {B}\nEOF",
    "missing-file": f"cat {A} ~/skills/nope/SKILL.md",
    "bat-range": f"bat -r 1:40 {A} {B}",
}


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("case", sorted(REFUSED))
def test_whole_skill_files_over_limit_are_refused(world, host, case):
    command = REFUSED[case].format(skills=world["skills"])
    decision, reason, proc = decide(world, command, host)
    assert decision == "deny", (case, proc.stdout, proc.stderr)
    assert "whole SKILL.md files in one call" in reason, reason
    assert "one file per call with the Read tool" in reason, reason
    assert "only the section your brief names" in reason, reason


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("case", sorted(ALLOWED))
def test_other_reads_pass(world, host, case):
    decision, reason, proc = decide(world, ALLOWED[case], host)
    assert decision == "allow", (case, reason, proc.stderr)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_successful_cd_counts_only_the_printed_skill(world, host):
    repo = world["home"] / "repo"
    (repo / "child").mkdir()
    for folder in (repo, repo / "child"):
        (folder / "SKILL.md").write_text(LINE * 200)
    command = "cd child && cat SKILL.md"
    decision, reason, _ = decide(world, "cd child & cat SKILL.md child/SKILL.md", host)
    assert decision == "deny" and "whole SKILL.md files" in reason
    for extra in (" ../SKILL.md", " " + B, "; cat " + B):
        decision, reason, _ = decide(world, command + extra, host)
        assert decision == "deny" and "whole SKILL.md files" in reason
    decision, reason, proc = decide(world, command, host)
    assert proc.returncode == 0 and decision == "allow", (reason, proc.stderr)


def test_refusal_is_filed_under_its_own_rule(world):
    decide(world, f"cat {A} {B}", "claude")
    entries = [json.loads(line) for line in world["ledger"].read_text().splitlines()]
    assert [e["rule"] for e in entries] == ["skill-bulk-read"]
