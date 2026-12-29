#!/usr/bin/env python3
"""Closing-job rule: a required check is green only when every expected part row succeeded.

Usage: NEEDS='${{ toJSON(needs) }}' parts-green.py PART[=ROW,ROW...]... [--not-needed PART:DETECTOR]

Each PART must appear in NEEDS with result "success". For a matrix PART, each ROW
must also have reported its own output ROW=success as its last step, so a row that
never ran, was deleted or did not finish is red by name even when GitHub's aggregate
result says success. An output that is not an expected ROW is red too. Failure,
cancelled, skipped, a missing part, an unlisted extra part or unreadable NEEDS is red.

The one exception: `--not-needed PART:DETECTOR` lets PART be skipped when DETECTOR
(itself a named part) said needed=false and PART has no outputs: an explicit "not needed for this change",
never a guess from an empty value.
"""
import json
import os
import sys


def verdict(needs, parts, not_needed):
    """parts maps PART -> list of expected rows (empty for a plain job). Return (green, lines)."""
    if not isinstance(needs, dict):
        return False, ["no part results given"]
    lines, green = [], True
    extra = sorted(set(needs) - set(parts))
    if extra:
        green = False
        lines.append(f"parts not checked by this rule: {', '.join(extra)}")
    for part, rows in parts.items():
        entry = needs.get(part)
        result = entry.get("result") if isinstance(entry, dict) else None
        outputs = entry.get("outputs") if isinstance(entry, dict) else None
        outputs = outputs if isinstance(outputs, dict) else {}
        detector = not_needed.get(part)
        if detector and result == "skipped" and entry.get("outputs", {}) == {}:
            found = needs.get(detector)
            said = found.get("outputs") if isinstance(found, dict) else None
            if isinstance(said, dict) and said.get("needed") == "false":
                lines.append(f"{part}: not needed for this change ({detector} said so)")
                continue
        if result != "success":
            green = False
            lines.append(f"{part}: {result if result else 'missing'} (needs success)")
        for row in rows:
            value = outputs.get(row)
            if value != "success":
                green = False
                lines.append(f"{part} row {row}: {repr(value) if value else 'missing or empty'} (needs success)")
            else:
                lines.append(f"{part} row {row}: success")
        unexpected = sorted(set(outputs) - set(rows)) if rows else []
        if unexpected:
            green = False
            lines.append(f"{part}: rows not expected by this rule: {', '.join(unexpected)}")
        if result == "success" and not rows:
            lines.append(f"{part}: success")
    return green, lines


def parse(argv):
    parts, not_needed, args = {}, {}, list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--not-needed":
            spec = args.pop(0) if args else ""
            part, _, detector = spec.partition(":")
            if not part or not detector:
                raise ValueError("--not-needed takes PART:DETECTOR")
            not_needed[part] = detector
            continue
        part, sep, row_list = arg.partition("=")
        rows = row_list.split(",") if sep else []
        if not part or part in parts or (sep and (not all(rows) or len(set(rows)) != len(rows))):
            raise ValueError(f"bad part argument {arg!r}: PART or PART=ROW,ROW with distinct rows")
        parts[part] = rows
    if not parts or not set(not_needed) | set(not_needed.values()) <= set(parts):
        raise ValueError("name every part; --not-needed parts and detectors must be named too")
    return parts, not_needed


def main(argv):
    try:
        parts, not_needed = parse(argv)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    try:
        needs = json.loads(os.environ.get("NEEDS", ""))
    except ValueError:
        needs = None
    green, lines = verdict(needs, parts, not_needed)
    for line in lines:
        print(line)
    print("ALL PARTS GREEN" if green else "RED: a part did not succeed", file=sys.stdout if green else sys.stderr)
    return 0 if green else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
