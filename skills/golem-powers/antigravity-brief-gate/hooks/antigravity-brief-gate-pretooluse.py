#!/usr/bin/env python3
"""Fail-closed Claude PreToolUse gate on T3 dispatches to an Antigravity child.

An Antigravity thread runs with no guard hooks, so its brief is the only thing
between it and a secrets file, an install, a build or a dev server. This gate
reads the dispatch text plus the brief files it names and refuses the dispatch
when any of them (1) names a secrets file, (2) asks for an install, (3) asks for
a build, (4) asks for a dev server, or (5) lacks the hard-rules block. Neon's
throwaway proof (use 6) may build when it is (6) complete. Contract: ../SKILL.md. Secrets come from secret-read-guard/secret-files.json only.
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
    6: "is a throwaway proof (use 6) that is not complete",
}

# The one use that may build: Neon's throwaway proof (agent-routing, Antigravity use 6).
# It is recognised by one fixed line and needs four fixed things, never by its prose.
USE_LINE = "This is a throwaway proof of a speed-up (Antigravity use 6)."
BASELINE = "Baseline, measured"
PROOF_FORM = (f" Only Neon's throwaway proof of a speed-up may build. Its brief passes with a Neon model on the dispatch "
              f"(gemini-4-neon) and these three lines, outside any code block:\nRead and follow {HARD_RULES}\n{USE_LINE}\n{BASELINE} today: 840 ms.")
PROOF_COMMANDS = [re.compile(p) for p in (
    r"\bgit\s+push\b", r"\bgh\s+pr\s+create\b", r"\brm\s+(?:-\S+\s+)*(?:-\w*[rR]\w*|--recursive)\b")]
LINE_MARKS = re.compile(r"^\s*(?:(?:[-+*>]|\d+[.)])\s+)*")
FENCE = re.compile(r">*(`{3,}(?=[^`]*$)|~{3,})")
MODEL_ROLES = os.path.join(os.path.dirname(os.path.dirname(SKILLS_DIR)), "standards", "model-roles.json")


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


def dispatches(tool, tool_input):
    """(provider ids, text, target or modelSelection) for each child this call starts."""
    if not isinstance(tool_input, dict):
        raise ValueError("tool_input must be an object")
    if tool == "create_threads":
        threads = tool_input.get("threads")
        if not isinstance(threads, list):
            raise ValueError("threads must be a list")
        for thread in threads:
            if not isinstance(thread, dict):
                raise ValueError("each thread must be an object")
            yield target_ids(thread.get("target")), thread.get("prompt"), thread.get("target")
    elif tool == "t3_thread_launch":
        yield selection_ids(tool_input.get("modelSelection")), tool_input.get("message"), tool_input.get("modelSelection")
    else:
        yield target_ids(tool_input.get("target")), tool_input.get("task"), tool_input.get("target")


def model_of(target):
    target = json.loads(target) if isinstance(target, str) else target
    return target.get("model") if isinstance(target, dict) else None


def is_antigravity(ids):
    return any(isinstance(value, str) and ANTIGRAVITY.match(value.strip()) for value in ids)


def followed_briefs(text, cwd, home):
    """The path after each `Read and follow` in `text`."""
    for word in dict.fromkeys(path_at(text, match.end()) for match in READ_AND_FOLLOW.finditer(text)):
        if not word:
            continue  # `Read and follow <path to this file>` is a placeholder, not a path
        path = expand(word, home)
        if not os.path.isabs(path):
            if not cwd:
                raise Refusal(f"named brief {word!r} is relative and the dispatch has no cwd")
            path = os.path.join(cwd, path)
        yield path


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

    for path in followed_briefs(text, cwd, home):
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
    """({path: brief text}, check-1 hit or None). A brief whose spelling or resolved
    path (a symlink, a relative path) is a secrets file is never opened: it
    fails check 1 on that resolved match, named by its basename only."""
    if len(paths) > MAX_BRIEFS:
        raise Refusal(f"the dispatch names {len(paths)} brief files; the cap is {MAX_BRIEFS}")
    texts, total, protected = {}, 0, None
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
        texts[path] = data.decode("utf-8", errors="replace")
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


def unfenced(text):
    """The lines of `text` outside fenced blocks; an unclosed fence runs to the end."""
    out, fence, column = [], "", 0
    for line in text.splitlines():
        body = LINE_MARKS.sub("", line)
        if not fence:
            opened = FENCE.match(body)
            if opened:
                fence, column = opened.group(1), len(line) - len(body)
            else:
                out.append(line)
            continue
        inner = line.lstrip(" \t>")
        if inner.strip() and set(inner.strip()) == {fence[0]} and len(inner.strip()) >= len(fence) \
                and len(line) - len(inner) <= column + 3:
            fence = ""
    return out


def neon_ids():
    """The Neon model ids in standards/model-roles.json; empty when it can't be read, so no model counts."""
    try:
        with open(MODEL_ROLES, encoding="utf-8") as stream:
            return list(json.load(stream)["roles"]["gemini.judgment"]["t3_delegate"]["models"])
    except (OSError, ValueError, KeyError, TypeError):
        return []


def proof_problem(sources, assigned, model):
    """None unless USE_LINE stands in `assigned` (the task and its Read-and-follow briefs) outside a
    fence; else what this throwaway proof lacks or orders ("" when complete)."""
    lines = [LINE_MARKS.sub("", line).strip(" \t*_`").lower() for source in assigned for line in unfenced(source)]
    if USE_LINE.lower() not in lines:
        return None
    raw = [line.strip() for source in sources for line in source.splitlines()]
    with open(HARD_RULES, encoding="utf-8") as stream:
        rules = {line.strip() for line in stream}
    problems = []
    if not any(line.startswith(BASELINE.lower()) and re.search(r"\d", line) for line in lines):
        problems.append(f'no measured baseline: add a line "{BASELINE} today: 840 ms." with your number')
    if not rules <= {*raw, ""}:
        problems.append(f'not the whole hard-rules file: add the line "Read and follow {HARD_RULES}"')
    ids = neon_ids()
    if model not in ids:
        problems.append('no Neon model on the dispatch: set "model": "gemini-4-neon"' if ids else
                        "no Neon model can be checked: standards/model-roles.json is missing or unreadable")
    order = first_hit(PROOF_COMMANDS, "\n".join(line for line in raw if line not in rules))
    if order:
        problems.append(f'it names "{order}", which a proof never runs: drop that line, even one '
                        "that only forbids it (the hard-rules file already does)")
    return "; ".join(problems)


def judge(text, cwd, home, secrets, marker, model=None):
    """{check number: evidence} for one Antigravity child; empty means allow."""
    if not isinstance(text, str):
        text = ""
    briefs, protected = read_briefs(named_briefs(text, cwd, home), secrets)
    sources = [text, *briefs.values()]
    failed = {1: protected} if protected else {}
    for source in sources:
        for number, hit in ((1, secret_hit(source, secrets, home)), (2, first_hit(INSTALL, source)),
                            (3, first_hit(BUILD, source)), (4, first_hit(DEV_SERVER, source))):
            if hit and number not in failed:
                failed[number] = hit
    if not any(line.strip() == marker for source in sources for line in source.splitlines()):
        failed[5] = "no marker line"
    if not any(USE_LINE.lower() in source.lower() for source in sources):
        return failed
    followed = {os.path.realpath(path) for path in followed_briefs("\n".join(unfenced(text)), cwd, home)}
    assigned = [text, *(body for path, body in briefs.items() if os.path.realpath(path) in followed)]
    problem = proof_problem(sources, assigned, model)
    if problem is not None:
        failed.pop(3, None)
        if problem:
            failed[6] = problem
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
        children = [(body, model_of(target)) for ids, body, target
                    in dispatches(match.group(1), payload.get("tool_input")) if is_antigravity(ids)]
        if not children:
            print("{}")
            return 0
        text = "\n".join(body for body, _ in children if isinstance(body, str))
        home = os.path.normpath(os.environ.get("HOME") or os.path.expanduser("~"))
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else ""
        secrets = load_secret_list(home)
        marker = load_marker()
        failed = {}
        for body, model in children:
            for number, hit in judge(body, cwd, home, secrets, marker, model).items():
                failed.setdefault(number, hit)
        if not failed:
            print("{}")
            return 0
        parts = "; ".join(f"{n} {CHECKS[n]} ({failed[n] if n == 6 else failed[n][:80]})" for n in sorted(failed))
        if list(failed) == [6]:
            return deny(f"Failed: {parts}.{PROOF_FORM}", text, "checks-6")
        return deny(f"Failed: {parts}. An Antigravity child never installs, builds, runs a dev server "
                    "or touches a secrets file: drop those steps (a \"don't\" line naming one trips "
                    "this too; the hard rules already forbid them), and carry the hard rules by naming "
                    "skills/golem-powers/agent-routing/references/antigravity-hard-rules.md in the task "
                    "(Read and follow <its absolute path>) or pasting it whole." + (PROOF_FORM if {3, 6} & set(failed) else ""),
                    text, "checks-" + "".join(str(n) for n in sorted(failed)))
    except Refusal as exc:
        return deny(f"It could not check the brief: {exc}. Name at most {MAX_BRIEFS} readable brief "
                    f"files under {MAX_BRIEF_BYTES // 1024} KB in all.", text, "fail-closed")
    except Exception as exc:
        cause = type(exc).__name__ if type(exc) is not ValueError else str(exc)[:80]
        return deny(f"It could not check the brief ({cause}).", text, "error")


if __name__ == "__main__":
    sys.exit(main())
