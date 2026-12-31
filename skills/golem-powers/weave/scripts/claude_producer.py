"""Screen one reviewed Claude census unit locally. No discovery, redaction or delivery.
python3 -I -B claude_producer.py [--name-unlisted-types] [--name-api-fields] PIN.json EXPECTED_PIN_SHA256 NEW_PRIVATE_DIRECTORY
--name-api-fields prints key names and closed classes only, including shape_leaf.
shape_leaf reports char:, len: and leaves: classes for shape text no projected record covers. See claude_producer.md.
"""
from collections import Counter
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from types import SimpleNamespace

S = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(S))

import condense
import domain_source
import privacy_gate
import view_check
import view_owner
import view_pack
from view_pack import encode, label, read, write_private

LIMIT = 300_000
HISTORICAL = "side/hotvals/HASHES.json"
SCRIPTS = ("condense", "domain_source", "view_pack", "view_owner", "view_check",
           "privacy_gate", "claude_producer")

QUEUE_KEYS = frozenset({
    "type", "operation", "timestamp", "sessionId", "content",
    # Optional envelope fields checked by project before the skip.
    "session_id", "parentSessionId", "parent_session_id", "agentId", "isSidechain", "is_subagent", "cwd",
})
QUEUE_OPERATIONS = frozenset({"enqueue", "dequeue", "remove", "popAll"})

# Only these dated records are candidates. The selector has the final say.
SKIP_TYPES = frozenset({
    "queue-operation", "api-request-shape", "api-request",
    "attachment",
    "progress",
    "summary",
    "file-history-snapshot",
    "system",
})

# Diagnostic vocabulary only. Membership never admits a record or block.
BASE_RECORD_TYPES = frozenset({
    "user", "assistant", "tool_use", "tool_result", *SKIP_TYPES,
    "api-request-blob", "error", *condense.CLAUDE_METADATA_FIELDS,
})
BLOCK_TYPES = frozenset({
    "text", "thinking", "redacted_thinking", "tool_use", "tool_result",
    "image", "document", "server_tool_use", "web_search_tool_result",
    "image_url", "file", "audio", "video",
})


def category(obj, allowed):
    value = obj.get("type") if isinstance(obj, dict) else None
    return value if isinstance(value, str) and value in allowed else "other"


def diagnostic(exc, *, name_unlisted_types=False, name_api_fields=False):
    # Keep only this module's frames. Skip need itself to identify its caller.
    at = "main:0"
    row = block = None
    tb = exc.__traceback__
    while tb:
        frame = tb.tb_frame
        if frame.f_globals is globals() and frame.f_code is not need.__code__:
            at = f"{frame.f_code.co_name}:{tb.tb_lineno}"
            if frame.f_code is project.__code__:
                row = frame.f_locals.get("row")
            elif frame.f_code is validate_blocks.__code__:
                block = frame.f_locals.get("block")
        tb = tb.tb_next
    row = row if isinstance(row, dict) else {}
    labels = dict(at=at, record_type=record_label(row.get("type"), name_unlisted_types),
                block_type=category(block, BLOCK_TYPES),
                record_shape=dict(has_timestamp="timestamp" in row, has_message="message" in row,
                                  has_content_key="content" in row or
                                  isinstance(row.get("message"), dict) and "content" in row["message"]))
    return api_labels(labels, row, exc, name_api_fields)


def batch_counts(lines, *, name_unlisted_types=False, name_api_fields=False):
    histogram, fields = {}, Counter()
    reasons = set("""
        digest scope adjudicate uncertainty identity coverage prior_identity outside_child parent
        refused_span media unsupported_record unsupported_block blob cutoff other_cwd empty
        unsupported_event size duplicate orphan tool_identity open_call native_links script
        workspace index_freshness index scanner scanner_binding roundtrip gate_drift isolation
        invalid_or_changed aiza inputs audience widened uncovered_text
    """.split()) | set(privacy_gate.clean_reports(1))
    sites = {f"{fn.__name__}:{line}" for fn in tuple(globals().values())
             if getattr(fn, "__globals__", None) is globals()
             for _, _, line in fn.__code__.co_lines() if line is not None}
    for line in lines:
        report = json.loads(line)
        if report["admitted"] is True:
            continue
        reason, at = report.get("held", report.get("deferred")), report["at"]
        need(reason in reasons and at in sites and (reason == "uncovered_text") == at.startswith("covered:"), "scope")
        bucket = histogram.setdefault(reason, {}).setdefault(at, Counter())
        bucket[record_label(report["record_type"], name_unlisted_types)] += 1
        if name_api_fields:
            fields.update(api_field_counts(report))
    return dict(histogram=histogram, api_fields=fields) if name_api_fields else dict(histogram=histogram)


class Hold(Exception):
    """Only constant diagnostics may leave the private workspace."""


def need(condition, reason):
    if not condition:
        raise Hold(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def checked(path, digest):
    data = view_check.file_bytes(path)
    need(sha(data) == digest, "digest")
    return data


def save(path, obj):
    data = encode(obj) + b"\n"
    write_private(path, data)
    return sha(data)


def rows(path, digest):
    for line in checked(path, digest).splitlines():
        yield view_check.decode(line)


def scope(unit, info, coverage):
    need(unit["provider"] == "claude" and unit["mac"] == "M4" and unit["schema_version"] == 1
         and unit["domain"] == coverage["domain"] == info["domain"]
         and unit["as_of"] == coverage["as_of"] and len(unit["copies"]) == 1
         and unit["kind"] in ("main", "native") and unit["is_native"] is (unit["kind"] == "native"),
         "scope")
    copy, = unit["copies"]
    for item in (unit, copy):
        need(not item.get("adjudicate") and not item.get("adjudicate_lines")
             and "adjudicate" not in item["reasons"] and item.get("reason") != "adjudicate"
             and all(op["name"] != "adjudicate" for op in item["operations"]), "adjudicate")
        need(item["uncertainty"] == [], "uncertainty")
    need(copy["source_id"] == condense.digest(condense.file_unit_id("M4", copy["src"])), "identity")
    return copy


def select(info):
    inv = Path(info["inventory"])
    coverage = view_check.decode(checked(inv / "coverage.json", info["coverage_sha256"]))
    need(coverage["valid"] is True and coverage["parse_errors"] == 0, "coverage")
    units = list(rows(inv / "domain-units.jsonl", coverage["sha256"]))
    edges = rows(inv / "edges.jsonl", info["edges_sha256"])
    prior = [r for r in rows(Path(info["prior"]), info["prior_sha256"])
             if r["harness"] == "claude" and r["mac"] in ("M4", "m4")]
    by_id = {u["unit_id"]: u for u in units}
    need(len(by_id) == len(units) == coverage["admitted"], "identity")
    unit = by_id[info["unit_id"]]
    copy = scope(unit, info, coverage)
    old, = [r for r in prior if r["path"] == copy["src"]]
    sid = old["session_id"]
    need(label(sid) and old["parse_errors"] == 0 and old["bytes"] == copy["size"]
         and (old["is_subagent"] is True) == unit["is_native"], "prior_identity")
    # A shared session id is not evidence that two native siblings parent each other.
    need(not any(r.get("parent_unit_id") == old["unit_id"] or
                 (not unit["is_native"] and r["parent_session_id"] == sid)
                 for r in prior if r is not old), "outside_child")
    incoming = [e for e in edges if e["child"] == unit["unit_id"] and e["kind"] != "fork"]
    if unit["is_native"]:
        parent = old.get("parent_session_id")
        need(label(parent), "parent")
        key = condense.native_key("claude", parent)
        need(key in by_id and incoming == [dict(kind="native", parent=key, child=unit["unit_id"])],
             "parent")
        main = scope(by_id[key], info, coverage)
        matches = [r for r in prior if r["session_id"] == parent and not r["is_subagent"]]
        need(by_id[key]["kind"] == "main" and len(matches) == 1 and matches[0]["path"] == main["src"]
             and matches[0]["parse_errors"] == 0 and matches[0]["bytes"] == main["size"]
             and old.get("parent_unit_id") == matches[0]["unit_id"], "parent")
    else:
        need(not incoming and not old["parent_session_id"]
             and sum(r["session_id"] == sid and not r["is_subagent"] for r in prior) == 1, "parent")
    return unit, copy, old, coverage["sha256"]


def intact(obj):
    need(not any(obj.get(k) for k in ("truncated", "compacted", "redacted", "refused", "refusal"))
         and obj.get("stop_reason") not in ("refusal", "max_tokens"), "refused_span")
    need(not any(obj.get(k) for k in ("images", "local_images", "attachments"))
         and obj.get("type") not in ("image", "image_url", "file", "document", "audio", "video"), "media")


def validate_queue(row):
    operation = row.get("operation")
    need(row.keys() <= QUEUE_KEYS and "sessionId" in row
         and isinstance(operation, str) and operation in QUEUE_OPERATIONS, "unsupported_record")
    content = row.get("content", "")
    if not isinstance(content, str):
        need(isinstance(content, list), "unsupported_record")
        for block in content:
            need(isinstance(block, dict), "unsupported_record")
            intact(block)
            need(block.get("type") == "text" and isinstance(block.get("text"), str), "unsupported_record")


def validate_blocks(row, n, links):
    typ = row["type"]
    if typ in ("tool_use", "tool_result"):
        blocks = [row]
    else:
        need(typ in ("assistant", "user") and isinstance(row.get("message"), dict), "unsupported_record")
        msg = row["message"]
        intact(msg)
        need(msg.get("role", typ) == typ and msg.get("type", "message") == "message"
             and not row.keys() & {"content", "payload", "text", "tool_use", "tool_result"},
             "unsupported_record")
        content = msg.get("content")
        if isinstance(content, str):
            need(label(content), "unsupported_block")
            return
        need(isinstance(content, list) and content, "unsupported_block")
        blocks = content
    for block in blocks:
        need(isinstance(block, dict), "unsupported_block")
        intact(block)
        kind = block.get("type")
        if kind == "tool_use":
            need(typ != "user" and label(block.get("name")) and label(block.get("id"))
                 and isinstance(block.get("input"), dict), "unsupported_block")
            links.append((n, "call", block["id"]))
        elif kind == "tool_result":
            body = block.get("content")
            need(typ != "assistant" and label(block.get("tool_use_id"))
                 and (isinstance(body, str) or isinstance(body, list) and body
                      and all(isinstance(b, dict) and b.get("type") == "text"
                              and isinstance(b.get("text"), str) for b in body)), "unsupported_block")
            if isinstance(body, list):
                for part in body:
                    intact(part)
            links.append((n, "result", block["tool_use_id"]))
        elif kind == "thinking" and typ == "assistant":
            need(label(block.get("thinking")) and not block.keys() & {"text", "refusal"}, "unsupported_block")
        else:
            need(kind == "text" and label(block.get("text")), "unsupported_block")


def project(unit, copy, old, cwd, counts, *, history=None):
    sid, native = old["session_id"], unit["is_native"]
    cutoff = condense.utc(unit["as_of"])
    path_parent = condense.claude_parent(Path(copy["src"]))
    parent = old.get("parent_session_id")
    need(not path_parent or native and path_parent.stem == parent, "parent")
    pending = False
    agents, links, projected, texts, shown = set(), [], [], set(), set()
    turn = 0
    state = condense.DiskState(":memory:")
    with closing(state.db):
        for n, line in enumerate(domain_source.decoded_lines(copy), 1):
            counts["records"] = n
            row = None
            row = json.loads(line)
            typ = row["type"]
            need(condense.declared_ids(row) == {sid} and
                 all(row.get(k, sid) == sid for k in ("sessionId", "session_id")), "identity")
            need(all(row.get(k, parent) == parent for k in ("parentSessionId", "parent_session_id"))
                 and not row.get("forkedFromId"), "parent")
            if "agentId" in row:
                need(native and label(row["agentId"]), "identity")
                agents.add(row["agentId"])
            need(all(row.get(k, native) is native for k in ("isSidechain", "is_subagent")), "identity")
            intact(row)
            need(b"data:image/" not in line and b"data:audio/" not in line, "media")
            if "timestamp" not in row:
                if typ == "api-request-blob":
                    need(not row.keys() & {"cwd", "tool_use", "tool_result", "toolUseResult"}
                         and any(row.get(k) for k in ("message", "blob", "data", "request")), "blob")
                    pending = True
                else:
                    need(condense.claude_bookkeeping(row), "unsupported_record")
                continue
            need(condense.utc(row["timestamp"]) < cutoff, "cutoff")
            pending = False
            need(folder(row.get("cwd", cwd)) == cwd if history is None else history.observe(row, n), "other_cwd")
            if isinstance(typ, str) and typ in SKIP_TYPES:
                if typ in SKIP_VALIDATORS:
                    texts.update(SKIP_VALIDATORS[typ](row) or ())
                if not list(condense.events(row, "claude", state)):
                    counts["skipped"][typ] += 1
                    counts["skipped_queue"] = counts["skipped"]["queue-operation"]
                    continue
            validate_blocks(row, n, links)
            events = list(condense.events(row, "claude", state))
            need(events, "empty")
            if not turn or any(kind == "owner" for kind, *_ in events):
                turn += 1
            for kind, tool, body, details, ident in shown_events(events, shown):
                if kind == "agent" and details.get("type") == "thinking":
                    counts["excluded_reasoning"] += 1
                    continue
                need(kind in ("owner", "agent", "tool_call", "tool_result"), "unsupported_event")
                if kind == "tool_call":
                    # condense.text treats a dict with a text key as a text block.
                    # A tool's arguments must retain every field.
                    body = encode(details["input"]).decode()
                need("data:image/" not in body and "data:audio/" not in body, "media")
                projected.append((n, typ, f"t{turn}", kind, tool, body, ident))
                counts["events"] += 1
                counts["body_bytes"] += len(body.encode())
                need(counts["body_bytes"] <= LIMIT, "size")
        if not pending:
            row = None
    need(not pending, "blob")
    need(len(agents) == int(native)
         and condense.native_key("claude", sid, next(iter(agents), None)) == unit["unit_id"], "identity")
    need(projected, "empty")
    return covered(texts, shown, projected), links


def source_for(stream, rows, links):
    """Use the D1 wire format. Keep native call identities in memory only."""
    events, calls, returned, observed = [], {}, set(), []
    for i, (n, channel, tid, kind, tool, text, ident) in enumerate(rows, 1):
        k, role, actor, how = {
            "owner": ("ask", "user", "unknown", "mixed"),
            "agent": ("outcome", "assistant", "agent", "direct"),
            "tool_call": ("call", "assistant", "agent", "direct"),
            "tool_result": ("result", "tool", "tool", "direct"),
        }[kind]
        fields = {}
        if k == "ask" and events:
            prev = events[-1]
            if (prev["kind"] == "ask" and prev["turn_id"] == tid and prev["text"] == text
                    and {prev["channel"], channel} == {"response_item", "event_msg"}):
                k = "echo"
                fields["echo_of"] = prev["id"]
        if k in ("call", "result"):
            if k == "call":
                need(ident not in calls, "duplicate")
                calls[ident] = ("c" + str(len(calls) + 1), tool)
            else:
                need(ident in calls and ident not in returned and calls[ident][1] == tool, "orphan")
                returned.add(ident)
            need(label(tool), "tool_identity")
            fields.update(call_id=calls[ident][0], tool=tool)
            observed.append((n, k, ident))
        events.append(dict(row=i, id="e" + str(i), kind=k, text=text, turn_id=tid, role=role,
                           provenance=dict(actor=actor, delivery=how), native_line=n, channel=channel,
                           size_bytes=len(text.encode()), **fields))
    need(set(calls) == returned, "open_call")
    need(observed == links, "native_links")
    return dict(stream=stream, revision="d1-v1", first=1, last=len(events),
                last_complete=events[-1]["id"], events=events)


def verify_installation(info):
    for name in SCRIPTS:
        script = S / (name + ".py")
        need(script.resolve() == script, "script")
        checked(script, info["scripts"][script.name])
    root, index = Path(info["root"]), info["index"]
    need(root.is_absolute() and root.resolve() == root, "workspace")
    need(condense.utc(index["built_utc"]) >= condense.utc(index["required_since"]), "index_freshness")
    checked(privacy_gate.local(root, Path(index["receipt"])), index["receipt_sha256"])
    current = privacy_gate.local(root, Path(index["path"]))
    need(current.resolve() != (root / HISTORICAL).resolve(), "index")
    checked(current, index["sha256"])
    checked(root / HISTORICAL, index["historical_sha256"])
    for stage in privacy_gate.clean_reports(1):
        folder = "phase2/claude-stages/tool" if stage in ("shapes", "hotvals") else "pilot/tool"
        checked(root / folder / (stage + ".py"), info["scanner_versions"][stage])


def screen(info, files):
    index = info["index"]
    expected = [dict(sha256=sha(view_check.file_bytes(p))) for p in files]
    receipts = []
    for name, digest in ((index["path"], index["sha256"]), (HISTORICAL, index["historical_sha256"])):
        args = SimpleNamespace(root=Path(info["root"]), tools=Path("pilot/tool"),
                               extra_tools=Path("phase2/claude-stages/tool"), index=Path(name),
                               audience="reader", files=files)
        receipt = privacy_gate.scan(args)
        need(receipt["admitted"] is True, receipt.get("blocked", "scanner"))
        need(len(receipt["groups"]) == 9 and receipt["files"] == expected
             and receipt["versions"] == dict(info["scanner_versions"], index=digest), "scanner_binding")
        receipts.append(receipt)
    return receipts


def pack(work, src):
    """Check the complete stream and all overflow slots with a disposable coverage plan."""
    source, view, side = work / "source.json", work / "view", work / "owner.json"
    view_pack.pack(src, view, 4000)
    save(side, view_owner.classify(src, {"schema": "synthetic-markers-v1", "rules": []}))
    need(encode(view_pack.verify(src, view)) == encode(src), "roundtrip")
    parts = [p for _, group in read(view / "view.json")["bodies"] for p in group]
    identity = dict(stream=src["stream"], revision=src["revision"], source_sha256=sha(source.read_bytes()))
    segment = dict(reader="check", first=1, last=src["last"])
    overflow = [dict(reader=p["slot"], slot=p["slot"]) for p in parts]
    events = [dict(row=e["row"], id=e["id"], size_bytes=e["size_bytes"], primary=True)
              for e in src["events"]]
    reports = [dict(identity, reader="check", events=events, findings=[])]
    reports.extend(dict(identity, reader=p["slot"], part=p) for p in parts)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        plan, probe = Path(tmp) / "plan", Path(tmp) / "probe"
        save(plan, dict(identity, segments=[segment], overflow=overflow))
        write_private(probe, b"".join(encode(r) + b"\n" for r in reports))
        result = view_check.validate(source, view, plan, probe)
        need(result["primary"] == len(events) and result["overflow"] == len(parts), "coverage")
    return [source, side, view / "view.json", *(view / (p["slot"] + ".txt") for p in parts)]


def produce(work, info, counts):
    unit, copy, old, inventory = select(info)
    projected, links, folders = project_pin(unit, copy, old, info, counts)
    src = source_for(info["unit"], projected, links)
    checks = dict(unit=info["unit"], unit_id_sha256=sha(unit["unit_id"].encode()),
                  kinds=dict(Counter(r[3] for r in projected)), flags=[], input_sha256=inventory,
                  decoder=info["scripts"]["domain_source.py"], selector=info["scripts"]["condense.py"],
                  **counts, **folders)
    check_sha = save(work / "checks.json", checks)
    bodies = work / "event-bodies.txt"
    write_private(bodies, b"".join(r[5].encode() + b"\n" for r in projected))
    preflight = screen(info, [bodies])
    bodies.unlink()
    prior = save(work / "preflight.json", dict(checks=check_sha, receipts=preflight))
    source = work / "source.json"
    source_sha = save(source, src)
    before = screen(info, [source])
    files = pack(work, src)
    size = sum(p.stat().st_size for p in files[2:])
    need(size <= LIMIT, "size")
    first, second = screen(info, files), screen(info, files)
    for i in (0, 1):
        need(first[i]["files"] == second[i]["files"] and first[i]["files"][:1] == before[i]["files"]
             and before[i]["files"] == [dict(sha256=source_sha)], "gate_drift")
    need(first[0]["files"] == first[1]["files"] ==
         [dict(sha256=sha(view_check.file_bytes(p))) for p in files], "gate_drift")
    for name, pair in (("before", before), ("first", first), ("second", second)):
        save(work / (name + ".json"), pair[0])
        save(work / (name + "-historical.json"), pair[1])
    return dict(admitted=True, unit=info["unit"], checks=check_sha, preflight=prior, source=source_sha,
                view_bytes=size, gates=[len(first[0]["groups"]), len(second[0]["groups"])],
                authorized=False, deliveries=0, **counts)


def check_workspace(dest):
    parent = dest.parent
    try:
        resolved = parent.resolve(strict=True)
        meta = parent.lstat()
    except (OSError, RuntimeError):
        raise Hold("workspace") from None
    need(resolved == parent and "docs.local" in resolved.parts
         and stat.S_ISDIR(meta.st_mode) and stat.S_IMODE(meta.st_mode) == 0o700
         and meta.st_uid == os.getuid() and not os.path.lexists(dest), "workspace")
    return meta.st_dev, meta.st_ino


def main():
    os.umask(0o077)
    counts = initial_counts()
    args, options = parse_options(sys.argv[1:])
    try:
        need(sys.flags.isolated and sys.dont_write_bytecode, "isolation")
        if args == ["--counts"]:
            print(json.dumps(batch_counts(sys.stdin, **options)))
            return 0
        pin, expected, dest = args
        dest = Path(dest).absolute()
        workspace = check_workspace(dest)
        info = view_check.decode(checked(Path(pin), expected))
        need(isinstance(info["unit"], str) and re.fullmatch(r"U[0-9]{4}", info["unit"])
             and folder(info.get("cwd")) is not None, "scope")
        verify_installation(info)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            work = Path(tmp)
            report = produce(work, info, counts)
            verify_installation(info)
            checked(Path(pin), expected)
            save(work / "proof.json", dict(report, pin_sha256=expected))
            need(check_workspace(dest) == workspace, "workspace")
            work.rename(dest)
    except Exception as exc:
        # No input paths, diagnostics, scanner stdout or source digests on a hold.
        reason = str(exc) if isinstance(exc, Hold) else "invalid_or_changed"
        key = "deferred" if reason == "size" else "held"
        labels = diagnostic(exc, **options)
        print(json.dumps({key: reason, "admitted": False, "deliveries": 0, **counts, **labels}))
        return 2
    print(json.dumps(report))
    return 0


# Keep new validators and vocabulary below the existing diagnostic sites.
API_ENVELOPE = frozenset({
    "type", "timestamp", "sessionId", "session_id", "parentSessionId", "parent_session_id",
    "agentId", "isSidechain", "is_subagent", "cwd",
})
API_HASH = re.compile(r"[0-9a-f]{16,128}|sha256:[0-9a-f]{64}")
API_VERSION = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,2}(?:[-+][0-9A-Za-z.]{1,24})?")
API_FIELDS = {
    "api-request-shape": {"shapeHash": API_HASH, "version": API_VERSION, "shape": dict},
    "api-request": {"shapeHash": API_HASH, "requestDigest": API_HASH,
                    "querySource": re.compile(r"[A-Za-z][A-Za-z0-9_:-]{0,63}")},
}


def validate_api_request(row):
    fields, texts, budget = API_FIELDS[row["type"]], set(), walk_budget()
    # The selector ignores both bodies. Return (field, free text) pairs for the unit's coverage check.
    for key in sorted(row.keys() - API_ENVELOPE):  # One budget, so diagnostics must walk in this order.
        need(api_field_failure(fields, key, row[key], budget, texts) is None, "unsupported_record")
    return texts


# A pattern is a string rule. int and bool are exact types. dict and list are walked roots.
API_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,128}")
API_FIELDS["api-request"].update({
    "id": API_TOKEN, "base": API_TOKEN, "version": API_VERSION, "keep": int, "echoWireToolInputs": bool,
    "cacheControl": list, "tail": list, "params": dict, "thread": dict,
})
# The one key outside SHAPE_KEY, and the one field it was seen in. Every other $ key holds.
WALK_EXTRA_KEYS = {"shape": frozenset({"$schema"})}


SHAPE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]{0,63}")
SHAPE_TEXT = re.compile(r"[A-Za-z0-9_.:/+-]{0,64}")
# Count containers from the field's root and charge compact JSON with ASCII escapes.
# Byte limits cover all walked fields of one record together.
SHAPE_MAX_DEPTH = 32
SHAPE_MAX_LIST = 4096
SHAPE_MAX_BYTES = 1_048_576
# Key names and structure strings get no coverage check. Bound their combined
# volume separately per record. Both patterns are ASCII, so len counts UTF-8 bytes.
SHAPE_MAX_STRUCTURE_BYTES = 65_536


def walk_budget():
    """Bytes charged so far to one record. Share it between that record's walked fields."""
    return SimpleNamespace(used=0, structure=0)


def valid_shape(shape, texts=None, *, budget=None, root=dict, extra_keys=frozenset()):
    """Return the first closed failure class without exposing a path or value.

    Strings outside SHAPE_TEXT are free text. They go into texts, in memory only, so the unit
    can prove a projected record shows them. Nothing here writes, hashes or reports them.
    """
    if not isinstance(shape, root):
        return "not_object" if root is dict else "not_list"
    texts = set() if texts is None else texts
    budget = walk_budget() if budget is None else budget

    def visit(value, depth):
        if isinstance(value, (dict, list)):
            if depth > SHAPE_MAX_DEPTH:
                return "depth"
            if isinstance(value, dict):
                if any(not isinstance(k, str) or not (SHAPE_KEY.fullmatch(k) or k in extra_keys) for k in value):
                    return "key_name"
            elif len(value) > SHAPE_MAX_LIST:
                return "list_length"
            # Delimiters and commas now; keys and scalars as the walk reaches them.
            budget.used += 2 + max(0, len(value) - 1)
            if budget.used > SHAPE_MAX_BYTES:
                return "size"
            for key, child in value.items() if isinstance(value, dict) else enumerate(value):
                if isinstance(value, dict):
                    budget.used += len(json.dumps(key)) + 1
                    budget.structure += len(key)
                    if budget.used > SHAPE_MAX_BYTES or budget.structure > SHAPE_MAX_STRUCTURE_BYTES:
                        return "size"
                failure = visit(child, depth + 1)
                if failure:
                    return failure
            return None
        if isinstance(value, float) and not math.isfinite(value):
            return "leaf_type"
        if value is not None and not isinstance(value, (int, float, str)):
            return "leaf_type"
        if isinstance(value, str) and len(value) > SHAPE_MAX_BYTES - budget.used:
            return "size"
        budget.used += len(json.dumps(value))
        if budget.used > SHAPE_MAX_BYTES:
            return "size"
        if isinstance(value, str):
            if SHAPE_TEXT.fullmatch(value):
                budget.structure += len(value)
                if budget.structure > SHAPE_MAX_STRUCTURE_BYTES:
                    return "size"
            else:
                texts.add(value)
        return None

    return visit(shape, 1)


SKIP_VALIDATORS = {
    "queue-operation": validate_queue,
    "api-request-shape": validate_api_request,
    "api-request": validate_api_request,
}


DIAGNOSTIC_ONLY_TYPES = frozenset({
    "agent-color", "agent-name", "agent-setting", "ai-title",
    "attribution-snapshot", "bridge-session", "content-replacement",
    "create", "data-flow-records", "derived-from", "file-history-delta", "fork-context-ref",
    "frame-link", "marble-origami-commit", "marble-origami-snapshot", "permission-mode",
    "pr-link", "relocated", "repl-mode", "result", "session-owner", "speculation-accept",
    "started", "tag", "task-summary", "worktree-state",
})
RECORD_TYPES = BASE_RECORD_TYPES | DIAGNOSTIC_ONLY_TYPES


def record_label(value, name_unlisted_types):
    if not isinstance(value, str):
        return "other"
    if value in RECORD_TYPES:
        return value
    if name_unlisted_types and re.fullmatch(r"[a-z][a-z0-9-]{0,39}", value):
        return value
    return "other"


def initial_counts():
    return dict(records=0, events=0, body_bytes=0, excluded_reasoning=0,
                skipped={typ: 0 for typ in sorted(SKIP_TYPES)}, skipped_queue=0)


API_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")
JSON_SHAPES = {int: "int", float: "float", bool: "bool", type(None): "null", list: "list", dict: "dict"}
STRING_CLASSES = {
    "hex": re.compile(r"[0-9a-fA-F]+"),
    "sha256_prefixed": re.compile(r"sha256:[0-9a-fA-F]{64}"),
    "alnum": re.compile(r"[A-Za-z0-9]+"),
    "base64url": re.compile(r"[A-Za-z0-9_-]+"),
}
STRING_SHAPES = {f"{name}/{bucket}" for name in (*STRING_CLASSES, "other")
                 for bucket in ("0", "1-15", "16-128", "129+")}
LEAF_CHARS = {
    " ": "space", "!": "exclam", '"': "dquote", "#": "hash", "$": "dollar", "%": "percent",
    "&": "amp", "'": "squote", "(": "paren", ")": "paren", "*": "star", ",": "comma",
    ";": "semicolon", "<": "angle", ">": "angle", "=": "equals", "?": "question", "@": "at",
    "[": "bracket", "]": "bracket", "\\": "backslash", "^": "caret", "`": "backtick",
    "{": "brace", "}": "brace", "|": "pipe", "~": "tilde",
}
LEAF_LENGTHS = {"len:65-128", "len:129-1024", "len:1025+"}
LEAF_COUNTS = {"leaves:1", "leaves:2-15", "leaves:16-128", "leaves:129+"}


def leaf_classes(values):
    """Name the disallowed character classes, long lengths and count of free-text strings."""
    tokens = set()
    for value in values:
        if len(value) > 64:
            tokens.add("len:65-128" if len(value) <= 128 else
                       "len:129-1024" if len(value) <= 1024 else "len:1025+")
        for char in value:
            if ord(char) > 127:
                tokens.add("char:non_ascii")
            elif ord(char) < 32 or ord(char) == 127:
                tokens.add("char:control")
            elif char in LEAF_CHARS:
                tokens.add("char:" + LEAF_CHARS[char])
    n = len(values)
    tokens.add("leaves:1" if n == 1 else "leaves:2-15" if n < 16 else
               "leaves:16-128" if n <= 128 else "leaves:129+")
    return tokens


class Uncovered(Hold):
    """Carry closed class tokens per field for uncovered text. The text stays in covered()."""

    def __init__(self, tokens):
        super().__init__("uncovered_text")
        self.tokens = tokens


def shown_events(events, shown):
    """Yield each event after recording the text a projected record carries.

    Only text a reader is shown counts: thinking, which the projection excludes, never covers.
    A tool call counts every string inside its arguments, which the view shows JSON-encoded.
    """
    for event in events:
        kind, _, body, details, _ = event
        if kind == "tool_call":
            stack = [details.get("input")]
            while stack:
                value = stack.pop()
                if isinstance(value, str):
                    shown.add(value)
                elif isinstance(value, dict):
                    stack.extend(value.values())
                elif isinstance(value, list):
                    stack.extend(value)
        elif isinstance(body, str) and not (kind == "agent" and details.get("type") == "thinking"):
            shown.add(body)
        yield event


def covered(texts, shown, projected):
    """Return the projection only if every skipped free-text string appears in a projected record."""
    # Leaves without a NUL cannot match across the separator, so one scan settles them.
    joined = "\0".join(shown)
    missing = {t for t in {t for _, t in texts} if t not in shown and
               not (t in joined if "\0" not in t else any(t in s for s in shown))}
    if missing:
        raise Uncovered({field: leaf_classes([t for key, t in texts if key == field and t in missing])
                         for field in {key for key, t in texts if t in missing}})
    return projected


FIELD_SHAPES = {
    "shape_leaf": ({"char:" + name for name in LEAF_CHARS.values()}
                   | {"char:control", "char:non_ascii"} | LEAF_LENGTHS | LEAF_COUNTS),
    "shape_rule": {"not_object", "not_list", "depth", "size", "key_name", "leaf_type", "list_length", "uncovered_text"},
    "not_string": set(JSON_SHAPES.values()),
    "not_int": {"string", *JSON_SHAPES.values()} - {"int"},
    "not_bool": {"string", *JSON_SHAPES.values()} - {"bool"},
    "pattern_mismatch": STRING_SHAPES,
    "unlisted_key": STRING_SHAPES | {None},
}


def string_shape(value):
    name = next((name for name, pattern in STRING_CLASSES.items() if pattern.fullmatch(value)), "other")
    size = len(value)
    bucket = "0" if not size else "1-15" if size < 16 else "16-128" if size <= 128 else "129+"
    return f"{name}/{bucket}"


def api_field_failure(fields, key, value, budget, texts=None):
    if key not in fields:
        return "unlisted_key", string_shape(value) if isinstance(value, str) else None
    rule = fields[key]
    if rule in (dict, list):
        found = set()
        failure = valid_shape(value, found, budget=budget, root=rule,
                              extra_keys=WALK_EXTRA_KEYS.get(key, frozenset()))
        if texts is not None:
            texts.update((key, text) for text in found)
        return ("shape_rule", failure) if failure else None
    if rule in (int, bool):
        # An exact type: a bool is an int to isinstance.
        return None if type(value) is rule else (f"not_{rule.__name__}", JSON_SHAPES.get(type(value), "string"))
    if not isinstance(value, str):
        return "not_string", JSON_SHAPES[type(value)]
    if not rule.fullmatch(value):
        return "pattern_mismatch", string_shape(value)
    return None


def add_api_fields(labels, row):
    fields, budget = API_FIELDS[row["type"]], walk_budget()
    failures = []
    for key in sorted(row.keys() - API_ENVELOPE):
        failure = api_field_failure(fields, key, row[key], budget)
        if failure is None:
            continue
        kind, shape = failure
        label = key if key in fields or API_KEY.fullmatch(key) else "other"
        failures.append(dict(key=label, kind=kind, shape=shape))
    labels["api_fields"] = sorted(failures, key=lambda f: (f["key"], f["kind"], f["shape"] or ""))
    return labels


def api_labels(labels, row, exc, name_api_fields):
    if isinstance(exc, Uncovered):
        # Raised after the last row, so name the type from the fields. Both types: the shape record wins.
        labels["record_type"] = "api-request-shape" if "shape" in exc.tokens else "api-request"
        if name_api_fields:
            fields = [dict(key=key, kind="shape_rule", shape="uncovered_text") for key in exc.tokens]
            fields.extend(dict(key=key, kind="shape_leaf", shape=token)
                          for key, tokens in exc.tokens.items() for token in tokens)
            labels["api_fields"] = sorted(fields, key=lambda f: (f["key"], f["kind"], f["shape"]))
        return labels
    if name_api_fields and labels["at"].startswith("validate_api_request:"):
        return add_api_fields(labels, row)
    return labels


def api_field_counts(report):
    if "api_fields" not in report:
        return
    fields = report["api_fields"]
    site = report["at"].partition(":")[0]
    need((site, report.get("held")) in (("validate_api_request", "unsupported_record"),
                                         ("covered", "uncovered_text"))
         and report["record_type"] in API_FIELDS and isinstance(fields, list), "scope")
    rules = API_FIELDS[report["record_type"]]
    if site == "covered":
        # One hold can name fields of both types. Its record type follows from them.
        rules = {key: rule for typ in API_FIELDS.values() for key, rule in typ.items()}
        named = any(isinstance(field, dict) and field.get("key") == "shape" for field in fields)
        need(named == (report["record_type"] == "api-request-shape"), "scope")
    for field in fields:
        need(isinstance(field, dict) and field.keys() == {"key", "kind", "shape"}, "scope")
        key, kind, shape = field["key"], field["kind"], field["shape"]
        need(isinstance(key, str) and API_KEY.fullmatch(key) and isinstance(kind, str)
             and kind in FIELD_SHAPES and (shape is None or isinstance(shape, str))
             and shape in FIELD_SHAPES[kind], "scope")
        if kind in ("shape_rule", "shape_leaf"):
            need(rules.get(key) in (dict, list), "scope")
        for name, rule in (("not_object", dict), ("not_list", list), ("not_int", int), ("not_bool", bool)):
            need(name not in (kind, shape) or rules.get(key) is rule, "scope")
        # Leaf classes and the uncovered rule come only from the coverage check, and it adds nothing else.
        from_coverage = kind == "shape_leaf" or (kind, shape) == ("shape_rule", "uncovered_text")
        need(from_coverage == (site == "covered"), "scope")
        yield f"{key}|{kind}|{shape or 'null'}"


def parse_options(args):
    # Preserve three positional paths even when their names look like flags.
    types, fields = "--name-unlisted-types", "--name-api-fields"
    if len(args) in (2, 4):
        for flag, option in ((types, "name_unlisted_types"), (fields, "name_api_fields")):
            if args.count(flag) == 1:
                return [arg for arg in args if arg != flag], {option: True}
    if len(args) in (3, 5) and args.count(types) == args.count(fields) == 1:
        rest = [arg for arg in args if arg not in (types, fields)]
        if len(rest) == 3 or rest == ["--counts"]:
            return rest, dict(name_unlisted_types=True, name_api_fields=True)
    return args, {}


def folder(cwd):
    """One spelling per folder, by text alone: the disk is never read. None if refused.

    Refusals see the original text. os.path.normpath would collapse `..` and keep a leading `//`.
    """
    if (not isinstance(cwd, str) or not cwd.startswith("/")
            or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", cwd)):
        return None
    parts = cwd.split("/")
    return None if ".." in parts else "/" + "/".join(p for p in parts if p not in ("", "."))


class FolderHistory:
    """Only explicit dated observations establish a move. Never add paths to public counts."""

    def __init__(self):
        self.previous = None
        self.rows = Counter()
        self.moves = []

    def observe(self, row, line):
        if "cwd" not in row:
            return True
        cwd = folder(row["cwd"])
        if cwd is None:
            return False
        if self.previous is not None and cwd != self.previous:
            self.moves.append({"line": line, "from": self.previous, "to": cwd})
        self.rows[cwd] += 1
        self.previous = cwd
        return True


def project_pin(unit, copy, old, info, counts):
    need("folders" not in info or info["folders"] == "any", "scope")
    cwd = folder(info["cwd"])
    need(cwd is not None, "scope")
    history = FolderHistory() if "folders" in info else None
    projected, links = project(unit, copy, old, cwd, counts, history=history)
    if history is not None and history.rows:
        need(cwd in history.rows, "other_cwd")
    private = {} if history is None else dict(moves=history.moves, folder_rows=history.rows)
    return projected, links, private


if __name__ == "__main__":
    sys.exit(main())
