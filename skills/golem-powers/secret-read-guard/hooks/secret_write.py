"""Refuse writing a secret inside a Git working tree (owner ruling, 23 Dec 2026).

A secret never lives inside a repo folder, not even in a git-ignored file. It
lives outside, under ~/.config/<tool>/, and is loaded per command. A write is
refused when its target lies inside a Git working tree (linked worktrees and
ignored folders included) and either the target is a secret file by the
guard's own name list (secret-files.json `names`, minus `not_names`), or the
new text holds a real-looking credential.

Covered: Write, Edit/MultiEdit (new text only), NotebookEdit, Codex
apply_patch (added lines only), and the plain shell forms: redirects and
heredocs to a named file, tee, cp/mv/ln/install of a secret file, sed -i.
Unchanged: reads, writes outside a repo, deleting or emptying a secret file
that is already there, invented keys in tests.

AIDEV-NOTE: one entry point, `reason_for(payload)`, called once from the
PreToolUse hook. Kept in its own file so other changes to the guard don't
collide with it. A write refusal repeats nothing from the input: it says what
was found and, for a patch, the position of the file ("file 2 of 3 in this
patch"). `Refusal` serves the read rules, which do show a path or a word from
the input: it hides a credential that is part of one.
"""
from __future__ import annotations

import os
import re
import sys
from collections import defaultdict, deque
from pathlib import Path

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.append(str(Path(_HERE).parents[1] / "_shared"))

import secret_values  # noqa: E402

RULE = "secret-in-repo"

# --- What a refusal may repeat from the input ---------------------------------

HIDDEN = "<redacted>"
_SHOWN_LIMIT = 4096  # PATH_MAX on Linux: nothing longer is a usable path


def _hides_credential(word: str) -> bool:
    """One path part or shell word that is, or contains, a real-looking
    credential by this module's own checks. Joined words are also judged piece
    by piece, so plain words around a value do not carry it through. Hex ids
    are no credential (see _HEXISH), also when joined to a short word: the
    worktree folder t3-<8 hex>-<16 hex> still shows. Nor is a joined word
    without one piece of 5+ characters mixing letters and digits:
    2026-12-24-r2-review.md."""
    if len(word) > 255 or credential_kind(word):
        return True
    for run in _VALUE_CHARS.findall(word):
        pieces = [p for p in re.split(r"[._/+=~-]+", run) if not (len(p) >= 8 and _HEXISH.fullmatch(p))]
        mixed = any(len(p) >= 5 and re.search(r"[0-9]", p) and re.search(r"[A-Za-z]", p) for p in pieces)
        if any(real_looking(p, shape_only=True) for p in [*pieces, *(["-".join(pieces)] if mixed else [])]):
            return True
    return False


def shown_text(text: str) -> str:
    """`text` (a path, or command words) as a refusal may show it: every part
    that looks like a credential becomes a fixed placeholder. The caller knows
    the input, so the rest is enough to say which file is meant."""
    if len(text) > _SHOWN_LIMIT:
        return HIDDEN
    parts = re.split(r"([/\s()'\"`]+)", text)
    shown = "".join(HIDDEN if part and _hides_credential(part) else part for part in parts)
    return HIDDEN if credential_kind(shown) else shown


class Refusal(str):
    """A refusal template. Whatever fills it from the input goes through
    `shown_text`; `reader` is the guard's own masked-reader path."""

    def format(self, *, reader="", **values):
        return super().format(reader=reader, **{name: shown_text(str(value)) for name, value in values.items()})


ADVICE = (
    "a secret never lives inside a repo folder, not even in a git-ignored file. "
    "Keep it outside, in ~/.config/<tool>/<name>.env, and load it per command in a subshell: "
    "( set -a; . ~/.config/<tool>/<name>.env; set +a; <cmd> )"
)
INVENTED_ADVICE = (
    "Invented keys for tests stay writable in the form the guard already treats as fake: "
    "a key body made only of EXAMPLE, FAKE, DUMMY, PLACEHOLDER or REDACTED words and one "
    "repeated filler character (the sk-ant- prefix, then EXAMPLE, then AAAA...), or a key assembled at run time "
    "('ghp_' + 'z' * 36)"
)
WRONG_REFUSAL = "A {thing} that is not a credential is a wrong refusal: report it to the lead"
# A write refusal repeats nothing from the input. `where` is empty, or the
# file's position in a patch, counted here; `kind` is one of our fixed labels.
_TARGET = "; the target{where} is inside a Git working tree; "
NAME_REASON = ("it writes a secret file by name" + _TARGET + ADVICE + ". "
               + WRONG_REFUSAL.format(thing="file"))
CONTENT_REASON = ("it writes a real-looking credential ({kind})" + _TARGET + ADVICE + ". "
                  + INVENTED_ADVICE + ". " + WRONG_REFUSAL.format(thing="value"))

# --- Credential shapes -------------------------------------------------------

# A key NAME that says its value is a credential (the masked reader's list,
# without `session` and `signature`, which name ids and digests in code, and
# without `author`; `authorization` still counts).
_SECRET_WORD = re.compile(
    r"token|secret|passw(?:or)?d|pwd|api[_-]?key|apikey|access[_-]?key|private[_-]?key|"
    r"credential|auth(?!or(?!i[sz]))|bearer|cookie", re.I)
_NAME_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-")
_VALUE_CHARS = re.compile(r"[A-Za-z0-9+/=_.~-]+")
_HEXISH = re.compile(r"(?:0x)?[0-9a-fA-F-]+")  # hashes, git commit ids, UUIDs, 0x addresses
_DIGEST = re.compile(r"(?i)(?:sha\d*|md5|blake2?b?)[-:_]")
# Invented-key words, any case: `<your-key>` style text, docs and fixtures.
_INVENTED = re.compile(r"(?i)example|fake|dummy|placeholder|redacted|your|here|changeme|replace|"
                       r"sample|mock|invalid|xxxx|test")
_SCHEME = re.compile(r"(?i)(?:bearer|basic|token)\s+")

# Prefixed shapes the provider list does not carry; each body must not be a
# placeholder by the shared rule (marker words plus one filler character).
_PREFIXED = tuple((name, re.compile(pattern)) for name, pattern in (
    ("Stripe secret key", r"(?<![A-Za-z0-9_])[sr]k_(?:live|test)_(?P<body>[A-Za-z0-9]{16,})"),
    ("GitLab token", r"(?<![A-Za-z0-9_])glpat-(?P<body>[A-Za-z0-9_-]{20,})"),
    ("Supabase token", r"(?<![A-Za-z0-9_])(?:sbp_|sb_secret_)(?P<body>[A-Za-z0-9_-]{16,})"),
    ("Google API key", r"(?<![A-Za-z0-9_])AIza(?P<body>[0-9A-Za-z_-]{35})(?![0-9A-Za-z_-])"),
    # Real or escaped (`\n` in JSON) line breaks, and `Name: value` header
    # lines (Proc-Type, DEK-Info, PGP Version) before the body. Each header
    # line ends in a line break and stops before the next key, so a line splits
    # only one way and is read for one key only (linear time).
    ("private key", r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
                    r"(?:(?:\\n|[ \t\r\n])*[A-Za-z][A-Za-z-]*: (?:[^\n\\-]|-(?!----BEGIN ))*(?:\\n|\n))*"
                    r"(?P<body>(?:[A-Za-z0-9+/=\s]|\\n){64,})"),
))
# Anchored at each literal `://` (a scheme scan from the left would backtrack
# quadratically on `a.a.a...`); both sides are bounded.
_USERINFO = re.compile(r"[^/\s:@'\"]{1,128}:(?P<value>[^@/\s'\"]{1,256})@")


def _url_passwords(text: str):
    start = 0
    while (mark := text.find("://", start)) != -1:
        start = mark + 3
        scheme = mark
        while scheme > 0 and mark - scheme < 32 and (text[scheme - 1].isalnum() or text[scheme - 1] in "+.-"):
            scheme -= 1
        if scheme == mark or not text[scheme].isalpha():
            continue
        match = _USERINFO.match(text, start)
        if match:
            yield match["value"]
_ASSIGN = re.compile(r"\s*(?:=>|:=|=(?!=)|:)\s*")


def _invented(body: str) -> bool:
    """Fixture and docs spellings: the shared placeholder rule (marker words
    plus one filler character), invented-key words, a `...` cut, few distinct
    characters (a short unit repeated: aB3aB3..., ya29.AAAA...), or a run of
    six ascending characters (ABCDEF, 123456), which random keys almost never hold."""
    if secret_values._placeholder(body) or _INVENTED.search(body) or "..." in body:
        return True
    distinct = len(set(body))
    if distinct <= 8 or distinct < 0.3 * min(len(body), 48):
        return True
    run = 1
    for before, after in zip(body, body[1:]):
        run = run + 1 if ord(after) == ord(before) + 1 and after.isalnum() and before.isalnum() else 1
        if run >= 6:
            return True
    return False


def real_looking(value: str, *, shape_only: bool = False) -> bool:
    """A literal that reads as a credential rather than a name, reference,
    path, hash or placeholder. `shape_only` also counts invented spellings: a
    write rule must let those through, but a message must not repeat them."""
    if not 16 <= len(value) <= 512 or not _VALUE_CHARS.fullmatch(value):
        return False  # `$VAR`, `<your-key>`, `process.env.X()`, prose, short words
    if value[0] in "/.~" or _HEXISH.fullmatch(value) or _DIGEST.match(value):
        return False
    if not (re.search(r"[0-9]", value) and re.search(r"[A-Za-z]", value)):
        return False
    if not shape_only and _invented(value):
        return False
    # Words joined by separators (process.env.OPENAI_API_KEY, my-token-v2,
    # GH1_DEMO_HOST_TOKEN): a name, not a value. A credential is mostly pieces
    # that mix letters and digits.
    pieces = [p for p in re.split(r"[._/+=~-]+", value) if p]
    words = sum(len(p) for p in pieces if p.isalpha() and len(p) >= 2)
    return words < 0.6 * sum(len(p) for p in pieces)


_NAME_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
# Any word of the key name holding one of these (token is matched as a whole
# word below, so `tokenizer` and `max_tokens_x` do not count).
_OTHER_WORD = re.compile(r"secret|passw(?:or)?d|pwd|apikey|credential|auth(?!or(?!i[sz]))|bearer|cookie", re.I)
_PAIR_WORDS = {("api", "key"), ("access", "key"), ("private", "key")}
# A credential word followed by one of these names something about the key,
# not the key: client_id, CookieName, auth.domain, id_token_hint.
_ABOUT_WORDS = frozenset("id ids name names domain domains url urls uri uris type types hint hints "
                         "count counts address addresses contract contracts cache".split())
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_SCHEME_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+")  # AWS4-HMAC-SHA256
# Any letter case, a root dot, digit-only labels; the last label is letters
# only, and the whole name is one case, so `aB3xK9.Qw7.zz` is no hostname.
_HOSTNAME = re.compile(r"(?i)[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,24}\.?")


def _credential_name(name: str) -> bool:
    """A key name whose value is a credential: one of its words is a credential
    word, and no word after it says the value is an id, name, url, count..."""
    words = [w.lower() for w in _NAME_WORDS.findall(name)]
    if "per" in words:
        return False  # cost_per_token, requests_per_token
    for i, word in enumerate(words):
        span = 1
        if word in ("token", "tokens") or _OTHER_WORD.search(word):
            pass
        elif (word, words[i + 1] if i + 1 < len(words) else "") in _PAIR_WORDS:
            span = 2
        else:
            continue
        return not any(later in _ABOUT_WORDS for later in words[i + span:])
    return False


def _named_value_skip(name: str, value: str) -> bool:
    """Values that are no credential under any name (name rule only)."""
    if _NUMBER.fullmatch(value) or (_HOSTNAME.fullmatch(value) and value in (value.lower(), value.upper())):
        return True
    return "authoriz" in name.lower() and bool(_SCHEME_NAME.fullmatch(value))


def _assigned_values(text: str):
    """(name, value) pairs for a credential-looking key: NAME=value,
    "name": "value", name: value, --name=value. Linear: each name is read once."""
    done = 0
    for match in _SECRET_WORD.finditer(text):
        if match.start() < done:
            continue
        start, end = match.start(), match.end()
        while start > 0 and text[start - 1] in _NAME_CHARS and match.start() - start < 128:
            start -= 1
        while end < len(text) and text[end] in _NAME_CHARS and end - match.end() < 128:
            end += 1
        done = end
        j = end + 1 if end < len(text) and text[end] in "\"'" else end
        if j < len(text) and text[j] == "]":
            j += 1  # cfg['api_key'] = ...
        sep = _ASSIGN.match(text, j)
        if not sep:
            continue
        j = sep.end()
        scheme = _SCHEME.match(text, j)
        if scheme:
            j = scheme.end()
        if j < len(text) and text[j] in "\"'`":
            close = text.find(text[j], j + 1, j + 514)
            value = text[j + 1:close] if close != -1 else ""
            done = close + 1 if close != -1 else j + 1
        else:
            stop = j
            while stop < len(text) and stop - j < 513 and not text[stop].isspace() and text[stop] not in ",;)}]>\"'`\\":
                stop += 1
            value = text[j:stop]
            done = stop
        # Names inside a value already read are not read again (linear time).
        yield text[start:end], value


_JWT_AFTER_EQUALS = re.compile(
    r"(?<==)(?P<body>eyJ[A-Za-z0-9_-]{9,}={0,2}\.eyJ[A-Za-z0-9_-]{9,}={0,2}\.[A-Za-z0-9_-]{16,}={0,2})"
    r"(?![A-Za-z0-9_=-])")


def _jwt_shaped(value: str) -> bool:
    """Three parts with an `eyJ` header: the JWT rules decide it alone."""
    parts = value.split(".")
    return len(parts) == 3 and parts[0].startswith("eyJ")


# A written code for a space, a control or a sign (never a letter, a digit, `-`
# or `_`) and a colour code: each leaves a letter or a digit before the next word.
_SIGN = r"(?:[01][0-9a-f]|2[0-9a-cef]|3[a-f]|40|5[b-e]|60|7[b-f])"
_ESCAPED_SEPARATOR = re.compile(
    r"(?:(?:\x1b|\\(?:u001b|x1b|033|e))\[[0-9;?]{0,20}[a-z]"
    rf"|\\(?:[bfnrtv]|u00{_SIGN}|u202[89]|x{_SIGN}|0[0-4][0-7])|%(?:25){{0,3}}{_SIGN})"
    r"(?=[a-z0-9_-])", re.I)


def _sign(code: re.Match) -> str:
    """What the second read sees for a written code: `=` for `=` and `:`, else a space."""
    return "=" if code[0][-2:].lower() in ("3d", "3a") else " "


def credential_kind(text: str) -> str | None:
    """The kind of the first real-looking credential in `text`, never the value."""
    if not text:
        return None
    kind = _credential_kind(text)
    if kind or not ("\\" in text or "%" in text or "\x1b" in text):
        return kind
    view = _ESCAPED_SEPARATOR.sub(_sign, text)
    return _credential_kind(view) if view != text else None


def _credential_kind(text: str) -> str | None:
    kind = secret_values.find_value_kind(text)
    if kind:
        return kind
    for name, pattern in _PREFIXED:
        for match in pattern.finditer(text):
            if not _invented(re.sub(r"\s|\\n", "", match["body"])):
                return name
    for value in _url_passwords(text):
        if real_looking(value):
            return "password in a URL"
    # The shared JWT scan skips a token right after `=`; here it counts
    # under every name (NAME=<jwt>, ?id_token_hint=<jwt>).
    for match in _JWT_AFTER_EQUALS.finditer(text) if "=eyJ" in text else ():
        if not secret_values._placeholder(match["body"], jwt=True):
            return "JWT format"
    # Provider shapes, private keys and URL passwords above count under every
    # key name; the skips below belong to the name-based rule only.
    for name, value in _assigned_values(text):
        if (_credential_name(name) and not _named_value_skip(name, value) and not _jwt_shaped(value)
                and real_looking(value)):
            return "credential-named value"
    for match in re.finditer(r"(?i)\bbearer\s+([A-Za-z0-9+/=_.~-]{16,})", text):
        if real_looking(match.group(1)) and not _jwt_shaped(match.group(1)):
            return "bearer token"
    return None


# --- Where a write lands ------------------------------------------------------

def repo_root(path: str, home: str) -> str | None:
    """The Git working tree holding `path` (by real path), or None.

    A `.git` folder or file (linked worktrees) marks it; ignored folders count.
    A home folder or filesystem root under Git is not a repo folder here, so
    the advised ~/.config/<tool>/ location stays usable.
    """
    folder = os.path.realpath(os.path.dirname(os.path.realpath(path)))
    outer = {os.path.realpath(home), "/"}
    while True:
        if folder in outer:
            return None
        if os.path.lexists(os.path.join(folder, ".git")):
            return folder
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent


# Project and plugin MCP configs must be named .mcp.json and are committed by
# design. The read rules still cover the name; for a write, the content rule
# alone decides, so a real token in one is still refused.
_COMMITTED_CONFIGS = frozenset((".mcp.json",))


# Templates meant to be committed (.env.dev.example, .env.local.sample): not a
# secret by name; their content is still judged.
_TEMPLATE_ENDINGS = (".example", ".sample", ".template")


def _secret_name(secrets, path: str) -> bool:
    spellings = (path, os.path.realpath(path))
    if all(os.path.basename(p).casefold() in _COMMITTED_CONFIGS for p in spellings):
        return False
    if all(os.path.basename(p).casefold().endswith(_TEMPLATE_ENDINGS) for p in spellings):
        return False
    return any(secrets.name_mentioned(p) for p in spellings)


def judge_target(secrets, home: str, path: str, text: str | None, *, emptying_ok=True,
                 where: str = "") -> str | None:
    """Refusal for writing `text` (None: content unknown) to absolute `path`.
    The path never goes into the refusal; `where` is the caller's own words."""
    root = repo_root(path, home)
    if root is None:
        return None
    if _secret_name(secrets, path):
        if emptying_ok and text is not None and not text.strip() and os.path.isfile(path):
            return None  # emptying a secret file that is already there
        return NAME_REASON.format(where=where)
    kind = credential_kind(text) if text else None
    if kind:
        return CONTENT_REASON.format(kind=kind, where=where)
    return None


# --- Tools --------------------------------------------------------------------

def _abs(cwd: str, path: str) -> str:
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))


_PATCH_FILE = re.compile(r"^\*\*\*[^\S\n]+(Add|Update|Delete) File:[^\S\n]*(.+?)[^\S\n]*$")
_PATCH_MOVE = re.compile(r"^\*\*\*[^\S\n]+Move to:[^\S\n]*(.+?)[^\S\n]*$")


def judge_patch(secrets, home: str, cwd: str, patch: str) -> str | None:
    """Codex apply_patch: added lines only; a Delete File section adds nothing."""
    sections, current = [], None
    for line in patch.split("\n"):
        header = _PATCH_FILE.match(line)
        if header:
            current = {"op": header.group(1), "path": header.group(2), "added": []}
            sections.append(current)
            continue
        move = _PATCH_MOVE.match(line)
        if move and current is not None:
            current["move"] = move.group(1)
            continue
        if current is not None and line.startswith("+"):
            current["added"].append(line[1:])
    for number, section in enumerate(sections, 1):
        if section["op"] == "Delete":
            continue
        text = "\n".join(section["added"])
        targets = [(section["path"], False)] + ([(section["move"], True)] if section.get("move") else [])
        for target, moved_onto in targets:
            path = _abs(cwd, target)
            if not section["added"] and not moved_onto and section["op"] == "Update":
                continue  # only removed lines
            place = f"{'the new place of ' if moved_onto else ''}file {number} of {len(sections)} in this patch"
            reason = judge_target(secrets, home, path, text if section["added"] else None,
                                  emptying_ok=False, where=f", {place},")
            if reason:
                return reason
    return None


def reason_for(payload: dict) -> str | None:
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if tool not in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Bash", "Monitor", "apply_patch"):
        return None
    if not isinstance(tool_input, dict):
        raise ValueError("tool_input must be an object")
    cwd = payload.get("cwd") or tool_input.get("cwd") or os.getcwd()
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        raise ValueError("cwd must be an absolute path")
    home = os.path.normpath(os.environ.get("HOME") or os.path.expanduser("~"))
    import secret_paths
    secrets = secret_paths.load(home)

    def field(name):
        value = tool_input.get(name)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{tool} {name} must be a string")
        return value

    if tool == "Write":
        path = field("file_path")
        return judge_target(secrets, home, _abs(cwd, path), field("content") or "") if path else None
    if tool == "Edit":
        path, old, new = field("file_path"), field("old_string") or "", field("new_string") or ""
        if not path or (new in old and _secret_name(secrets, _abs(cwd, path))):
            return None  # removing text from a secret file adds nothing
        return judge_target(secrets, home, _abs(cwd, path), new, emptying_ok=False)
    if tool == "MultiEdit":
        path, edits = field("file_path"), tool_input.get("edits") or []
        if not path or not isinstance(edits, list):
            return None
        new = [e.get("new_string") or "" for e in edits if isinstance(e, dict)]
        old = [e.get("old_string") or "" for e in edits if isinstance(e, dict)]
        if all(isinstance(n, str) and isinstance(o, str) and n in o for n, o in zip(new, old)) \
                and _secret_name(secrets, _abs(cwd, path)):
            return None
        return judge_target(secrets, home, _abs(cwd, path), "\n".join(n for n in new if isinstance(n, str)),
                            emptying_ok=False)
    if tool == "NotebookEdit":
        path = field("notebook_path")
        source = "" if tool_input.get("edit_mode") == "delete" else (field("new_source") or "")
        return judge_target(secrets, home, _abs(cwd, path), source, emptying_ok=False) if path and source else None
    if tool == "apply_patch":
        return judge_patch(secrets, home, cwd, field("command") or "")
    command = field("command") or ""
    if "*** Begin Patch" in command and re.search(r"\bapply_?patch\b", command):
        import shell_parse
        tokens = shell_parse._shell_tokens(command, _operator_origin=True, _quote_origin=True)
        if (len(tokens) == 2 and tokens[0] == "echo"
                and isinstance(tokens[1], shell_parse._tokens._SingleQuotedWord)):
            return judge_shell(secrets, home, cwd, command)
        begin = command.index("*** Begin Patch")
        end = command.find("*** End Patch", begin)
        reason = judge_patch(secrets, home, cwd, command[begin:end if end != -1 else len(command)])
        if reason:
            return reason
    return judge_shell(secrets, home, cwd, command)


# --- Shell: the plain forms ---------------------------------------------------

_OUT_REDIRECT = re.compile(r"^\d*(>>|>\||>|&>>|&>)$")
_COPIERS = frozenset("cp gcp mv gmv ln gln install ginstall ditto".split())
_COPIER_VALUES = frozenset(("-t", "--target-directory", "-S", "--suffix", "-m", "--mode", "-o",
                            "--owner", "-g", "--group"))
_EMPTY_WRITERS = frozenset((":", "true"))


def _filled(ctx, word):
    """`$NAME` filled from a literal this command assigned itself (K=v; echo $K).
    Single-quoted words stay as typed; the environment is never read."""
    import secret_shell
    if "$" not in word or isinstance(word, ctx.parser._tokens._SingleQuotedWord):
        return word

    def known(match):
        values = ctx.vars.get(match.group(1) or match.group(2))
        if not values or not all(isinstance(v, str) and "$" not in v and "`" not in v for v in values):
            return match.group(0)
        return " ".join(values)
    return secret_shell._VAR_RE.sub(known, word)


def _echo_text(ctx, cmd, args):
    words = [_filled(ctx, a) for a in args if isinstance(a, str)]
    if cmd == "echo":
        while words and re.fullmatch(r"-[neE]+", words[0]):
            words = words[1:]
        return " ".join(words)
    # printf: the format with each %s filled in turn, then the format and its
    # arguments one per line (as before).
    text = ""
    if words:
        rest = iter(words[1:])
        text = re.sub(r"%s", lambda _: next(rest, ""), words[0].replace("\\n", "\n").replace("\\t", "\t"))
    return "\n".join([text, *words])


def judge_shell(secrets, home: str, cwd: str, command: str) -> str | None:
    import shell_parse
    import secret_shell
    if shell_parse.policy_command_size_reason(command):
        return None  # the read rules already refuse an over-limit command
    ctx = secret_shell.Context(shell_parse, secrets, home)
    docs = []
    active = shell_parse._strip_heredoc_bodies(command, documents=docs)
    heredocs = defaultdict(deque)
    for delimiter, _, text in docs:
        heredocs[delimiter].append(text)
    tokens = shell_parse._shell_tokens(active, _operator_origin=True, _quote_origin=True)
    tokens, _ = secret_shell._collapse_substitutions(ctx, tokens)
    pairs = secret_shell._segments(ctx, tokens)
    secret_shell._collect_vars(ctx, [segment for segment, _ in pairs])
    cwds = [cwd]
    piped_text = None
    for index, (segment, op) in enumerate(pairs):
        words, redirects, i = [], [], 0
        while i < len(segment):
            token = segment[i]
            if isinstance(token, ctx.operator):
                redirects.append((str(token), segment[i + 1] if i + 1 < len(segment) else ""))
                i += 2
                continue
            words.append(token)
            i += 1
        texts = []
        for redir, target in redirects:
            bare = redir.lstrip("0123456789")
            if bare in ("<<", "<<-") and heredocs.get(str(target)):
                texts.append(heredocs[str(target)].popleft())
            elif bare == "<<<" and isinstance(target, str):
                texts.append(target)
        if index and pairs[index - 1][1] == "|" and piped_text is not None:
            texts.append(piped_text)
        cmd, args = "", []
        if words:
            positions = shell_parse._command_position_flags(words)
            starts = [k for k, flag in enumerate(positions) if flag]
            ci, _ = secret_shell._unwrap(words, starts[0] if starts else 0)
            if ci is not None and isinstance(words[ci], str):
                cmd, args = os.path.basename(words[ci]).lstrip("\\"), words[ci + 1:]
        # What the segment writes: echo/printf words, heredoc and here-string
        # bodies, piped echo text; "" for `> f`, `: > f`, `cat /dev/null > f`;
        # None when a program's output is unknown (`curl ... > f`, `cat a > f`).
        if cmd in ("echo", "printf"):
            content = "\n".join([_echo_text(ctx, cmd, args)] + texts)
        elif texts or not cmd or cmd in _EMPTY_WRITERS or (cmd == "cat" and args == ["/dev/null"]):
            content = "\n".join(texts)
        else:
            content = None
        # Redirects and heredocs to a named file.
        for redir, target in redirects:
            if not _OUT_REDIRECT.match(redir) or not isinstance(target, str):
                continue
            for path in _paths(ctx, target, cwds):
                reason = judge_target(secrets, home, path, content)
                if reason:
                    return reason
        if cmd == "tee":
            text = "\n".join(texts) if texts else None
            for word in args:
                if isinstance(word, str) and not word.startswith("-"):
                    for path in _paths(ctx, word, cwds):
                        reason = judge_target(secrets, home, path, text, emptying_ok=False)
                        if reason:
                            return reason
        elif cmd in _COPIERS:
            reason = _judge_copy(ctx, secrets, home, args, cwds)
            if reason:
                return reason
        elif cmd in ("sed", "gsed"):
            reason = _judge_sed(ctx, secrets, home, args, cwds)
            if reason:
                return reason
        elif cmd in ("cd", "pushd") and len(args) == 1 and isinstance(args[0], str):
            resolved = _paths(ctx, args[0], cwds)
            if len(resolved) == 1:
                cwds = resolved
        piped_text = content if op == "|" else None
    return None


def _paths(ctx, word, cwds):
    """Absolute targets a literal word names; [] for /dev/*, fds and run-time words."""
    import secret_shell
    if not word or word.lstrip("-").isdigit() or word.startswith("/dev/"):
        return []
    resolved = secret_shell.resolve(ctx, word, cwds)
    return [p for p in resolved or [] if not p.startswith("/dev/")]


def _judge_copy(ctx, secrets, home, args, cwds):
    """cp/mv/ln/install onto a secret name inside a repo."""
    free, target_dir, i = [], None, 0
    words = [a for a in args if isinstance(a, str)]
    while i < len(words):
        word = words[i]
        if word == "--":
            free.extend(words[i + 1:])
            break
        if word.startswith("-") and word != "-":
            flag = word.partition("=")[0]
            if flag in ("-t", "--target-directory"):
                if "=" in word:
                    target_dir = word.partition("=")[2]
                elif i + 1 < len(words):
                    target_dir = words[i + 1]
                    i += 1
            elif flag in _COPIER_VALUES and "=" not in word:
                i += 1
            i += 1
            continue
        free.append(word)
        i += 1
    if target_dir is None:
        if len(free) < 2:
            return None
        sources, dest = free[:-1], free[-1]
    else:
        sources, dest = free, target_dir
    # A secret source copied under a name the list does not cover is already
    # refused by the read rules (REASON_COPY/REASON_LINK); what is left is a
    # copy landing on a secret name inside a repo.
    dests = _paths(ctx, dest, cwds)
    for source in sources:
        source_paths = _paths(ctx, source, cwds)
        for base in dests:
            into_dir = target_dir is not None or dest.endswith("/") or os.path.isdir(base) or len(sources) > 1
            landing = [os.path.join(base, os.path.basename(p)) for p in source_paths] if into_dir else [base]
            for path in landing:
                reason = judge_target(secrets, home, path, None, emptying_ok=False)
                if reason:
                    return reason
    return None


def _judge_sed(ctx, secrets, home, args, cwds):
    words = [a for a in args if isinstance(a, str)]
    if not any(w == "-i" or w.startswith(("-i", "--in-place")) or (re.fullmatch(r"-[A-Za-z]*i[A-Za-z]*", w))
               for w in words):
        return None
    script = "\n".join(w for w in words if not w.startswith("-"))
    for word in words:
        if word.startswith("-") or not word:
            continue
        for path in _paths(ctx, word, cwds):
            if not os.path.isfile(path) and not _secret_name(secrets, path):
                continue  # the script itself, or a file that is not there
            reason = judge_target(secrets, home, path, script, emptying_ok=False)
            if reason:
                return reason
    return None
