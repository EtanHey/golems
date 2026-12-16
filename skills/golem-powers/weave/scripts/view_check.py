"""Check one frozen view against its original sanitized stream and reader receipts.

    python3 view_check.py SOURCE VIEW_DIR ASSIGNMENTS RECEIPTS.jsonl

Keep SOURCE and ASSIGNMENTS independent of reader output. Use a stable, immutable
view_pack directory. There is no discovery. All three JSON inputs (assignments
and each type of receipt) carry stream, revision and source_sha256 (file bytes).

Assignments add two lists:
  segments  [{reader, first, last}, ...] in inclusive primary row order
  overflow  [{reader, slot}, ...] one per distinct view_pack overflow file
A split requires a contiguous string turn_id per turn in SOURCE. Each segment
after the first also reads the preceding two whole turns as non-primary context.

Each JSONL record adds a unique reader and either:
  events    [{row, id, size_bytes, primary}, ...] in order, including context
  findings  [{line_start, line_end, event_ids, quote}, ...] or [] for no findings
or just part (the exact view_pack slot/start/end/sha256 object). Finding lines
are inclusive source rows. Use "[WITHHELD]" as quote and the stream label for
optional source_path. Project findings to these fields plus optional id, claim,
ts, pr and provenance fields. Coordinates establish coverage only. Claims need review.
"""
import hashlib
import json
from pathlib import Path
import sys

import view_pack


def check(condition):
    if not condition:
        raise ValueError


def decode(data):
    record = json.loads(data.decode("utf-8"), object_pairs_hook=view_pack.unique_object)
    check(isinstance(record, dict))
    view_pack.encode(record)  # Reject nonfinite numbers and invalid Unicode.
    return record


def file_bytes(path):
    check(path.is_file() and not path.is_symlink())
    return path.read_bytes()


def context_starts(events):
    """Map legal primary boundaries to the first row of their two-turn overlap."""
    starts, seen, context = [], set(), {}
    previous = None
    for event in events:
        turn = event["turn_id"]
        check(view_pack.label(turn))
        if turn != previous:
            check(turn not in seen)
            seen.add(turn)
            if len(starts) >= 2:
                context[event["row"]] = starts[-2]
            starts.append(event["row"])
            previous = turn
    return context


def check_finding(finding, rows, first, last, identity):
    allowed = {"line_start", "line_end", "event_ids", "quote", "source_path", "id", "claim", "ts", "pr"}
    check(finding.keys() <= allowed | identity.keys())
    start, end = finding["line_start"], finding["line_end"]
    check(type(start) is type(end) is int and first <= start <= end <= last and end - start < 5)
    check(finding["quote"] == "[WITHHELD]")
    check(finding["event_ids"] == [rows[i]["id"] for i in range(start, end + 1)])
    check(finding.get("source_path", identity["stream"]) == identity["stream"])
    for key, value in identity.items():
        check(finding.get(key, value) == value)


def check_segments(segments, reports, source, identity):
    events = source["events"]
    rows = {e["row"]: e for e in events}
    context = context_starts(events) if len(segments) > 1 else {}
    following = source["first"]
    overlap = findings = 0
    for assignment in segments:
        check(assignment.keys() == {"reader", "first", "last"})
        first, last = assignment["first"], assignment["last"]
        check(type(first) is type(last) is int and following == first <= last <= source["last"])
        start = first if first == source["first"] else context[first]
        report = reports.pop(assignment["reader"])
        check(report.keys() == identity.keys() | {"reader", "events", "findings"})
        # Compare the full sequence, including each repeated occurrence and its role.
        expected = [dict(row=i, id=rows[i]["id"], size_bytes=len(rows[i]["text"].encode()),
                         primary=i >= first) for i in range(start, last + 1)]
        check(view_pack.encode(report["events"]) == view_pack.encode(expected))
        check(isinstance(report["findings"], list))
        for finding in report["findings"]:
            check_finding(finding, rows, start, last, identity)
            findings += 1
        overlap += first - start
        following = last + 1
    check(following == source["last"] + 1)
    return overlap, findings


def validate(source_path, directory, assignments, receipts):
    raw = file_bytes(source_path)
    source = decode(raw)
    # Only use the codec's tables after full reconstruction against the original.
    manifest = directory / "view.json"
    snapshot = file_bytes(manifest)
    view_pack.verify(source, directory)
    check(snapshot == file_bytes(manifest))
    view = decode(snapshot)
    identity = dict(stream=source["stream"], revision=source["revision"],
                    source_sha256=hashlib.sha256(raw).hexdigest())
    plan = decode(file_bytes(assignments))
    check(plan.keys() == identity.keys() | {"segments", "overflow"})
    check(all(plan[key] == value for key, value in identity.items()))
    segments, overflow = plan["segments"], plan["overflow"]
    check(isinstance(segments, list) and isinstance(overflow, list))

    reports = {}
    for line in file_bytes(receipts).splitlines():
        report = decode(line)
        reader = report["reader"]
        check(view_pack.label(reader) and reader not in reports)
        check(all(report[key] == value for key, value in identity.items()))
        reports[reader] = report

    overlap, findings = check_segments(segments, reports, source, identity)
    # Several occurrences can share a body. Its slots are routed exactly once.
    parts = {p["slot"]: p for _, body_parts in view["bodies"] for p in body_parts}
    for assignment in overflow:
        check(assignment.keys() == {"reader", "slot"})
        expected = parts.pop(assignment["slot"])
        report = reports.pop(assignment["reader"])
        check(report.keys() == identity.keys() | {"reader", "part"})
        check(view_pack.encode(report["part"]) == view_pack.encode(expected))
    check(not parts and not reports)
    return dict(disposition="accept", primary=len(source["events"]), overlap=overlap,
                segments=len(segments), overflow=len(overflow), findings=findings)


def main():
    try:
        result = validate(*map(Path, sys.argv[1:]))
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError, OverflowError):
        # Malformed JSON, IDs, paths and even codec diagnostics stay private.
        print('{"disposition":"reject"}')
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
