#!/usr/bin/env python3
"""Stream Claude Code and Codex JSONL into private weave evidence and counts.

Usage: condense.py {inventory,census,inventory-census,condense,all}
                  --mac m1 --output-dir /caller/chosen/directory
                  [--claude-root PATH ...] [--codex-root PATH ...]

Domain inventory-census requires explicit roots, --domain NAME --as-of UTC
--domain-config FILE [--t3-metadata FILE]. JSON maps use schema_version 1,
domain, paths and optional aliases (absolute strings or {path,mac?,start?,end?}),
tools (exact name to build/publish/answers) and commands (operation to argv
prefix). Tool and command values also accept {operation,mac?,start?,end?}
and {argv,mac?,start?,end?} respectively. --mac must be nonblank and rules
cannot differ from it only in case. A timeless root still covers its recorded
subpaths when a matching alias is inactive. A match through today's symlink
alone then needs adjudication.
The as_of bound is exclusive. Regenerate older inclusive inventories.
A v1 T3 export has as_of and sessions with provider, session_id,
optional agent_id, tracked [{path,start,end?}] and delegate_of {provider,
session_id,agent_id?}. Intervals are nonempty and half-open. The observed
session span includes both endpoints. Validate the entire export before joining. Unknown fields,
including unsupported coverage claims or gap records, require a schema update.
edges.jsonl includes excluded units. Only resolved native and delegate links
carry selection downstream. Descendant-only units have reason "descendant"
and retain empty per-copy reasons. Forks are context, never spawn evidence.
Missing spawn endpoints and conflicting parents count as unresolved_edges.
Missing fork sources are counted separately. Unselected descendants of pending
parents remain pending. These gaps and cycles prevent complete local selection.
coverage.complete concerns only supplied evidence. unmatched includes both
future_only (only later dated records observed) and unexplained rows. Both hold
selection pending independent reconciliation. v1 cannot certify an outside
exception or detect omitted export rows. reconciliation_required always applies
even to a complete local selection. Compare against an independent denominator.
Shell prefixes match simple commands including env/assignments and sh, bash
or zsh -c/-lc. Analyze bare and double-quoted $(...) recursively. Hold a
computed executable or wrapper argument with its substitution class. A quoted
heredoc delimiter protects literal data. With an unquoted delimiter, analyze
substitutions too. Shells reading stdin run the body as a script. Other known
interpreters, ssh and unexplained wrappers hold for adjudication.
python3 and python3.N -c (also after env, assignments or a bare uv run)
clear only on a static ast read, never by running the script: imports at top
level from PY_MODULES only, names from PY_BUILTINS or bound in the script,
attributes from PY_ATTRS (class-pattern classes and keywords too), open() only
with a literal read mode, no dunder name anywhere (bound names included), no
shell expansion that could change the script text, no redirect anywhere on the
line to a file other than /dev/null (read-write <> included) and no output
piped to another command. A bare python (maybe Python 2) and a relative
interpreter path hold. Options outside PY_FLAGS, assignments outside PY_SAFE_ENV and prefix words
anywhere on the line, comments and strings included, keep the hold. No
operation is ever read from inside a script. The proof trusts the interpreter
on PATH and its startup files, as every rule here trusts its executables. Undated
evidence and incomplete live tails are reported per unit. A valid inventory
can be incomplete. Inspect coverage and exclusions before claiming coverage.
Keep all outputs private. Discovery needs the adjacent coverage.json receipt.

For diagnostics only, add --adjudicate-reasons to a domain inventory-census
with an explicit --claude-root. It prints one JSON object with Claude units
(hashed unit_id, existing uncertainty, adjudicate_reasons) and batch totals.
It writes no census artifacts and changes no selection, admission or hold.
Each label counts once per flagged line per copy. Two causes on one line
count under both. ambiguous_path also counts each affected tracked interval
once across copies. Graph causes count once per affected unit.
Add --reason-classes to split unsupported_shell_syntax, unknown_shell_wrapper
and python_c_script into class counts in each unit and in totals. The first class per label on a
line wins. WRAPPER_NAMES and WRAPPER_COUNT_CLASSES in condense.py list the
wrapper classes. Unlisted names count as other. Other labels keep their integer counts.
grep, egrep, fgrep, rg, jq and yq use -c for counting or formatting.
A held python -c line counts python_c_script beside its wrapper class, with
one PY_CLASSES class: py_interpreter_unmodelled, py_option_unmodelled,
py_env_unmodelled, py_shell_expansion, py_parse_error, py_process_api,
py_dynamic_exec, py_import:<name> (PY_KNOWN_IMPORTS only), py_import_other,
py_import_scope, py_file_write, py_piped_output, py_attr_other, py_name_other
or py_prefix_words.
Shell labels: bash_c_escaped_substitution, heredoc_interpreter_stdin,
piped_shell_stdin, xargs_prefix_stdin,
unknown_shell_wrapper, embedded_command_prefix, invalid_shell_input,
unsupported_command, unsupported_shell_syntax, wrapper_depth, python_c_script.
Record labels: ambiguous_path, open_tail, undated_cwd, undated_tool_call,
undated_identity. Graph labels: missing_parent_id, conflicting_parents,
missing_parent, cyclic_ancestry, ancestor_adjudicate.

Defaults scan ~/.claude/projects, ~/.codex/sessions and ~/.codex/archived_sessions.
Reads nested *.jsonl including Claude subagents, plus *.jsonl.gz in domain mode.
Unknown metadata is null. session_id remains the native record id, including a
shared parent id in Claude children. unit_id is the unique file key: the JSON
encoding of [mac, canonical absolute source path], stable across modes/reruns
at that location. It also appears in condensed/outcome rows; never key files by
session_id alone. Claude <sid>/subagents/**/*.jsonl paths establish subagent status,
the parent id and the sibling <sid>.jsonl parent file (record metadata wins).
Missing native session ids remain null; unit_id still identifies those files.
Repo/worktree attribution requires explicit record metadata or a cwd inside a
recognized worktree layout; no repository basename guesses.

Era evidence (scanned across the ENTIRE session, never inferred from its date):
* t3: Claude entrypoint=t3-code; Codex session_meta originator='T3 Code';
  an actual mcp__t3-code__/mcp__t3_code__/mcp__*t3code_app_mcp_* call; a cwd
  under ~/.t3/worktrees/<repo>/<worktree>; or a harness-stamped '[T3 Code:'
  forwarded user message.
* cmux: explicit cmux workspace/surface metadata or an actual mcp__cmux__/
  mcp__cmuxlayer__ call. A tool description or instruction mentioning cmux/T3
  does not count. Conflicting evidence yields unknown, with evidence recorded.
* sdk-ts alone proves only the Agent SDK, NOT T3; it remains unknown.
* A child without its own era evidence inherits its resolved parent's era.
  Direct evidence and conflicts are never overwritten by inheritance. Parent
  lookup uses the Claude path or an unambiguous Codex parent_session_id.
  era_source is direct, parent, or null; entrypoint is retained for inspection.
  era_evidence names the matched rules (t3-tool-call, t3-worktree-cwd,
  cmux-marker, inherited-from-parent, none, etc.). An sdk-cli/sdk-ts run with
  <=1 distinct owner turn and ONLY cwd evidence stays unknown, labelled
  t3-worktree-cwd-only. It cannot inherit an era over that explicit exclusion.
  Dates never select an era or an era_hint.

Claude's split assistant records are credited once per message id, taking the
maximum of each usage counter. Codex total_token_usage is cumulative: use maxima
within each monotonic segment, counting an explicit counter reset as a new
segment. last_token_usage is diagnostic only (refreshes can repeat it); without
a cumulative total, Codex usage is unavailable. Counts are recorded session-file
usage, NOT billing: forked files can repeat history. Codex input includes cached
input; cache_read is a subset, so do not sum all columns as a token total.
Absent counters remain null; bytes/4 is separately labelled as an estimate.

Owner filtering retains relays/repeats as kind=relay, with reasons and counts.
Unlike the prep's broad prefix heuristic, ordinary 'You are'/'Read and follow'
instructions are not proof of a relay. Explicit scheduler/delegate/forwarding
wrappers, metadata, system injections and subagent prompts are filtered.
Tool calls/results are ALWAYS retained, including owner-answer tools.
Outcomes require structured flags/exit fields or anchored harness-written
strings: Claude error results starting 'Exit code N' or its exact rejection
sentence, Claude's two exact user-interrupt markers, and Codex's whole-line
'Process exited with code N' or JSON metadata.exit_code. Interrupt markers
are error events, never owner turns. Ordinary output words are not evidence.

Bounded memory: one JSON record (default <=32 MiB) or one run of consecutive
Claude records for the same message (<=4096 records and <=32 MiB or the record
limit, whichever is larger). Larger runs fail the file with message_too_large.
Fixed SQLite page cache,
disk-backed exact-repeat/message-id/call-id indices, streamed outputs. Oversized
or malformed lines produce outcome rows and incompleteness counters, never a
silent successful parse. Discovery snapshots file sizes; growing files stop at
that boundary. A second pass for condensation uses those same snapshots so late
era evidence applies to earlier rows. Output may not be inside a source tree.
Each artifact and the final done.json are published by atomic rename. A valid
done.json has processed==total; it is a completion receipt, not live/billing proof.
The terminal prints JSON counts only, including on failure; no session text.

Credential gate: before any sheet is written, each row's full text is redacted
(then truncated), and so are the inventory's cwd/repo/git_branch/worktree_path.
Credential-like values (upper-case KEY/TOKEN/SECRET/PASSWORD settings, any-case
password/secret/token/api_key and camelCase ...Token/...Secret assignments, quoted
or not, at any JSON escape depth; Linear, Anthropic, OpenAI, GitHub, Slack, AWS,
JWT, LiveKit API key ids; URL user:password@ or token@) become <redacted:<kind>:<length>>.
Whole-value placeholders (${VAR}, xxxx, your_token_here), file paths and, for
lower-case keywords, plain words, dotted identifiers and simple calls stay. Text blocks the
harness split are joined without the newline when a value runs across the seam,
including consecutive Claude records with the same role and message id.
done.json and census.json carry per-kind counts as 'redactions' (null when the
mode writes no text); the terminal adds the 'redacted' total. Never a value.
"""
from __future__ import annotations

import argparse
import ast
import builtins
import gzip
import hashlib
import json
import os
import re
import shlex
import sqlite3
import sys
import tempfile
import uuid
import warnings
from collections import Counter, defaultdict
from contextlib import ExitStack
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path

TOKEN_KEYS = ("input", "output", "cache_read", "cache_write")
ALIASES = {
    "input": ("input_tokens",), "output": ("output_tokens",),
    "cache_read": ("cache_read_input_tokens", "cached_input_tokens"),
    "cache_write": ("cache_creation_input_tokens", "cache_write_input_tokens"),
}
RELAY = re.compile(
    r"^(?:\[T3 Code:|\[Scheduled task|<task-notification>|<queue-operation>|"
    r"<last-prompt>|<system-reminder>|<environment_context>|# AGENTS\.md instructions|"
    r"Delegated task(?: node|:| )|Scheduled (?:task|check)(?:[: ])|"
    r"<subagent_notification>|<agent_notification>|\[T3 scheduled|"
    r"Note: the T3 server|Context handoff(?:[: ]))", re.I,
)
CLAUDE_EXIT = re.compile(r"\AExit code (-?\d+)(?:\n|\Z)")
CODEX_EXIT = re.compile(r"^Process exited with code (-?\d+)$", re.M)
CLAUDE_REJECTION = (
    "The user doesn't want to take this action right now. STOP what you are doing "
    "and wait for the user to tell you how to proceed."
)
INTERRUPTS = ("[Request interrupted by user]", "[Request interrupted by user for tool use]")

# Credential gate: every row's text, and the free-text inventory fields, are redacted
# before any sheet is written. The named group 'val' becomes <redacted:<kind>:<length>>;
# everything around it stays. A value is never printed or stored; only kinds and counts
# reach the receipt. Patterns stay linear: a name is only tried at a word start and is
# matched atomically (lookahead + backreference; CI still runs Python 3.9).
# A credential name, its closing quote (any JSON escape depth), ':' or '=', and an
# optional opening quote that selects the quoted value form below.
_ASSIGN = r"""\\*["']?\s*[:=]\s*(?:(?P<esc>\\*)(?P<q>["']))?"""
# Only a matching quote at the opening escape depth closes a serialized value.
# Consume backslashes in runs so an escaped inner quote cannot end the match.
_QUOTED = r"""(?:[^\r\n"'\\]|(?!(?P=esc)(?P=q))\\*["']|\\+(?![\\"']))+"""
# Punctuation is part of an unquoted value. Do not reinterpret a quoted opener
# or a URL password already replaced by an earlier rule as a new value.
_UNQUOTED = r"""(?!["']|<redacted:[a-z-]+:\d+>@)\S+"""
_VALUE = r"(?P<val>(?(q)" + _QUOTED + "|" + _UNQUOTED + "))"
# Try each scheme run only once, including on long strings with no colon.
_SCHEME = r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]*://"


SECRET_PATTERNS = (
    # Vendor shapes and URL credentials run first, so a generic assignment rule never
    # swallows a URL host after 'x-access-token:' (see _UNQUOTED).
    # An explicit LiveKit key assignment needs no digit in the id's tail.
    ("livekit-key-id", re.compile(r"LIVEKIT_API_KEY" + _ASSIGN + r"(?P<val>API[A-Za-z0-9]{12})(?![A-Za-z0-9])")),
    ("linear", re.compile(r"(?P<val>lin_(?:api|oauth)_[A-Za-z0-9]{20,})")),
    ("anthropic", re.compile(r"(?P<val>sk-ant-[A-Za-z0-9_\-]{20,})")),
    ("openai", re.compile(r"(?P<val>sk-(?:proj|svcacct|admin)-[A-Za-z0-9_\-]{20,})")),
    ("github", re.compile(r"(?P<val>(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("slack", re.compile(r"(?P<val>xox[abposr]-[A-Za-z0-9\-]{20,})")),
    ("aws", re.compile(r"(?P<val>AKIA[0-9A-Z]{16})")),
    # Only try the start of a base64url run. Repeated header prefixes must
    # not rescan the rest of the run. Empty claims encode to three characters.
    # Escaped whitespace starts a new run too. A diff's removal marker is a
    # boundary only at the start of a line, including in serialized output.
    ("jwt", re.compile(
        r"(?:(?<![A-Za-z0-9_-])|(?<=\\[nrt])|(?<=\n-)|(?<=\\n-)|(?<=^-))"
        r"(?P<val>eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{3,}\.[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]+)*)")),
    # Bare LiveKit API key id: 'API' + 12 base62 chars, a digit in the tail, not inside a
    # longer word, so CamelCase words such as 'APIConnections' stay.
    ("livekit-key-id", re.compile(
        r"(?P<val>(?<![A-Za-z0-9])API(?=[A-Za-z0-9]{12}(?![A-Za-z0-9]))(?=[A-Za-z]*[0-9])[A-Za-z0-9]{12})")),
    # The user can contain @. Split at the first colon and the last @ in the authority.
    # This is rpartition("@") with the exact val span also available to block_groups.
    ("url-cred", re.compile(_SCHEME + r"""[^/?#\s:"'<>]*:(?P<val>[^/?#\s"'<>]+)@""")),
    ("url-cred", re.compile(_SCHEME + r"""(?P<val>[^/?#\s:@"'<>]{16,})(?=@)""")),
    # Upper-case setting names: FOO_TOKEN=..., bare PASSWORD=..., X-API-KEY: ...
    ("env-secret", re.compile(
        r"(?P<name>(?<![A-Z0-9_])(?=[A-Z0-9_]*?(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL))"
        r"(?=(?P<run>[A-Z0-9_]+))(?P=run))" + _ASSIGN + _VALUE)),
    # Any-case bare keyword or camelCase tail: password: ..., "token": ..., apiKey=, clientSecret=
    ("bare-secret", re.compile(
        r"(?P<name>(?:(?<![A-Za-z0-9])|(?<=\\[nrt]))"
        r"(?i:(?:password|passwd|secret|token|api[-_]?key)(?:[-_](?:access[-_])?key)?)"
        r"|(?<=[a-z0-9])(?:Token|Secret|Password|Passwd|Credentials?))" + _ASSIGN + _VALUE)),
)
SECRET_KINDS = tuple(dict.fromkeys(kind for kind, _ in SECRET_PATTERNS))
PLACEHOLDER = re.compile(
    r"<redacted:[a-z-]+:\d+>|\[REDACTED\]|\$\{[A-Z_][A-Z_0-9]*\}|\$[A-Z_][A-Z_0-9]*|[xX*]{3,}"
    r"|(?i:your[-_](?:api[-_]key|token|password|secret)(?:[-_]here)?|your_value_goes_here_now"
    r"|example_value_long_enough|placeholder_value_here|changeme|replace_me)")
WORDISH = re.compile(r"[A-Za-z_][A-Za-z_]*(?:\.[A-Za-z_][A-Za-z_]*)*")
_CALL_ARG = r"""(?:%s|"[^"]{0,11}"|'[^']{0,11}'|[0-9]{1,6})""" % WORDISH.pattern
CALL_ARGS = re.compile(r"(?:%s(?:,%s)*)?" % (_CALL_ARG, _CALL_ARG))
PATH_NAME = re.compile(r"(?:PATH|FILE|DIR|LOCATION)S?$")
PATH_VALUE = re.compile(r"(?:~|\.\.?|/(?:Users|home|etc|var|opt|private|tmp|usr|Library|Volumes))/")
META_TEXT = ("cwd", "repo", "git_branch", "worktree_path")


def obj(value):
    return value if isinstance(value, dict) else {}


def string(value):
    return value if isinstance(value, str) and value else None


def text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return join_blocks([text(v) for v in value])
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        return value["text"]
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def emit(handle, value):
    handle.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def keep(kind, match):
    """True for placeholders, file paths and code identifiers that only look like values."""
    value = match.group("val")
    if PLACEHOLDER.fullmatch(value):
        return True
    if kind in ("env-secret", "bare-secret"):
        # A wrapper can contain a literal secret. Only exempt complete calls
        # with simple identifiers or short literals, even for a short wrapper.
        if kind == "bare-secret" and not match.group("q") and "(" in value:
            head, _, rest = value.rstrip(",;]}'\"").partition("(")
            if rest.endswith(")") and WORDISH.fullmatch(head):
                return not head.lower().startswith("your") and bool(CALL_ARGS.fullmatch(rest[:-1]))
        if len(value) < (16 if kind == "env-secret" else 12):
            return True
        if PATH_VALUE.match(value) or ("/" in value and PATH_NAME.search(match.group("name"))):
            return True
        # Ignore surrounding code punctuation only for classification. If the value
        # needs redaction, its full unquoted span (including any suffix) still goes.
        if kind == "bare-secret" and not value.lower().startswith("your"):
            if WORDISH.fullmatch(value.rstrip("),;]}'\"")):
                return True
    return False


def redact(body, redactions):
    """Replace credential-like values; add per-kind counts to redactions."""
    for kind, pattern in SECRET_PATTERNS:
        def replace(match, kind=kind):
            if keep(kind, match):
                return match.group(0)
            redactions[kind] += 1
            whole, start = match.group(0), match.start()
            return "%s<redacted:%s:%d>%s" % (whole[:match.start("val") - start], kind, len(match.group("val")),
                                             whole[match.end("val") - start:])
        body = pattern.sub(replace, body)
    return body


def redact_meta(meta, redactions):
    """Inventory rows carry record text too (a repository URL can embed a token)."""
    return dict(meta, **{k: redact(meta[k], redactions) for k in META_TEXT if isinstance(meta.get(k), str)})


def block_groups(parts):
    """Yield (first index, text) without breaking a credential across blocks."""
    if len(parts) < 2:
        yield from enumerate(parts)
        return
    glued = "".join(parts)
    seams, offset = [], 0
    for part in parts:
        seams.append(offset)
        offset += len(part)
    joined = set()
    for kind, pattern in SECRET_PATTERNS:
        i = 1
        for match in pattern.finditer(glued):
            if keep(kind, match):
                continue
            while i < len(seams) and seams[i] < match.end("val"):
                # A preceding all-caps block can look like part of the name.
                # Preserve its newline if the assignment starts in the next block.
                if seams[i] > match.start() and not (
                        kind == "env-secret" and seams[i] < match.end("name")
                        and pattern.match(parts[i])):
                    joined.add(i)
                i += 1
    first = 0
    for i in range(1, len(parts)):
        if i not in joined:
            yield first, glued[seams[first]:seams[i]]
            first = i
    yield first, glued[seams[first]:]


def join_blocks(parts):
    return "\n".join(body for _, body in block_groups(parts))


def is_text(block):
    return obj(block).get("type") == "text" and isinstance(block.get("text"), str)


def assistant_blocks(blocks):
    """Keep separate agent rows except where adjacent text splits a value."""
    for plain, group in groupby(blocks, is_text):
        if not plain:
            yield from group
            continue
        run = list(group)
        for first, body in block_groups([block["text"] for block in run]):
            yield dict(run[first], text=body)


def join_record_text(batch):
    """Move only split values to their first block. Preserve line and usage metadata."""
    def blocks():
        for _, record, _, _ in batch:
            msg = record["message"]
            content = msg.get("content")
            if isinstance(content, str):
                content = msg["content"] = [dict(type="text", text=content)]
            if isinstance(content, list) and content:
                yield from content
            else:
                yield None  # break adjacency

    for plain, group in groupby(blocks(), is_text):
        if plain:
            run = list(group)
            parts = [block["text"] for block in run]
            for block in run:
                block["text"] = ""
            for first, body in block_groups(parts):
                run[first]["text"] = body


def message_records(path, size, limit, harness):
    """Apply the same Claude seams in both the owner census and publication passes."""
    stream = records(path, size, limit)
    if harness != "claude":
        yield from stream
        return

    def message_key(item):
        record = item[1]
        if record and record.get("type") in ("assistant", "user"):
            ident = string(obj(record.get("message")).get("id"))
            if ident:
                return record["type"], ident
        return None

    for key, group in groupby(stream, message_key):
        if key is None:
            yield from group
            continue
        batch, total = [], 0
        for item in group:
            total += item[3]
            # Fail closed instead of exposing a fragment at a forced flush.
            if total > max(limit, 32 * 1024 * 1024) or len(batch) >= 4096:
                raise ValueError("message_too_large")
            batch.append(item)
        if len(batch) > 1:
            join_record_text(batch)
        yield from batch


def file_unit_id(mac, path):
    return json.dumps([mac, str(path)], ensure_ascii=False, separators=(",", ":"))


class DiskState:
    """Session-local indices spill to disk instead of growing Python sets."""
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=OFF")
        self.db.execute("PRAGMA synchronous=OFF")  # regenerable scratch indices only
        self.db.execute("PRAGMA cache_size=-2048")
        self.db.execute("PRAGMA temp_store=FILE")
        self.db.executescript("""
            CREATE TABLE files(path TEXT PRIMARY KEY, harness TEXT, bytes INTEGER,
                               device INTEGER, inode INTEGER, mtime_ns INTEGER, prefix_hash BLOB, metadata TEXT,
                               session_id TEXT, resolved INTEGER DEFAULT 0);
            CREATE INDEX file_sessions ON files(harness,session_id);
            CREATE TABLE seen(scope TEXT, key TEXT, value TEXT, PRIMARY KEY(scope,key));
        """)

    def remember(self, scope, key, value=""):
        old = self.db.execute("SELECT value FROM seen WHERE scope=? AND key=?", (scope, key)).fetchone()
        self.db.execute("INSERT OR REPLACE INTO seen VALUES(?,?,?)", (scope, key, value))
        return old[0] if old else None

    def lookup(self, scope, key):
        row = self.db.execute("SELECT value FROM seen WHERE scope=? AND key=?", (scope, key)).fetchone()
        return row[0] if row else None

    def reset(self):
        self.db.execute("DELETE FROM seen")
        self.db.commit()


def incomplete_json(exc):
    if isinstance(exc, UnicodeDecodeError):
        return exc.reason == "unexpected end of data"
    if not isinstance(exc, json.JSONDecodeError):
        return False
    suffix = exc.doc[exc.pos:]
    return (not suffix or exc.msg.startswith("Unterminated string")
            or any(word.startswith(suffix) for word in ("true", "false", "null"))
            or bool(re.fullmatch(r"u[0-9a-fA-F]{0,3}|[eE][+-]?|[.-]", suffix)))


def records(path, size, limit, *, live=False):
    """Yield (line, object-or-null, error-or-null, raw byte count) at a frozen EOF."""
    archive = path.name.endswith(".jsonl.gz")
    with (gzip.open(path, "rb") if archive else path.open("rb")) as handle:
        remaining, number = sys.maxsize if archive else size, 0
        while remaining:
            chunk = handle.readline(min(limit + 1, remaining))
            if not chunk:
                if archive:
                    return
                yield number + 1, None, "source_shrank", 0
                return
            remaining -= len(chunk)
            number += 1
            length = len(chunk)
            oversized = length > limit
            if oversized:
                while remaining and not chunk.endswith(b"\n"):
                    chunk = handle.readline(min(limit, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    length += len(chunk)
                yield number, None, "record_too_large", length
                continue
            try:
                value = json.loads(chunk)
                if not isinstance(value, dict):
                    raise ValueError
                yield number, value, None, length
            except (ValueError, RecursionError) as exc:
                # Only a truncated final record at the frozen boundary is resumable.
                tail = live and not archive and not remaining and not chunk.endswith(b"\n")
                error = "open_tail" if tail and incomplete_json(exc) else "invalid_json"
                yield number, None, error, length


def call_era(name):
    if name.startswith(("mcp__cmux__", "mcp__cmuxlayer__")):
        return "cmux"
    if name.startswith(("mcp__t3_code__", "mcp__t3-code__")) or "t3code_app_mcp_" in name:
        return "t3"
    return None


def events(record, harness, state):
    """Normalize native structured blocks; never parse a tool description as a call."""
    typ = record.get("type")
    p = obj(record.get("payload"))
    if harness == "claude":
        msg = obj(record.get("message"))
        if typ in ("tool_use", "tool_result"):
            blocks = [record]
        elif typ in ("user", "assistant"):
            content = msg.get("content", "")
            blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
        elif typ in ("error", "system") and (record.get("error") or record.get("level") == "error"):
            yield "error", None, text(record.get("error") or record.get("content")), record, None
            return
        else:
            return
        # One owner row per message even when its native content has several text blocks.
        owner = []
        for block in assistant_blocks(blocks) if typ == "assistant" else blocks:
            if not isinstance(block, dict):
                continue
            bt = block.get("type")
            if bt in ("tool_use", "tool_result"):
                ident = block.get("id") if bt == "tool_use" else block.get("tool_use_id")
                name = string(block.get("name"))
                if bt == "tool_use" and ident and name:
                    state.remember("call", str(ident), name)
                if bt == "tool_result" and ident:
                    name = name or state.lookup("call", str(ident))
                body = block.get("input", {}) if bt == "tool_use" else block.get("content", "")
                details = dict(block)
                details.update(obj(record.get("toolUseResult")))
                details["_harness"] = "claude"
                yield "tool_call" if bt == "tool_use" else "tool_result", name, text(body), details, ident
            elif bt in ("text", "thinking", "redacted_thinking", "refusal"):
                body = block.get("text") or block.get("thinking") or block.get("refusal")
                if isinstance(body, str) and body.strip():
                    if typ == "user":
                        if body in INTERRUPTS:
                            yield "error", None, body, {"status": "cancelled"}, None
                        else:
                            owner.append(body)
                    else:
                        details = dict(block, stop_reason=msg.get("stop_reason"))
                        yield "agent", None, body, details, None
        if owner:
            yield "owner", None, join_blocks(owner), record, None
    else:
        pt = p.get("type")
        if typ == "response_item":
            if pt == "message":
                role = p.get("role")
                if role in ("user", "assistant"):
                    parts = p.get("content", [])
                    if isinstance(parts, str):
                        body = parts
                    elif isinstance(parts, list):
                        if role == "assistant":
                            for block in parts:
                                if isinstance(block, dict) and block.get("type") == "refusal":
                                    yield "agent", None, text(block.get("refusal", "")), block, None
                        body = join_blocks([b["text"] for b in parts
                                            if isinstance(b, dict) and b.get("type") != "refusal"
                                            and isinstance(b.get("text"), str)])
                    else:
                        body = ""
                    if body.strip():
                        yield "owner" if role == "user" else "agent", None, body, p, None
            elif pt in ("function_call", "custom_tool_call", "function_call_output", "custom_tool_call_output"):
                is_call = pt in ("function_call", "custom_tool_call")
                ident = p.get("call_id") or p.get("id")
                name = string(p.get("name") or p.get("tool_name"))
                if is_call and ident and name:
                    state.remember("call", str(ident), name)
                if not is_call and ident:
                    name = name or state.lookup("call", str(ident))
                body = p.get("arguments", p.get("input", "")) if is_call else p.get("output", "")
                yield "tool_call" if is_call else "tool_result", name, text(body), dict(p, _harness="codex"), ident
        elif typ == "event_msg" and pt in ("user_message", "agent_message", "error"):
            body = p.get("message") or p.get("text")
            if isinstance(body, str) and body.strip():
                yield {"user_message": "owner", "agent_message": "agent", "error": "error"}[pt], None, body, p, None
        elif typ == "event_msg" and pt in ("turn_aborted", "task_cancelled"):
            yield "error", None, text(p), p, None


def relay_reason(record, body, subagent):
    msg = obj(record.get("message"))
    if record.get("isMeta") or msg.get("role") in ("system", "developer"):
        return "system_injection"
    if record.get("promptSource") in ("scheduled", "schedule", "relay"):
        return "scheduled_or_relay_metadata"
    if subagent is True:
        return "subagent_context"
    if RELAY.match(body.lstrip()) or any(m in body for m in ("<command-name>", "<command-message>", "<local-command")):
        return "relay_wrapper"
    return None


def counters(usage):
    result = {}
    for key, aliases in ALIASES.items():
        for alias in aliases:
            value = usage.get(alias)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                result[key] = value
                break
    return result


class Usage:
    def __init__(self, state):
        self.state = state
        self.totals = Counter()
        self.present = set()
        self.last = {}
        self.without_id = self.resets = self.unusable = self.observations = 0

    def add(self, record, harness, number):
        if harness == "claude":
            msg = obj(record.get("message"))
            usage = obj(msg.get("usage"))
            if not usage or record.get("type") != "assistant":
                return
            values = counters(usage)
            ident = string(msg.get("id"))
            if not ident:
                self.without_id += 1
            ident = ident or f"raw-line:{number}"
            previous = self.state.lookup("usage", ident)
            previous = json.loads(previous) if previous else {}
            for key, value in values.items():
                self.totals[key] += max(0, value - previous.get(key, 0))
                self.present.add(key)
                previous[key] = max(value, previous.get(key, 0))
            self.state.remember("usage", ident, json.dumps(previous))
        else:
            p = obj(record.get("payload"))
            if record.get("type") != "event_msg" or p.get("type") != "token_count":
                return
            info = obj(p.get("info"))
            usage = obj(info.get("total_token_usage"))
            values = counters(usage)
            if not values:
                if obj(info.get("last_token_usage")):
                    self.unusable += 1
                return
            reset = any(key in self.last and value < self.last[key] for key, value in values.items())
            if reset:
                self.resets += 1
                self.last = {}
            for key, value in values.items():
                self.totals[key] += max(0, value - self.last.get(key, 0))
                self.present.add(key)
                self.last[key] = value
        if values:
            self.observations += 1

    def summary(self):
        return {"tokens": {k: self.totals[k] if k in self.present else None for k in TOKEN_KEYS},
                "usage_observations": self.observations,
                "usage_without_message_id": self.without_id,
                "cumulative_resets": self.resets,
                "unusable_last_usage_observations": self.unusable}


def metadata(record, meta, eras):
    p = obj(record.get("payload"))
    typ = record.get("type")
    if meta["harness"] is None:
        if typ in ("session_meta", "response_item", "event_msg", "turn_context"):
            meta["harness"] = "codex"
        elif typ in ("user", "assistant") and isinstance(record.get("message"), dict):
            meta["harness"] = "claude"
    if typ == "session_meta":
        meta["session_id"] = string(p.get("id")) or string(p.get("session_id")) or meta["session_id"]
        if p.get("originator") == "T3 Code":
            eras.add("t3-originator")
    else:
        meta["session_id"] = meta["session_id"] or string(record.get("sessionId")) or string(record.get("session_id"))
    if record.get("entrypoint") == "t3-code":
        eras.add("t3-entrypoint")
    meta["entrypoint"] = meta["entrypoint"] or string(record.get("entrypoint"))
    for source in (record, p if typ in ("session_meta", "turn_context") else {}):
        if any(source.get(k) for k in ("cmux_workspace_id", "cmux_surface_id", "cmuxWorkspaceId", "cmuxSurfaceId")):
            eras.add("cmux-marker")
        for key in ("cwd", "repo", "git_branch", "worktree_path", "parent_session_id"):
            if meta[key] is None:
                meta[key] = string(source.get(key))
        cwd = string(source.get("cwd"))
        if cwd:
            t3_root = Path.home() / ".t3/worktrees"
            cwd_path = Path(os.path.normpath(cwd))
            if t3_root in cwd_path.parents:
                eras.add("t3-worktree-cwd")
                relative = cwd_path.relative_to(t3_root)
                if len(relative.parts) >= 2:
                    meta["worktree_path"] = meta["worktree_path"] or str(t3_root.joinpath(*relative.parts[:2]))
            elif ".worktrees" in cwd_path.parts:
                index = cwd_path.parts.index(".worktrees")
                if len(cwd_path.parts) > index + 1:
                    meta["worktree_path"] = meta["worktree_path"] or str(Path(*cwd_path.parts[:index + 2]))
            else:
                for index in range(len(cwd_path.parts) - 2):
                    if cwd_path.parts[index:index+2] == (".claude", "worktrees"):
                        meta["worktree_path"] = meta["worktree_path"] or str(Path(*cwd_path.parts[:index+3]))
                        break
        if meta["git_branch"] is None:
            meta["git_branch"] = string(source.get("gitBranch")) or string(obj(source.get("git")).get("branch"))
        if meta["repo"] is None:
            meta["repo"] = string(obj(source.get("git")).get("repository_url"))
        if meta["parent_session_id"] is None:
            meta["parent_session_id"] = string(source.get("parentSessionId")) or string(source.get("forkedFromId"))
        for flag in ("is_subagent", "isSidechain"):
            if isinstance(source.get(flag), bool):
                meta["is_subagent"] = source[flag] if meta["is_subagent"] is None else meta["is_subagent"] or source[flag]
    spawn = obj(obj(p.get("source")).get("subagent")).get("thread_spawn")
    if isinstance(spawn, dict):
        meta["is_subagent"] = True
        meta["parent_session_id"] = meta["parent_session_id"] or string(spawn.get("parent_thread_id"))
    elif typ == "session_meta" and p.get("source") in ("cli", "exec", "vscode") and meta["is_subagent"] is None:
        meta["is_subagent"] = False
    ts = string(record.get("timestamp")) or (string(p.get("timestamp")) if typ == "session_meta" else None)
    if ts:
        meta["started_at"] = meta["started_at"] or ts
        meta["ended_at"] = ts


def claude_parent(path):
    # Workflow descendants also live at <sid>/subagents/workflows/<workflow>/*.jsonl.
    for ancestor in path.parents:
        if ancestor.name == "subagents":
            directory = ancestor.parent
            return directory.parent / (directory.name + ".jsonl")
    return None


def empty_meta(provider):
    meta = dict.fromkeys(("session_id", "harness", "started_at", "ended_at", "cwd", "repo",
                          "git_branch", "worktree_path", "parent_session_id", "is_subagent", "entrypoint"))
    meta["harness"] = provider
    return meta


def scan(path, hint, size, limit, state, mac):
    state.reset()
    meta = empty_meta(hint)
    meta.update(mac=mac, path=str(path), bytes=size, records=0, owner_turns=0)
    meta["unit_id"] = file_unit_id(mac, path)
    if hint == "claude" and claude_parent(path):
        meta["is_subagent"] = True
    usage, eras, counts = Usage(state), set(), Counter()
    previous_owner_candidates = 0
    for number, record, error, _ in message_records(path, size, limit, hint):
        meta["records"] += 1
        if error:
            counts[error] += 1
            continue
        was_subagent = meta["is_subagent"]
        metadata(record, meta, eras)
        if was_subagent is not True and meta["is_subagent"] is True:
            # Late metadata applies to earlier user rows, just as late era evidence does.
            counts["subagent_context"] += previous_owner_candidates
            meta["owner_turns"] = 0
            counts["exact_repeat"] = 0
            previous_owner_candidates = 0
        usage.add(record, meta["harness"], number)
        for kind, tool, body, details, _ in events(record, meta["harness"], state):
            if tool and kind == "tool_call":
                era = call_era(tool)
                if era:
                    eras.add(era + "-tool-call")
            if kind == "owner":
                if body.lstrip().startswith("[T3 Code:"):
                    eras.add("t3-forwarded-message")
                reason = relay_reason(record, body, meta["is_subagent"])
                if reason:
                    counts[reason] += 1
                else:
                    previous_owner_candidates += 1
                    if state.remember("owner", digest(body)) is not None:
                        counts["exact_repeat"] += 1
                    else:
                        meta["owner_turns"] += 1
    if eras == {"t3-worktree-cwd"} and meta["entrypoint"] in ("sdk-cli", "sdk-ts") and meta["owner_turns"] <= 1:
        eras = {"t3-worktree-cwd-only"}
    kinds = {e.split("-", 1)[0] for e in eras if e != "t3-worktree-cwd-only"}
    meta["era"] = next(iter(kinds)) if len(kinds) == 1 else "unknown"
    meta["era_evidence"] = sorted(eras) if eras else ["none"]
    meta["era_source"] = "direct" if eras else None
    meta["filtered_owner_rows"] = dict(counts)
    meta["parse_errors"] = sum(counts[k] for k in ("invalid_json", "record_too_large", "source_shrank"))
    meta.update(usage.summary())
    return meta


def resolve_meta(path, state, trail=()):
    """Resolve parent metadata on disk, independent of discovery/path sort order."""
    saved = state.db.execute("SELECT metadata,resolved FROM files WHERE path=?", (str(path),)).fetchone()
    if not saved or not saved[0] or str(path) in trail or len(trail) >= 64:
        return None
    meta = json.loads(saved[0])
    if saved[1]:
        return meta
    explicit_parent_id = meta["parent_session_id"]
    parent_path = claude_parent(path) if meta["harness"] == "claude" else None
    if parent_path:
        meta["parent_session_id"] = meta["parent_session_id"] or parent_path.stem
    elif meta["is_subagent"] is True and meta["parent_session_id"]:
        matches = state.db.execute(
            "SELECT path FROM files WHERE harness=? AND session_id=? AND path!=? LIMIT 2",
            (meta["harness"], meta["parent_session_id"], str(path))).fetchall()
        if len(matches) == 1:
            parent_path = Path(matches[0][0])
    if parent_path:
        parent = resolve_meta(parent_path, state, (*trail, str(path)))
        if parent:
            # Explicit parent record fields win over path-derived fallback ids.
            if not explicit_parent_id:
                meta["parent_session_id"] = parent["session_id"] or meta["parent_session_id"]
            meta["parent_unit_id"] = parent["unit_id"]
            if meta["era_evidence"] == ["none"] and parent["era"] in ("cmux", "t3"):
                meta["era"] = parent["era"]
                meta["era_source"] = "parent"
                meta["era_evidence"] = ["inherited-from-parent"]
    state.db.execute("UPDATE files SET metadata=?,resolved=1 WHERE path=?", (json.dumps(meta), str(path)))
    return meta


def outcomes(kind, body, details):
    found = set()
    if kind == "error" or details.get("is_error") is True or details.get("isError") is True:
        found.add("tool_error" if kind == "tool_result" else "error")
    if kind not in ("tool_result", "error", "agent"):
        return found
    sources = [details]
    try:
        if kind == "tool_result":
            sources.append(obj(json.loads(body)))
    except (ValueError, RecursionError):
        pass
    for structured in sources:
        exit_sources = (structured, obj(structured.get("metadata"))) if details.get("_harness") == "codex" else (structured,)
        if any(isinstance(s.get(k), int) and not isinstance(s[k], bool)
               and s[k] != 0 for s in exit_sources for k in ("exit_code", "exitCode")):
            found.add("nonzero_exit")
        if structured.get("isError") is True or structured.get("is_error") is True:
            found.add("tool_error")
        tags = [structured.get(k) for k in ("type", "status", "stop_reason", "code")]
        tags.extend(obj(structured.get("error")).get(k) for k in ("type", "code"))
        if any(t in ("turn_aborted", "task_cancelled", "cancelled", "canceled", "interrupted") for t in tags):
            found.add("cancelled")
        if any(t in ("refusal", "permission_denied", "approval_denied", "approval_rejected") for t in tags):
            found.add("refusal")
    if kind == "tool_result" and details.get("_harness") == "claude" and details.get("is_error") is True:
        match = CLAUDE_EXIT.match(body)
        if match and int(match.group(1)) != 0:
            found.add("nonzero_exit")
        if body.startswith(CLAUDE_REJECTION):
            found.add("refusal")
    if kind == "tool_result" and details.get("_harness") == "codex":
        if any(int(match.group(1)) != 0 for match in CODEX_EXIT.finditer(body)):
            found.add("nonzero_exit")
    return found


def condense(path, meta, limit, text_limit, state, rows, owners, errors, redactions):
    state.reset()
    counts = Counter()
    for number, record, error, raw_bytes in message_records(path, meta["bytes"], limit, meta["harness"]):
        base = {k: meta[k] for k in ("mac", "era", "session_id", "unit_id")}
        base.update(ts=(string(record.get("timestamp")) if record else None),
                    raw_path=str(path), raw_line=number)
        if error:
            row = dict(base, kind="error", tool=None, size_bytes=raw_bytes, text=error, outcome=error)
            emit(rows, row)
            emit(errors, row)
            counts["errors"] += 1
            continue
        for kind, tool, body, details, _ in events(record, meta["harness"], state):
            reason = None
            if kind == "owner":
                reason = relay_reason(record, body, meta["is_subagent"])
                if not reason and state.remember("owner", digest(body)) is not None:
                    reason = "exact_repeat"
                if reason:
                    kind = "relay"
                    counts[reason] += 1
            # Redact the whole body before truncating, so a cut never leaves a partial value.
            # size_bytes stays the raw body size.
            encoded = redact(body, redactions).encode("utf-8")
            row = dict(base, kind=kind, tool=tool, size_bytes=len(body.encode("utf-8")),
                       text=encoded[:text_limit].decode("utf-8", errors="ignore"),
                       truncated=len(encoded) > text_limit)
            if reason:
                row["filter_reason"] = reason
            emit(rows, row)
            counts[kind] += 1
            if kind == "owner":
                emit(owners, row)
            for outcome in sorted(outcomes(kind, body, details)):
                emit(errors, dict(row, kind="error", outcome=outcome))
                counts["errors"] += 1
    return counts


def prefix_hash(path, size):
    """Hash exactly the frozen JSONL prefix, even if more records arrive."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while size:
            chunk = handle.read(min(size, 1024 * 1024))
            if not chunk:
                raise ValueError("source changed during selection")
            digest.update(chunk)
            size -= len(chunk)
    return digest.digest()


def discover(roots, state, archives=False, outside=None):
    count = 0
    for root, harness in roots:
        paths = [root] if root.is_file() else root.rglob("*.jsonl*" if archives else "*.jsonl")
        for path in paths:
            if not (path.suffix == ".jsonl" or archives and path.name.endswith(".jsonl.gz")):
                continue
            resolved = path.resolve()
            if archives and not resolved.is_relative_to(root):
                if outside is None:
                    raise ValueError("source outside roots")
                outside.add(digest(str(path)))
                continue
            if not resolved.is_file():
                continue
            path = resolved
            stat = path.stat()
            # Only the domain census can accept growth. Bind the prefix now,
            # before the file waits behind other sources in the scan queue.
            prefix = prefix_hash(path, stat.st_size) if archives and path.suffix == ".jsonl" else None
            cur = state.db.execute(
                "INSERT OR IGNORE INTO files(path,harness,bytes,device,inode,mtime_ns,prefix_hash) VALUES(?,?,?,?,?,?,?)",
                (str(path), harness, stat.st_size, stat.st_dev, stat.st_ino, stat.st_mtime_ns, prefix))
            count += cur.rowcount
    state.db.commit()
    return count


def census_add(groups, meta):
    key = (meta["mac"], meta["era"], meta["harness"])
    if key not in groups:
        groups[key] = dict(mac=key[0], era=key[1], harness=key[2], sessions=0, bytes=0,
                           sessions_without_usage=0, sessions_with_parse_errors=0,
                           tokens={k: None for k in TOKEN_KEYS},
                           sessions_with_counter={k: 0 for k in TOKEN_KEYS},
                           usage_without_message_id=0, cumulative_resets=0,
                           unusable_last_usage_observations=0)
    group = groups[key]
    group["sessions"] += 1
    group["bytes"] += meta["bytes"]
    group["sessions_without_usage"] += meta["usage_observations"] == 0
    group["sessions_with_parse_errors"] += meta["parse_errors"] > 0
    for field in ("usage_without_message_id", "cumulative_resets", "unusable_last_usage_observations"):
        group[field] += meta[field]
    for field, value in meta["tokens"].items():
        if value is not None:
            group["tokens"][field] = (group["tokens"][field] or 0) + value
            group["sessions_with_counter"][field] += 1
    group["content_token_estimate"] = {"value": group["bytes"] / 4, "method": "bytes/4", "estimate": True}


def source_error(exc):
    if isinstance(exc, FileNotFoundError):
        return "source_vanished"
    return str(exc) if isinstance(exc, ValueError) else "source_io_error"


def utc(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("naive timestamp")
    return stamp.astimezone(timezone.utc)


def native_key(provider, session, agent=None):
    return digest(json.dumps([provider, session, agent]))


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate export field")
    return fields


def tracking_export(path, cutoff):
    """Validate every v1 row, including rows with no local source."""
    export = json.loads(path.read_text(), object_pairs_hook=unique_fields)
    if (not isinstance(export, dict) or set(export) != {"schema_version", "as_of", "sessions"}
            or type(export["schema_version"]) is not int or export["schema_version"] != 1
            or utc(export["as_of"]) != cutoff or not isinstance(export["sessions"], list)):
        raise ValueError("invalid tracking export")

    def identity(row, extra=()):
        if (not isinstance(row, dict) or row.keys() - {"provider", "session_id", "agent_id"} - set(extra)
                or row["provider"] not in ("claude", "codex")
                or not (string(row["session_id"]) or "").strip()
                or (row.get("agent_id") is not None and not (string(row["agent_id"]) or "").strip())):
            raise ValueError("invalid tracking identity")
        return native_key(row["provider"], row["session_id"], row.get("agent_id"))

    tracked = {}
    for row in export["sessions"]:
        key = identity(row, ("tracked", "delegate_of"))
        if key in tracked:
            raise ValueError("duplicate session")
        parent = identity(row["delegate_of"]) if row.get("delegate_of") is not None else None
        if not isinstance(row.get("tracked", []), list):
            raise ValueError("invalid tracked folders")
        intervals = []
        for folder in row.get("tracked", []):
            if (not isinstance(folder, dict) or folder.keys() - {"path", "start", "end"}
                    or not string(folder["path"]) or not folder["path"].startswith(("/", "~/"))):
                raise ValueError("invalid tracked path")
            start = utc(folder["start"])
            end = utc(folder["end"]) if folder.get("end") is not None else None
            if end is not None and start >= end:
                raise ValueError("invalid tracked interval")
            intervals.append((folder["path"], start, end))
        tracked[key] = dict(delegate_of=parent, tracked=intervals)
    return tracked


SHELL_OPERATORS = {"<<": "heredoc", "$(": "command_substitution", "<(": "process_substitution",
                   ">(": "process_substitution", "`": "backtick", "'": "unterminated_quote",
                   '"': "unterminated_quote"}
WRAPPER_NAMES = {"timeout", "nohup", "env", "sudo", "xargs", "nice", "time", "caffeinate",
                 "uv", "npx", "bunx", "pnpm", "poetry", "pipx", "docker", "ssh", "bash", "sh", "zsh",
                 "python", "python3", "node", "ruby", "perl", "fish", "dash", "ksh", "osascript",
                 "deno", "bun", "gtimeout", "script", "su", "screen", "tmux", "ash", "csh", "tcsh", "mksh"}
# For these tools -c is a count or format flag.
NON_SCRIPT_C = {"grep", "egrep", "fgrep", "rg", "jq", "yq"}
# Count classes for the hold only. Membership does not imply a launcher.
WRAPPER_COUNT_CLASSES = {
    "jq", "yq", "grep", "egrep", "fgrep", "rg", "ag", "wc", "head", "tail", "cut",
    "awk", "gawk", "sed", "sort", "uniq", "tr",
    "psql", "mysql", "sqlite3", "redis-cli", "duckdb",
    "git", "gh", "npm", "yarn", "pip", "pip3", "make", "cargo", "go", "swift", "xcrun",
    "codex", "claude", "gemini",
    "python3.9", "python3.10", "python3.11", "python3.12", "python3.13", "python3.14",
    "tar",   # -c creates an archive from paths that may contain spaces.
    "gzip",  # -c writes compressed file contents to stdout.
    "bzip2", # -c streams compressed output for named files.
    "xz",    # -c sends output to stdout for a given path.
}
REASON_CLASSES = {
    "unsupported_shell_syntax": {*SHELL_OPERATORS.values(), "quoted_substitution", "shlex_error"},
    "unknown_shell_wrapper": WRAPPER_NAMES | WRAPPER_COUNT_CLASSES | {"other"},
}  # python_c_script is added below, beside PY_CLASSES.


class UnsupportedShellSyntax(ValueError):
    """Only a fixed parser class, never the rejected text."""


SHELL_TOKEN = re.compile(
    r"""\\.|'[^']*'|"|(?<![^\s;|&(])#[^\n]*|&&|(?<![<>])&(?!>)|\|\||[;|\n]|<<|[$<>]\(|[\x60'()]|\bcase\b""", re.S)
DOUBLE_TOKEN = re.compile(r'\\.|"|\$\(|`', re.S)
BODY_TOKEN = re.compile(r'\\[\\$`\n]|\$\(|`')
DELIMITER = re.compile(r"""<<(-?)[ \t]*(?:'([^'\n]+)'|"([^"\\\n]+)"|([\w./-]+))(?=[ \t\n;&|<>])""")
STDIN_INTERPRETERS = {"python", "python3", "node", "ruby", "perl", "ssh", "osascript", "deno", "bun"}
COMMAND_RUNNERS = {"exec", "command", "builtin", "eval", "source", "."}
OPAQUE_STDIN_WRAPPERS = WRAPPER_NAMES - {"bash", "sh", "zsh", "ssh", "xargs"}
# NUL cannot occur in a shell word. Keep the class through shlex and word concatenation.
SUBSTITUTION_WORD = "\0{}\0"
SUBSTITUTION_MARKER = re.compile(r"\0(command_substitution|quoted_substitution)\0")


def read_heredoc(text, start):
    """Return the header span, the lines to skip and the receiving command's input."""
    delimiter = DELIMITER.match(text, start)
    if not delimiter:
        raise UnsupportedShellSyntax("heredoc")
    tabs, single, double, bare = delimiter.groups()
    word = single or double or bare
    newline = text.find("\n", delimiter.end())
    if newline < 0:
        raise UnsupportedShellSyntax("heredoc")
    pos = newline + 1
    while pos < len(text):
        end = text.find("\n", pos)
        if end < 0:
            end = len(text)
        line = text[pos:end]
        if (line.lstrip("\t") if tabs else line) == word:
            body = text[newline + 1:pos]
            if tabs:
                body = re.sub(r"^\t+", "", body, flags=re.M)
            return delimiter.end(), newline, end + 1, (body, bare is not None)
        # A continued line can swallow or form the delimiter.
        if bare and line.endswith("\\"):
            raise UnsupportedShellSyntax("heredoc")
        pos = end + 1
    raise UnsupportedShellSyntax("heredoc")


def substitution_end(text, start, depth, kind="command_substitution"):
    if text.startswith("$((", start):
        raise UnsupportedShellSyntax("command_substitution")
    if depth >= 5:
        raise ValueError("wrapper depth")
    for op, _, end, _ in shell_tokens(text, start + 2, depth + 1, kind):
        if op == ")":
            return end
    raise UnsupportedShellSyntax(kind)


def shell_tokens(text, pos, depth, closing=None):
    """Scan one quote scope. A nested substitution has its own quotes and comments."""
    quoted = False
    pending = None
    while match := (DOUBLE_TOKEN if quoted else SHELL_TOKEN).search(text, pos):
        start, pos = match.span()
        op = match.group()
        if pending and pos > pending[0] and start != pending[0]:
            raise UnsupportedShellSyntax("heredoc")
        if op == '"':
            quoted = not quoted
        elif op == "$(":
            kind = "quoted_substitution" if quoted else "command_substitution"
            pos = substitution_end(text, start, depth, kind)
            yield op, start, pos, (text[start + 2:pos - 1], kind)
        elif op == "<<":
            if pending:
                raise UnsupportedShellSyntax("heredoc")
            pos, newline, after, body = read_heredoc(text, start)
            pending = newline, after
            yield op, start, pos, body
        elif op in SHELL_OPERATORS:
            if quoted:
                raise UnsupportedShellSyntax("quoted_substitution")
            raise UnsupportedShellSyntax(SHELL_OPERATORS[op])
        elif op in ("case", "(", ")"):
            if closing:
                if op != ")" or pending:
                    raise UnsupportedShellSyntax(closing)
                yield op, start, pos, None
                return
        elif op in ("&&", "&", "||", ";", "|", "\n") or op.startswith("#"):
            if op == "\n" and pending:
                pos = pending[1]
                pending = None
            yield op, start, pos, None
    if closing:
        raise UnsupportedShellSyntax(closing)
    if quoted:
        raise UnsupportedShellSyntax("unterminated_quote")
    if pending:
        raise UnsupportedShellSyntax("heredoc")


def expand_heredoc(body, depth, scripts):
    """Quotes are ordinary data here. Only the outer shell's expansions run."""
    parts = []
    pos = 0
    while match := BODY_TOKEN.search(body, pos):
        parts.append(body[pos:match.start()])
        if match.group() == "`":
            raise UnsupportedShellSyntax("backtick")
        if match.group() == "$(":
            pos = substitution_end(body, match.start(), depth)
            scripts.append(body[match.end():pos - 1])
            parts.append(SUBSTITUTION_WORD.format("command_substitution"))
        else:
            parts.append(match.group()[1:])
            pos = match.end()
    return "".join(parts) + body[pos:]


def simple_commands(command, depth):
    """Yield argv, pipe flag, substitutions, optional stdin, the word text and
    whether the outer shell expands that stdin, for each command."""
    if isinstance(command, list) and all(isinstance(arg, str) for arg in command):
        yield command, False, [], None, None, False
        return
    if not isinstance(command, str):
        raise ValueError("unsupported command")
    start, piped = 0, False
    parts, scripts, stdin, expanding = [], [], None, False
    for op, left, right, data in shell_tokens(command, 0, depth):
        parts.append(command[start:left])
        start = right
        if op == "$(":
            script, kind = data
            scripts.append(script)
            parts.append(SUBSTITUTION_WORD.format(kind))
        elif op == "<<":
            # Remove only the heredoc redirection, including an explicit stdin fd.
            fd = re.search(r"(?<!\S)(\d+)$", parts[-1])
            if fd:
                if fd[1] != "0":
                    raise UnsupportedShellSyntax("heredoc")
                parts[-1] = parts[-1][:fd.start()]
            body, expand = data
            stdin = expand_heredoc(body, depth, scripts) if expand else body
            expanding = expand
            parts.append(" ")
        else:
            text = "".join(parts)
            argv = shlex.split(text)
            if argv or scripts or stdin is not None:
                yield argv, piped, scripts, stdin, text, expanding
                piped = op == "|"
            parts, scripts, stdin, expanding = [], [], None, False
    text = "".join(parts) + command[start:]
    yield shlex.split(text), piped, scripts, stdin, text, expanding


PYTHON_NAME = re.compile(r"^python(?:3(?:\.\d{1,2})?)?$")
# Flag-only interpreter options: bytecode, isolation, buffering and banner.
# None changes what a script can reach. -i reads code from stdin, -W imports a
# category by name and -m runs a module, so they and every other option hold.
PY_FLAGS = frozenset("BEIPSsuq")
# Startup variables that only set encoding, buffering, hashing or isolation.
# PYTHONPATH, PYTHONINSPECT, PYTHONWARNINGS, loader variables and the rest hold.
PY_SAFE_ENV = frozenset({"PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE", "PYTHONIOENCODING", "PYTHONUTF8",
                         "PYTHONHASHSEED", "PYTHONSAFEPATH", "PYTHONNOUSERSITE", "LANG", "LC_ALL", "LC_CTYPE",
                         "TZ", "NO_COLOR", "TERM", "COLUMNS"})
# The only modules a cleared script may import, at top level. None offers a way
# to start a process, run text as code, import a module by name or write a file
# by itself. Their members are reachable only through PY_ATTRS.
PY_MODULES = {
    "json": "parses and prints JSON; dump writes only to a stream the script already holds",
    "sys": "argv, the three standard streams, exit and version facts; modules and path stay out of PY_ATTRS",
    "re": "pattern matching over strings; a replacement is a string or a vetted callable",
    "math": "arithmetic on numbers",
    "collections": "Counter, defaultdict, OrderedDict, deque and ChainMap containers (namedtuple stays out)",
    "itertools": "lazy iteration over values the script already holds",
    "functools": "reduce, partial, caching and cmp_to_key over vetted callables",
    "operator": "itemgetter and arithmetic only (attrgetter and methodcaller stay out)",
    "datetime": "date and time arithmetic and formatting",
    "time": "clocks, sleep and time formatting",
    "string": "character-class constants, capwords and Template (named lookups only)",
    "textwrap": "string wrapping and indentation",
    "base64": "encoding and decoding bytes",
    "hashlib": "digests of bytes",
    "statistics": "averages and spreads of numbers",
    "csv": "reading and writing rows through a stream the script already holds",
    "shlex": "splitting and quoting strings; nothing runs them",
    "unicodedata": "character properties and normalisation",
    "pprint": "pretty-printing values",
}
# Attribute and imported member names a cleared script may use, on any object.
# No name here reaches a module, a frame, a code loader or a process API from
# any value the script can hold; test_domain checks that against the modules.
PY_ATTRS = frozenset("""
    loads load dumps dump JSONDecodeError JSONDecoder JSONEncoder decode encode default
    argv stdin stdout stderr exit version_info version platform maxsize byteorder
    compile match search fullmatch findall finditer sub subn split escape error
    IGNORECASE I MULTILINE M DOTALL S VERBOSE X ASCII A
    group groups groupdict span start end string pos endpos lastindex lastgroup pattern flags
    pi e tau inf nan sqrt isqrt floor ceil trunc log log2 log10 exp fabs fsum prod gcd lcm isnan isinf
    isfinite isclose comb perm factorial hypot dist sin cos tan asin acos atan atan2 radians degrees
    copysign fmod modf
    Counter defaultdict OrderedDict deque ChainMap most_common elements total subtract default_factory
    appendleft popleft extendleft rotate maxlen maps new_child parents
    chain from_iterable groupby islice count cycle repeat product permutations combinations
    combinations_with_replacement accumulate zip_longest starmap takewhile dropwhile filterfalse compress
    tee pairwise batched
    reduce partial lru_cache cache cmp_to_key cache_info cache_clear
    itemgetter add mul neg truediv floordiv mod eq ne lt le gt ge
    datetime date time timedelta timezone UTC MINYEAR MAXYEAR now utcnow today fromisoformat
    fromtimestamp utcfromtimestamp strptime strftime isoformat timestamp astimezone year month day hour
    minute second microsecond weekday isoweekday isocalendar tzinfo utc utcoffset total_seconds days
    seconds microseconds combine min max resolution
    sleep monotonic perf_counter time_ns monotonic_ns perf_counter_ns gmtime localtime mktime
    tm_year tm_mon tm_mday tm_hour tm_min tm_sec tm_wday tm_yday
    ascii_letters ascii_lowercase ascii_uppercase digits hexdigits octdigits punctuation whitespace
    printable capwords Template substitute safe_substitute template
    dedent indent wrap fill shorten
    b64encode b64decode urlsafe_b64encode urlsafe_b64decode b32encode b32decode b16encode b16decode
    sha256 sha1 md5 sha224 sha384 sha512 blake2b blake2s hexdigest digest update digest_size block_size
    mean fmean geometric_mean harmonic_mean median median_low median_high mode multimode pstdev stdev
    pvariance variance quantiles
    reader writer DictReader DictWriter QUOTE_ALL QUOTE_MINIMAL QUOTE_NONE QUOTE_NONNUMERIC
    writerow writerows writeheader fieldnames line_num dialect delimiter quotechar
    quote join
    name category normalize east_asian_width numeric decimal digit
    pprint pformat
    strip lstrip rstrip rsplit splitlines replace startswith endswith lower upper title capitalize
    casefold find rfind index rindex format format_map isdigit isalpha isalnum isspace isupper
    islower isnumeric isdecimal isidentifier isprintable isascii istitle zfill ljust rjust center
    partition rpartition removeprefix removesuffix expandtabs swapcase translate maketrans hex fromhex
    append extend insert pop remove sort reverse copy clear get items keys values setdefault popitem
    fromkeys discard union intersection difference symmetric_difference issubset issuperset isdisjoint
    bit_length bit_count to_bytes from_bytes is_integer real imag conjugate as_integer_ratio
    numerator denominator
    read readline readlines write writelines flush close closed buffer encoding errors newlines
    isatty readable writable seekable mode
    args
""".split())
# Builtins a cleared script may name. Every exception class is also allowed.
PY_BUILTINS = frozenset("""
    print len range enumerate zip map filter sorted reversed sum min max abs round int float complex
    str bool list dict set tuple frozenset bytes bytearray repr ascii format isinstance issubclass
    hasattr any all ord chr hex oct bin divmod pow hash id iter next slice callable input open exit
    quit super property staticmethod classmethod dir NotImplemented Ellipsis
""".split()) | {name for name, value in vars(builtins).items()
                if not name.startswith("_") and isinstance(value, type) and issubclass(value, BaseException)}
# Builtins that run text, reach any attribute by name or open a debugger or pager.
PY_DYNAMIC = frozenset({"exec", "eval", "compile", "getattr", "setattr", "delattr", "globals", "locals",
                        "vars", "breakpoint", "help"})
PY_PROCESS_MODULES = frozenset({"os", "posix", "subprocess", "pty", "ctypes", "multiprocessing", "asyncio",
                                "concurrent", "signal", "webbrowser", "platform", "socket", "selectors",
                                "venv", "ensurepip"})
PY_DYNAMIC_MODULES = frozenset({"importlib", "runpy", "code", "codeop", "pydoc", "pdb", "pickle", "marshal",
                                "zipimport", "pkgutil", "builtins", "inspect", "types", "gc", "timeit", "doctest",
                                "unittest", "site", "cProfile", "profile", "trace", "shelve", "dbm"})
# Diagnostic names only. An import outside this list counts as py_import_other.
PY_KNOWN_IMPORTS = ("pathlib", "shutil", "glob", "io", "tempfile", "typing", "dataclasses", "uuid", "zlib",
                    "gzip", "tarfile", "zipfile", "plistlib", "argparse", "threading", "urllib", "http",
                    "sqlite3", "random", "decimal", "fractions", "copy", "enum", "struct", "binascii",
                    "fnmatch", "getpass", "locale", "logging", "sysconfig", "traceback", "warnings",
                    "difflib", "html", "xml", "email", "yaml", "requests", "numpy", "pandas")
# Hold classes for python -c, in priority order. One per line; the first wins.
PY_CLASSES = ("py_interpreter_unmodelled", "py_option_unmodelled", "py_env_unmodelled", "py_shell_expansion",
              "py_parse_error", "py_process_api", "py_dynamic_exec",
              *(f"py_import:{name}" for name in PY_KNOWN_IMPORTS), "py_import_other", "py_import_scope",
              "py_file_write", "py_piped_output", "py_nested_shell", "py_attr_other", "py_name_other",
              "py_prefix_words")
REASON_CLASSES["python_c_script"] = set(PY_CLASSES)
# A redirect word left in argv by shlex: fd, operator and the target if attached.
PY_REDIRECT = re.compile(r"^(\d*|&)(<>|>>|>\||>&|>|<&|<)(.*)$")
# Characters that can separate prefix words inside a python -c line: shell
# separators and Python punctuation. A configured word is matched whole.
PY_SEPARATOR = r"[\s;&|'\"`()\[\]{},#=+%:]"
# A $ the shell expands inside double quotes; unquoted, $'...' and $"..." too.
QUOTED_EXPANSION = re.compile(r"\$[A-Za-z_0-9{(\[@*#?$!-]")
BARE_EXPANSION = re.compile(r"\$[A-Za-z_0-9{(\[@*#?$!'\"-]")


def shell_words(text):
    """Per shlex word: whether the shell can change its text after shlex reads
    it, which redirect characters (<, > or &) it holds outside quotes, and
    whether it is plain (no quote or backslash, so shlex kept it as written).

    A change is a parameter expansion outside single quotes, an escaped $ or
    backtick that shlex keeps but the shell strips, or a line continuation. A
    redirect character outside quotes is a redirect even when shlex glues it to
    a quoted word. Returns None when the word split does not line up with shlex."""
    words, flag, redirect, plain, started, quote, i = [], False, "", True, False, None, 0
    while i < len(text):
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = None
        elif quote == '"':
            if ch == "\\" and i + 1 < len(text):
                if text[i + 1] in "$`\n":
                    flag = True
                i += 1
            elif ch == '"':
                quote = None
            elif QUOTED_EXPANSION.match(text, i) or ch == "`":
                flag = True
        elif ch in " \t\r\n":
            if started:
                words.append((flag, redirect, plain))
            flag, redirect, plain, started = False, "", True, False
        else:
            started = True
            if ch == "\\":
                flag = flag or text[i + 1:i + 2] == "\n"
                plain = False
                i += 1
            elif ch in "'\"":
                quote = ch
                plain = False
            elif BARE_EXPANSION.match(text, i) or ch == "`":
                flag = True
            elif ch in "<>&":
                redirect += ch
        if quote:
            started = True
        i += 1
    if quote:
        return None
    if started:
        words.append((flag, redirect, plain))
    return words


def redirect_hold(op, target):
    """None when a redirect can neither write a file nor change the script, else py_file_write.

    Output may only go to /dev/null or an open descriptor: a file it writes
    could be a script a later command runs. A read-write <> opens a file for
    writing. Input from a file is data the script reads. Only the duplication
    operators >& and <& name a descriptor; a target such as &1 after > is a file."""
    if op == "<":
        return None
    if op in (">&", "<&") and re.fullmatch(r"\d+|-", target):
        return None
    if op != "<>" and target == "/dev/null":
        return None
    return "py_file_write"


def python_redirects(argv, redirects, plain):
    """Drop the redirect words of a python line. Return (kept word indexes, hold class or None).

    redirects holds each word's unquoted <, > and & characters, and plain says
    whether the word has no quoting. A redirect is read only when its word is
    plain and holds exactly the operator's own characters, and a separate
    target is one plain word with none. Anything else, such as a second
    operator inside the target or a quoted target, holds."""
    kept, hold, k = [], None, 0
    while k < len(argv):
        word, chars = argv[k], redirects[k]
        redirect = PY_REDIRECT.match(word)
        if not chars:
            # A quoted word is an argument. One that reads like a file redirect still holds.
            kept.append(k)
            if redirect and redirect[3]:
                hold = hold or redirect_hold(redirect[2], redirect[3])
            k += 1
            continue
        if not redirect:
            kept.append(k)
            hold = hold or ("py_file_write" if ">" in chars else "py_shell_expansion")
            k += 1
            continue
        fd, op, target = redirect.groups()
        if not plain[k] or chars != "".join(ch for ch in fd + op if ch in "<>&"):
            hold = hold or "py_file_write"
        elif not target:
            k += 1
            if k >= len(argv) or redirects[k] or not plain[k]:
                hold = hold or "py_file_write"
            else:
                hold = hold or redirect_hold(op, argv[k])
        else:
            hold = hold or redirect_hold(op, target)
        k += 1
    return kept, hold


def python_c_script(argv):
    """Return (word index, script) for python -c, "py_option_unmodelled", or None."""
    if not any(re.match(r"^-[A-Za-z]*c", arg) for arg in argv[1:]):
        return None
    for i, arg in enumerate(argv[1:], 1):
        if arg in ("-", "--") or not arg.startswith("-"):
            return None
        if arg.startswith("--"):
            return "py_option_unmodelled"
        for k, ch in enumerate(arg[1:], 2):
            if ch == "m":
                return None
            if ch == "c":
                if arg[k:]:
                    return i, arg[k:]
                return (i + 1, argv[i + 1]) if i + 1 < len(argv) else "py_option_unmodelled"
            if ch not in PY_FLAGS:
                return "py_option_unmodelled"
    return None


def python_import_class(module, level):
    top = module.split(".")[0]
    if level == 0 and module in PY_MODULES:
        return None
    if top in PY_PROCESS_MODULES:
        return "py_process_api"
    if top in PY_DYNAMIC_MODULES:
        return "py_dynamic_exec"
    if level == 0 and top in PY_KNOWN_IMPORTS:
        return f"py_import:{top}"
    return "py_import_other"


def python_identifiers(node):
    """Every identifier a node names as a plain string, beside the ones in its child nodes."""
    names = []
    for field in ("id", "arg", "attr", "name", "asname", "rest", "module"):
        value = getattr(node, field, None)
        if isinstance(value, str):
            names.append(value)
    for field in ("names", "kwd_attrs"):
        value = getattr(node, field, None)
        if isinstance(value, list):
            names.extend(item for item in value if isinstance(item, str))
    return names


def python_script_class(script):
    """"" when a static read proves the script launches nothing, else its hold class.

    The script is parsed with ast and never run. Every name, attribute, import
    and open() call must sit inside the closed lists above."""
    try:
        with warnings.catch_warnings():
            # Invalid escape warnings would print script text.
            warnings.simplefilter("ignore")
            tree = ast.parse(script)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return "py_parse_error"
    found, bound, opened = set(), set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bound.add(node.id)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        # Match nodes go by class name: Python 3.9's ast has no Match* classes.
        elif type(node).__name__ in ("MatchAs", "MatchStar") and node.name:
            bound.add(node.name)
        elif type(node).__name__ == "MatchMapping" and node.rest:
            bound.add(node.rest)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif type(node).__name__ in ("TypeVar", "ParamSpec", "TypeVarTuple"):
            bound.add(node.name)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
            opened.add(node.func)
            mode = node.args[1] if len(node.args) > 1 else None
            if len(node.args) > 6 or any(isinstance(arg, ast.Starred) for arg in node.args):
                found.add("py_file_write")
            for keyword in node.keywords:
                if keyword.arg not in ("mode", "buffering", "encoding", "errors", "newline"):
                    found.add("py_file_write")
                elif keyword.arg == "mode":
                    mode = keyword.value
            if mode is not None and not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)
                                         and set(mode.value) <= set("rbt")):
                found.add("py_file_write")

    def attribute(name):
        # A name the script reads as an attribute of some value.
        if name.startswith("_"):
            found.add("py_dynamic_exec")
        elif name not in PY_ATTRS:
            found.add("py_attr_other")

    for node in ast.walk(tree):
        # Dunder names reach the import system and the builtins module, also
        # when bound as a plain string: import as, def, class, an argument, a
        # match capture or **rest, global or a call keyword.
        if any(name.startswith("__") for name in python_identifiers(node)):
            found.add("py_dynamic_exec")
        if type(node).__name__ == "MatchClass":
            # A class pattern reads each keyword as an attribute of the subject,
            # and positional ones through the class's __match_args__ names.
            cls = node.cls
            attribute(cls.id if isinstance(cls, ast.Name) else cls.attr if isinstance(cls, ast.Attribute) else "_")
            for name in node.kwd_attrs:
                attribute(name)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if node not in tree.body:
                found.add("py_import_scope")
            if isinstance(node, ast.Import):
                found.update(python_import_class(alias.name, 0) for alias in node.names)
            else:
                found.add(python_import_class(node.module or "", node.level))
                for alias in node.names:
                    if alias.name == "*":
                        found.add("py_import_scope")
                    elif alias.name.startswith("_"):
                        found.add("py_dynamic_exec")
                    elif alias.name not in PY_ATTRS:
                        found.add("py_attr_other")
        elif isinstance(node, ast.Attribute):
            attribute(node.attr)
        elif isinstance(node, ast.Name):
            name = node.id
            # Dunder globals reach the import system and the builtins module.
            if name.startswith("__") or name in PY_DYNAMIC:
                found.add("py_dynamic_exec")
            elif name == "open":
                if node not in opened:
                    found.add("py_file_write")
            elif hasattr(builtins, name) and name not in PY_BUILTINS:
                found.add("py_name_other")
            elif name not in PY_BUILTINS and name not in bound:
                found.add("py_name_other")
    found.discard(None)
    return min(found, key=PY_CLASSES.index) if found else ""


def python_c_verdict(argv, assigned, expands, redirects, plain, expanded):
    """None leaves the command to the wrapper rules. "" clears it. Else a PY_CLASSES hold."""
    if not PYTHON_NAME.match(os.path.basename(argv[0])):
        return None
    if any(SUBSTITUTION_MARKER.search(arg) for arg in argv):
        return None
    # Redirects can sit anywhere on the line, before -c too.
    kept, redirected = python_redirects(argv, redirects, plain)
    argv, expands = [argv[k] for k in kept], [expands[k] for k in kept]
    found = python_c_script(argv)
    if found is None:
        return None
    # A relative path can name any local program. A bare python can be Python 2,
    # where input() runs the text it reads; the decider reads Python 3 only.
    if os.path.basename(argv[0]) == "python" or ("/" in argv[0] and not argv[0].startswith("/")):
        return "py_interpreter_unmodelled"
    if isinstance(found, str):
        return found
    index, script = found
    # Output sent to a file could become a script that a later command runs.
    if redirected:
        return redirected
    if any(name not in PY_SAFE_ENV for name in assigned):
        return "py_env_unmodelled"
    # An outer shell already expanded this text, so any $ may have changed it.
    if any(expands[:index + 1]) or (expanded and BARE_EXPANSION.search(script)):
        return "py_shell_expansion"
    return python_script_class(script)


def embedded_prefix(argv, prefixes):
    """Whether a configured prefix appears in the words, each part whole, with
    separators between the parts and around them (as in a script string)."""
    text = " ".join(argv)
    return any(re.search(rf"(?:^|(?<={PY_SEPARATOR})){(PY_SEPARATOR + '+').join(map(re.escape, p))}(?={PY_SEPARATOR}|\Z)",
                         text) for p in prefixes.values())


def shell_operations(command, prefixes, depth=0, *, causes=None, expanded=False, nested=False):
    """nested: this text runs in a shell another command started (bash -c, a
    heredoc read by a shell, a command substitution). The outer command can add
    redirects, pipes, assignments or expansions the inner python line never sees."""
    def adjudicate(label):
        if causes is not None:
            causes.setdefault(label)
        return "adjudicate"

    def hold_python(name, verdict):
        if causes is not None:
            causes.setdefault("unknown_shell_wrapper", name if name in WRAPPER_NAMES | WRAPPER_COUNT_CLASSES else "other")
            causes.setdefault("python_c_script", verdict)
        return "adjudicate"

    if depth > 5:
        raise ValueError("wrapper depth")
    # A cleared python line whose output the next command reads through a pipe.
    cleared_python = None
    for argv, piped, scripts, stdin, text, stdin_expanded in simple_commands(command, depth):
        if cleared_python and piped:
            # The next command could run that output as code, as python3 or sh
            # reading stdin does, so the line holds as it did before the decider.
            yield hold_python(cleared_python, "py_piped_output")
        cleared_python = None
        for inner in scripts:
            yield from shell_operations(inner, prefixes, depth + 1, causes=causes, expanded=expanded, nested=True)
        words = shell_words(text) if text is not None else [(False, "", True)] * len(argv)
        if words is None or len(words) != len(argv):
            # Unaligned: assume every word expands, which holds any python line.
            words = [(True, "", False)] * len(argv)
        expands, redirects, plain = (list(column) for column in zip(*words)) if words else ([], [], [])
        i = 0
        while i < len(argv) and (argv[i] in ("env", "/usr/bin/env") or re.match(r"^[A-Za-z_]\w*=", argv[i])):
            i += 1
        assigned = [word.split("=", 1)[0] for word in argv[:i] if "=" in word]
        argv, expands, redirects, plain = argv[i:], expands[i:], redirects[i:], plain[i:]
        if not argv:
            continue
        executable = os.path.basename(argv[0])
        if stdin is not None and re.match(r"^\d*[<>]|^&>", argv[0]):
            # A redirect alone is data. More words can hide the stdin consumer.
            if len(argv) == 1 or (len(argv) == 2 and re.fullmatch(r"(?:\d*|&)>>?", argv[0])):
                continue
            raise UnsupportedShellSyntax("heredoc")
        # A runner can consume the heredoc even via a substituted argument.
        if stdin is not None and executable in COMMAND_RUNNERS:
            raise UnsupportedShellSyntax("heredoc")
        wrapper = executable in WRAPPER_NAMES or executable in COMMAND_RUNNERS or PYTHON_NAME.match(executable)
        words = argv if wrapper else argv[:1]
        for word in words:
            if marker := SUBSTITUTION_MARKER.search(word):
                raise UnsupportedShellSyntax(marker[1])
        if stdin is not None and executable in STDIN_INTERPRETERS:
            yield adjudicate("heredoc_interpreter_stdin")
            continue
        if stdin is not None and executable in OPAQUE_STDIN_WRAPPERS:
            raise UnsupportedShellSyntax("heredoc")
        if executable in ("bash", "sh", "zsh"):
            if len(argv) >= 3 and argv[1] in ("-c", "-lc"):
                script = argv[2]
                # shlex can retain escapes the outer shell removes inside double
                # quotes. An argv array has no such outer shell to interpret them.
                if isinstance(command, str) and (r"\$(" in script or r"\`" in script):
                    yield adjudicate("bash_c_escaped_substitution")
                else:
                    yield from shell_operations(script, prefixes, depth + 1, causes=causes,
                                                expanded=expanded or expands[2], nested=True)
                continue
            if stdin is not None:
                if any(re.match(r"^-[a-zA-Z]*c", arg) for arg in argv[1:]):
                    # Unrecognized option grouping or redirect before -c.
                    raise UnsupportedShellSyntax("heredoc")
                yield from shell_operations(stdin, prefixes, depth + 1, causes=causes,
                                            expanded=expanded or stdin_expanded, nested=True)
                continue
            if piped and (len(argv) == 1 or argv[1].startswith("-")):
                yield adjudicate("piped_shell_stdin")
                continue
        if executable == "xargs":
            # Standard input can supply the rest of the configured prefix.
            arguments = {os.path.basename(arg) for arg in argv[1:]}
            if any(os.path.basename(p[0]) in arguments for p in prefixes.values()):
                yield adjudicate("xargs_prefix_stdin")
                continue
        if executable in ("echo", "printf"):
            continue
        for name, prefix in prefixes.items():
            if prefix[0] in (argv[0], executable) and argv[1:len(prefix)] == prefix[1:]:
                yield name
                break
        else:
            # An opaque launcher can carry a whole command in one quoted argument.
            # Markers contain no separators. Keep adjacent text on the same word.
            words = [word for arg in argv for word in re.findall(r"[^\s;&|]+", arg)]
            # We search anywhere, so a bare substitution (zero or more words)
            # can supply a whole prefix by itself. Other markers cover one word.
            bare = any(SUBSTITUTION_WORD.format("command_substitution") in word for word in words)
            words = [None if SUBSTITUTION_MARKER.search(word) else word for word in words]
            prefix_hit = bool(prefixes) and (bare or any(
                all(words[j+i] in (None, part) for i, part in enumerate(p))
                for p in prefixes.values() for j in range(len(words) - len(p) + 1)))
            # python -c (also behind env or a bare uv run): clear it only on a static proof.
            offset = 2 if executable == "uv" and argv[1:2] == ["run"] and len(argv) > 2 else 0
            verdict = python_c_verdict(argv[offset:], assigned, expands[offset:], redirects[offset:],
                                       plain[offset:], expanded)
            if verdict == "" and nested:
                # A nested shell's outer context is not modelled, so it never clears.
                verdict = "py_nested_shell"
            if verdict is not None:
                # Prefix words inside the script's strings or comments still hold.
                prefix_hit = prefix_hit or embedded_prefix(argv, prefixes)
                name = os.path.basename(argv[offset])
                if verdict == "" and not prefix_hit:
                    cleared_python = name
                    continue
                hold_python(name, verdict or "py_prefix_words")
                yield adjudicate("embedded_command_prefix") if prefix_hit else "adjudicate"
                continue
            unknown_shell = (executable not in NON_SCRIPT_C and len(argv) >= 3
                             and argv[1] in ("-c", "-lc") and " " in argv[2])
            if unknown_shell and causes is not None:
                causes.setdefault("unknown_shell_wrapper", executable if executable in WRAPPER_NAMES | WRAPPER_COUNT_CLASSES else "other")
            if (not unknown_shell or causes is not None) and prefix_hit:
                yield adjudicate("embedded_command_prefix")
            elif unknown_shell:
                yield "adjudicate"


def scoped_value(entry, field, mac):
    """Compile one rule against this host and an inclusive evidence span."""
    spec = entry if isinstance(entry, dict) else {field: entry}
    if spec.keys() - {field, "mac", "start", "end"}:
        raise ValueError("unknown scope field")
    host = spec.get("mac", mac)
    if not (string(host) or "").strip() or (host != mac and host.casefold() == mac.casefold()):
        raise ValueError("invalid mac")
    lo = utc(spec["start"]) if spec.get("start") is not None else None
    hi = utc(spec["end"]) if spec.get("end") is not None else None
    if lo and hi and lo >= hi:
        raise ValueError("empty domain interval")

    def active(start, end, until=None):
        # The tracked interval may end before the last observed event.
        return (host == mac and (not hi or start < hi)
                and (not lo or (lo <= end and (not until or lo < until))))

    return spec[field], active


class DomainRules:
    def __init__(self, config, mac):
        self.historical, self.timeless = [], []
        for entry in config["paths"] + config.get("aliases", []):
            raw, active = scoped_value(entry, "path", mac)
            root = Path(raw).expanduser()
            if not root.is_absolute() or ".." in root.parts:
                raise ValueError("absolute domain path required")
            if isinstance(entry, dict) and entry.keys() - {"path"}:
                self.historical.append((root, active))
            else:
                self.timeless.append(root)
        self.resolved_roots = [root.resolve() for root in self.timeless]

        allowed = {"build", "publish", "answers"}
        self.tools, self.commands = {}, {}
        for name, entry in config["tools"].items():
            operation, active = scoped_value(entry, "operation", mac)
            if operation not in allowed:
                raise ValueError("unknown operation")
            self.tools[name] = operation, active
        for operation, entry in config["commands"].items():
            prefix, active = scoped_value(entry, "argv", mac)
            if operation not in allowed or not isinstance(prefix, list) or not prefix or not all(map(string, prefix)):
                raise ValueError("invalid command")
            self.commands[operation] = prefix, active

    def matches(self, raw, start, end, uncertainty, until=None):
        if not raw:
            return False
        if not string(raw) or not raw.startswith(("/", "~/")) or ".." in Path(raw).parts:
            uncertainty.add("ambiguous_path")
            return False
        path = Path(raw).expanduser()
        scopes = [active for root, active in self.historical if path.is_relative_to(root)]
        if scopes:
            if any(active(start, end, until) for active in scopes):
                return True
            if any(path.is_relative_to(root) for root in self.timeless):
                return True
        resolved = path.resolve()
        if not any(resolved.is_relative_to(root) for root in self.resolved_roots):
            return False
        if scopes:
            # Today's destination alone cannot establish historical membership.
            uncertainty.add("ambiguous_path")
            return False
        return True

    def operations(self, tool, body, stamp, causes=None):
        if tool in self.tools:
            operation, active = self.tools[tool]
            if active(stamp, stamp):
                yield operation
                return
        if tool in ("Bash", "exec_command", "shell", "shell_command"):
            prefixes = {name: argv for name, (argv, active) in self.commands.items() if active(stamp, stamp)}
            try:
                args = obj(json.loads(body))
            except (ValueError, RecursionError):
                if causes is not None:
                    causes.setdefault("invalid_shell_input")
                yield "adjudicate"
                return
            try:
                yield from shell_operations(args.get("command", args.get("cmd")), prefixes, causes=causes)
            except (ValueError, RecursionError) as exc:
                # Never expose exception text, including shlex diagnostics.
                if causes is not None:
                    label = {"unsupported command": "unsupported_command", "wrapper depth": "wrapper_depth"}.get(str(exc))
                    if label:
                        causes.setdefault(label)
                    else:
                        kind = exc.args[0] if isinstance(exc, UnsupportedShellSyntax) else "shlex_error"
                        causes.setdefault("unsupported_shell_syntax", kind)
                yield "adjudicate"


# Only observed Claude bookkeeping fields. events() ignores unknown envelopes,
# so an empty event stream alone cannot rule out embedded messages or calls.
CLAUDE_METADATA_FIELDS = {
    "api-request-route": {"provider", "credential"},
    "atis-latch": {"atis"},
    "custom-title": {"customTitle"},
    "last-prompt": {"lastPrompt", "leafUuid"},
    "mode": {"mode"},
    "tools-used": {"tools"},
    "cost-state": {"hasUnknownModelCost", "modelUsage", "startTime", "totalAPIDuration",
                   "totalAPIDurationWithoutRetries", "totalCostUSD", "totalDuration",
                   "totalLinesAdded", "totalLinesRemoved", "totalToolDuration"},
}


def claude_bookkeeping(row):
    fields = CLAUDE_METADATA_FIELDS.get(string(row.get("type")))
    if not fields or row.keys() - {"type", "sessionId", "session_id"} - fields:
        return False
    for key, value in row.items():
        if key == "tools":
            if not isinstance(value, list) or not all(isinstance(tool, str) for tool in value):
                return False
        elif key == "modelUsage":
            if not isinstance(value, dict) or not all(
                    isinstance(stats, dict) and all(isinstance(n, (int, float)) for n in stats.values())
                    for stats in value.values()):
                return False
        elif isinstance(value, (dict, list)):
            return False
    return True


def declared_ids(row):
    """Collect every declaration, including conflicts that metadata() would overwrite."""
    ids = [row.get("sessionId"), row.get("session_id")]
    if row.get("type") == "session_meta":
        payload = obj(row.get("payload"))
        ids.extend((payload.get("id"), payload.get("session_id")))
    return {value for value in ids if string(value)}


def domain_scan(path, provider, size, args, state, rules, cutoff, counts, outside_dates):
    state.reset()
    meta = empty_meta(provider)
    parent = claude_parent(path) if provider == "claude" else None
    if parent:
        meta["is_subagent"] = True
    start = end = agent = None
    parents, spawns, forks = set(), set(), set()
    reasons, calls, pending, uncertainty = set(), [], {}, set()
    adjudicate_lines = set()
    diagnostics = provider == "claude" and getattr(args, "adjudicate_reasons", False)
    causes = Counter() if diagnostics else None
    line_causes = set() if diagnostics else None
    shell_causes = {} if diagnostics else None
    split = diagnostics and getattr(args, "reason_classes", False)

    def flag(label, count=1):
        uncertainty.add(label)
        if diagnostics:
            causes[label] += count

    # Record only identity and date quality outside the window. Never group
    # these copies under an in-window unit or use their paths, edges or events.
    outside_keys = set()
    all_future = True
    undated_sid = None
    pending_blob = undated_declarations = 0
    for line, row, error, _ in records(path, size, args.max_record_bytes, live=True):
        if error:
            all_future = False
        if error == "open_tail":
            counts["open_tail"] += 1
            flag("open_tail")
            continue
        if error:
            counts["parse_errors"] += 1
            continue
        typ = row.get("type")
        payload = obj(row.get("payload")) if typ in ("session_meta", "turn_context") else {}
        try:
            stamp = utc(row.get("timestamp") or payload.get("timestamp"))
        except (AttributeError, ValueError, OverflowError):
            stamp = None
            all_future = False
            counts["undated_rows"] += 1
            if any(string(source.get("cwd")) for source in (row, payload)):
                flag("undated_cwd")
            if typ != "user" and any(event[0] == "tool_call" for event in events(row, provider, state)):
                flag("undated_tool_call")
        if pending_blob and stamp is not None:
            # Only the very next dated row in this file can bound a run
            # of request snapshots. Never borrow its timestamp or events.
            if stamp >= cutoff or declared_ids(row) != {undated_sid}:
                flag("undated_identity", pending_blob)
            pending_blob = 0
        if stamp is None and (ids := declared_ids(row)):
            undated_declarations += 1
            undated_sid = undated_sid or next(iter(ids))
            if provider != "claude" or not undated_sid.strip() or ids != {undated_sid}:
                flag("undated_identity")
            elif typ == "api-request-blob":
                pending_blob += 1
            elif not claude_bookkeeping(row):
                flag("undated_identity")
        if stamp is None or stamp >= cutoff:
            if typ == "session_meta":
                sid = string(payload.get("id")) or string(payload.get("session_id"))
            else:
                sid = string(row.get("sessionId")) or string(row.get("session_id"))
            shared = provider == "claude" and (parent or row.get("isSidechain") or row.get("is_subagent"))
            agent_id = string(row.get("agentId")) if shared else None
            if sid and (not shared or agent_id):
                outside_keys.add(native_key(provider, sid, agent_id))
            elif sid:
                all_future = False
            continue
        start, end = min(start or stamp, stamp), max(end or stamp, stamp)
        metadata(row, meta, set())
        # Legacy metadata also uses forkedFromId as a parent fallback. Keep
        # distinct evidence here so a sidechain flag cannot promote a fork.
        for source in (row, payload):
            if fork := string(source.get("forkedFromId")):
                forks.add(fork)
            if parent_id := string(source.get("parent_session_id")) or string(source.get("parentSessionId")):
                parents.add(parent_id)
        spawn = obj(obj(obj(payload.get("source")).get("subagent")).get("thread_spawn"))
        if parent_id := string(spawn.get("parent_thread_id")):
            spawns.add(parent_id)
        agent = agent or string(row.get("agentId"))
        if diagnostics:
            line_causes.clear()
            shell_causes.clear()
        for source in (row, payload):
            if rules.matches(source.get("cwd"), stamp, stamp, line_causes if diagnostics else uncertainty):
                reasons.add("cwd")
        if diagnostics:
            uncertainty.update(line_causes)
        for kind, tool, body, details, ident in events(row, provider, state):
            if kind == "tool_call" and tool and typ != "user":
                for name in rules.operations(tool, body, stamp, shell_causes):
                    if name == "adjudicate":
                        uncertainty.add(name)
                        adjudicate_lines.add(line)
                        continue
                    reasons.add(name)
                    call = dict(name=name, tool=tool, at=stamp.isoformat(), line=line, status="unknown",
                                call_id=digest(str(ident)) if ident else None)
                    calls.append(call)
                    if ident:
                        pending.setdefault(str(ident), []).append(call)
            elif kind == "tool_result" and ident and str(ident) in pending:
                status = "failed" if outcomes(kind, body, details) else "returned"
                for call in pending.pop(str(ident)):
                    call["status"] = status
        if diagnostics:
            causes.update(line_causes)
            causes.update((label, kind) if split and kind else label for label, kind in shell_causes.items())
    only_future = all_future and start is None and len(outside_keys) == 1
    for identity in outside_keys:
        if identity in outside_dates:
            outside_dates[identity] = only_future and outside_dates[identity] is not False
    sid, native = meta["session_id"], meta["is_subagent"]
    if pending_blob or (undated_sid and undated_sid != sid):
        flag("undated_identity", pending_blob)
        # A mismatched anchor invalidates all undated declarations, including
        # any already counted individually. Otherwise only trailing blobs remain.
        if diagnostics and undated_sid != sid:
            causes["undated_identity"] = undated_declarations
    source_id = digest(file_unit_id(args.mac, path))
    # A Claude child may share its parent's id. A filename alone never proves a mirror.
    shared = provider == "claude" and native
    key = native_key(provider, sid, agent if shared else None) if sid and (not shared or agent) else source_id
    parents = (parents - forks) | spawns
    if parent and start and not parents:
        parents.add(parent.stem)
    copy = dict(source_id=source_id, src=str(path), size=size, mtime=path.stat().st_mtime,
                reasons=sorted(reasons), operations=calls, uncertainty=sorted(uncertainty),
                adjudicate_lines=sorted(adjudicate_lines))
    return key, dict(copy=copy, causes=causes, start=start, end=end, native=native, parents=parents, forks=forks,
                     provider=provider, future_key=next(iter(outside_keys)) if only_future else None)


def domain_graph(grouped, tracked, reasons, counts):
    """Index all evidence before expanding direct hits, once per logical unit."""
    links = set()
    gaps = defaultdict(set)
    children = defaultdict(set)
    for key, items in grouped.items():
        provider = items[0]["provider"]
        parents = {native_key(provider, p) for item in items if item["native"] for p in item["parents"]}
        if not parents and any(item["native"] and item["start"] for item in items):
            gaps[key].add("missing_parent_id")
        for parent in parents:
            links.add(("native", parent, key))
        if delegate := tracked.get(key, {}).get("delegate_of"):
            parents.add(delegate)
        if len(parents) > 1:
            gaps[key].add("conflicting_parents")
        for item in items:
            if item["copy"]["uncertainty"]:
                gaps[key].update(item["copy"]["uncertainty"])
            for fork in item["forks"]:
                links.add(("fork", native_key(provider, fork), key))
    for key, session in tracked.items():
        if parent := session["delegate_of"]:
            links.add(("delegate", parent, key))

    missing_forks = set()
    unresolved = Counter()
    for kind, parent, child in links:
        if kind == "fork":
            if parent not in grouped:
                missing_forks.add(parent)
        elif parent not in grouped or child not in grouped:
            if child in grouped:
                gaps[child].add("missing_parent")
                unresolved["missing_parent"] += 1
            else:
                unresolved["missing_child" if parent in grouped else "missing_both"] += 1
        elif "conflicting_parents" in gaps.get(child, ()):
            unresolved["conflicting_parents"] += 1
        else:
            children[parent].add(child)
    counts["missing_fork_sources"] = len(missing_forks)
    counts["unresolved_edges"] = sum(unresolved.values())

    # Peeling roots leaves only cycles and units whose ancestry runs through
    # one. Report them even in an excluded component with no direct hits.
    incoming = Counter(child for targets in children.values() for child in targets)
    roots = [key for key in children if key not in incoming]
    while roots:
        for child in children.get(roots.pop(), ()):
            incoming[child] -= 1
            if not incoming[child]:
                roots.append(child)
    for key, remaining in incoming.items():
        if remaining:
            gaps[key].add("cyclic_ancestry")

    pending = [key for key in reasons if reasons[key]]
    while pending:
        for child in children.get(pending.pop(), ()):
            if not reasons[child]:
                reasons[child].add("descendant")
                pending.append(child)
    # Positive evidence wins. Only a dependent negative needs the parent's
    # decision. Seed every unresolved component once, including cycles.
    pending = [key for key in gaps if not reasons[key]]
    visited = set(pending)
    while pending:
        for child in children.get(pending.pop(), ()):
            if not reasons[child] and child not in visited:
                visited.add(child)
                pending.append(child)
    # A seed can also depend on another pending unit. Ignore self-links.
    for parent in visited:
        for child in children.get(parent, ()):
            if child != parent and child in visited:
                gaps[child].add("ancestor_adjudicate")
    return sorted(links), gaps, unresolved


def check_source(path, device, inode, size, mtime_ns, allow_growth):
    current = path.stat()
    if (current.st_dev, current.st_ino) != (device, inode):
        raise ValueError("source replaced")
    if current.st_size == size:
        if current.st_mtime_ns != mtime_ns:
            raise ValueError("source changed during selection")
    elif not allow_growth or current.st_size < size:
        raise ValueError("source changed during selection")
    return current


GRAPH_CAUSES = {"missing_parent_id", "conflicting_parents", "missing_parent",
                "cyclic_ancestry", "ancestor_adjudicate"}
RECORD_CAUSES = {"ambiguous_path", "open_tail", "undated_cwd", "undated_tool_call", "undated_identity"}
SHELL_CAUSES = {"bash_c_escaped_substitution", "heredoc_interpreter_stdin", "piped_shell_stdin", "xargs_prefix_stdin",
                "unknown_shell_wrapper", "embedded_command_prefix", "invalid_shell_input",
                "unsupported_command", "unsupported_shell_syntax", "wrapper_depth", "python_c_script"}


def diagnostic_counts(causes):
    result = {}
    for key, count in causes.items():
        if isinstance(key, tuple):
            label, kind = key
            if kind not in REASON_CLASSES.get(label, ()):
                raise ValueError("unknown diagnostic class")
            result.setdefault(label, {})[kind] = count
        elif key in GRAPH_CAUSES or key in RECORD_CAUSES or key in SHELL_CAUSES:
            result[key] = count
        else:
            raise ValueError("unknown diagnostic label")
    return dict(sorted(result.items()))


def adjudication_report(grouped, gaps, tracked_gaps, unit_key):
    """Reduce only closed counters. Never serialize a source, copy or operation."""
    units, totals = [], Counter()
    for key, items in grouped.items():
        if items[0]["provider"] != "claude":
            continue
        uncertainty = gaps.get(key, set())
        causes = Counter(uncertainty & GRAPH_CAUSES)
        for item in items:
            causes.update(item["causes"])
        if key in tracked_gaps:
            causes["ambiguous_path"] += len(tracked_gaps[key])
        if uncertainty - GRAPH_CAUSES - RECORD_CAUSES - {"adjudicate"}:
            raise ValueError("unknown diagnostic label")
        totals.update(causes)
        units.append(dict(unit_id=unit_key(key, items), uncertainty=sorted(uncertainty),
                          adjudicate_reasons=diagnostic_counts(causes)))
    return dict(units=units, totals=diagnostic_counts(totals))


def domain_census(args, roots, out, stage, state):
    config = json.loads(args.domain_config.read_text(), object_pairs_hook=unique_fields)
    cutoff = utc(args.as_of)
    if config["schema_version"] != 1 or config["domain"] != args.domain:
        raise ValueError("domain map mismatch")
    rules = DomainRules(config, args.mac)
    tracked = tracking_export(args.t3_metadata, cutoff) if args.t3_metadata else {}
    outside = set()
    physical = discover(roots, state, archives=True, outside=outside) + len(outside)
    counts = Counter(physical=physical, admitted=0, excluded=len(outside), duplicates=0, grown_during_scan=0,
                     parse_errors=0, undated_rows=0, open_tail=0, uncertain_units=0, outside_root=len(outside))
    grouped = {}
    # None = unseen, True = future-only, False = ambiguous in at least one copy.
    outside_dates = dict.fromkeys(tracked)
    for raw, provider, size, device, inode, mtime_ns, prefix in state.db.execute(
            "SELECT path,harness,bytes,device,inode,mtime_ns,prefix_hash FROM files ORDER BY path"):
        path = Path(raw)
        before = check_source(path, device, inode, size, mtime_ns, prefix is not None)
        key, item = domain_scan(path, provider, size, args, state, rules, cutoff, counts, outside_dates)
        after = check_source(path, device, inode, before.st_size, before.st_mtime_ns, prefix is not None)
        if after.st_size > size:
            if prefix_hash(path, size) != prefix:
                raise ValueError("source changed during selection")
            check_source(path, device, inode, after.st_size, after.st_mtime_ns, allow_growth=True)
            counts["grown_during_scan"] += 1
        grouped.setdefault(key, []).append(item)
    diagnostics = getattr(args, "adjudicate_reasons", False)
    reasons, tracked_gaps = {}, defaultdict(set)
    for key, items in grouped.items():
        reasons[key] = {r for i in items for r in i["copy"]["reasons"]}
        for item in items:
            if not item["start"]:
                continue
            uncertainty = set(item["copy"]["uncertainty"])
            for index, (folder, start, hi) in enumerate(tracked.get(key, {}).get("tracked", [])):
                lo = max(item["start"], start)
                flags = set() if diagnostics else uncertainty
                if (lo <= item["end"] and (not hi or lo < hi)
                        and rules.matches(folder, lo, item["end"], flags, hi)):
                    reasons[key].add("tracked")
                if diagnostics and flags:
                    uncertainty.update(flags)
                    tracked_gaps[key].add(index)
            item["copy"]["uncertainty"] = sorted(uncertainty)
    links, gaps, unresolved = domain_graph(grouped, tracked, reasons, counts)
    # Bind future-only exclusions to their native identity without letting
    # them join the in-window graph, explain export rows or shadow a session.
    future_counts = Counter(item["future_key"] for items in grouped.values() for item in items)

    def unit_key(key, items):
        future = items[0]["future_key"]
        if (not reasons[key] and future and len(items) == 1 and future_counts[future] == 1
                and future not in grouped and future not in tracked):
            return future
        return key

    if diagnostics:
        print(json.dumps(adjudication_report(grouped, gaps, tracked_gaps, unit_key)))
        return 1 if counts["parse_errors"] else 0

    groups = Counter()
    with (stage / "domain-units.jsonl").open("w") as units, (stage / "edges.jsonl").open("w") as edges, \
            (stage / "exclusions.jsonl").open("w") as exclusions:
        for source_id in sorted(outside):
            emit(exclusions, dict(source_id=source_id, reason="outside_root"))
        for kind, parent, child in links:
            emit(edges, dict(kind=kind, parent=parent, child=child))
        for key, items in grouped.items():
            copies = [i["copy"] for i in items]
            uncertainty = sorted(gaps.get(key, ()))
            counts["uncertain_units"] += bool(uncertainty)
            counts["duplicates"] += len(copies) - 1
            provider = items[0]["provider"]
            if not reasons[key]:
                emit(exclusions, dict(unit_id=unit_key(key, items), copies=copies, uncertainty=uncertainty,
                                      reason="adjudicate" if uncertainty else "no_match"))
                counts["excluded"] += 1
                continue
            flags = {i["native"] for i in items}
            kind = "native" if True in flags else "main" if False in flags else "unknown"
            if tracked.get(key, {}).get("delegate_of"):
                kind = "delegate"
            start = min(i["start"] for i in items if i["start"])
            end = max(i["end"] for i in items if i["end"])
            month = start.strftime("%Y-%m")
            groups[provider, kind, month] += 1
            counts["admitted"] += 1
            emit(units, dict(schema_version=1, as_of=cutoff.isoformat(), domain=args.domain, unit_id=key,
                             mac=args.mac, provider=provider, kind=kind, is_native=True in flags, month=month,
                             started_at=start.isoformat(), ended_at=end.isoformat(), reasons=sorted(reasons[key]),
                             copies=copies, uncertainty=uncertainty,
                             operations=[op for c in copies for op in c["operations"]]))
    valid = not counts["parse_errors"]
    unmatched = tracked.keys() - grouped.keys()
    future = sum(bool(outside_dates.get(key)) for key in unmatched)
    coverage = dict(schema_version=1, as_of=cutoff.isoformat(), domain=args.domain, **counts,
                    complete=valid and bool(args.t3_metadata) and not counts["uncertain_units"]
                    and not counts["unresolved_edges"] and not outside and not unmatched,
                    unresolved_edge_reasons=dict(sorted(unresolved.items())), reconciliation_required=True,
                    valid=valid,
                    t3="available" if args.t3_metadata else "unavailable",
                    unmatched=len(unmatched) if args.t3_metadata else None,
                    future_only=future if args.t3_metadata else None,
                    unexplained=len(unmatched) - future if args.t3_metadata else None,
                    decoders=["jsonl", "jsonl.gz"], map_sha256=digest(json.dumps(config, sort_keys=True)),
                    sha256=digest((stage / "domain-units.jsonl").read_text()),
                    groups=[dict(mac=args.mac, provider=p, kind=k, month=m, count=n)
                            for (p, k, m), n in sorted(groups.items())])
    (stage / "coverage.json").write_text(json.dumps(coverage, indent=2) + "\n")
    for name in ("domain-units.jsonl", "edges.jsonl", "exclusions.jsonl", "coverage.json"):
        (stage / name).replace(out / name)
    print(json.dumps(counts))
    return 0 if valid else 1


def run(args):
    roots = [(p.expanduser().resolve(), h) for h, paths in
             (("claude", args.claude_root), ("codex", args.codex_root)) for p in paths]
    out = args.output_dir.expanduser().resolve()
    if any(out == root or root in out.parents or out in root.parents for root, _ in roots):
        raise ValueError("output_overlaps_source")
    out.mkdir(parents=True, exist_ok=True)
    if getattr(args, "domain", None):
        if not getattr(args, "adjudicate_reasons", False):
            (out / "coverage.json").unlink(missing_ok=True)
        if any(not root.exists() for root, _ in roots):
            raise ValueError("missing source")
        with tempfile.TemporaryDirectory(dir=out) as folder:
            stage = Path(folder)
            state = DiskState(stage / "state.sqlite3")
            try:
                return domain_census(args, roots, out, stage, state)
            finally:
                state.db.close()
    # Never leave a previous success receipt beside an interrupted replacement.
    done = out / "done.json"
    if done.exists():
        done.replace(out / "previous-done.json")
    stage = out / (".condense-" + uuid.uuid4().hex)
    stage.mkdir()
    state = DiskState(stage / "state.sqlite3")
    counts, groups = Counter(total=0, processed=0, bytes=0, parse_errors=0, file_errors=0), {}
    redactions = Counter()
    names = []
    try:
        total = discover(roots, state)
        counts["total"] = total
        with ExitStack() as stack:
            def output(name):
                names.append(name)
                return stack.enter_context((stage / name).open("w", encoding="utf-8"))
            inventory = output("session-inventory.jsonl") if args.mode in ("all", "inventory", "inventory-census") else None
            if args.mode in ("all", "condense"):
                rows, owners, errors = output("sessions.jsonl"), output("owner.jsonl"), output("outcomes.jsonl")
            else:
                rows = owners = None
                errors = output("outcomes.jsonl")
            for raw_path, harness, size, device, inode in state.db.execute(
                "SELECT path,harness,bytes,device,inode FROM files ORDER BY path"
            ):
                path = Path(raw_path)
                try:
                    stat = path.stat()
                    if stat.st_dev != device or stat.st_ino != inode:
                        raise ValueError("source_replaced")
                    meta = scan(path, harness, size, args.max_record_bytes, state, args.mac)
                    counts["parse_errors"] += meta["parse_errors"]
                    state.db.execute("UPDATE files SET metadata=?,session_id=? WHERE path=?",
                                     (json.dumps(meta), meta["session_id"], raw_path))
                except (OSError, ValueError) as exc:
                    counts["file_errors"] += 1
                    emit(errors, dict(raw_path=raw_path, raw_line=None, kind="error",
                                      unit_id=file_unit_id(args.mac, path),
                                      outcome=source_error(exc)))
            state.db.commit()
            for raw_path, size, device, inode in state.db.execute(
                "SELECT path,bytes,device,inode FROM files WHERE metadata IS NOT NULL ORDER BY path"
            ):
                path = Path(raw_path)
                try:
                    meta = resolve_meta(path, state)
                    if rows:
                        stat = path.stat()
                        if stat.st_dev != device or stat.st_ino != inode:
                            raise ValueError("source_replaced")
                        counts.update(condense(path, meta, args.max_record_bytes, args.text_bytes,
                                               state, rows, owners, errors, redactions))
                    elif meta["parse_errors"]:
                        # Inventory/census proof also exposes every incomplete raw offset.
                        for number, _, error, length in records(path, size, args.max_record_bytes):
                            if error:
                                emit(errors, dict(raw_path=raw_path, raw_line=number, kind="error",
                                                  unit_id=meta["unit_id"],
                                                  outcome=error, size_bytes=length))
                    if inventory:
                        emit(inventory, redact_meta(meta, redactions))
                    census_add(groups, meta)
                    counts["processed"] += 1
                    counts["bytes"] += size
                except (OSError, ValueError) as exc:
                    counts["file_errors"] += 1
                    emit(errors, dict(raw_path=raw_path, raw_line=None, kind="error",
                                      unit_id=file_unit_id(args.mac, path),
                                      outcome=source_error(exc)))
            # Kinds and counts only; null when this mode writes no row text.
            redacted = {k: redactions[k] for k in SECRET_KINDS} if rows or inventory else None
            if redacted is not None:
                counts["redacted"] = sum(redactions.values())
            if args.mode in ("all", "census", "inventory-census"):
                handle = output("census.json")
                json.dump({"schema_version": 1, "groups": list(groups.values()),
                           "usage_basis": "recorded session-file usage; fork history may overlap",
                           "input_semantics": "Codex input includes cache_read; Claude input excludes cache fields",
                           "unknown_counters": "null means unavailable; partial coverage is sessions_with_counter",
                           "counts": dict(counts), "redactions": redacted}, handle, indent=2)
                handle.write("\n")
        for name in names:
            (stage / name).replace(out / name)
        complete = counts.get("processed", 0) == total and not counts["file_errors"] and not counts["parse_errors"]
        receipt = dict(schema_version=1, mode=args.mode, mac=args.mac, complete=complete,
                       finished_at=datetime.now(timezone.utc).isoformat(), **dict(counts),
                       redactions=redacted)
        (stage / "done.json").write_text(json.dumps(receipt, indent=2) + "\n")
        (stage / "done.json").replace(done)
        print(json.dumps(dict(counts), sort_keys=True))
        return 0 if complete else 1
    finally:
        state.db.close()
        # Only this invocation's scratch files are removed; published evidence remains.
        (stage / "state.sqlite3").unlink(missing_ok=True)
        stage.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("inventory", "census", "inventory-census", "condense", "all"))
    parser.add_argument("--mac", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--claude-root", action="append", type=Path)
    parser.add_argument("--codex-root", action="append", type=Path)
    parser.add_argument("--text-bytes", type=int, default=4000)
    parser.add_argument("--max-record-bytes", type=int, default=32 * 1024 * 1024)
    parser.add_argument("--domain")
    parser.add_argument("--domain-config", type=Path)
    parser.add_argument("--as-of")
    parser.add_argument("--t3-metadata", type=Path)
    parser.add_argument("--adjudicate-reasons", action="store_true",
                        help="only report Claude domain adjudication counts on stdout")
    parser.add_argument("--reason-classes", action="store_true",
                        help="split syntax and wrapper counts by fixed class with --adjudicate-reasons. "
                             "Wrapper classes: " + ", ".join(sorted(REASON_CLASSES["unknown_shell_wrapper"])))
    args = parser.parse_args()
    if args.reason_classes and not args.adjudicate_reasons:
        parser.error("--reason-classes requires --adjudicate-reasons")
    if args.adjudicate_reasons and not args.claude_root:
        parser.error("adjudication diagnostics require an explicit Claude root")
    if args.adjudicate_reasons or any(v is not None for v in (
            args.domain, args.domain_config, args.as_of, args.t3_metadata)):
        if not (args.mode == "inventory-census" and args.domain and args.domain_config and args.as_of
                and (args.claude_root or args.codex_root)):
            parser.error("domain inventory requires explicit roots, domain, config and cutoff")
        if not args.mac.strip():
            parser.error("--mac must not be empty")
    # Explicit roots select just those sources; absent roots select all defaults.
    if args.claude_root is None and args.codex_root is None:
        args.claude_root = [Path.home() / ".claude/projects"]
        args.codex_root = [Path.home() / ".codex/sessions", Path.home() / ".codex/archived_sessions"]
    args.claude_root = args.claude_root or []
    args.codex_root = args.codex_root or []
    if args.text_bytes < 0 or args.max_record_bytes < 1:
        print('{"configuration_errors":1}')
        return 2
    try:
        return run(args)
    except (OSError, EOFError, ValueError, sqlite3.Error, KeyError, TypeError, AttributeError, OverflowError):
        print('{"run_errors":1}')
        return 1


if __name__ == "__main__":
    sys.exit(main())
