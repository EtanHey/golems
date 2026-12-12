"""Bounded provider-format classification; diagnostics never contain input bytes.

Shared by Claude and Codex. Heuristics only: no provider validates a value.
"""
import re

MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_DEPTH = 64
MAX_NODES = 100000
_LEFT = r"(?<![A-Za-z0-9_-])"
# Boundaries use exactly each body's alphabet. A delimiter must not force a
# greedy body to retry at every prefix inside the same contiguous word.
PROVIDER_FORMATS = tuple(
    (name, re.compile((_LEFT if prefix == r"sk-" else "") + prefix + r"(?P<body>" + body + r")(?![" + alphabet + r"])"))
    for name, prefix, body, alphabet in (
        ("AWS access key ID format", r"A(?:KIA|SIA)", r"[A-Z0-9]{16}", "A-Z0-9"),
        ("Anthropic API key format", r"sk-ant-", r"[A-Za-z0-9_-]{40,}", "A-Za-z0-9_-"),
        ("OpenAI project API key format", r"sk-proj-", r"[A-Za-z0-9_-]{40,}", "A-Za-z0-9_-"),
        ("OpenAI service account API key format", r"sk-svcacct-", r"[A-Za-z0-9_-]{40,}", "A-Za-z0-9_-"),
        ("OpenAI admin API key format", r"sk-admin-", r"[A-Za-z0-9_-]{40,}", "A-Za-z0-9_-"),
        ("OpenAI classic API key format", r"sk-", r"[A-Za-z0-9]{48}", "A-Za-z0-9"),
        ("GitHub token format", r"gh[pousr]_", r"[A-Za-z0-9]{36}", "A-Za-z0-9"),
        ("GitHub fine-grained token format", r"github_pat_", r"[A-Za-z0-9_]{60,}", "A-Za-z0-9_"),
        ("Slack token format", r"(?:xox[abprs]|xapp|xoxe)-", r"[A-Za-z0-9_-]{24,}", "A-Za-z0-9_-"),
    )
)
# Consume the first segment once at its true word boundary. Recognizing an
# optional underscore prefix afterwards covers stateless installation JWTs
# without retrying a long suffix at every underscore in an ordinary blob.
_JWT = re.compile(
    r"(?<![A-Za-z0-9_=-])(?P<body>[A-Za-z0-9_-]{12,}={0,2}\."
    r"eyJ[A-Za-z0-9_-]{9,}={0,2}\.[A-Za-z0-9_-]{16,}={0,2})(?![A-Za-z0-9_=-])")
_JWT_HEADER = re.compile(r"(?:[A-Za-z0-9_-]*_)?(?P<header>eyJ[A-Za-z0-9_-]{9,})={0,2}")
_MARKERS = re.compile(r"EXAMPLE|FAKE|DUMMY|PLACEHOLDER|REDACTED")
_HINTS = (
    ("AKIA", "ASIA"), ("sk-ant-",), ("sk-proj-",), ("sk-svcacct-",),
    ("sk-admin-",), ("sk-",), ("ghp_", "gho_", "ghu_", "ghs_", "ghr_"),
    ("github_pat_",), ("xox", "xapp-", "xoxe-"),
)


def _placeholder(body, jwt=False):
    if jwt:
        header, payload, signature = body.split(".")
        header = _JWT_HEADER.fullmatch(header)["header"]
        body = header[3:] + payload[3:].rstrip("=") + signature.rstrip("=")
    # Only whole-body marker words, separators and one repeated character.
    # No case folding, substring exemption or dominant-character threshold.
    remainder = _MARKERS.sub("", body).replace("-", "").replace("_", "")
    return not remainder or len(set(remainder)) == 1


def _matches(text):
    for (name, pattern), hints in zip(PROVIDER_FORMATS, _HINTS):
        if not any(hint in text for hint in hints):
            continue
        for match in pattern.finditer(text):
            yield name, match
    for match in _JWT.finditer(text) if "eyJ" in text else ():
        if _JWT_HEADER.fullmatch(match["body"].split(".", 1)[0]):
            yield "JWT format", match


def scan_formats(text, include_placeholders=False):
    """Yield only (fixed format name, placeholder bool)."""
    for kind, match in _matches(text):
        placeholder = _placeholder(match["body"], jwt=kind == "JWT format")
        if include_placeholders or not placeholder:
            yield kind, placeholder


def find_value_kind(text):
    return next((kind for kind, _ in scan_formats(text)), None)


def mask_values(text):
    """Mask every recognized shape, including exempt placeholders, in reasons."""
    text = _JWT.sub("<redacted>", text)
    for _, pattern in PROVIDER_FORMATS:
        text = pattern.sub("<redacted>", text)
    return text


class InspectionLimit(ValueError):
    """A fixed, value-free refusal caused by an inspection bound."""


def check_json_depth(raw):
    """Bound nesting before json.loads can hit its interpreter recursion limit."""
    depth, quoted, escaped = 0, False, False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise InspectionLimit("input exceeds depth limit")
        elif char in "]}":
            depth -= 1


# Arbitrary object names must never appear in a diagnostic.
_FIELDS = frozenset((
    "command", "content", "file_path", "old_string", "new_string", "edits",
    "arguments", "args", "headers", "token", "data", "params", "cwd",
    "pattern", "path", "glob", "type", "output_mode", "replace_all",
))


def _field_path(parts):
    def segment(part):
        kind, value = part
        if kind == "index":
            return f"[{value}]"
        if kind == "schema":
            return "." + value
        return f".<{kind}:{value}>"
    return "tool_input" + "".join(segment(part) for part in parts)


def find_input_value_kind(tool_input):
    """DFS with O(depth) traversal state and no path per scalar or sibling."""
    nodes, size = 0, 0
    parts, frames = [], []
    value = tool_input
    while True:
        nodes += 1
        if nodes > MAX_NODES:
            raise InspectionLimit("input exceeds node limit")
        if len(parts) > MAX_DEPTH:
            raise InspectionLimit("input exceeds depth limit")
        if isinstance(value, str):
            size += len(value.encode("utf-8", errors="surrogatepass"))
            if size > MAX_INPUT_BYTES:
                raise InspectionLimit("payload exceeds inspection limit")
            kind = find_value_kind(value)
            if kind:
                return kind, _field_path(parts)
        elif isinstance(value, (dict, list)):
            frames.append((iter(enumerate(value.items() if isinstance(value, dict) else value)),
                           isinstance(value, dict)))
            parts.append(None)
        while frames:
            iterator, mapping = frames[-1]
            item = next(iterator, None)
            if item is None:
                frames.pop()
                parts.pop()
                continue
            index, child = item
            if mapping:
                key, child = child
                nodes += 1
                if nodes > MAX_NODES:
                    raise InspectionLimit("input exceeds node limit")
                size += len(key.encode("utf-8", errors="surrogatepass"))
                if size > MAX_INPUT_BYTES:
                    raise InspectionLimit("payload exceeds inspection limit")
                kind = find_value_kind(key)
                if kind:
                    parts[-1] = ("key", index)
                    return kind, _field_path(parts)
                # At most one component per depth, never a full path per node.
                parts[-1] = ("schema", key) if key in _FIELDS else ("field", index)
            else:
                parts[-1] = ("index", index)
            value = child
            break
        else:
            return None


def input_value_reason(tool_input):
    classification = find_input_value_kind(tool_input)
    if not classification:
        return None
    kind, field_path = classification
    return (f"{kind} in {field_path}; never put secret values in tool input. "
            "Load keys per command in a subshell from ~/.config/golems/*.env: "
            "( set -a; . <file>; set +a; <cmd> ). "
            "A key only the user can give must go through the secret card "
            "(request_secret) without its `value` field, never chat or a command line")
