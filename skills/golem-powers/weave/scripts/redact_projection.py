"""Rebuild a selected Codex stream in memory, retaining native event order.

The selector counts condense.events rows. Completed actions without a matching
call add two rows to the view, never to that independent selection check.
"""
from collections import Counter
from contextlib import closing
from decimal import Decimal
import json
import re

import condense
import domain_source
from view_pack import encode as encode_json, label


def require(ok):
    if not ok:
        raise ValueError("invalid projection")


def encode(value):
    """Encode decoded JSON for both view text and mirror keys, preserving decimal scale."""
    if isinstance(value, Decimal):
        require(value.is_finite())
        return str(value).encode("ascii")
    if isinstance(value, dict):
        return b"{" + b",".join(encode_json(k) + b":" + encode(value[k]) for k in sorted(value)) + b"}"
    if isinstance(value, list):
        return b"[" + b",".join(encode(v) for v in value) + b"]"
    return encode_json(value)


def selector_value(value):
    """Leave block joining to the selector, including lists with decimal-valued blocks."""
    if isinstance(value, list):
        return [selector_value(v) for v in value]
    try:
        return condense.text(value)
    except TypeError:
        # Its JSON fallback cannot serialize Decimal.
        return encode(value).decode()


# codex-rs/protocol/src/items.rs TurnItem (rust-v0.178.0), plus the
# explicitly held Error sentinel. Never copy an unrecognized tag to a receipt.
ITEM_TYPES = frozenset({
    "UserMessage", "FunctionCallOutput", "HookPrompt", "AgentMessage", "Plan",
    "Reasoning", "CommandExecution", "DynamicToolCall", "CollabAgentToolCall",
    "SubAgentActivity", "WebSearch", "ImageView", "Extension", "ImageGeneration",
    "EnteredReviewMode", "ExitedReviewMode", "FileChange", "McpToolCall",
    "ContextCompaction", "Error",
})


def item_type(name):
    return name if isinstance(name, str) and name in ITEM_TYPES else "other"


# Top-level record types and payload tags this file already branches on.
RECORD_TYPES = frozenset({
    "session_meta", "turn_context", "event_msg", "response_item",
    "token_usage_record", "world_state",
})
PAYLOAD_TYPES = frozenset({
    "task_started", "task_complete", "token_count", "agent_reasoning",
    "agent_reasoning_raw_content", "reasoning", "thread_settings_applied",
    "token_usage_record", "additional_tools", "world_state", "message",
    "custom_tool_call", "function_call", "custom_tool_call_output",
    "function_call_output", "web_search_call", "image_generation_call",
    "item_completed",
})
# Holds in these functions name the completed item. Other projection holds do not.
ITEM_SITES = frozenset({"completed_action", "excluded", "split_action", "check_action_content"})


def record_label(record):
    if not isinstance(record, dict):
        return "other"
    kind = record.get("type")
    if isinstance(kind, str) and kind in RECORD_TYPES:
        return kind
    payload = record.get("payload")
    tag = payload.get("type") if isinstance(payload, dict) else None
    return tag if isinstance(tag, str) and tag in PAYLOAD_TYPES else "other"


def diagnostic(exc):
    """Projection frame plus closed-list types. No path, message, or raw tag."""
    at = item = record = None
    tb = exc.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        code = frame.f_code
        if frame.f_globals is globals() and code is not require.__code__:
            at = f"{code.co_name}:{tb.tb_lineno}"
            if code is _project.__code__:
                record = frame.f_locals.get("record")
            if code.co_name in ITEM_SITES:
                if isinstance(found := frame.f_locals.get("item"), dict):
                    item = found
        tb = tb.tb_next
    if at is None:
        return None
    out = dict(at=at, record_type=record_label(record))
    if hasattr(exc, "mirror_mismatches"):
        out["mirror_mismatches"] = exc.mirror_mismatches
    if at.split(":", 1)[0] in ITEM_SITES:
        out["item_type"] = item_type(item.get("type") if isinstance(item, dict) else None)
    return out


def action_key(tool, block):
    obj = block.get("arguments", block.get("input"))
    if isinstance(obj, str):
        try:
            obj = json.loads(obj, parse_float=Decimal)
        except ValueError:
            pass  # Raw custom tool input.
    if tool in ("exec", "exec_command", "shell", "shell_command"):
        kind, field = "command_execution", "command"
    elif tool == "apply_patch":
        kind, field = "file_change", "patch"
    else:
        return (block.get("namespace"), tool), encode(obj)
    if isinstance(obj, dict):
        obj = obj.get(field, obj.get("cmd") if field == "command" else None)
    if isinstance(obj, (str, list)) and obj:
        return kind, encode(obj)


def mirror_keys(tool, request):
    if tool in ("command_execution", "file_change"):
        yield tool, encode(request)
        return
    yield (None, tool), encode(request)
    if tool == "mcp_tool_call":
        server, name = request["server"], request["tool"]
        yield (None, f"mcp__{server}__{name}"), encode(request["arguments"])
        yield (f"mcp__{server}", name), encode(request["arguments"])
    elif tool == "dynamic_tool_call":
        yield (request.get("namespace"), request["tool"]), encode(request["arguments"])
    elif tool == "collab_agent_tool_call":
        yield (None, request["tool"]), encode({k: v for k, v in request.items() if k != "tool"})
    elif tool == "image_view":
        yield (None, "view_image"), encode(request)
    elif tool == "web_search" and request["action"] == dict(type="search", query=request["query"]):
        yield (None, tool), encode(dict(query=request["query"]))


def check_action_content(value):
    if isinstance(value, dict):
        check_content(value)
        require(value.get("type") not in ("image", "audio", "input_image", "inputImage", "input_audio",
                                          "refusal", "redacted", "redacted_thinking", "compaction",
                                          "compacted", "context_compacted")
                and "blob" not in value and not value.get("needs_redaction") and value.get("stop_reason") != "refusal")
        for nested in value.values():
            check_action_content(nested)
    elif isinstance(value, list):
        for nested in value:
            check_action_content(nested)


def split_action(item, tool, inputs, outputs):
    # No unclassified field can disappear, even on a potential mirror.
    fields = item.keys() - {"type", "id"}
    if item["type"] == "Extension":
        fields.remove("kind")
    require(fields <= inputs | outputs)
    check_action_content(item)
    return tool, {k: item[k] for k in fields & inputs}, {k: item[k] for k in fields & outputs}


def completed_action(item):
    if item["type"] == "CommandExecution":
        cmd = item["command"]
        require(label(cmd) or isinstance(cmd, list) and cmd and all(map(label, cmd)))
        require(isinstance(item["aggregated_output"], str) and type(item["exit_code"]) is int)
        return "command_execution", cmd, {k: item[k] for k in ("aggregated_output", "exit_code")}
    kind = item["type"]
    if kind == "FileChange":
        require(isinstance(item["changes"], (list, dict)) and item["changes"])
        result = {k: item[k] for k in ("stdout", "stderr", "status")}
        require(all(isinstance(v, str) for v in result.values()))
        if "exit_code" in item:
            result["exit_code"] = item["exit_code"]
        return "file_change", item["changes"], result
    if kind == "McpToolCall":
        require(label(item["server"]) and label(item["tool"]) and "arguments" in item)
        require((item["status"] == "completed" and isinstance(item.get("result"), dict))
                or (item["status"] == "failed" and isinstance(item.get("error"), dict)))
        return split_action(item, "mcp_tool_call", {"server", "tool", "arguments", "environmentId"},
                            {"status", "result", "error", "duration", "connectorId", "mcpAppResourceUri",
                             "mcpAppUi", "linkId", "appName", "actionName", "pluginId", "readOnlyHint"})
    if kind == "DynamicToolCall":
        require(label(item["tool"]) and "arguments" in item and item["status"] in ("completed", "failed"))
        require(isinstance(item.get("content_items"), list) or label(item.get("error"))
                or type(item.get("success")) is bool)
        return split_action(item, "dynamic_tool_call", {"namespace", "tool", "arguments"},
                            {"status", "content_items", "success", "error", "duration"})
    if kind == "CollabAgentToolCall":
        require(label(item["tool"]) and item["status"] in ("completed", "failed", "interrupted"))
        require(label(item["sender_thread_id"]) and isinstance(item.get("receiver_thread_ids", []), list)
                and isinstance(item.get("agents_states", {}), dict))
        return split_action(item, "collab_agent_tool_call",
                            {"tool", "sender_thread_id", "receiver_thread_ids", "receiver_agents",
                             "prompt", "model", "reasoning_effort"}, {"status", "agents_states"})
    ext = item["kind"] if kind == "Extension" else None
    if kind == "WebSearch" or ext == "web.search":
        require(isinstance(item["query"], str) and (isinstance(item.get("action"), dict)
                or ext and item.get("action") is None))
        require(item.get("results") is None or isinstance(item["results"], list))
        tool, request, result = split_action(item, ext or "web_search", {"query", "action"}, {"results"})
        request.setdefault("action", None)
        result.setdefault("results", None)
        return tool, request, result
    if kind == "ImageView" or ext == "clock.sleep":
        if ext:
            require(type(item["durationMs"]) is int and item["durationMs"] >= 0)
        else:
            require(label(item["path"]))
        tool, request, _ = split_action(item, ext or "image_view", {"durationMs"} if ext else {"path"}, set())
        # Only the completion event itself is available, never infer success or load a file.
        return tool, request, {"completed": True}
    if kind == "ImageGeneration" or ext == "image_gen.generation":
        # Nonempty result is inline binary, outside the text-only scanner contract.
        require(item["status"] in ("completed", "failed") and item.get("result", "") == "")
        if ext:
            require(label(item.get("fileId")) or "result" in item)
            return split_action(item, ext, {"revisedPrompt", "transparentBackground", "inputImages"},
                                {"status", "fileId", "result", "savedPath", "failure", "generationId", "imageMetadata"})
        require("result" in item)
        return split_action(item, "image_generation", {"revised_prompt"}, {"status", "result", "saved_path"})
    raise ValueError("unsupported completed item")


def excluded(item):
    kind = item["type"]
    if kind == "ContextCompaction":
        require(item.keys() == {"type", "id"})
    elif kind == "SubAgentActivity":
        base = {"type", "id", "kind", "agent_thread_id", "agent_path"}
        require(item.keys() in (base, base | {"model", "reasoning_effort"}))
        require(item["kind"] in ("started", "interacted", "interrupted", "completed")
                and label(item["agent_thread_id"]) and label(item["agent_path"]))
        for key in ("model", "reasoning_effort"):
            require(item.get(key) is None or label(item[key]))
    elif kind == "Reasoning":
        require(item.keys() in ({"type", "id", "summary_text"}, {"type", "id", "summary_text", "raw_content"}))
        for parts in (item["summary_text"], item.get("raw_content", [])):
            require(isinstance(parts, list) and all(isinstance(part, str) for part in parts))
    else:
        return False
    require(label(item["id"]))
    return True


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


def project(unit, wanted, proof=None):
    state = condense.DiskState(":memory:")
    with closing(state.db):
        return _project(unit, wanted, state, proof)


def _project(unit, wanted, state, proof=None):
    events, turns, calls, completed = [], {}, {}, set()
    messages, mirrors, actions, kinds = Counter(), Counter(), Counter(), Counter()
    native, outputs = Counter(), Counter()
    current, turn_indices, mirror_shapes = None, {}, {}
    body_bytes, identities = 0, []
    for n, (raw, record) in enumerate(domain_source.decoded_records(unit["copies"][0]), 1):
        require(b"data:image/" not in raw and b"data:audio/" not in raw)
        p = record["payload"]
        check_content(record)
        check_content(p)
        pair = channel, tag = record["type"], p.get("type")
        remember_turn(turn_indices, p.get("turn_id"))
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
        selector_record = record
        if channel == "response_item" and tag in ("custom_tool_call", "function_call",
                                                  "custom_tool_call_output", "function_call_output"):
            field = "arguments" if "arguments" in p else "input"
            if tag.endswith("_output"):
                field = "output"
            require(isinstance(p.get(field), (str, list, dict)))
            if not isinstance(p[field], str):
                # Only the selector counts flattened bytes. Project the original structure below.
                selector_record = dict(record, payload={**p, field: selector_value(p[field])})
        turn = p.get("turn_id") or current
        require(label(turn))
        rows = list(condense.events(selector_record, "codex", state))
        if pair in (("response_item", "web_search_call"), ("response_item", "image_generation_call")):
            # These have no condense rows and no separate output. Require a later
            # matching completion to supply the pair, including any out-of-band results.
            require(p.get("status") in (None, "completed") and not p.get("encrypted_content"))
            common = {"type", "id", "status", "encrypted_content"}
            if tag == "web_search_call":
                require(p.keys() <= common | {"action"} and isinstance(p["action"], dict))
                native[turn, "web_search", encode(p["action"])] += 1
            else:
                require(p.keys() <= common | {"revised_prompt", "result"}
                        and p["result"] == "" and p["status"] == "completed")
                native[turn, "image_generation", encode(p.get("revised_prompt"))] += 1
            continue
        if pair == ("event_msg", "item_completed"):
            item = p.get("item")
            try:
                check_content(item)
                if excluded(item):
                    continue
                if item["type"] in ("UserMessage", "AgentMessage"):
                    parts = item["content"]
                    require(isinstance(parts, list) and parts and all(isinstance(b, dict)
                            and isinstance(b["text"], str) and not b.keys() - {"type", "text", "text_elements"}
                            for b in parts))
                    role = "owner" if item["type"] == "UserMessage" else "agent"
                    remember_mirror(mirrors, mirror_shapes, turn, role, parts)
                    continue
                ident = ("item", item["id"])
                require(label(item["id"]) and ident not in completed)
                completed.add(ident)
                if item["type"] == "FunctionCallOutput":
                    require(item.keys() <= {"id", "type", "name", "namespace", "output"})
                    key = turn, item["id"], item["name"], item.get("namespace"), encode(item["output"])
                    require(outputs[key])
                    outputs[key] -= 1
                    continue
                tool, request, result = completed_action(item)
                if tool == "web_search" or (tool == "image_generation" and result["status"] == "completed"):
                    field = "action" if tool == "web_search" else "revised_prompt"
                    native_key = turn, tool, encode(request.get(field))
                    if native[native_key]:
                        native[native_key] -= 1
                key = next((key for key in mirror_keys(tool, request) if actions[turn, *key]), None)
                if key:
                    actions[turn, *key] -= 1
                    continue
                text = request if isinstance(request, str) else encode(request).decode()
                rows = [("tool_call", tool, text, item, ident),
                        ("tool_result", tool, encode(result).decode(), item, ident)]
            except Exception as exc:
                exc.item_type = item_type(item.get("type") if isinstance(item, dict) else None)
                raise
        else:
            require(len(rows) == 1)
            kind, tool, body, _, ident = rows[0]
            kinds[kind] += 1
            body_bytes += len(body.encode())
            if kind in ("owner", "agent"):
                messages[turn, kind, body] += 1
            if kind in ("tool_call", "tool_result"):
                # Keep the selector's flattened byte count above. The view needs
                # all structured fields, including siblings of a "text" field.
                value = p.get("arguments", p.get("input")) if kind == "tool_call" else p["output"]
                if isinstance(value, (list, dict)):
                    check_action_content(value)
                    rows = [(kind, tool, encode(value).decode(), p, ident)]
            if kind == "tool_call":
                key = action_key(tool, p)
                if key:
                    actions[turn, *key] += 1
            elif kind == "tool_result" and tag == "function_call_output":
                outputs[turn, ident, tool, p.get("namespace"), encode(p["output"])] += 1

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

    require(not any(native.values()))
    require(identities == [unit["unit_id"]])
    require(events)
    accepted = match_prefixes(mirrors, messages, mirror_shapes)
    try:
        require(not (mirrors - messages))
    except ValueError as exc:
        exc.mirror_mismatches = mirror_account(mirrors - messages, messages, turn_indices, mirror_shapes)
        raise
    finally:
        if proof is not None:
            proof["accepted_prefix_mirrors"] = accepted
    require(sum(e["kind"] == "result" for e in events) == len(calls))
    require(n == wanted["records"])
    require(sum(kinds.values()) == wanted["events"])
    require(dict(kinds) == wanted["kinds"])
    require(body_bytes == wanted["body_bytes"])
    return dict(stream=wanted["unit"], revision="masked-v1", first=1, last=len(events),
                last_complete=events[-1]["id"], events=events)


MIRROR_CATEGORIES = frozenset({
    "role_swapped", "other_turn", "whitespace_only", "prefix", "same_turn_other_text",
    "duplicate_mirror", "no_message_in_turn",
})
MIRROR_LIMIT = 20


def remember_turn(indices, turn_id):
    # Include turns without projected events, leaving view numbering untouched.
    if isinstance(turn_id, str) and turn_id:
        indices.setdefault(turn_id, len(indices) + 1)


def remember_mirror(mirrors, shapes, turn, role, parts):
    key = turn, role, condense.text(parts)
    mirrors[key] += 1
    shapes.setdefault(key, []).append((len(parts), any(part.get("text_elements") for part in parts)))


def match_prefixes(mirrors, messages, shapes):
    """Reserve exact copies first. Longer prefixes have fewer possible matches."""
    unmatched = mirrors - messages
    if not unmatched:
        return 0
    available = messages - mirrors
    candidates = {}
    for turn, role, body in available:
        if role == "agent":
            candidates.setdefault(turn, []).append(body)
    for bodies in candidates.values():
        bodies.sort(key=len)  # Stable: first seen breaks ties.

    accepted = 0
    for key in sorted(unmatched, key=lambda key: -len(key[2])):
        turn, role, text = key
        if role != "agent" or not text.strip():
            continue
        # The same text can have several distinct shapes. Keep rejected copies
        # in input order for the mismatch report.
        # Reserve exact matches for copies that cannot take a prefix first.
        copies = shapes[key]
        order = sorted(range(len(copies)), key=lambda i: copies[i] == (1, False))
        reserved = set(order[:messages[key]])
        copies = [copy for i, copy in enumerate(copies) if i not in reserved]
        eligible = [i for i, (parts, elements) in enumerate(copies) if parts == 1 and not elements]
        count = 0
        for body in candidates.get(turn, ()):
            if count == len(eligible):
                break
            if len(body) > len(text) and body.startswith(text):
                take = min(len(eligible) - count, available[turn, role, body])
                available[turn, role, body] -= take
                count += take
        matched = set(eligible[:count])
        mirrors[key] -= count
        accepted += count
        shapes[key] = [copy for i, copy in enumerate(copies) if i not in matched]
    return accepted


def mirror_category(key, messages, indices):
    turn, role, text = key
    other = "agent" if role == "owner" else "owner"
    if (turn, other, text) in messages:
        return dict(category="role_swapped")
    candidates = []
    for tid, kind, body in messages:
        if kind != role:
            continue
        if tid != turn and body == text:
            return dict(category="other_turn", turn_delta=indices[tid] - indices[turn])
        if tid == turn and body != text:
            candidates.append(body)
    if candidates:
        words = text.split()
        if any(body.split() == words for body in candidates):
            return dict(category="whitespace_only")
        for body in candidates:
            if body.startswith(text) or text.startswith(body):
                return dict(category="prefix", message_chars=len(body))
        closest = min(candidates, key=lambda body: abs(len(body) - len(text)))
        return dict(category="same_turn_other_text", message_chars=len(closest))
    return dict(category="duplicate_mirror" if key in messages else "no_message_in_turn")


def mirror_account(unmatched, messages, indices, shapes):
    """Bound comparisons and output by distinct keys, in first mirror order."""
    entries = []
    for key, excess in unmatched.items():
        turn, role, text = key
        parts, elements = shapes[key][-1]
        entries.append(dict(role=role, turn_index=indices[turn], excess=excess, mirror_chars=len(text),
                            mirror_parts=parts, has_text_elements=elements,
                            **mirror_category(key, messages, indices)))
        if len(entries) == MIRROR_LIMIT:
            break
    return dict(total=len(unmatched), entries=entries)
