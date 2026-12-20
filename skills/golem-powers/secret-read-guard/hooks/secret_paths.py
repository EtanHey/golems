"""Which paths hold secrets, from the data list in ../secret-files.json.

AIDEV-NOTE: policy data lives in secret-files.json; this module only matches.
It reads a candidate file only to answer "is this a Claude settings file with
an env block", and never returns or prints what it read.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import unicodedata
from pathlib import Path

SKILL_DIR = Path(os.path.realpath(__file__)).parents[1]
LIST_PATH = SKILL_DIR / "secret-files.json"
MASKED_READER = SKILL_DIR / "scripts" / "masked-read.py"
_JSON_SNIFF_BYTES = 1024 * 1024


def canon(text: str) -> str:
    """The filesystem's idea of one name: APFS ignores case AND treats Unicode
    composed and decomposed spellings (é vs e + U+0301) as the same file. NFD,
    casefold, then NFC gives one key for all of them."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", text).casefold())


class SecretList:
    def __init__(self, data: dict, home: str):
        self.home = home
        self.paths = [self._expand(p) for p in data["paths"]]
        self.names = list(data["names"])
        self.not_names = list(data.get("not_names", []))
        self.json_env_names = list(data.get("json_env_names", []))
        # APFS (the fleet's Macs) ignores case and Unicode normalization:
        # `.ENV` opens `.env`, so every comparison below uses canon().
        self.backup_re = re.compile(data["backup_suffix_re"], re.I)
        self.helpers = list(data.get("helpers", []))
        self.secret_var_re = re.compile(data["secret_var_re"])
        self.private_agents = list(data.get("private_dir_agents", []))
        for value in (self.names, self.not_names, self.json_env_names, self.helpers, self.private_agents):
            if not all(isinstance(v, str) and v for v in value):
                raise ValueError("secret list entries must be non-empty strings")
        # Session folders: no access at all below them (names included).
        # Both spellings of each folder count: as written and through links.
        self.private_dirs = []
        self.private_names = {}  # canonical folder -> the list's spelling, for messages
        for pattern in data.get("private_dirs", []):
            folder = os.path.normpath(self._expand(pattern))
            if not os.path.isabs(folder) or re.search(r"[*?\[]", folder):
                raise ValueError("private_dirs entries must be literal absolute folders")
            for spelling in (folder, os.path.realpath(folder)):
                if canon(spelling) not in self.private_dirs:
                    self.private_dirs.append(canon(spelling))
                    self.private_names[canon(spelling)] = pattern
        # Inline code that builds a folder from parts below home:
        # os.path.join(home, ".claude", "projects"), Path.home() / ".codex" / "sessions".
        joined = []
        for pattern in data.get("private_dirs", []):
            if pattern.startswith("~/"):
                parts = [p for p in pattern[2:].split("/") if p]
                if len(parts) >= 2:
                    joined.append(r"(?<![\w-])" + r"[^\w\n]{1,24}".join(map(re.escape, parts)) + r"(?![\w.-])")
        self.private_joined = re.compile("|".join(joined), re.I) if joined else None
        # Set by the hook from its payload: the session's own transcript, and
        # whether the caller is an agent type the list exempts (brain-worker).
        self.private_allow = set()
        self.private_exempt = False

    def allow_private(self, path: str) -> None:
        """The session's own transcript stays readable: the harness tells a
        compacted session to read it."""
        if isinstance(path, str) and os.path.isabs(path):
            for spelling in (os.path.normpath(path), os.path.realpath(path)):
                self.private_allow.add(canon(spelling))

    def exempt_agent(self, agent_type) -> bool:
        """`brain-worker`, or a plugin spelling of it (`golems:brain-worker`)."""
        if not isinstance(agent_type, str) or not agent_type:
            return False
        name = canon(agent_type.rsplit(":", 1)[-1])
        return any(name == canon(a) for a in self.private_agents)

    def _spellings(self, path: str) -> list[str]:
        out = [canon(os.path.normpath(path))]
        try:
            real = canon(os.path.realpath(path))
        except (OSError, ValueError):
            real = None
        if real and real not in out:
            out.append(real)
        return out

    def private_dir(self, path: str) -> str | None:
        """The session folder that `path` is, or lies below; None when the path
        is outside them, is the allowed transcript, or the caller is exempt."""
        if self.private_exempt or not self.private_dirs:
            return None
        spellings = self._spellings(path)
        if any(s in self.private_allow for s in spellings):
            return None
        for spelling in spellings:
            for folder in self.private_dirs:
                if spelling == folder or spelling.startswith(folder + "/"):
                    return self.private_names[folder]
        return None

    def private_below(self, path: str) -> str | None:
        """A session folder strictly below `path` (a recursive search from
        `path` would walk into it)."""
        if self.private_exempt:
            return None
        for spelling in self._spellings(path):
            prefix = spelling.rstrip("/") + "/"
            for folder in self.private_dirs:
                if folder.startswith(prefix):
                    return self.private_names[folder]
        return None

    def _expand(self, pattern: str) -> str:
        if not isinstance(pattern, str) or not pattern:
            raise ValueError("secret list entries must be non-empty strings")
        if pattern == "~" or pattern.startswith("~/"):
            return self.home + pattern[1:]
        return pattern

    def _variants(self, path: str) -> list[str]:
        """The path plus its backup-stripped spellings (x.env.bak-1 -> x.env)."""
        out = [path]
        head, base = os.path.split(path)
        while True:
            stripped = self.backup_re.sub("", base)
            if not stripped or stripped == base:
                break
            base = stripped
            out.append(os.path.join(head, base))
        return out

    def _name_match(self, base: str) -> bool:
        base = canon(base)
        if any(fnmatch.fnmatchcase(base, canon(p)) for p in self.not_names):
            return False
        return any(fnmatch.fnmatchcase(base, canon(p)) for p in self.names)

    def json_env_name(self, base: str) -> bool:
        return any(fnmatch.fnmatchcase(canon(v), canon(p))
                   for v in self._variants(base) for p in self.json_env_names)

    def is_helper(self, name: str) -> bool:
        return isinstance(name, str) and canon(os.path.basename(name)) in {canon(h) for h in self.helpers}

    def path_pattern_match(self, path: str) -> bool:
        """String-only match against the absolute `paths` patterns, on canonical keys."""
        return any(fnmatch.fnmatchcase(canon(v), canon(p)) for v in self._variants(path) for p in self.paths)

    def name_mentioned(self, text: str) -> bool:
        """A bare listed name (auth.json, x.env) in code text; no file needed."""
        return any(self._name_match(os.path.basename(v)) for v in self._variants(text))

    def is_secret(self, path: str, assume_exists: bool = False) -> bool:
        """Absolute path -> does reading it print a secret?

        `assume_exists` treats a listed basename as protected even when no file
        is there yet (a printer's operand that this same command may create)."""
        candidates = [os.path.normpath(path)]
        try:
            real = os.path.realpath(path)
        except (OSError, ValueError):
            real = None
        if real and real not in candidates:
            candidates.append(real)
        for candidate in candidates:
            if self.path_pattern_match(candidate):
                return True
        for candidate in candidates:
            exists = os.path.isfile(candidate)
            if not exists and not assume_exists:
                continue
            for variant in self._variants(candidate):
                base = os.path.basename(variant)
                if self._name_match(base):
                    return True
                if (exists and self.json_env_name(base)
                        and _has_env_block(candidate, self.secret_var_re)):
                    return True
        return False

    def roots(self) -> list[str]:
        """Fixed directory prefixes of the absolute patterns (for recursive searches)."""
        out = []
        for pattern in self.paths:
            if not pattern.startswith("/"):
                continue
            fixed = re.split(r"[*?\[]", pattern, maxsplit=1)[0]
            root = fixed if fixed.endswith("/") else os.path.dirname(fixed)
            root = os.path.normpath(root)
            if root not in out and root != "/":
                out.append(root)
        return out


def _has_env_block(path: str, secret_var_re) -> bool:
    """A Claude settings file whose `env` block holds a secret-named key."""
    try:
        with open(path, "rb") as stream:
            data = stream.read(_JSON_SNIFF_BYTES + 1)
    except OSError:
        return False
    if len(data) > _JSON_SNIFF_BYTES:
        return True  # too large to judge: fail closed
    text = data.decode("utf-8", errors="replace")
    try:
        value = json.loads(text)
    except ValueError:
        # JSONC or broken JSON: judge the key names inside an "env": {...} spelling.
        block = re.search(r'"env"\s*:\s*\{(.*?)\}', text, re.S)
        keys = re.findall(r'"([^"]+)"\s*:', block.group(1)) if block else []
        return any(secret_var_re.search(k) for k in keys)
    env = value.get("env") if isinstance(value, dict) else None
    return isinstance(env, dict) and any(secret_var_re.search(str(k)) for k in env)


def load(home: str | None = None, list_path: str | os.PathLike | None = None) -> SecretList:
    home = home if home is not None else os.environ.get("HOME") or os.path.expanduser("~")
    source = Path(list_path) if list_path else LIST_PATH
    with open(source, encoding="utf-8") as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("secret list must be a JSON object")
    return SecretList(data, os.path.normpath(home))
