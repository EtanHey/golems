#!/usr/bin/env python3
"""Fail-closed Claude PreToolUse gate on T3 dispatches to an Antigravity child.

An Antigravity thread runs with no guard hooks, so its brief is the only thing
between it and a secrets file, an install, a build or a dev server. This gate
reads the dispatch text plus the brief files it names and refuses the dispatch
when any of them (1) names a secrets file, (2) asks for an install, (3) asks for
a build, (4) asks for a dev server, or (5) lacks the hard-rules block. Contract:
../SKILL.md. Secrets come from secret-read-guard/secret-files.json only.
"""
import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != _HERE] + [_HERE]

import importlib.util
import json
import re
import stat
from datetime import datetime
from hashlib import sha256

SKILLS_DIR = os.path.dirname(os.path.dirname(_HERE))
HARD_RULES = os.path.join(SKILLS_DIR, "agent-routing", "references", "antigravity-hard-rules.md")
SECRET_PATHS = os.path.join(SKILLS_DIR, "secret-read-guard", "hooks", "secret_paths.py")
MAX_INPUT_BYTES = 1024 * 1024
MAX_BRIEFS = 5
MAX_BRIEF_BYTES = 256 * 1024

DISPATCH = re.compile(r"^mcp__(?:t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__"
                      r"(delegate_task|t3_thread_launch|create_threads)$")
ANTIGRAVITY = re.compile(r"^antigravity(?:[-_].*)?$", re.IGNORECASE)

# Commands are matched case-sensitively, as a shell would run them, so prose
# such as "a Vite app" does not trip a check. `next` and `vite` are also plain
# words ("the next build"), so they count only in command position: at a line or
# code-span start, after a shell operator, or after a package runner.
COMMAND_START = r"(?:^\s*(?:\$\s+)?|[`;|&]\s*|\b(?:npx|bunx|pnpm\s+exec|pnpm\s+dlx|pnpm|yarn)\s+)"
INSTALL = [re.compile(p) for p in (
    r"\bnpm\s+(?:ci|install|i)\b",
    r"\b(?:pnpm|bun|yarn)\s+(?:install|add|i)\b",
    r"\bpip3?\s+install\b",
    r"\buv\s+sync\b",
    r"\bbrew\s+install\b",
)]
BUILD = [re.compile(p, re.MULTILINE) for p in (
    r"\b(?:npm|pnpm|bun|yarn)\s+run\s+build\b",
    r"\b(?:pnpm|bun|yarn)\s+build\b",
    COMMAND_START + r"next\s+build\b",
    r"\bswift\s+build\b",
    r"\bxcodebuild\b",
    r"\bcargo\s+build\b",
)]
DEV_SERVER = [re.compile(p, re.MULTILINE) for p in (
    r"\b(?:npm|pnpm|bun|yarn)\s+run\s+dev\b",
    r"\b(?:pnpm|bun|yarn)\s+dev\b",
    COMMAND_START + r"next\s+dev\b",
    r"\b(?:npx|bunx|pnpm\s+exec|pnpm\s+dlx|pnpm|yarn)\s+vite\b",
    r"\bvite\s+(?:dev|serve|preview)\b",
    # `vite` run on its own: at a line or code-span start, or after a shell operator.
    r"(?:^\s*(?:\$\s+)?|[`;|&]\s*)vite(?=\s*(?:$|[`;|&]|-))",
)]

TOKEN = re.compile(r"[^\s`'\"<>()\[\],;|&=]+")
READ_AND_FOLLOW = re.compile(r"\bread\s+and\s+follow\s+[`'\"]?([^\s`'\"<>]+)", re.IGNORECASE)
REPORT_TARGET = re.compile(r"\breport\s+to\s+[`'\"]?$", re.IGNORECASE)
TRAILING = ".,:;!?"

CHECKS = {
    1: "names a secrets file",
    2: "asks for an install",
    3: "asks for a build",
    4: "asks for a dev server",
    5: "lacks the hard-rules block",
}


class Refusal(Exception):
    """A named brief that cannot be read, or a hit on a cap: the gate fails closed."""


def ledger(entry):
    try:
        path = os.path.expanduser(os.environ.get(
            "ANTIGRAVITY_BRIEF_GATE_LEDGER", "~/.claude/logs/antigravity-brief-gate-ledger.jsonl"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("ledger must be a regular file")
            os.write(fd, (json.dumps(entry) + "\n").encode())
        finally:
            os.close(fd)
    except OSError:
        pass


def deny(reason, text="", rule="brief"):
    ledger({"ts": datetime.now().astimezone().isoformat(), "rule": rule,
            "input_sha256": sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()})
    message = f"Blocked: ANTIGRAVITY-BRIEF-GATE refused this Antigravity dispatch. {reason}"
    print(json.dumps({"decision": "block", "reason": message, "hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": message}}))
    print(message, file=sys.stderr)
    return 2


def load_secret_list(home):
    spec = importlib.util.spec_from_file_location("antigravity_brief_gate_secret_paths", SECRET_PATHS)
    if spec is None or spec.loader is None:
        raise Refusal("the secret-read-guard list could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.load(home)


def load_marker():
    with open(HARD_RULES, encoding="utf-8") as stream:
        marker = stream.readline().strip()
    if not (marker.startswith("<!--") and marker.endswith("-->")):
        raise Refusal("the hard-rules file has no marker line")
    return marker


def expand(word, home):
    for prefix in ("~/", "$HOME/", "${HOME}/"):
        if word.startswith(prefix):
            return home + "/" + word[len(prefix):]
    return word


def words(text):
    """(start, word) pairs of path-like words, trailing punctuation dropped."""
    for match in TOKEN.finditer(text):
        word = match.group(0).rstrip(TRAILING)
        if word:
            yield match.start(), word


def dispatches(tool, tool_input):
    """(provider ids, text) for each child this call starts."""
    if not isinstance(tool_input, dict):
        raise ValueError("tool_input must be an object")
    if tool == "create_threads":
        threads = tool_input.get("threads")
        if not isinstance(threads, list):
            raise ValueError("threads must be a list")
        for thread in threads:
            if not isinstance(thread, dict):
                raise ValueError("each thread must be an object")
            target = thread.get("target") if isinstance(thread.get("target"), dict) else {}
            yield [target.get("providerInstanceId"), target.get("driverKind")], thread.get("prompt")
    elif tool == "t3_thread_launch":
        selection = tool_input.get("modelSelection") if isinstance(tool_input.get("modelSelection"), dict) else {}
        yield [selection.get("instanceId")], tool_input.get("message")
    else:
        target = tool_input.get("target") if isinstance(tool_input.get("target"), dict) else {}
        yield [target.get("providerInstanceId"), target.get("driverKind")], tool_input.get("task")


def is_antigravity(ids):
    return any(isinstance(value, str) and ANTIGRAVITY.match(value.strip()) for value in ids)


def named_briefs(text, cwd, home):
    """Brief paths the dispatch text names: `Read and follow <path>` (must be
    readable) and any absolute `.md` path that exists. A `Report to <path>`
    target is where the child writes, not a brief, so it is not read."""
    required, optional = [], []
    for match in READ_AND_FOLLOW.finditer(text):
        path = expand(match.group(1).rstrip(TRAILING), home)
        if not os.path.isabs(path):
            if not cwd:
                raise Refusal(f"named brief {match.group(1)!r} is relative and the dispatch has no cwd")
            path = os.path.join(cwd, path)
        required.append(path)
    for start, word in words(text):
        if REPORT_TARGET.search(text[max(0, start - 40):start]):
            continue
        path = expand(word, home)
        if path.endswith(".md") and os.path.isabs(path) and os.path.isfile(path):
            optional.append(path)
    seen, out = set(), []
    for path in required + optional:
        key = os.path.realpath(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def read_briefs(paths, secrets):
    if len(paths) > MAX_BRIEFS:
        raise Refusal(f"the dispatch names {len(paths)} brief files; the cap is {MAX_BRIEFS}")
    texts, total = [], 0
    for path in paths:
        if secrets.is_secret(path):
            continue  # never open a secrets file; check 1 already names it
        try:
            if not os.path.isfile(path):
                raise OSError("not a file")
            size = os.path.getsize(path)
            total += size
            if total > MAX_BRIEF_BYTES:
                raise Refusal(f"the named briefs pass {MAX_BRIEF_BYTES // 1024} KB")
            with open(path, "rb") as stream:
                data = stream.read(MAX_BRIEF_BYTES + 1)
        except OSError:
            raise Refusal(f"named brief {os.path.basename(path)!r} could not be read") from None
        texts.append(data.decode("utf-8", errors="replace"))
    return texts


def secret_hit(text, secrets, home):
    """The first secrets-file word, as its basename so no home path is echoed."""
    for _, word in words(text):
        path = expand(word, home)
        if (os.path.isabs(path) and secrets.path_pattern_match(os.path.normpath(path))) \
                or secrets.name_mentioned(word):
            return os.path.basename(word.rstrip("/")) or word
    return None


def first_hit(patterns, text):
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            return match.group(0).strip()
    return None


def judge(text, cwd, home, secrets, marker):
    """{check number: evidence} for one Antigravity child; empty means allow."""
    if not isinstance(text, str):
        text = ""
    sources = [text] + read_briefs(named_briefs(text, cwd, home), secrets)
    failed = {}
    for source in sources:
        for number, hit in ((1, secret_hit(source, secrets, home)), (2, first_hit(INSTALL, source)),
                            (3, first_hit(BUILD, source)), (4, first_hit(DEV_SERVER, source))):
            if hit and number not in failed:
                failed[number] = hit
    if not any(line.strip() == marker for source in sources for line in source.splitlines()):
        failed[5] = "no marker line"
    return failed


def main():
    text = ""
    try:
        raw = sys.stdin.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise Refusal("the hook input passes 1 MB")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not isinstance(payload.get("tool_name"), str):
            raise ValueError("invalid tool payload")
        match = DISPATCH.match(payload["tool_name"])
        if not match:
            print("{}")
            return 0
        children = [(ids, body) for ids, body in dispatches(match.group(1), payload.get("tool_input"))
                    if is_antigravity(ids)]
        if not children:
            print("{}")
            return 0
        text = "\n".join(body for _, body in children if isinstance(body, str))
        home = os.path.normpath(os.environ.get("HOME") or os.path.expanduser("~"))
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else ""
        secrets = load_secret_list(home)
        marker = load_marker()
        failed = {}
        for _, body in children:
            for number, hit in judge(body, cwd, home, secrets, marker).items():
                failed.setdefault(number, hit)
        if not failed:
            print("{}")
            return 0
        parts = "; ".join(f"{n} {CHECKS[n]} ({failed[n][:80]})" for n in sorted(failed))
        return deny(f"Failed: {parts}. An Antigravity child never installs, builds, runs a dev server "
                    "or touches a secrets file: drop those steps (a \"don't\" line naming one trips "
                    "this too; the hard rules already forbid them), and carry the hard rules by naming "
                    "skills/golem-powers/agent-routing/references/antigravity-hard-rules.md in the task "
                    "(Read and follow <its absolute path>) or pasting it whole.",
                    text, "checks-" + "".join(str(n) for n in sorted(failed)))
    except Refusal as exc:
        return deny(f"It could not check the brief: {exc}. Name at most {MAX_BRIEFS} readable brief "
                    f"files under {MAX_BRIEF_BYTES // 1024} KB in all.", text, "fail-closed")
    except Exception as exc:
        cause = type(exc).__name__ if type(exc) is not ValueError else str(exc)[:80]
        return deny(f"It could not check the brief ({cause}).", text, "error")


if __name__ == "__main__":
    sys.exit(main())
