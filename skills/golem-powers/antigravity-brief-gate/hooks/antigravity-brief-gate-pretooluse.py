#!/usr/bin/env python3
"""Fail-closed Claude PreToolUse gate on T3 dispatches to an Antigravity child.

An Antigravity thread runs with no guard hooks, so its brief is the only thing
between it and a secrets file, an install, a build or a dev server. This gate
reads the dispatch text plus the brief files it names and refuses the dispatch
when any of them (1) names a secrets file, (2) asks for an install, (3) asks for
a build, (4) asks for a dev server, or (5) lacks the hard-rules block. One use may
build, Neon's throwaway proof of a speed-up (use 6): it is refused instead when (6)
it misses one of that use's conditions (speedup_proof.py). Contract: ../SKILL.md.
Secrets come from secret-read-guard/secret-files.json only.
"""
import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != _HERE] + [_HERE]

import importlib.util
import json
import re
import stat

SKILLS_DIR = os.path.dirname(os.path.dirname(_HERE))
HARD_RULES = os.path.join(SKILLS_DIR, "agent-routing", "references", "antigravity-hard-rules.md")
SPEEDUP_PROOF = os.path.join(_HERE, "speedup_proof.py")
# Every way speedup_proof.py lets a brief call itself a throwaway proof holds one of these.
PROOF_HINTS = ("throw", "dispos", "discard", "merge", "delete", "binned", "scrap")
SECRET_PATHS = os.path.join(SKILLS_DIR, "secret-read-guard", "hooks", "secret_paths.py")
# Hook input is always parsed up to this bound, about twice the largest batch the
# T3 schema allows (20 create_threads entries x 120,000 characters, each at most
# six JSON characters). Provider identity comes only from the parsed JSON. Input
# past the bound, or input that does not parse, is allowed only when no JSON
# spelling of "antigravity" (any letter as itself in any case, or as a `\uXXXX`
# escape) appears anywhere in it: then no string in it can name an Antigravity
# child. Otherwise it is refused (fail closed).
MAX_INPUT_CHARS = 32 * 1024 * 1024
SCAN_CHUNK = 1024 * 1024
ENCODED_ANTIGRAVITY = re.compile("".join(
    f"(?:{c}|\\\\u00(?:{ord(c):02x}|{ord(c.upper()):02x}))" for c in "antigravity"), re.IGNORECASE)
ENCODED_MAX = len("antigravity") * len("\\u0061")
MAX_BRIEFS = 5
MAX_BRIEF_BYTES = 256 * 1024

DISPATCH = re.compile(r"^mcp__(?:t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__"
                      r"(delegate_task|t3_thread_launch|create_threads)$")
ANTIGRAVITY = re.compile(r"^antigravity(?:[-_].*)?$", re.IGNORECASE)

# Commands are matched case-sensitively, as a shell would run them, so prose
# such as "a Vite app" does not trip a check. `next` and `vite` are also plain
# words ("the next build"), so they count only in command position: at a line,
# list-item or code-span start, after a shell operator, after a package runner,
# or right after an instruction verb ("Run next build", "Then run: next build",
# "Start vite"). Markdown emphasis or a code span may wrap the command
# ("Run **next build**"). A package runner may take flags first ("npx --no-install vite").
RUNNER = r"\b(?:npx|bunx|pnpm\s+exec|pnpm\s+dlx|pnpm|yarn)\s+(?:-[\w=.@/-]*\s+)*"
COMMAND_START = (r"(?:(?:^[ \t]*(?:[$>][ \t]+)?(?:(?:\d+[.)]|[-*+])[ \t]+)?|[`;|&]\s*|" + RUNNER +
                 r"|\b(?i:run|start|launch|execute|exec|invoke|then|try)(?:[ \t]*:)?\s+)[`*_]{0,3})")
# After a bare `vite`: the end of the command, a flag, or a positional root path.
# `vite-node` is another executable, so a flag needs whitespace before it.
VITE_ARGS = r"(?=[.!]?[*_`]*[ \t]*$|[*_]*\s*[`;|&]|\s+-|\s+(?:\.{1,2}/|/|~/|[\w.-]+/))"
VITE = r"vite(?![\w-])"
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
    COMMAND_START + r"vite\s+build\b",
    r"\bswift\s+build\b",
    r"\bxcodebuild\b",
    r"\bcargo\s+build\b",
)]
DEV_SERVER = [re.compile(p, re.MULTILINE) for p in (
    r"\b(?:npm|pnpm|bun|yarn)\s+run\s+dev\b",
    r"\b(?:pnpm|bun|yarn)\s+dev\b",
    COMMAND_START + r"next\s+dev\b",
    RUNNER + VITE,
    r"\bvite\s+(?:dev|serve|preview)\b",
    # `vite` run on its own, in command position.
    COMMAND_START + VITE + VITE_ARGS,
)]

TOKEN = re.compile(r"[^\s`'\"<>()\[\],;|&=]+")
# A quoted or code-span path is one candidate word whatever it holds: spaces,
# parentheses, punctuation ("/abs/Design(v2).md"), and inside double or single
# quotes a backslash-escaped quote ("Design \"Red\" Notes.md"), which does not
# end the span. An opening quote right after a backslash is itself escaped.
QUOTED = re.compile(r"(?<!\\)\"((?:[^\"\\\n]|\\.)+)\"|(?<!\\)'((?:[^'\\\n]|\\.)+)'|`([^`\n]+)`")
QUOTED_AT = re.compile(r"\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'|`([^`\n]*)`")
UNESCAPE = re.compile(r"\\([\"'\\])")
# Zero-width after `follow`, so a second `Read and follow` on the same line is found too.
READ_AND_FOLLOW = re.compile(r"\bread\s+and\s+follow\s+", re.IGNORECASE)
PATH_AT = re.compile(r"[^\s<>]+")
REPORT_TARGET = re.compile(r"\breport\s+to\s+[`'\"*_]*$", re.IGNORECASE)
TRAILING = ".,:;!?"
EMPHASIS = "*"  # Markdown `*` never ends a real path; `_` is stripped only as a matched pair

CHECKS = {
    1: "names a secrets file",
    2: "asks for an install",
    3: "asks for a build",
    4: "asks for a dev server",
    5: "lacks the hard-rules block",
    6: "is a throwaway proof (use 6) that misses a condition",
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
    from datetime import datetime  # here, not at the top: only a refusal needs them, and an allow should not wait
    from hashlib import sha256
    ledger({"ts": datetime.now().astimezone().isoformat(), "rule": rule,
            "input_sha256": sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()})
    message = f"Blocked: ANTIGRAVITY-BRIEF-GATE refused this Antigravity dispatch. {reason}"
    print(json.dumps({"decision": "block", "reason": message, "hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": message}}))
    print(message, file=sys.stderr)
    return 2


def load_module(name, path, what):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Refusal(f"{what} could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_secret_list(home):
    return load_module("antigravity_brief_gate_secret_paths", SECRET_PATHS, "the secret-read-guard list").load(home)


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


def clean(word):
    """Drop trailing punctuation, quotes and Markdown emphasis around a word:
    `**/abs/brief.md**.` -> `/abs/brief.md`, `_.env.local_` -> `.env.local`."""
    previous = None
    while word != previous:
        previous = word
        word = word.strip(" \t" + EMPHASIS + "\"'`").rstrip(TRAILING)
        if len(word) > 2 and word[0] == "_" == word[-1]:
            word = word[1:-1]
    return word


def span_text(match):
    """The text of a QUOTED/QUOTED_AT match, with escaped quotes unescaped
    (a code span keeps its backslashes, as Markdown does)."""
    double, single, code = match.groups()
    if code is not None:
        return code
    return UNESCAPE.sub(r"\1", double if double is not None else single)


def words(text):
    """(start, word) pairs of path-like words: each space-split token, as written
    and with its emphasis cleaned, plus each quoted or code-span text whole."""
    for match in TOKEN.finditer(text):
        raw = match.group(0).rstrip(TRAILING)
        for word in dict.fromkeys((raw, clean(raw))):
            if word:
                yield match.start(), word
    for match in QUOTED.finditer(text):
        word = clean(span_text(match))
        if word:
            yield match.start(), word


def path_at(text, pos):
    """The path starting at `text[pos]`: a quoted span whole, else up to the next space."""
    end = len(text)
    while pos < end and text[pos] in " \t" + EMPHASIS:
        pos += 1
    if pos + 1 < end and text[pos] == "_" and text[pos + 1] in "\"'`":
        pos += 1
    if text[pos:pos + 1] in ("\"", "'", "`"):
        match = QUOTED_AT.match(text, pos)
        if match and span_text(match):
            return clean(span_text(match))
    match = PATH_AT.match(text, pos)
    return clean(match.group(0)) if match else ""


def target_ids(target):
    """Provider ids of a `target`, as T3 resolves it (OrchestratorMcpService
    resolveTarget): `providerInstanceId` names the instance, and a `driverKind`
    given beside it must match that instance's driver, so either one naming
    Antigravity means an Antigravity child. T3 also accepts the whole target as
    JSON text (OrchestratorMcpDelegateTaskInput), so a string is parsed."""
    if isinstance(target, str):
        target = json.loads(target)
        if not isinstance(target, dict):
            raise ValueError("target text must hold an object")
    if not isinstance(target, dict):
        return []
    return [target.get("providerInstanceId"), target.get("driverKind")]


def selection_ids(selection):
    """The provider id of a `modelSelection`, with T3's precedence (ModelSelection
    decode): `instanceId` when the key is present, else a string legacy `provider`."""
    if not isinstance(selection, dict):
        return []
    if "instanceId" in selection:
        return [selection["instanceId"]]
    return [selection.get("provider")]


def model_of(target):
    """The model a `target` (or its JSON text) or a `modelSelection` names, else None."""
    if isinstance(target, str):
        target = json.loads(target)
    return target.get("model") if isinstance(target, dict) else None


def dispatches(tool, tool_input):
    """(provider ids, text, model) for each child this call starts."""
    if not isinstance(tool_input, dict):
        raise ValueError("tool_input must be an object")
    if tool == "create_threads":
        threads = tool_input.get("threads")
        if not isinstance(threads, list):
            raise ValueError("threads must be a list")
        for thread in threads:
            if not isinstance(thread, dict):
                raise ValueError("each thread must be an object")
            target = thread.get("target")
            yield target_ids(target), thread.get("prompt"), model_of(target)
    elif tool == "t3_thread_launch":
        selection = tool_input.get("modelSelection")
        yield selection_ids(selection), tool_input.get("message"), model_of(selection) if isinstance(selection, dict) else None
    else:
        target = tool_input.get("target")
        yield target_ids(target), tool_input.get("task"), model_of(target)


def is_antigravity(ids):
    return any(isinstance(value, str) and ANTIGRAVITY.match(value.strip()) for value in ids)


def named_briefs(text, cwd, home):
    """Brief paths the dispatch text names: `Read and follow <path>` (must be
    readable) and any absolute `.md` path that exists. A `Report to <path>`
    target is where the child writes, not a brief, so it is not read."""
    seen, out = set(), []

    def add(path):
        key = os.path.realpath(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
            if len(out) > MAX_BRIEFS:  # stop before more lookups: the cap refuses anyway
                raise Refusal(f"the dispatch names more than {MAX_BRIEFS} brief files; the cap is {MAX_BRIEFS}")

    for word in dict.fromkeys(path_at(text, match.end()) for match in READ_AND_FOLLOW.finditer(text)):
        if not word:
            continue  # `Read and follow <path to this file>` is a placeholder, not a path
        path = expand(word, home)
        if not os.path.isabs(path):
            if not cwd:
                raise Refusal(f"named brief {word!r} is relative and the dispatch has no cwd")
            path = os.path.join(cwd, path)
        add(path)
    checked = set()
    for start, word in words(text):
        path = expand(word, home)
        if not (path.endswith(".md") and os.path.isabs(path)) or path in checked:
            continue
        if REPORT_TARGET.search(text[max(0, start - 40):start]):
            continue
        checked.add(path)
        if os.path.isfile(path):
            add(path)
    return out


def read_briefs(paths, secrets):
    """(brief texts, check-1 hit or None). A brief whose spelling or resolved
    path (a symlink, a relative path) is a secrets file is never opened: it
    fails check 1 on that resolved match, named by its basename only."""
    if len(paths) > MAX_BRIEFS:
        raise Refusal(f"the dispatch names {len(paths)} brief files; the cap is {MAX_BRIEFS}")
    texts, total, protected = [], 0, None
    for path in paths:
        if secrets.is_secret(path):
            protected = protected or f"{os.path.basename(path)} resolves to a secrets file"
            continue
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
    return texts, protected


def secret_hit(text, secrets, home):
    """The first secrets-file word, as its basename so no home path is echoed."""
    seen = set()  # a word's verdict never changes; prose repeats most words
    for _, word in words(text):
        if word in seen:
            continue
        seen.add(word)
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


def judge_proof(sources, model, failed):
    """Use 6, Neon's throwaway proof, may build: swap check 3 for that use's own
    conditions. A Claude model on this provider is not under use 6, so nothing
    changes for it."""
    if isinstance(model, str) and "claude" in model.lower():
        return
    with open(HARD_RULES, encoding="utf-8") as stream:
        hard_rules = stream.read()
    lowered = [source.lower() for source in sources if source != hard_rules]
    if not any(hint in source for source in lowered for hint in PROOF_HINTS):
        return
    proof = load_module("antigravity_brief_gate_speedup_proof", SPEEDUP_PROOF, "the use 6 conditions")
    if not proof.applies(sources, hard_rules, builds=3 in failed):
        return
    failed.pop(3, None)
    parts = proof.missing(sources, hard_rules, model)
    if parts:
        failed[6] = "; ".join(parts)


def judge(text, cwd, home, secrets, marker, model=None):
    """{check number: evidence} for one Antigravity child; empty means allow."""
    if not isinstance(text, str):
        text = ""
    briefs, protected = read_briefs(named_briefs(text, cwd, home), secrets)
    sources = [text] + briefs
    failed = {1: protected} if protected else {}
    for source in sources:
        for number, hit in ((1, secret_hit(source, secrets, home)), (2, first_hit(INSTALL, source)),
                            (3, first_hit(BUILD, source)), (4, first_hit(DEV_SERVER, source))):
            if hit and number not in failed:
                failed[number] = hit
    if not any(line.strip() == marker for source in sources for line in source.splitlines()):
        failed[5] = "no marker line"
    judge_proof(sources, model, failed)
    return failed


def may_name_antigravity(head, stream):
    """Whether any JSON spelling of "antigravity" (see ENCODED_ANTIGRAVITY) appears
    in `head` or the rest of `stream`, read in chunks so input past the bound is
    never held whole. False proves no string in the input decodes to name an
    Antigravity provider, whether or not the input parses."""
    tail, chunk = "", head
    while chunk:
        window = tail + chunk
        if ENCODED_ANTIGRAVITY.search(window):
            return True
        tail = window[-(ENCODED_MAX - 1):]
        chunk = stream.read(SCAN_CHUNK)
    return False


def main():
    text = ""
    try:
        raw = sys.stdin.read(MAX_INPUT_CHARS + 1)
        problem = None
        if len(raw) > MAX_INPUT_CHARS:
            problem = f"the hook input passes {MAX_INPUT_CHARS // (1024 * 1024)} MiB"
        else:
            try:
                payload = json.loads(raw)
            except (ValueError, RecursionError):
                problem = "the hook input could not be parsed"
        if problem:
            if not may_name_antigravity(raw, sys.stdin):
                print("{}")
                return 0
            raise Refusal(f"{problem} and may name antigravity")
        if not isinstance(payload, dict) or not isinstance(payload.get("tool_name"), str):
            raise ValueError("invalid tool payload")
        match = DISPATCH.match(payload["tool_name"])
        if not match:
            print("{}")
            return 0
        children = [(ids, body, model) for ids, body, model in dispatches(match.group(1), payload.get("tool_input"))
                    if is_antigravity(ids)]
        if not children:
            print("{}")
            return 0
        text = "\n".join(body for _, body, _ in children if isinstance(body, str))
        home = os.path.normpath(os.environ.get("HOME") or os.path.expanduser("~"))
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else ""
        secrets = load_secret_list(home)
        marker = load_marker()
        failed = {}
        for _, body, model in children:
            for number, hit in judge(body, cwd, home, secrets, marker, model).items():
                failed.setdefault(number, hit)
        if not failed:
            print("{}")
            return 0
        parts = "; ".join(f"{n} {CHECKS[n]} ({failed[n] if n == 6 else failed[n][:80]})" for n in sorted(failed))
        rule = "checks-" + "".join(str(n) for n in sorted(failed))
        if list(failed) == [6]:
            return deny(f"Failed: {parts}. Naming skills/golem-powers/agent-routing/references/"
                        "antigravity-hard-rules.md in the task (Read and follow <its absolute path>) supplies every "
                        "condition except the model, the use line and the baseline.", text, rule)
        proof = (" The one build allowed is Neon's throwaway proof of a speed-up: if this is one, add the line \"This is "
                 "a throwaway proof of a speed-up (Antigravity use 6).\"" if 3 in failed else "")
        return deny(f"Failed: {parts}. An Antigravity child never installs, builds, runs a dev server "
                    "or touches a secrets file: drop those steps (a \"don't\" line naming one trips "
                    "this too; the hard rules already forbid them), and carry the hard rules by naming "
                    "skills/golem-powers/agent-routing/references/antigravity-hard-rules.md in the task "
                    "(Read and follow <its absolute path>) or pasting it whole." + proof,
                    text, rule)
    except Refusal as exc:
        return deny(f"It could not check the brief: {exc}. Name at most {MAX_BRIEFS} readable brief "
                    f"files under {MAX_BRIEF_BYTES // 1024} KB in all.", text, "fail-closed")
    except Exception as exc:
        cause = type(exc).__name__ if type(exc) is not ValueError else str(exc)[:80]
        return deny(f"It could not check the brief ({cause}).", text, "error")


if __name__ == "__main__":
    sys.exit(main())
