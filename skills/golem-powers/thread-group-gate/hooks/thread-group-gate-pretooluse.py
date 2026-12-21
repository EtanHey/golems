#!/usr/bin/env python3
"""Keep explicit T3 thread grouping tied to locally verifiable worker activity."""

import os
import sys

# Direct invocations also keep the hook directory behind the standard library.
_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [entry for entry in sys.path if entry and os.path.realpath(entry) != _HERE]

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

TOOL = re.compile(r"mcp__(?:t3_code|t3-code|t3_code_direct|t3-code-direct|t3code)__t3_thread_group")
PROTECTED_SEAT = re.compile(r"^(orc|triage|coach)(?:\b|_)")
UNKNOWN = "Grouping is only for a lead with a running top-level worker or one awaiting review. If that is true here, ask the skills lead."
THREADS = "orchestration_v2_projection_threads"

# t3_thread_launch gives the thread and its initial message the same ID and
# records the local caller as senderThreadId. A later send is not launch
# evidence. Delegates, forks, side chats and linked launches are excluded.
# Keep threads first so SQLite does a primary-key lookup for each launch
# message instead of scanning the partial index of all user-role messages.
ACTIVE_WORKERS = """
    SELECT t.thread_id, json_extract(m.payload_json, '$.senderThreadId')
    FROM orchestration_v2_projection_threads AS t
    CROSS JOIN orchestration_v2_projection_messages AS m
      ON m.message_id = t.thread_id AND m.thread_id = t.thread_id
    WHERE t.deleted_at IS NULL AND t.archived_at IS NULL
      AND json_extract(t.payload_json, '$.createdBy') = 'agent'
      AND json_extract(t.payload_json, '$.creationSource') = 'mcp'
      AND json_type(t.payload_json, '$.lineage.parentThreadId') = 'null'
      AND json_type(t.payload_json, '$.lineage.relationshipToParent') = 'null'
      AND json_extract(t.payload_json, '$.lineage.sideChat') IS NULL
      AND json_extract(t.payload_json, '$.lineage.workflowStep') IS NULL
      AND json_extract(t.payload_json, '$.delegatedFrom') IS NULL
      AND json_extract(t.payload_json, '$.settledAt') IS NULL
      AND json_extract(t.payload_json, '$.settledOverride') IS NOT 'settled'
      AND json_extract(t.payload_json, '$.handoff.state') IS NOT 'departed'
      AND m.role = 'user'
      AND json_extract(m.payload_json, '$.createdBy') = 'agent'
      AND json_extract(m.payload_json, '$.creationSource') = 'mcp'
      AND json_extract(m.payload_json, '$.linkedSender') IS NULL
      AND json_type(m.payload_json, '$.senderThreadId') = 'text'
      AND json_extract(m.payload_json, '$.senderThreadId') <> t.thread_id
      AND (
        EXISTS (
          SELECT 1 FROM orchestration_v2_projection_runs AS r
          WHERE r.thread_id = t.thread_id AND r.status = 'running' AND r.completed_at IS NULL
        ) OR (
          EXISTS (
            SELECT 1 FROM json_each(t.payload_json, '$.pullRequests') AS pr
            WHERE json_extract(pr.value, '$.snapshot.state') = 'open'
              AND json_extract(pr.value, '$.source') IS NOT 'stack-dismissed'
          ) AND (
            SELECT r.completed_at IS NOT NULL FROM orchestration_v2_projection_runs AS r
            WHERE r.thread_id = t.thread_id ORDER BY r.ordinal DESC LIMIT 1
          )
        )
      )
"""


def normalized(value):
    return value.strip().casefold() if isinstance(value, str) else ""


def thread(db, thread_id):
    row = db.execute(
        f"SELECT title, payload_json FROM {THREADS}"
        " WHERE thread_id = ? AND deleted_at IS NULL AND archived_at IS NULL",
        (thread_id,),
    ).fetchone()
    return (row[0], json.loads(row[1])) if row and row[1] is not None else (None, None)


def ineligible(title, state):
    if not normalized(title) or not isinstance(state, dict):
        return UNKNOWN
    if PROTECTED_SEAT.match(normalized(title)):
        return "Keep orc, triage and coach ungrouped."
    lineage = state.get("lineage")
    if not isinstance(lineage, dict) or not {"parentThreadId", "relationshipToParent"} <= lineage.keys():
        return UNKNOWN
    if (state.get("createdBy") != "agent" or state.get("delegatedFrom") is not None
            or lineage["parentThreadId"] is not None or lineage["relationshipToParent"] is not None
            or lineage.get("sideChat") or lineage.get("workflowStep")):
        return "Keep owner threads and nested delegates ungrouped."
    if (state.get("settledAt") is not None or state.get("settledOverride") == "settled"
            or (state.get("handoff") or {}).get("state") == "departed"):
        return UNKNOWN
    return None


def grouping_reason(db, target, group):
    title, state = thread(db, target)
    reason = ineligible(title, state)
    if reason:
        return reason
    name = normalized(group["name"])
    if any(name == normalized(title) for (title,) in db.execute(
            f"SELECT title FROM {THREADS} WHERE deleted_at IS NULL")):
        return "The group name matches a thread title. Use the domain name."
    workers = dict(db.execute(ACTIVE_WORKERS))
    if target in workers.values():
        return None
    if target in workers:
        lead_title, lead_state = thread(db, workers[target])
        if not ineligible(lead_title, lead_state):
            lead_group = lead_state.get("group")
            if isinstance(lead_group, dict) and (lead_group.get("id"), lead_group.get("name")) == (
                    group["id"], group["name"]):
                return None
    return UNKNOWN


def check(tool_input):
    if not isinstance(tool_input, dict):
        return UNKNOWN
    if tool_input.get("action") == "ungroup":
        return None
    if "environmentId" in tool_input:
        return "The linked environment's thread titles and worker state cannot be verified locally. Ask the skills lead."
    group = tool_input.get("group")
    caller = os.environ.get("T3CODE_THREAD_ID")
    target = tool_input.get("threadId", caller)
    if (tool_input.get("action") != "group" or not isinstance(group, dict)
            or not normalized(group.get("name")) or not normalized(group.get("id"))
            or not normalized(caller) or not normalized(target)):
        return UNKNOWN

    base = Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3")
    path = base / "userdata" / "statev2.sqlite"
    # Read current WAL state, with read-only shared memory on SQLite's Unix
    # VFS. immutable=1 would silently miss changes still in the WAL.
    uri = path.as_uri() + "?mode=ro&vfs=unix&readonly_shm=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if not thread(db, caller)[0]:
            return UNKNOWN
        return grouping_reason(db, target, group)


def main():
    try:
        raw = sys.stdin.read(64 * 1024 + 1)
        event = json.loads(raw) if len(raw) <= 64 * 1024 else None
        if not isinstance(event, dict) or not isinstance(event.get("tool_name"), str):
            reason = UNKNOWN
        elif not TOOL.fullmatch(event["tool_name"]):
            return 0
        else:
            reason = check(event.get("tool_input"))
    except (ValueError, OSError, sqlite3.Error, AttributeError):
        reason = UNKNOWN
    if reason is None:
        return 0
    message = f"Blocked by the T3 thread grouping rule. {reason}"
    print(json.dumps({"decision": "block", "reason": message, "hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": message,
    }}))
    print(message, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
