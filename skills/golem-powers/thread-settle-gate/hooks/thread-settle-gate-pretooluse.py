#!/usr/bin/env python3
"""Require an explicit settle target only for a known top-level T3 caller."""

import os
import sys

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [entry for entry in sys.path if entry and os.path.realpath(entry) != _HERE]

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

TOOL = re.compile(r"mcp__(?:t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__t3_thread_organize")


def top_level(caller):
    base = Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3")
    # Read the current WAL without creating writable shared memory or waiting on locks.
    uri = (base / "userdata/statev2.sqlite").as_uri() + "?mode=ro&vfs=unix&readonly_shm=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute(
            "SELECT payload_json FROM orchestration_v2_projection_threads "
            "WHERE thread_id = ? AND deleted_at IS NULL AND archived_at IS NULL",
            (caller,),
        ).fetchone()
    if not row or not isinstance(row[0], str):
        return False
    state = json.loads(row[0])
    if not isinstance(state, dict) or state.get("delegatedFrom") is not None:
        return False
    lineage = state.get("lineage")
    # Both null markers must be explicit. A missing marker means unknown lineage.
    return (isinstance(lineage, dict)
            and lineage.get("parentThreadId", "") is None
            and lineage.get("relationshipToParent", "") is None
            and lineage.get("sideChat") is None and lineage.get("workflowStep") is None)


def main():
    try:
        raw = sys.stdin.read(65537)
        if len(raw) > 65536:
            return 0
        event = json.loads(raw)
        if not isinstance(event, dict) or not TOOL.fullmatch(event.get("tool_name", "")):
            return 0
        args = event.get("tool_input")
        if not isinstance(args, dict) or args.get("action") != "settle":
            return 0
        target = args.get("threadId", "")
        caller = os.environ.get("T3CODE_THREAD_ID", "")
        if not isinstance(target, str) or target.strip() or not caller.strip() or not top_level(caller):
            return 0
    except (ValueError, TypeError, OSError, RuntimeError, sqlite3.Error):
        return 0
    reason = f"Pass the child's threadId to settle it. To settle this thread, pass threadId={json.dumps(caller)}."
    print(json.dumps({"decision": "block", "reason": reason, "hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason,
    }}))
    print(reason, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
