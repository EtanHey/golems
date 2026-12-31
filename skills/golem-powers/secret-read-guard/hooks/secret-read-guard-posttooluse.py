#!/usr/bin/env python3
"""Warning-only MCP result inspection. Never blocks or replaces tool output.

Separate from PreToolUse deliberately: detection errors must fail open here.
The JSON prefix reader avoids materializing a huge response and can still scan
an incomplete final string when the byte cap cuts through an MCP text block.
"""
import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [p for p in sys.path if p and os.path.realpath(p) != _HERE] + [_HERE]

import json
import re
import stat
from datetime import datetime
from hashlib import sha256
from pathlib import Path

sys.path.append(str(Path(_HERE).parents[1] / "_shared"))
from secret_values import (InspectionLimit, MAX_INPUT_BYTES, MAX_DEPTH, MAX_NODES,
                           check_json_depth, find_value_kind, mask_values)


def ledger(rule, raw, tool, kind=None):
    entry = {"ts": datetime.now().astimezone().isoformat(), "tool": tool,
             "kind": kind, "input_sha256": sha256(raw).hexdigest(), "rule": rule}
    try:
        target = os.path.expanduser(os.environ.get(
            "SECRET_READ_GUARD_LEDGER", "~/.claude/logs/secret-read-guard-ledger.jsonl"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("ledger must be regular")
            os.fchmod(fd, 0o600)
            os.write(fd, (json.dumps(entry) + "\n").encode())
        finally:
            os.close(fd)
    except OSError:
        pass  # A broken ledger cannot block a result that already arrived.


class Inspection:
    def __init__(self):
        self.kind = None
        self.tool = None
        self.event = None
        self.response = False
        self.failure = False
        self.nodes = 0
        self.bytes = 0

    def node(self):
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise InspectionLimit("node limit")

    def scan(self, text, depth):
        self.bytes += len(text.encode("utf-8", errors="surrogatepass"))
        if self.bytes > MAX_INPUT_BYTES:
            raise InspectionLimit("byte limit")
        if self.kind is None:
            self.kind = find_value_kind(text)
        # MCP text blocks often contain another serialized JSON document.
        # Decode its strings too (including unicode escapes), with shared caps.
        if self.kind is None and text.lstrip().startswith(('{', '[', '"')):
            try:
                check_json_depth(text)
                PrefixReader(text, self).value(True, depth + 1)
            except InspectionLimit:
                raise
            except ValueError:
                pass  # Ordinary prose beginning with a brace is still text.


class PrefixReader:
    """Bounded JSON traversal retaining only scalar strings and O(depth) state."""
    def __init__(self, raw, inspection):
        self.raw, self.state, self.at = raw, inspection, 0
        self.decoder = json.JSONDecoder()

    def space(self):
        while self.at < len(self.raw) and self.raw[self.at] in " \r\n\t":
            self.at += 1

    def take(self, char):
        self.space()
        if self.at >= len(self.raw) or self.raw[self.at] != char:
            raise ValueError("incomplete JSON")
        self.at += 1

    def string(self, selected, depth):
        start = self.at
        try:
            text, self.at = json.decoder.scanstring(self.raw, start + 1, True)
        except ValueError:
            # Decode the bounded prefix of an unterminated string. At most six
            # trailing characters can belong to an incomplete JSON escape.
            for trim in range(7):
                tail = self.raw[start:len(self.raw) - trim if trim else len(self.raw)]
                try:
                    text = json.loads(tail + '"')
                except ValueError:
                    continue
                if selected:
                    self.state.scan(text, depth)
                break
            raise ValueError("incomplete string") from None
        if selected:
            self.state.scan(text, depth)
        return text

    def value(self, selected=False, depth=0, root=False):
        if depth > MAX_DEPTH:
            raise InspectionLimit("depth limit")
        self.state.node()
        self.space()
        if self.at >= len(self.raw):
            raise ValueError("missing value")
        char = self.raw[self.at]
        if char == '"':
            return self.string(selected, depth)
        if char in "[{":
            mapping = char == "{"
            close = "}" if mapping else "]"
            self.at += 1
            self.space()
            if self.at < len(self.raw) and self.raw[self.at] == close:
                self.at += 1
                return
            seen = set() if root else None
            while True:
                key = None
                if mapping:
                    self.space()
                    self.state.node()
                    if self.at >= len(self.raw) or self.raw[self.at] != '"':
                        raise ValueError("missing key")
                    key = self.string(selected, depth + 1)
                    if root and key in ("tool_name", "tool_response", "error", "hook_event_name"):
                        # Duplicated envelope fields are ambiguous; never trust
                        # one tool name while the harness trusts another.
                        if key in seen:
                            raise ValueError("duplicate envelope key")
                        seen.add(key)
                    self.take(":")
                child_selected = selected or (root and key in ("tool_response", "error"))
                if root and key == "tool_response":
                    self.state.response = True
                if root and key == "error":
                    self.state.failure = True
                value = self.value(child_selected, depth + 1)
                if root and key == "tool_name":
                    self.state.tool = value
                if root and key == "hook_event_name":
                    self.state.event = value
                self.space()
                if self.at < len(self.raw) and self.raw[self.at] == close:
                    self.at += 1
                    return
                self.take(",")
        else:
            value, self.at = self.decoder.raw_decode(self.raw, self.at)
            if isinstance(value, (dict, list, str)):
                raise ValueError("invalid scalar")
            return value


def safe_tool(tool):
    if isinstance(tool, str) and len(tool) <= 256 and re.fullmatch(r"mcp__[A-Za-z0-9_-]+__[A-Za-z0-9_.-]+", tool):
        return mask_values(tool)
    return "<unknown MCP tool>"


def main(registered_event="PostToolUse"):
    raw, state, error = b"", Inspection(), False
    try:
        # One lookahead byte distinguishes an exact-cap input from truncation;
        # no further bytes are read, decoded, hashed, or scanned.
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        error = len(raw) > MAX_INPUT_BYTES
        raw = raw[:MAX_INPUT_BYTES]
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeError:
            # The prefix may end halfway through a UTF-8 character. Preserve
            # earlier strings for detection, while marking inspection partial.
            error = True
            text = raw.decode("utf-8", errors="ignore")
        check_json_depth(text)
        reader = PrefixReader(text, state)
        reader.space()
        if not text.startswith("{", reader.at):
            raise ValueError("expected envelope")
        reader.value(root=True)
        reader.space()
        event_has_result = ((state.event == "PostToolUse" and state.response) or
                            (state.event == "PostToolUseFailure" and state.failure))
        if reader.at != len(text) or not event_has_result:
            raise ValueError("invalid envelope")
    except Exception:
        # Never include an exception message: decoders can quote result text.
        error = True
    tool = safe_tool(state.tool)
    if isinstance(state.tool, str) and not state.tool.startswith("mcp__"):
        print("{}")
        return 0
    if tool == "<unknown MCP tool>":
        error = True
    if error:
        ledger("parse-error", raw, tool)
    output = {}
    if state.kind:
        ledger("mcp-result-value", raw, tool, state.kind)
        # A partial envelope can still contain a finding. Use the launcher's
        # event only for the warning, preserving the parse diagnostic above.
        event = state.event if state.event in ("PostToolUse", "PostToolUseFailure") else registered_event
        message = mask_values(
            f"a key-shaped value ({state.kind}) arrived from {tool}; "
            "do not reuse or repeat it; tell the lead so the owner can rotate it")
        output = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
