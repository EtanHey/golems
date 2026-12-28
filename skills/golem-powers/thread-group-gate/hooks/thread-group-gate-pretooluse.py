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
# The repo groups ship with the release beside the skills tree:
# <root>/skills/golem-powers/thread-group-gate/hooks -> <root>/standards.
GROUPS_FILE = Path(_HERE).parents[3] / "standards" / "thread-groups.json"
GROUPS_UNREADABLE = "The repo group list (standards/thread-groups.json) cannot be read. Ask the skills lead."
REMOTE = ("Another Mac's threads cannot be read here, so its worker state, repo and thread titles were not "
          "checked. Only an exact id and name from standards/thread-groups.json can be used there.")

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


def repo_groups():
    """Entries of standards/thread-groups.json keyed by repo, or None when unreadable."""
    try:
        with open(GROUPS_FILE, "rb") as handle:
            raw = handle.read(64 * 1024 + 1)
        data = json.loads(raw) if len(raw) <= 64 * 1024 else None
    except (OSError, ValueError, RecursionError):
        return None
    # type() is int: JSON true and 1.0 also compare equal to 1.
    entries = data.get("groups") if isinstance(data, dict) and type(data.get("schema")) is int \
        and data["schema"] == 1 else None
    if not isinstance(entries, list):
        return None
    groups = {}
    for entry in entries:
        if not (isinstance(entry, dict) and isinstance(entry.get("icon"), dict)
                and all(normalized(entry.get(key)) for key in ("repo", "id", "name"))):
            return None
        groups[normalized(entry["repo"])] = entry
    return groups if len(groups) == len(entries) else None


def same_group(entry, group):
    return entry is not None and (entry["id"], entry["name"]) == (group.get("id"), group.get("name"))


def repo_group(db, thread_id, groups):
    """The entry for the repo of this thread's T3 project; UNKNOWN when the project is unreadable."""
    row = db.execute(
        f"SELECT p.workspace_root FROM {THREADS} AS t JOIN projection_projects AS p"
        " ON p.project_id = t.project_id WHERE t.thread_id = ? AND p.deleted_at IS NULL",
        (thread_id,),
    ).fetchone()
    if not row or not normalized(row[0]):
        return UNKNOWN
    root = row[0].strip().replace("\\", "/").split("/.worktrees/")[0].rstrip("/")
    parts = root.rsplit("/", 4)
    if parts[-4:-2] == [".t3", "worktrees"] and all(p not in ("", ".", "..") for p in parts[-2:]):
        return groups.get(normalized(parts[-2]))
    return groups.get(normalized(parts[-1]))


def grouping_reason(db, target, group, groups):
    title, state = thread(db, target)
    reason = ineligible(title, state)
    if reason:
        return reason
    name = normalized(group["name"])
    exact = any(same_group(entry, group) for entry in groups.values())
    if not exact and any(name == normalized(title) for (title,) in db.execute(
            f"SELECT title FROM {THREADS} WHERE deleted_at IS NULL")):
        return "The group name matches a thread title. Use the domain name."
    workers = dict(db.execute(ACTIVE_WORKERS))
    lead_title, lead_state = None, None
    if target in workers and target not in workers.values():
        # A thread that counts only as a worker needs a readable launcher (orc, owner and settled
        # ones are readable); a lead needs none.
        lead_title, lead_state = thread(db, workers[target])
        if not isinstance(lead_state, dict):
            return UNKNOWN
    if target in workers.values() or target in workers:
        own = repo_group(db, target, groups)
        if own == UNKNOWN:
            return UNKNOWN
        if own is not None:
            if same_group(own, group):
                return None
            return (f"This thread's repo has its own group: id {own['id']}, name {own['name']}"
                    " (standards/thread-groups.json). Use that one.")
    if target in workers.values():
        return None
    if target in workers:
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
    groups = repo_groups()
    if groups is None:
        return GROUPS_UNREADABLE
    group = tool_input.get("group")
    if "environmentId" in tool_input:
        if not normalized(tool_input["environmentId"]):
            return UNKNOWN
        exact = (tool_input.get("action") == "group" and isinstance(group, dict)
                 and any(same_group(entry, group) for entry in groups.values()))
        return None if exact else REMOTE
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
        return grouping_reason(db, target, group, groups)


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
