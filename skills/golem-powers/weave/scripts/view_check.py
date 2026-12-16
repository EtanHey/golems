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
On rejection, exit 1 and emit only disposition and a reason from REASONS.
"""
import hashlib
import json
from pathlib import Path
import sys

import view_pack
from view_pack import require as check


# Includes the codec's fixed validation messages with spaces replaced by underscores.
# New or unexpected diagnostics must never reach the wire without explicit review.
REASONS = frozenset("""
    usage malformed_input plan provenance stale_digest context finding segment gap
    overlap missing_reader duplicate_reader duplicate_row out_of_order receipt
    duplicate_slot unknown_slot overflow uncovered_overflow unassigned
    duplicate_key missing_or_indirect_file bad_provenance incomplete_bounds bad_row
    unknown_kind compacted_source incomplete_payload missing_call_id duplicate_call
    unknown_call duplicate_result unexpected_call_id invalid_echo unexpected_echo_link
    wrong_tail invalid_reference revision_or_bounds_mismatch incomplete_view bad_body
    missing_payload bad_range_or_payload_digest unexpected_files invalid_metadata
    event_mismatch unused_entries
""".split())


def decode(data):
    record = json.loads(data.decode("utf-8"), object_pairs_hook=view_pack.unique_object)
    check(isinstance(record, dict), "malformed_input")
    view_pack.encode(record)  # Reject nonfinite numbers and invalid Unicode.
    return record


def file_bytes(path):
    check(path.is_file() and not path.is_symlink(), "missing_or_indirect_file")
    return path.read_bytes()


def context_starts(events):
    """Map legal primary boundaries to the first row of their two-turn overlap."""
    starts, seen, context = [], set(), {}
    previous = None
    for event in events:
        turn = event.get("turn_id")
        check(view_pack.label(turn), "context")
        if turn != previous:
            check(turn not in seen, "context")
            seen.add(turn)
            if len(starts) >= 2:
                context[event["row"]] = starts[-2]
            starts.append(event["row"])
            previous = turn
    return context


def check_finding(finding, rows, first, last, identity):
    allowed = {"line_start", "line_end", "event_ids", "quote", "source_path", "id", "claim", "ts", "pr"}
    check(finding.keys() <= allowed | identity.keys(), "finding")
    start, end = finding["line_start"], finding["line_end"]
    check(type(start) is type(end) is int and first <= start <= end <= last and end - start < 5, "finding")
    check(finding["quote"] == "[WITHHELD]", "finding")
    check(finding["event_ids"] == [rows[i]["id"] for i in range(start, end + 1)], "finding")
    check(finding.get("source_path", identity["stream"]) == identity["stream"], "finding")
    for key, value in identity.items():
        check(finding.get(key, value) == value, "stale_digest" if key == "source_sha256" else "finding")


def check_identity(record, identity):
    for key, value in identity.items():
        check(record[key] == value, "stale_digest" if key == "source_sha256" else "provenance")


def event_error(events, expected):
    """Diagnose a failed exact comparison without relaxing its type or order checks."""
    rows = [e["row"] for e in events]
    if len(set(rows)) != len(rows):
        return "duplicate_row"
    if any(a > b for a, b in zip(rows, rows[1:])):
        return "out_of_order"
    if rows != [e["row"] for e in expected]:
        return "gap"
    for actual, wanted in zip(events, expected):
        if actual["primary"] is True and not wanted["primary"]:
            return "overlap"
        if actual["primary"] is False and wanted["primary"]:
            return "gap"
    return "event_mismatch"


def take_report(reports, assignment):
    report = reports.pop(assignment["reader"], None)
    check(report is not None, "missing_reader")
    return report


def check_segments(segments, reports, source, identity):
    events = source["events"]
    rows = {e["row"]: e for e in events}
    context = context_starts(events) if len(segments) > 1 else {}
    following = source["first"]
    overlap = findings = 0
    for assignment in segments:
        check(assignment.keys() == {"reader", "first", "last"}, "segment")
        first, last = assignment["first"], assignment["last"]
        check(type(first) is type(last) is int and source["first"] <= first <= last <= source["last"], "segment")
        check(following == first, "overlap" if first < following else "gap")
        start = first if first == source["first"] else context.get(first)
        check(start is not None, "context")
        report = take_report(reports, assignment)
        check(report.keys() == identity.keys() | {"reader", "events", "findings"}, "receipt")
        # Compare the full sequence, including each repeated occurrence and its role.
        expected = [dict(row=i, id=rows[i]["id"], size_bytes=len(rows[i]["text"].encode()),
                         primary=i >= first) for i in range(start, last + 1)]
        if view_pack.encode(report["events"]) != view_pack.encode(expected):
            raise view_pack.InvalidView(event_error(report["events"], expected))
        check(isinstance(report["findings"], list), "receipt")
        for finding in report["findings"]:
            check_finding(finding, rows, start, last, identity)
            findings += 1
        overlap += first - start
        following = last + 1
    check(following == source["last"] + 1, "gap")
    return overlap, findings


def validate(source_path, directory, assignments, receipts):
    raw = file_bytes(source_path)
    source = decode(raw)
    # Only use the codec's tables after full reconstruction against the original.
    manifest = directory / "view.json"
    snapshot = file_bytes(manifest)
    view_pack.verify(source, directory)
    check(snapshot == file_bytes(manifest), "incomplete_view")
    view = decode(snapshot)
    identity = dict(stream=source["stream"], revision=source["revision"],
                    source_sha256=hashlib.sha256(raw).hexdigest())
    plan = decode(file_bytes(assignments))
    check(plan.keys() == identity.keys() | {"segments", "overflow"}, "plan")
    check_identity(plan, identity)
    segments, overflow = plan["segments"], plan["overflow"]
    check(isinstance(segments, list) and isinstance(overflow, list), "plan")

    reports = {}
    for line in file_bytes(receipts).splitlines():
        report = decode(line)
        reader = report["reader"]
        check(view_pack.label(reader), "receipt")
        check(reader not in reports, "duplicate_reader")
        check_identity(report, identity)
        reports[reader] = report

    overlap, findings = check_segments(segments, reports, source, identity)
    # Several occurrences can share a body. Its slots are routed exactly once.
    parts = {p["slot"]: p for _, body_parts in view["bodies"] for p in body_parts}
    slots = set(parts)
    for assignment in overflow:
        check(assignment.keys() == {"reader", "slot"}, "plan")
        check(assignment["slot"] in slots, "unknown_slot")
        expected = parts.pop(assignment["slot"], None)
        check(expected is not None, "duplicate_slot")
        report = take_report(reports, assignment)
        check(report.keys() == identity.keys() | {"reader", "part"}, "receipt")
        check(view_pack.encode(report["part"]) == view_pack.encode(expected), "overflow")
    check(not parts and not reports, "uncovered_overflow" if parts else "unassigned")
    return dict(disposition="accept", primary=len(source["events"]), overlap=overlap,
                segments=len(segments), overflow=len(overflow), findings=findings)


def main():
    try:
        check(len(sys.argv) == 5, "usage")
        result = validate(*map(Path, sys.argv[1:]))
    except view_pack.InvalidView as error:
        reason = str(error).replace(" ", "_")
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError, OverflowError):
        reason = "malformed_input"
    else:
        print(json.dumps(result))
        return 0
    print(json.dumps(dict(disposition="reject", reason=reason if reason in REASONS else "malformed_input")))
    return 1


if __name__ == "__main__":
    sys.exit(main())
