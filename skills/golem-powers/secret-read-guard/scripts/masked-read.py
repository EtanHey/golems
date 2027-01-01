#!/usr/bin/env python3
"""Print a secret-bearing file's STRUCTURE with every value redacted.

The one sanctioned way to look at a file secret-read-guard protects:

    python3 masked-read.py <file> [<file>...]
    python3 masked-read.py --ps [filter...]

Every value becomes `<redacted len=N sha=xxxxxxxx>` (sha = first 8 hex of the
value's sha256, so two files can be compared without showing either). JSON,
YAML, env and TOML keep their keys and nesting; comments are dropped, because
people paste keys into comments. An unknown format prints key names only.

MCP server configs stay auditable. Inside any JSON `mcpServers` object (a
`.mcp.json`, `~/.claude.json`, Claude Desktop's config) server names and plain
fields such as `command`, `args`, `type`, `url` and `cwd` stay readable, while
everything under `env` and `headers`, every field whose key names a credential
(token, secret, password, api key, auth, cookie...), the value after a
credential-named flag in `args`, and every string with a credential shape
(sk-/ghp_/sbp_/xox* prefixes, JWTs, long random tokens, URL passwords,
credential-named query values, Bearer values) are redacted. A `.claude.json`
prints only its mcpServers objects: its other keys hold history and account
data.

`--ps` prints `pid ppid command` for every process, with the same credential
shapes redacted in each command line. Filters are case-insensitive substrings
matched against the redacted line, so a filter can't probe a hidden value.

AIDEV-NOTE: never add a flag that prints a raw value; that is what the guard
exists to stop. Compare values by their sha instead. Credential shapes are a
heuristic for the readable MCP and --ps views only; every other value is
redacted whatever it looks like.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import unicodedata
import urllib.parse

MAX_BYTES = 4 * 1024 * 1024
MAX_CLAUDE_JSON_BYTES = 64 * 1024 * 1024  # ~/.claude.json carries long histories
KEY = r"[A-Za-z_][A-Za-z0-9_.-]*"
BACKUP_RE = re.compile(r"(?:\.bak(?:[-._][^/]*)?|~|\.orig|\.old|\.swp)$", re.I)

# A key or flag NAME that says its value is a credential.
SECRET_WORD = (r"(?:token|secret|passw(?:or)?d|pwd|api[_-]?key|apikey|access[_-]?key|private[_-]?key|"
               r"credential|cookie|auth|bearer|session|signature)")
SECRET_NAME = re.compile(SECRET_WORD, re.I)
FLAG_SECRET = re.compile(rf"^--?[A-Za-z0-9_.\-]*{SECRET_WORD}[A-Za-z0-9_.\-]*$", re.I)
# A VALUE that looks like a credential wherever it sits.
SHAPES = re.compile("|".join([
    r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}",
    r"\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}",
    r"\bgh[pousr]_[A-Za-z0-9]{20,}",
    r"\bgithub_pat_[A-Za-z0-9_]{20,}",
    r"\bglpat-[A-Za-z0-9_\-]{16,}",
    r"\bxox[abposr]-[A-Za-z0-9\-]{10,}",
    r"\bsbp_[A-Za-z0-9]{16,}",
    r"\bsb_(?:secret|publishable)_[A-Za-z0-9_\-]{16,}",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\bAIza[0-9A-Za-z_\-]{30,}",
    r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[^-]*(?:-----END [A-Z ]*PRIVATE KEY-----)?",
    # A long random-looking word (letters AND digits), not a path segment.
    r"(?<![A-Za-z0-9_\-/.])(?=[A-Za-z0-9_\-]*[0-9])(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_\-])",
]))
# A written code for a space, a control or a sign (never a letter, a digit, `-`
# or `_`) and a colour code: each leaves a letter or a digit before the next word.
SIGN = r"(?:[01][0-9a-f]|2[0-9a-cef]|3[a-f]|40|5[b-e]|60|7[b-f])"
ESCAPED_SEPARATOR = re.compile(
    r"(?:\x1b|\\(?:u001b|x1b|033|e))\[[0-9;?]{0,20}[a-z]"
    rf"|\\(?:[bfnrtv]|u00{SIGN}|u202[89]|x{SIGN}|0[0-4][0-7])|%(?:25){{0,3}}{SIGN}", re.I)
NOT_TAG = r"(?!<redacted)"
URL_USERINFO = re.compile(r"(?i)(?<![a-z])([a-z][a-z0-9+.\-]{0,31}://[^/\s:@]*:)([^@/\s]+)(@)")
URL = re.compile(r"(?i)\b[a-z][a-z0-9+.\-]*://[^\s'\"]+")
URL_SEGMENT = re.compile(r"(?<=/)(?=[^/?#\s]*[0-9])(?=[^/?#\s]*[A-Za-z])[A-Za-z0-9_\-]{24,}(?=[/?#]|$)")
# Every query parameter; its name is percent-decoded before it is judged (api%5Fkey is api_key).
QUERY_PARAM = re.compile(r"([?&;])([^=&#\s'\"]*)=([^&#\s'\"]*)")
# An explicit auth scheme: its value is a credential at any length.
SCHEME = re.compile(r"(?i)\b(bearer|basic|token)(\s+)" + NOT_TAG + r"([^\s'\"]+)")
ASSIGN_SECRET = re.compile(
    rf"(?i)((?<![^\s'\"(,=])-{{0,2}}[A-Za-z0-9_.\-]*{SECRET_WORD}[A-Za-z0-9_.\-]*\s*[=:]\s*)(['\"]?)"
    rf"{NOT_TAG}(?!(?:bearer|basic)\b)([^\s'\"]+)")
FLAG_THEN_VALUE = re.compile(
    rf"(?i)((?<![^\s'\"])--?[A-Za-z0-9_.\-]*{SECRET_WORD}[A-Za-z0-9_.\-]*\s+)(['\"]?){NOT_TAG}(?!--)([^\s'\"]+)")
# Flattened ps text has no argv boundaries: the first credential marker (a
# dash-flag naming a credential, `NAME=`/`Name:` naming one, or an auth
# scheme word) ends the readable part; everything after it is redacted.
CMDLINE_MARKER = re.compile(
    rf"(?i)(?<![^\s'\"])(?:"
    rf"(-{{1,2}}[A-Za-z0-9_.\-]*{SECRET_WORD}[A-Za-z0-9_.\-]*)(\s*=\s*|\s+)"
    rf"|([A-Za-z0-9_.\-]*{SECRET_WORD}[A-Za-z0-9_.\-]*)(\s*[=:]\s*)"
    rf"|(bearer|basic)(\s+))")
# One argv element that is itself `name=value` / `Name: value` with a credential
# name: the argv boundary is known, so the WHOLE value, spaces included, goes.
ARG_ASSIGN = re.compile(rf"(?is)^(-{{0,2}}[A-Za-z0-9_.\-]*{SECRET_WORD}[A-Za-z0-9_.\-]*\s*[=:]\s*)(.+)$")


def redact(value):
    text = value if isinstance(value, str) else json.dumps(value)
    digest = hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()[:8]
    return f"<redacted len={len(text)} sha={digest}>"


def mask_text(text):
    """Redact credential shapes inside one readable string; keep the rest."""
    text = URL_USERINFO.sub(lambda m: m.group(1) + redact(m.group(2)) + m.group(3), text)
    text = QUERY_PARAM.sub(_query_param, text)
    text = URL.sub(lambda m: URL_SEGMENT.sub(lambda s: redact(s.group(0)), m.group(0)), text)
    text = SCHEME.sub(lambda m: m.group(1) + m.group(2) + redact(m.group(3)), text)
    text = ASSIGN_SECRET.sub(lambda m: m.group(1) + m.group(2) + redact(m.group(3)), text)
    text = FLAG_THEN_VALUE.sub(lambda m: m.group(1) + m.group(2) + redact(m.group(3)), text)
    for pattern, group in ((SCHEME, 3), (ASSIGN_SECRET, 3), (FLAG_THEN_VALUE, 3), (SHAPES, 0)):
        text = _mask_after_signs(text, pattern, group)
    return SHAPES.sub(lambda m: redact(m.group(0)), text)


def _mask_after_signs(text, pattern, group):
    """Find with every written sign read as the sign, mask in the text itself."""
    # The same length, so an offset in the view is an offset in the text.
    view = ESCAPED_SEPARATOR.sub(lambda m: _sign(m[0]).rjust(len(m[0])), text)
    if view == text:
        return text
    parts, start = [], 0
    for match in pattern.finditer(view):
        parts += text[start:match.start(group)], redact(text[match.start(group):match.end(group)])
        start = match.end(group)
    return "".join(parts) + text[start:]


def _sign(code):
    """What the view shows for a written code: `=` for `=` and `:`, else a space."""
    return "=" if code[-2:].lower() in ("3d", "3a") else " "


def mask_command_line(text):
    """One flattened process command line: credential shapes redacted, and
    from the first credential marker on, the rest of the line goes whole
    (a dash-leading or quoted value, or one with spaces, can't be told apart
    from the next argument once argv is flattened)."""
    for match in CMDLINE_MARKER.finditer(text):
        name = next(g for g in (match.group(1), match.group(3), match.group(5)) if g)
        rest = text[match.end():]
        if not rest.strip():
            continue  # a credential flag with nothing after it
        return mask_text(text[:match.start()]) + name + match.group(0)[len(name):] + redact(rest)
    return mask_text(text)


def _query_param(match):
    sep, name, value = match.groups()
    if value and not value.startswith("<redacted") and SECRET_NAME.search(urllib.parse.unquote_plus(name)):
        return f"{sep}{name}={redact(value)}"
    return match.group(0)


def _servers_key(key):
    return isinstance(key, str) and key.lower() == "mcpservers"


def _secret_key(key):
    return isinstance(key, str) and (key.lower() in ("env", "headers") or bool(SECRET_NAME.search(key)))


def redact_all(value):
    """Every leaf redacted, keys kept; never re-enters a readable view."""
    if isinstance(value, dict):
        return {str(k): redact_all(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_all(v) for v in value]
    return redact(value)


def mask_json(value):
    """Default view: every value redacted. A `mcpServers` object reached only
    through ordinary keys becomes the readable MCP view; anything under env,
    headers or a credential-named key stays fully redacted."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if _secret_key(k):
                out[str(k)] = redact_all(v)
            elif _servers_key(k) and isinstance(v, dict):
                out[str(k)] = mask_servers(v)
            else:
                out[str(k)] = mask_json(v)
        return out
    if isinstance(value, list):
        return [mask_json(v) for v in value]
    return redact(value)


def mask_servers(servers):
    """`mcpServers`: names and plain fields readable, credentials redacted."""
    return {str(name): mask_mcp(config) for name, config in servers.items()}


def mask_mcp(value, key=None):
    if _secret_key(key):
        return redact_all(value)
    if isinstance(value, dict):
        return {str(k): mask_mcp(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        if key == "args":
            return mask_args(value)
        return [mask_mcp(v) for v in value]
    if isinstance(value, str):
        return mask_text(value)
    return value  # numbers, booleans, null


def mask_args(args):
    out, hide_next = [], False
    for item in args:
        if isinstance(item, str):
            assign = ARG_ASSIGN.match(item)
            if hide_next:
                out.append(redact(item))  # whatever it starts with, even a dash
            elif assign:
                out.append(assign.group(1) + redact(assign.group(2)))
            else:
                out.append(mask_text(item))
            hide_next = bool(FLAG_SECRET.match(item))
        else:
            out.append(mask_mcp(item))
            hide_next = False
    return out


def mcp_only(value):
    """Every non-empty mcpServers object in the tree, keyed by its path."""
    found = {}

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                if _secret_key(k):
                    continue  # never look for a readable view inside env/headers/credentials
                if _servers_key(k) and isinstance(v, dict):
                    if v:
                        found[" > ".join(path + [str(k)])] = mask_servers(v)
                else:
                    walk(v, path + [str(k)])
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, path + [f"[{i}]"])

    walk(value, [])
    return found


def _strip_quotes(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def mask_env(lines):
    out = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            out.append("")
        elif stripped.startswith("#"):
            out.append("# <comment redacted>")
        else:
            m = re.match(rf"^(\s*(?:export\s+)?)({KEY})(\s*=\s*)(.*)$", line)
            out.append(f"{m.group(1)}{m.group(2)}={redact(_strip_quotes(m.group(4)))}" if m
                       else f"<line redacted len={len(stripped)}>")
    return out


def mask_toml(lines):
    out = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            out.append("")
        elif stripped.startswith("#"):
            out.append("# <comment redacted>")
        elif re.match(r"^\[\[?[^\]=]+\]\]?\s*(#.*)?$", stripped):
            out.append(re.sub(r"\s*#.*$", "", stripped))
        else:
            m = re.match(rf"^(\s*)((?:{KEY}|\"[^\"]*\")(?:\s*\.\s*(?:{KEY}|\"[^\"]*\"))*)\s*=\s*(.*)$", line)
            out.append(f"{m.group(1)}{m.group(2)} = {redact(_strip_quotes(m.group(3)))}" if m
                       else f"<line redacted len={len(stripped)}>")
    return out


def mask_yaml(lines):
    out = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            out.append("")
        elif stripped.startswith("#"):
            out.append(line[:len(line) - len(line.lstrip())] + "# <comment redacted>")
        elif stripped in ("---", "..."):
            out.append(stripped)
        else:
            indent = line[:len(line) - len(line.lstrip())]
            m = re.match(r"^(-\s+)?([^:#\s][^:#]*?|\"[^\"]*\"|'[^']*'):(\s+(.*))?$", stripped)
            if m:
                dash, key, value = m.group(1) or "", m.group(2), (m.group(4) or "").strip()
                if value and value not in ("|", ">", "|-", ">-", "|+", ">+"):
                    out.append(f"{indent}{dash}{key}: {redact(_strip_quotes(value))}")
                else:
                    out.append(f"{indent}{dash}{key}:" + (f" {value}" if value else ""))
            elif stripped.startswith("- "):
                out.append(f"{indent}- {redact(_strip_quotes(stripped[2:]))}")
            else:
                out.append(f"{indent}<line redacted len={len(stripped)}>")
    return out


def key_names(lines):
    names = []
    for line in lines:
        m = re.match(rf"^\s*(?:export\s+)?[\"']?({KEY})[\"']?\s*[:=]", line)
        if m and m.group(1) not in names:
            names.append(m.group(1))
    return [f"<unknown format: {len(lines)} lines; key names only>"] + names


def _base(path):
    """Lower-cased, normalization-folded basename with backup suffixes removed."""
    base = unicodedata.normalize("NFC", unicodedata.normalize("NFD", os.path.basename(path)).casefold())
    while True:
        stripped = BACKUP_RE.sub("", base)
        if not stripped or stripped == base:
            return base
        base = stripped


def is_claude_json(path):
    base = _base(path)
    return base == ".claude.json" or base.startswith(".claude.json.backup")


def detect(path, text):
    base = _base(path)
    try:
        return "json", json.loads(text)
    except ValueError:
        pass
    if base.endswith(".toml"):
        return "toml", None
    if base.endswith((".yaml", ".yml")) or ".conf" in base:
        return "yaml", None
    if base.endswith(".env") or base.startswith(".env") or base.endswith(".envrc"):
        return "env", None
    lines = [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    if lines and all(re.match(rf"^\s*(export\s+)?{KEY}\s*=", l) for l in lines):
        return "env", None
    if lines and all(re.match(r"^\s*(-\s|[^:#\s][^:#]*:(\s|$))", l) for l in lines):
        return "yaml", None
    return "unknown", None


def render(path):
    limit = MAX_CLAUDE_JSON_BYTES if is_claude_json(path) else MAX_BYTES
    with open(path, "rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        return [f"<file larger than {limit} bytes; not read>"]
    text = data.decode("utf-8", errors="replace")
    kind, value = detect(path, text)
    lines = text.splitlines()
    if kind == "json":
        if is_claude_json(path):
            others = len(value) if isinstance(value, dict) else 0
            return ([f"# format: json (.claude.json: mcpServers objects only; {others} top-level keys "
                     "hold history and account data and are not shown)"]
                    + json.dumps(mcp_only(value), indent=2).splitlines())
        return ["# format: json"] + json.dumps(mask_json(value), indent=2).splitlines()
    body = {"env": mask_env, "toml": mask_toml, "yaml": mask_yaml}.get(kind, key_names)(lines)
    return [f"# format: {kind}"] + body


def ps_listing(filters):
    """`pid ppid command` per process, credential shapes redacted per line."""
    argv = ["ps", "-axww", "-o", "pid=", "-o", "ppid=", "-o", "args="]
    proc = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=20)
    if proc.returncode != 0:
        print(f"<ps failed with status {proc.returncode}>")
        return 1
    wanted = [f.casefold() for f in filters]
    print(f"{'PID':>7} {'PPID':>7} COMMAND (credential shapes redacted)")
    for line in proc.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        pid, ppid, command = parts[0], parts[1], (parts[2] if len(parts) > 2 else "")
        if pid == str(os.getpid()):
            continue  # this listing's own argv holds the filter words
        shown = f"{pid:>7} {ppid:>7} {mask_command_line(command)}"
        if wanted and not any(f in shown.casefold() for f in wanted):
            continue
        print(shown)
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if argv else 2
    if argv[0] == "--ps":
        return ps_listing(argv[1:])
    status = 0
    for path in argv:
        print(f"== {path}")
        try:
            print("\n".join(render(path)))
        except OSError as exc:
            print(f"<cannot read: {exc.strerror}>")
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
