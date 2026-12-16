#!/usr/bin/env python3
"""Project one selected domain session into a private, gated view_pack source.

SESSION is one single-copy domain inventory unit or one selected session
from the corpus manifest. Supply an opaque stream label and a trusted gate. Native
files are opened only by domain_source. No prompts or paths go to stdout.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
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
    "tool_result": ("result", "tool", "tool"),
}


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
        required = (record.get("type") == "event_msg"
                    and message.get("type") in ("user_message", "agent_message", "error"))
        yield record, record if provider == "claude" else message, required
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
        yield {**record, key: dict(message, content=[block])}, block, True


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


def native_events(record, provider, state):
    for part, block, required in spans(record, provider):
        projected = list(condense.events(part, provider, state))
        if required and not projected:
            raise Deferred("incomplete_span")
        for tag, tool, body, details, call in projected:
            if "refusal" in condense.outcomes(tag, body, details):
                raise Deferred("refused_span")
            if provider == "codex" and tag == "error":
                raise Deferred("unsupported_event")
            if tag in ("tool_call", "tool_result"):
                body = tool_text(tag, block, body)
            if "data:image/" in body or "data:audio/" in body:
                raise Deferred("media")
            yield tag, tool, body, block, call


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


def call_fields(kind, call, tool, calls, returned):
    if not view_pack.label(call) or not view_pack.label(tool):
        raise Deferred("invalid_link")
    if kind == "call":
        if call in calls:
            raise Deferred("invalid_link")
        calls[call] = (f"c{len(calls) + 1}", tool)
    else:
        if call not in calls or call in returned or calls[call][1] != tool:
            raise Deferred("invalid_link")
        returned.add(call)
    return dict(call_id=calls[call][0], tool=tool)


def _project(session):
    provider, unit_id, selected = selection(session)
    state = condense.DiskState(":memory:")
    events, turns, calls, returned = [], {}, {}, set()
    current_turn = None
    identified = False
    with closing(state.db):
        for line, raw in enumerate(domain_source.decoded_lines(selected), 1):
            if b"data:image/" in raw or b"data:audio/" in raw:
                raise Deferred("media")
            record = json.loads(raw, object_pairs_hook=view_pack.unique_object)
            payload = condense.obj(record.get("payload"))
            channel = record.get("type")
            if provider == "claude" and record.get("sessionId"):
                agent = record.get("agentId") if record.get("isSidechain") or record.get("is_subagent") else None
                if condense.native_key(provider, record["sessionId"], agent) != unit_id:
                    raise Deferred("identity")
            if provider == "codex" and channel == "session_meta":
                sid = payload.get("id") or payload.get("session_id")
                if identified or not view_pack.label(sid) or condense.native_key(provider, sid) != unit_id:
                    raise Deferred("identity")
                identified = True
            if channel == "turn_context" or (channel == "event_msg" and payload.get("type") == "task_started"):
                current_turn = payload.get("turn_id")
            for tag, tool, body, block, call in native_events(record, provider, state):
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
                elif kind in ("call", "result"):
                    links = call_fields(kind, call, tool, calls, returned)
                row = len(events) + 1
                events.append(dict(row=row, id=f"e{row}", kind=kind, role=role, turn_id=tid,
                                   provenance=dict(actor=actor, delivery=delivery), text=body,
                                   native_line=line, channel=channel, size_bytes=len(body.encode()), **links))
    if provider == "codex" and not identified:
        raise Deferred("identity")
    if calls.keys() != returned:
        raise Deferred("open_call")
    return events


def produce(session, stream, *, root, index, tools=Path("."), extra_tools=Path(".")):
    """Return a complete source only after both representations pass all nine groups."""
    try:
        events = _project(session)
        if not events:
            raise Deferred("empty_stream")
        source = dict(stream=stream, revision="d1-v1", first=1, last=len(events),
                      last_complete=events[-1]["id"], events=events)
        view_pack.expected(source)
        encoded = view_pack.encode(source) + b"\n"
        joined = "".join(e["text"] for e in events).encode()
        with tempfile.TemporaryDirectory() as temp:
            paths = [Path(temp) / "source", Path(temp) / "joined"]
            view_pack.write_private(paths[0], encoded)
            view_pack.write_private(paths[1], joined)
            receipt = privacy_gate.scan(argparse.Namespace(
                root=root, tools=tools, extra_tools=extra_tools, index=index,
                files=paths, audience="reader"))
            if (receipt["admitted"] is not True or len(receipt["groups"]) != 9 or receipt["files"] != [
                    {"sha256": privacy_gate.digest(data)} for data in (encoded, joined)]):
                raise Deferred("redaction_required")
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
    args = parser.parse_args()
    try:
        source = produce(view_pack.read(args.session), args.stream,
                         root=args.root, tools=args.tools, extra_tools=args.extra_tools, index=args.index)
        view_pack.write_private(args.output, view_pack.encode(source) + b"\n")
    except Deferred as exc:
        reason = str(exc)
    except (OSError, ValueError, RecursionError, OverflowError):
        reason = "invalid_input_or_output"
    else:
        print(json.dumps(dict(disposition="produced", rows=len(source["events"]))))
        return 0
    print(json.dumps(dict(disposition="defer", reason=reason)))
    return 2


if __name__ == "__main__":
    sys.exit(main())
