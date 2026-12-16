"""Rebuild a selected Codex stream in memory, retaining native event order.

The selector counts condense.events rows. Completed actions without a matching
call add two rows to the view, never to that independent selection check.
"""
from collections import Counter
from contextlib import closing
import json
import re

import condense
import domain_source
from view_pack import encode, label


def require(ok):
    if not ok:
        raise ValueError("invalid projection")


def action_key(tool, body):
    if tool in ("exec", "exec_command", "shell", "shell_command"):
        kind, field = "command_execution", "command"
    elif tool == "apply_patch":
        kind, field = "file_change", "patch"
    else:
        return None
    try:
        obj = json.loads(body)
    except ValueError:
        obj = body
    if isinstance(obj, dict):
        obj = obj.get(field, obj.get("cmd") if field == "command" else None)
    if isinstance(obj, (str, list)) and obj:
        return kind, encode(obj)


def completed_action(item):
    if item["type"] == "CommandExecution":
        cmd = item["command"]
        require(label(cmd) or isinstance(cmd, list) and cmd and all(map(label, cmd)))
        require(isinstance(item["aggregated_output"], str) and type(item["exit_code"]) is int)
        return "command_execution", cmd, {k: item[k] for k in ("aggregated_output", "exit_code")}
    require(item["type"] == "FileChange" and isinstance(item["changes"], (list, dict)) and item["changes"])
    result = {k: item[k] for k in ("stdout", "stderr", "status")}
    require(all(isinstance(v, str) for v in result.values()))
    if "exit_code" in item:
        result["exit_code"] = item["exit_code"]
    return "file_change", item["changes"], result


def check_content(obj):
    require(isinstance(obj, dict) and not any(obj.get(k) for k in (
        "compacted", "truncated", "redacted", "refused", "refusal", "images", "local_images", "attachments")))


SETTING_FIELDS = {
    "type", "thread_id", "turn_id", "root_turn_id", "session_id", "response_id",
    "model", "model_provider_id", "service_tier", "approvals_reviewer",
    "requested_approvals_reviewer", "reasoning_effort", "reasoning_summary",
    "personality", "mode", "timestamp", "created_at", "updated_at",
}


def check_settings(value, settings, key=None):
    """Only exclude known metadata strings and explicit harness fields."""
    if isinstance(value, dict):
        for name, nested in value.items():
            check_settings(nested, settings, name)
    elif isinstance(value, list):
        if settings and key == "runtime_workspace_roots":
            require(all(label(root) and re.fullmatch(r"/[A-Za-z0-9_./:+-]{0,255}", root) for root in value))
        else:
            for nested in value:
                check_settings(nested, settings)
    elif isinstance(value, str):
        if settings and key in ("cwd", "developer_instructions"):
            return
        require(key in SETTING_FIELDS and re.fullmatch(r"[A-Za-z0-9_./:+-]{1,256}", value))


def project(unit, wanted):
    state = condense.DiskState(":memory:")
    with closing(state.db):
        return _project(unit, wanted, state)


def _project(unit, wanted, state):
    events, turns, calls, completed = [], {}, {}, set()
    messages, mirrors, actions, kinds = Counter(), Counter(), Counter(), Counter()
    current = None
    body_bytes = 0
    identities = []
    for n, (raw, record) in enumerate(domain_source.decoded_records(unit["copies"][0]), 1):
        require(b"data:image/" not in raw and b"data:audio/" not in raw)
        p = record["payload"]
        check_content(record)
        check_content(p)
        channel, tag = record["type"], p.get("type")
        pair = channel, tag
        if pair == ("session_meta", None):
            sid = p.get("id") or p["session_id"]
            require(label(sid))
            identities.append(condense.native_key("codex", sid))
            continue
        if pair in (("turn_context", None), ("event_msg", "task_started")):
            current = p["turn_id"]
            require(label(current))
            continue
        if pair in (("event_msg", "task_complete"), ("event_msg", "token_count"),
                    ("event_msg", "agent_reasoning"), ("event_msg", "agent_reasoning_raw_content"),
                    ("response_item", "reasoning")):
            continue
        if pair in (("event_msg", "thread_settings_applied"),
                    ("event_msg", "token_usage_record"), ("token_usage_record", None)):
            check_settings(p, tag == "thread_settings_applied")
            continue
        if pair in (("response_item", "additional_tools"), ("world_state", None),
                    ("response_item", "world_state")):
            require(p.get("role") != "user" and not p.keys() & {"call_id", "text", "message", "content"})
            continue
        if pair == ("response_item", "message"):
            if p["role"] in ("system", "developer"):
                continue
            content = p["content"]
            if isinstance(content, list):
                for block in content:
                    check_content(block)
                    require(block["type"] in ("input_text", "output_text", "text")
                            and isinstance(block["text"], str))
            else:
                require(isinstance(content, str))
        if channel == "response_item" and tag in ("custom_tool_call", "function_call"):
            require(isinstance(p.get("arguments", p.get("input")), (str, list, dict)))
        if channel == "response_item" and tag in ("custom_tool_call_output", "function_call_output"):
            require(isinstance(p["output"], (str, list, dict)))
        turn = p.get("turn_id") or current
        require(label(turn))
        rows = list(condense.events(record, "codex", state))
        if pair == ("event_msg", "item_completed"):
            item = p["item"]
            check_content(item)
            if item["type"] == "Reasoning":
                continue
            if item["type"] in ("UserMessage", "AgentMessage"):
                parts = item["content"]
                require(isinstance(parts, list) and parts and all(isinstance(b, dict)
                        and isinstance(b["text"], str) and not b.keys() - {"type", "text", "text_elements"}
                        for b in parts))
                role = "owner" if item["type"] == "UserMessage" else "agent"
                mirrors[turn, role, condense.text(parts)] += 1
                continue
            ident = ("item", item["id"])
            require(label(item["id"]) and ident not in completed)
            completed.add(ident)
            tool, request, result = completed_action(item)
            key = turn, tool, encode(request)
            if actions[key]:
                actions[key] -= 1
                continue
            text = request if isinstance(request, str) else encode(request).decode()
            rows = [("tool_call", tool, text, item, ident),
                    ("tool_result", tool, encode(result).decode(), item, ident)]
        else:
            require(len(rows) == 1)
            kind, tool, body, _, ident = rows[0]
            kinds[kind] += 1
            body_bytes += len(body.encode())
            if kind in ("owner", "agent"):
                messages[turn, kind, body] += 1
            if kind == "tool_call":
                key = action_key(tool, body)
                if key:
                    actions[turn, *key] += 1

        tid = turns.setdefault(turn, f"t{len(turns) + 1}")
        for kind, tool, body, _, ident in rows:
            view_kind, role, actor, delivery = {
                "owner": ("ask", "user", "unknown", "mixed"),
                "agent": ("outcome", "assistant", "agent", "direct"),
                "tool_call": ("call", "assistant", "agent", "direct"),
                "tool_result": ("result", "tool", "tool", "direct"),
            }[kind]
            i = len(events) + 1
            event = dict(row=i, id=f"e{i}", text=body, kind=view_kind, role=role, turn_id=tid,
                         native_line=n, channel=channel, provenance=dict(actor=actor, delivery=delivery))
            if view_kind == "ask" and events:
                prev = events[-1]
                if (prev["kind"] == "ask" and prev["turn_id"] == tid and prev["text"] == body
                        and prev["channel"] != channel):
                    event.update(kind="echo", echo_of=prev["id"])
            if view_kind in ("call", "result"):
                require((label(ident) or isinstance(ident, tuple)) and label(tool))
                if view_kind == "call":
                    require(ident not in calls)
                    calls[ident] = (f"c{len(calls) + 1}", tool)
                call, name = calls[ident]
                require(name == tool)
                event.update(call_id=call, tool=tool)
            events.append(event)

    # view_pack.expected also rejects duplicate or out-of-order results.
    require(identities == [unit["unit_id"]] and events and not (mirrors - messages))
    require(sum(e["kind"] == "result" for e in events) == len(calls))
    require(n == wanted["records"] and sum(kinds.values()) == wanted["events"]
            and dict(kinds) == wanted["kinds"] and body_bytes == wanted["body_bytes"])
    return dict(stream=wanted["unit"], revision="masked-v1", first=1, last=len(events),
                last_complete=events[-1]["id"], events=events)
