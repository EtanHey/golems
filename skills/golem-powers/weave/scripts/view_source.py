#!/usr/bin/env python3
"""Project one selected domain session into a private, gated view_pack source.

SESSION is one single-copy domain inventory unit or one selected session
from the corpus manifest. Supply an opaque stream label and a trusted gate. Native
files are opened only by domain_source. No prompts or paths go to stdout.
"""
import argparse
from collections import Counter
from contextlib import closing
from itertools import count
import json
from pathlib import Path
import re
import stat
import sys
import tempfile

import condense
import domain_source
import privacy_gate
import view_pack


class Deferred(ValueError):
    """A fixed, content-free reason for withholding the entire unit."""


ROLES = {
    "owner": ("ask", "user", "unknown"),
    "agent": ("outcome", "assistant", "agent"),
    "error": ("outcome", "system", "system"),
    "tool_call": ("call", "assistant", "agent"),
    "web_search": ("call", "assistant", "agent"),
    "tool_result": ("result", "tool", "tool"),
}

EXEC_TOOLS = {"exec", "exec_command", "shell", "shell_command"}
LIFECYCLE = {
    ("session_meta", None), ("turn_context", None), ("event_msg", "task_started"),
    ("event_msg", "task_complete"), ("event_msg", "token_count"),
}
SETTING_KEYS = {
    "type", "thread_id", "turn_id", "root_turn_id", "session_id", "response_id",
    "model", "model_provider_id", "service_tier", "approvals_reviewer",
    "requested_approvals_reviewer", "reasoning_effort", "reasoning_summary",
    "personality", "mode", "timestamp", "created_at", "updated_at",
}


def check_settings(value, settings=False, key=None):
    """Validate nested settings/usage and count excluded fields, not containers."""
    if isinstance(value, dict):
        return sum(check_settings(child, settings, name) for name, child in value.items())
    if isinstance(value, list):
        if settings and key == "runtime_workspace_roots":
            if not all(isinstance(root, str) and root.startswith("/") and len(root) <= 256
                       and re.fullmatch(r"[A-Za-z0-9_./:+-]+", root) for root in value):
                raise Deferred("unprojected_record")
            return len(value)
        return sum(check_settings(child, settings) for child in value)
    if isinstance(value, str):
        if settings and key in ("cwd", "developer_instructions"):
            return 1
        if key not in SETTING_KEYS or len(value) > 256 or not re.fullmatch(r"[A-Za-z0-9_./:+-]+", value):
            raise Deferred("unprojected_record")
    return 0


def check_span(span):
    if (span.get("type") == "refusal" or span.get("refused") or span.get("refusal")
            or span.get("stop_reason") == "refusal"):
        raise Deferred("refused_span")
    if (span.get("type") in ("redacted_thinking", "redacted") or span.get("redacted")
            or span.get("needs_redaction")):
        raise Deferred("redaction_required")
    if (span.get("truncated") or span.get("compacted")
            or span.get("type") in ("compaction", "compacted", "context_compacted")):
        raise Deferred("incomplete_span")
    if (span.get("type") in ("image", "input_image", "audio", "input_audio")
            or any(span.get(key) for key in ("images", "local_images", "attachments"))):
        raise Deferred("media")


def spans(record, provider):
    """Feed individual content blocks to events in native order.

    The condenser normally joins user blocks and moves them past tool
    results. That loses paste boundaries and the order of mixed messages.
    """
    check_span(record)
    if provider == "claude" and (
            (record.get("type") == "system" and record.get("subtype") == "compact_boundary")
            or (record.get("type") == "user" and record.get("isCompactSummary") is True)):
        raise Deferred("incomplete_span")
    key = "message" if provider == "claude" else "payload"
    message = condense.obj(record.get(key))
    check_span(message)
    is_message = (record.get("type") in ("user", "assistant") if provider == "claude"
                  else record.get("type") == "response_item" and message.get("type") == "message"
                  and message.get("role") in ("assistant", "user"))
    blocks = message.get("content")
    # A withheld block defers the entire unit, even in an envelope that
    # condense.events would skip (for example, a developer message).
    if isinstance(blocks, list):
        for block in blocks:
            check_span(block)
    if not is_message:
        yield record, record if provider == "claude" else message, False
        return
    if isinstance(blocks, str):
        yield record, message, True
        return
    if not isinstance(blocks, list) or not blocks:
        raise Deferred("incomplete_span")
    for block in blocks:
        if provider == "codex" and (block.get("type") not in ("input_text", "output_text", "text")
                                    or not isinstance(block.get("text"), str)):
            raise Deferred("incomplete_span")
    # Preserve the Codex message projection unless there is a known paste
    # boundary. Multiple unmarked blocks alone do not establish provenance.
    if provider == "codex" and not any(b.get("pasted") is True for b in blocks):
        yield record, message, True
        return
    for block in blocks:
        if (provider == "claude" and record["type"] == "assistant"
                and block.get("type") == "thinking" and block.get("thinking") == ""
                and not block.get("text") and block.get("signature")):
            continue
        yield {**record, key: dict(message, content=[block])}, block, True


def message_text(item):
    content = item.get("content", item.get("text"))
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or not content:
        raise Deferred("unmatched_mirror")
    for part in content:
        if not isinstance(part, dict):
            raise Deferred("unmatched_mirror")
        check_span(part)
        if (not isinstance(part.get("text"), str)
                or set(part) - {"type", "text", "text_elements"}):
            raise Deferred("unmatched_mirror")
    return "\n".join(part["text"] for part in content)


def action_bodies(item):
    """Validate the complete native action even if it may be a mirror."""
    if item["type"] == "CommandExecution":
        request = item.get("command")
        argv = isinstance(request, list) and all(isinstance(arg, str) for arg in request)
        if (not request or not (isinstance(request, str) or argv)
                or not isinstance(item.get("aggregated_output"), str) or type(item.get("exit_code")) is not int):
            raise Deferred("unprojected_record")
        result = dict(aggregated_output=item["aggregated_output"], exit_code=item["exit_code"])
        return "command_execution", request, view_pack.encode(result).decode()
    changes = item.get("changes")
    fields = ("stdout", "stderr", "status")
    if (not isinstance(changes, (list, dict)) or not changes
            or not all(isinstance(item.get(key), str) for key in fields)):
        raise Deferred("unprojected_record")
    result = {key: item[key] for key in fields}
    if "exit_code" in item:
        result["exit_code"] = item["exit_code"]
    return "file_change", changes, view_pack.encode(result).decode()


class Projection:
    """Per-unit mirror evidence and content-free omission receipt."""

    def __init__(self):
        self.messages = Counter()
        self.pending = Counter()
        self.actions = Counter()
        self.declared = {}
        self.item_ids = set()
        self.zero_rows = Counter()
        self.excluded_reasoning = self.excluded_reasoning_text = self.excluded_harness = 0
        self.excluded_records = 0

    def exclude_reasoning(self, kind, block):
        summary = block.get("summary")
        for parts in (summary, block.get("content")):
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, dict):
                        check_span(part)
        self.excluded_reasoning += 1
        if kind == "reasoning" and (summary or block.get("content") or block.get("text")):
            self.excluded_reasoning_text += 1
        self.excluded_records += 1
        self.zero_rows[kind] += 1

    def exclude_harness(self, kind, fields=1):
        self.excluded_harness += fields
        self.excluded_records += 1
        self.zero_rows[kind] += 1

    def receipt(self, total, emitted):
        if self.pending - self.messages:
            raise Deferred("unmatched_mirror")
        for (_, role, _), n in self.pending.items():
            self.zero_rows["UserMessage" if role == "user" else "AgentMessage"] += n
        omitted = sum(self.zero_rows.values())
        if emitted + omitted != total:
            raise Deferred("record_balance")
        balance = dict(total=total, emitted=emitted, zero_rows=omitted - self.excluded_records,
                       excluded=self.excluded_records)
        return dict(zero_rows=dict(self.zero_rows), record_balance=balance,
                    excluded_reasoning=self.excluded_reasoning, excluded_reasoning_text=self.excluded_reasoning_text,
                    excluded_harness=self.excluded_harness)

    def remember_call(self, turn, ident, tool, block):
        if ident in self.declared:
            raise Deferred("invalid_link")
        self.declared[ident] = tool
        if tool not in EXEC_TOOLS and tool != "apply_patch":
            return
        args = block.get("arguments", block.get("input"))
        if isinstance(args, str):
            try:
                args = json.loads(args, object_pairs_hook=view_pack.unique_object)
            except json.JSONDecodeError:
                pass  # Custom calls can carry a raw patch or command.
        change = tool == "apply_patch"
        if isinstance(args, dict):
            args = args.get("patch") if change else args.get("command", args.get("cmd"))
        if isinstance(args, (str, list)) and args:
            family = "file_change" if change else "command_execution"
            self.actions[turn, family, view_pack.encode(args)] += 1

    def notification(self, kind, ident):
        family, _, suffix = kind.rpartition("_")
        tool = self.declared.get(ident) if view_pack.label(ident) else None
        if suffix not in ("begin", "end") or not tool or not (
                (family == "exec_command" and tool in EXEC_TOOLS)
                or (family == "patch_apply" and tool == "apply_patch")
                or (family == "web_search" and tool == "web_search")
                or (family == "mcp_tool_call" and (tool == "mcp_tool_call" or tool.startswith("mcp__")))):
            raise Deferred("unprojected_record")
        self.zero_rows[kind] += 1

    def completed(self, turn, item):
        check_span(item)
        kind = item.get("type")
        if kind == "Reasoning":
            self.exclude_reasoning(kind, item)
            return
        if kind in ("UserMessage", "AgentMessage"):
            role = "user" if kind == "UserMessage" else "assistant"
            if not view_pack.label(turn):
                raise Deferred("unmatched_mirror")
            self.pending[turn, role, message_text(item)] += 1
            return
        if kind in ("CommandExecution", "FileChange"):
            tool, request, result = action_bodies(item)
            ident = item.get("id")
            if not view_pack.label(ident) or ident in self.item_ids:
                raise Deferred("invalid_link")
            self.item_ids.add(ident)
            encoded = view_pack.encode(request)
            key = (turn, tool, encoded)
            if not self.actions[key]:
                body = request if isinstance(request, str) else encoded.decode()
                yield "tool_call", tool, body, item, ident
                yield "tool_result", tool, result, item, ident
                return
            self.actions[key] -= 1
        else:
            raise Deferred("unprojected_record")
        self.zero_rows[kind] += 1


def other_events(record, provider, block, turn, mirrors):
    """Account for every non-message record the condenser did not project."""
    channel = record.get("type")
    if provider == "claude":
        if channel in ("summary", "file-history-snapshot") or (
                channel == "system" and record.get("subtype") != "error"):
            mirrors.zero_rows[channel] += 1
            return
        if channel == "attachment":
            attachment = condense.obj(record.get("attachment"))
            check_span(attachment)
            prompt = attachment.get("prompt")
            if view_pack.label(prompt):
                yield "owner", None, prompt, {}, None
                return
        raise Deferred("unprojected_record")

    kind = block.get("type")
    pair = (channel, kind)
    if pair in LIFECYCLE:
        mirrors.zero_rows[kind or channel] += 1
        return
    if pair == ("response_item", "message") and block.get("role") in ("system", "developer"):
        mirrors.exclude_harness(block["role"])
        return
    if pair in (("response_item", "additional_tools"), ("response_item", "world_state"), ("world_state", None)):
        if block.get("role") == "user" or any(k in block for k in ("call_id", "message", "text")):
            raise Deferred("unprojected_record")
        mirrors.exclude_harness(kind or channel)
        return
    if pair in (("event_msg", "thread_settings_applied"), ("event_msg", "token_usage_record"),
                ("token_usage_record", None)):
        mirrors.exclude_harness(kind or channel, check_settings(block, kind == "thread_settings_applied"))
        return
    if pair in (("response_item", "reasoning"), ("event_msg", "agent_reasoning"),
                ("event_msg", "agent_reasoning_raw_content")):
        mirrors.exclude_reasoning(kind, block)
        return
    if channel == "event_msg" and kind == "item_completed":
        yield from mirrors.completed(turn, condense.obj(block.get("item")))
        return
    if channel == "response_item" and kind == "web_search_call":
        action = condense.obj(block.get("action"))
        check_span(action)
        query = action.get("query")
        if view_pack.label(query):
            if block.get("status") not in (None, "completed"):
                raise Deferred("open_call")
            yield "web_search", "web_search", query, block, None
            return
    if channel == "event_msg" and isinstance(kind, str):
        mirrors.notification(kind, block.get("call_id"))
        return
    raise Deferred("unprojected_record")


def tool_text(tag, block, body):
    # condense.text flattens lists and extracts a single "text" field from
    # objects. That can discard other arguments or structured result fields.
    if tag == "tool_call":
        value = block.get("arguments", block.get("input"))
    else:
        value = block.get("output", block.get("content"))
        if isinstance(value, dict):
            check_span(value)
        elif isinstance(value, list):
            for part in value:
                if isinstance(part, dict):
                    check_span(part)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return body


def native_events(record, provider, state, turn, mirrors):
    saw_part = False
    for part, block, is_message in spans(record, provider):
        saw_part = True
        projected = list(condense.events(part, provider, state))
        if not projected:
            if is_message:
                raise Deferred("incomplete_span")
            projected = other_events(part, provider, block, turn, mirrors)
            # Only message blocks can establish a paste boundary.
            block = {}
        for tag, tool, body, _, call in projected:
            if provider == "codex" and tag == "error":
                raise Deferred("unsupported_event")
            if tag in ("tool_call", "tool_result"):
                body = tool_text(tag, block, body)
            if "data:image/" in body or "data:audio/" in body:
                raise Deferred("media")
            yield tag, tool, body, block, call
    if not saw_part:  # Claude message containing only signed empty thinking blocks.
        mirrors.zero_rows["thinking"] += 1


def selection(session):
    if not session["copies"] or session.get("uncertainty"):
        raise Deferred("invalid_source")
    if "source" in session:
        if not view_pack.label(session["source_id"]):
            raise Deferred("invalid_source")
        selected = domain_source.session_copy(session)
        provider, unit_id = session["source"], session["label"]
    else:
        selected, = session["copies"]
        provider, unit_id = session["provider"], session["unit_id"]
    if selected.get("uncertainty") or provider not in ("codex", "claude") or not view_pack.label(unit_id):
        raise Deferred("invalid_source")
    return provider, unit_id, selected


def call_fields(kind, call, tool, calls, returned, ids, *, from_item):
    if not view_pack.label(call) or not view_pack.label(tool):
        raise Deferred("invalid_link")
    # Prefix both namespaces so a native call named "item:x" cannot collide.
    call = ("item:" if from_item else "call:") + call
    if kind == "call":
        if call in calls:
            raise Deferred("invalid_link")
        calls[call] = (f"c{next(ids)}", tool)
    else:
        if call not in calls or call in returned or calls[call][1] != tool:
            raise Deferred("invalid_link")
        returned.add(call)
    return dict(call_id=calls[call][0], tool=tool)


def _project(session):
    provider, unit_id, selected = selection(session)
    state = condense.DiskState(":memory:")
    events, turns, calls, returned = [], {}, {}, set()
    call_ids = count(1)
    mirrors = Projection()
    line = emitted = 0
    current_turn = None
    identified = False
    with closing(state.db):
        for line, raw in enumerate(domain_source.decoded_lines(selected), 1):
            if b"data:image/" in raw or b"data:audio/" in raw:
                raise Deferred("media")
            record = json.loads(raw, object_pairs_hook=view_pack.unique_object)
            payload = condense.obj(record.get("payload"))
            channel = record.get("type")
            if provider == "claude" and "sessionId" in record:
                agent = record.get("agentId") if record.get("isSidechain") or record.get("is_subagent") else None
                sid = record["sessionId"]
                if not view_pack.label(sid) or condense.native_key(provider, sid, agent) != unit_id:
                    raise Deferred("identity")
                identified = True
            if provider == "codex" and channel == "session_meta":
                sid = payload.get("id") or payload.get("session_id")
                if identified or not view_pack.label(sid) or condense.native_key(provider, sid) != unit_id:
                    raise Deferred("identity")
                identified = True
            if channel == "turn_context" or (provider == "codex" and channel == "event_msg"
                                             and payload.get("type") == "task_started"):
                current_turn = payload.get("turn_id")
            token = payload.get("turn_id") or record.get("turn_id") or current_turn
            if (provider == "codex" and channel == "event_msg" and payload.get("type") == "item_completed"
                    and token in turns and turns[token] != f"t{len(turns)}"):
                raise Deferred("noncontiguous_turn")
            before = len(events)
            for tag, tool, body, block, call in native_events(record, provider, state, token, mirrors):
                if provider == "claude":
                    if record.get("turn_id"):
                        current_turn = record["turn_id"]
                    elif current_turn is None or tag == "owner":
                        current_turn = f"line{line}"
                    token = payload.get("turn_id") or record.get("turn_id") or current_turn
                if not view_pack.label(token):
                    raise Deferred("unknown_turn")
                tid = turns.setdefault(token, f"t{len(turns) + 1}")
                if tid != f"t{len(turns)}":
                    raise Deferred("noncontiguous_turn")
                kind, role, actor = ROLES[tag]
                delivery = "direct"
                links = {}
                if tag == "owner":
                    delivery = "pasted" if block.get("pasted") is True else "mixed"
                    previous = events[-1] if events else None
                    if (previous and previous["kind"] == "ask" and previous["turn_id"] == tid
                            and previous["text"] == body
                            and {previous["channel"], channel} == {"response_item", "event_msg"}):
                        kind = "echo"
                        links["echo_of"] = previous["id"]
                elif tag == "web_search":
                    # A hosted search is self-contained, with no separate native return.
                    links = dict(call_id=f"c{next(call_ids)}", tool=tool)
                    ident = payload.get("call_id") or payload.get("id")
                    if view_pack.label(ident):
                        mirrors.remember_call(token, ident, tool, payload)
                elif kind in ("call", "result"):
                    links = call_fields(kind, call, tool, calls, returned, call_ids,
                                        from_item=channel == "event_msg")
                if provider == "codex":
                    if tag in ("owner", "agent"):
                        mirrors.messages[token, role, body] += 1
                    elif tag == "tool_call" and channel == "response_item":
                        mirrors.remember_call(token, call, tool, block)
                row = len(events) + 1
                events.append(dict(row=row, id=f"e{row}", kind=kind, role=role, turn_id=tid,
                                   provenance=dict(actor=actor, delivery=delivery), text=body,
                                   native_line=line, channel=channel, size_bytes=len(body.encode()), **links))
            if len(events) > before:
                emitted += 1
    receipt = mirrors.receipt(line, emitted)
    if not identified:
        raise Deferred("identity")
    if calls.keys() != returned:
        raise Deferred("open_call")
    return events, receipt


def check_gate(root, index, tools, extra_tools):
    """Separate missing installation files from a content rejection."""
    try:
        privacy_gate.read_index(privacy_gate.local(root, index))
        for name in privacy_gate.clean_reports(2):
            directory = extra_tools if name in ("shapes", "hotvals") else tools
            if not (privacy_gate.local(root, directory) / (name + ".py")).is_file():
                raise Deferred("gate_unavailable")
        if not privacy_gate.GREP.is_file():
            raise Deferred("gate_unavailable")
    except (OSError, TypeError, ValueError):
        raise Deferred("gate_unavailable") from None


def produce(session, stream, *, root, index, scratch_dir, tools=Path("."), extra_tools=Path("."),
            zero_rows=None, receipt=None):
    """Return a complete source only after both representations pass all nine groups."""
    try:
        events, counts = _project(session)
        if not events:
            raise Deferred("empty_stream")
        source = dict(stream=stream, revision="d1-v1", first=1, last=len(events),
                      last_complete=events[-1]["id"], events=events)
        view_pack.expected(source)
        encoded = view_pack.encode(source) + b"\n"
        joined = "".join(e["text"] for e in events).encode()
        try:
            mode = scratch_dir.lstat().st_mode
        except OSError:
            raise Deferred("invalid_scratch") from None
        if not stat.S_ISDIR(mode) or stat.S_IMODE(mode) != 0o700:
            raise Deferred("invalid_scratch")
        with tempfile.TemporaryDirectory(dir=scratch_dir) as temp:
            paths = [Path(temp) / "source", Path(temp) / "joined"]
            view_pack.write_private(paths[0], encoded)
            view_pack.write_private(paths[1], joined)
            scan = privacy_gate.scan(argparse.Namespace(
                root=root, tools=tools, extra_tools=extra_tools, index=index,
                files=paths, audience="reader"))
            if (scan["admitted"] is not True or len(scan["groups"]) != 9 or scan["files"] != [
                    {"sha256": privacy_gate.digest(data)} for data in (encoded, joined)]):
                check_gate(root, index, tools, extra_tools)
                raise Deferred("redaction_required")
        if zero_rows is not None:
            zero_rows.update(counts["zero_rows"])
        if receipt is not None:
            receipt.update(counts)
        return source
    except Deferred:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise Deferred("invalid_source") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--stream", required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--tools", type=Path, default=Path("."))
    parser.add_argument("--extra-tools", type=Path, default=Path("."))
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--scratch-dir", type=Path, required=True)
    args = parser.parse_args()
    counts = {}
    try:
        source = produce(view_pack.read(args.session), args.stream,
                         root=args.root, tools=args.tools, extra_tools=args.extra_tools, index=args.index,
                         scratch_dir=args.scratch_dir, receipt=counts)
        view_pack.write_private(args.output, view_pack.encode(source) + b"\n")
    except Deferred as exc:
        reason = str(exc)
    except (OSError, ValueError, RecursionError, OverflowError):
        reason = "invalid_input_or_output"
    else:
        print(json.dumps(dict(disposition="produced", rows=len(source["events"]), **counts)))
        return 0
    print(json.dumps(dict(disposition="defer", reason=reason)))
    return 2


if __name__ == "__main__":
    sys.exit(main())
