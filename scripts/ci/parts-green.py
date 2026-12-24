#!/usr/bin/env python3
"""Closing-job rule: a required check is green only when every part it needs succeeded.

Usage: NEEDS='${{ toJSON(needs) }}' parts-green.py PART... [--not-needed PART:DETECTOR]

Each PART must appear in NEEDS with result "success". Failure, cancelled, skipped,
a missing part, an unlisted extra part or unreadable NEEDS is red. The one exception:
`--not-needed PART:DETECTOR` lets PART be skipped when DETECTOR succeeded and its
`needed` output says "false", an explicit "not needed for this change", not a skip.
"""
import json
import os
import sys


def verdict(needs, parts, not_needed):
    """Return (green, lines)."""
    if not isinstance(needs, dict):
        return False, ["no part results given"]
    lines, green = [], True
    extra = sorted(set(needs) - set(parts))
    if extra:
        green = False
        lines.append(f"parts not checked by this rule: {', '.join(extra)}")
    for part in parts:
        entry = needs.get(part)
        result = entry.get("result") if isinstance(entry, dict) else None
        if result == "success":
            lines.append(f"{part}: success")
            continue
        detector = not_needed.get(part)
        if detector and result == "skipped":
            # The detector is a named part too, so it is red unless it succeeded.
            found = needs.get(detector)
            if (isinstance(found, dict) and isinstance(found.get("outputs"), dict) and
                    found["outputs"].get("needed") == "false"):
                lines.append(f"{part}: not needed for this change ({detector} said so)")
                continue
        green = False
        lines.append(f"{part}: {result if result else 'missing'} (needs success)")
    return green, lines


def main(argv):
    parts, not_needed, args = [], {}, list(argv)
    while args:
        arg = args.pop(0)
        if arg == "--not-needed":
            spec = args.pop(0) if args else ""
            part, _, detector = spec.partition(":")
            if not part or not detector:
                print("--not-needed takes PART:DETECTOR", file=sys.stderr)
                return 2
            not_needed[part] = detector
        else:
            parts.append(arg)
    if not parts or not set(not_needed) | set(not_needed.values()) <= set(parts):
        print("name every part; --not-needed parts and detectors must be named too", file=sys.stderr)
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
