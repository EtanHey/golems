"""Provider-format input checks. Return format names only, never matched bytes.

This is the single format list for Claude and Codex secret-read-guard paths.
It is a heuristic, not credential validation; no key is sent to a provider.
"""
from collections import Counter
import re

_RIGHT = r"(?![A-Za-z0-9_-])"
PROVIDER_FORMATS = tuple(
    (name, re.compile(pattern + _RIGHT)) for name, pattern in (
        ("AWS access key ID format", r"AKIA(?P<body>[A-Z0-9]{16})"),
        ("Anthropic API key format", r"sk-ant-(?P<body>[A-Za-z0-9_-]{40,})"),
        ("OpenAI project API key format", r"sk-proj-(?P<body>[A-Za-z0-9_-]{40,})"),
        ("OpenAI service account API key format", r"sk-svcacct-(?P<body>[A-Za-z0-9_-]{40,})"),
        ("OpenAI classic API key format", r"sk-(?P<body>[A-Za-z0-9]{48})"),
        ("GitHub token format", r"gh[pousr]_(?P<body>[A-Za-z0-9]{36})"),
        ("GitHub fine-grained token format", r"github_pat_(?P<body>[A-Za-z0-9_]{60,})"),
        ("Slack token format", r"xox[abprs]-(?P<body>[A-Za-z0-9-]{24,})"),
        # A JWT segment begins at a base64url boundary. This also avoids
        # quadratic retries over a large non-JWT blob containing many eyJ's.
        ("JWT format", r"(?<![A-Za-z0-9_-])(?P<body>eyJ[A-Za-z0-9_-]{9,}\.eyJ[A-Za-z0-9_-]{9,}\.[A-Za-z0-9_-]{16,})"),
    )
)
_PLACEHOLDERS = ("EXAMPLE", "FAKE", "DUMMY", "PLACEHOLDER", "REDACTED")


def _placeholder(body, jwt=False):
    # JWT's fixed eyJ prefixes and separators are not entropy-bearing body.
    if jwt:
        header, payload, signature = body.split(".")
        body = header[3:] + payload[3:] + signature
    upper = body.upper()
    if any(marker in upper for marker in _PLACEHOLDERS):
        return True
    # Exactly defined carve-out: one character occupies at least 80% of body.
    return max(Counter(body).values()) * 5 >= len(body) * 4


def scan_formats(text, include_placeholders=False):
    """Yield (format name, placeholder bool); never expose a match or offset."""
    for name, pattern in PROVIDER_FORMATS:
        for match in pattern.finditer(text):
            placeholder = _placeholder(match["body"], jwt=name == "JWT format")
            if include_placeholders or not placeholder:
                yield name, placeholder


def find_secret(text):
    return next((name for name, _ in scan_formats(text)), None)


# Only fixed schema names can appear in diagnostics. Arbitrary keys can hold
# the secret itself, an unprefixed body, or terminal/control text; label those
# by their position instead of copying any user-supplied name into output.
_FIELDS = frozenset((
    "command", "content", "file_path", "old_string", "new_string", "edits",
    "arguments", "args", "headers", "token", "data", "params", "cwd",
    "pattern", "path", "glob", "type", "output_mode", "replace_all",
))


def find_input_secret(tool_input):
    """Walk every JSON string, including object keys, using safe field paths."""
    pending = [(tool_input, "tool_input")]
    while pending:
        value, path = pending.pop()
        if isinstance(value, str):
            name = find_secret(value)
            if name:
                return name, path
        elif isinstance(value, dict):
            for index, (key, child) in enumerate(value.items()):
                name = find_secret(key)
                if name:
                    return name, f"{path}.<key:{index}>"
                field = key if key in _FIELDS else f"<field:{index}>"
                pending.append((child, f"{path}.{field}"))
        elif isinstance(value, list):
            pending.extend((child, f"{path}[{index}]") for index, child in enumerate(value))
    return None


def input_secret_reason(tool_input):
    found = find_input_secret(tool_input)
    if not found:
        return None
    name, path = found
    return (f"{name} in {path}; never put secret values in tool input. "
            "Load keys per command in a subshell from ~/.config/golems/*.env: "
            "( set -a; . <file>; set +a; <cmd> ). "
            "A key only the user can give must go through the secret card "
            "(request_secret), never chat or a command line")
