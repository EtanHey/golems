"""Compare decoded copies and plan primary coverage for a complete snapshot.

Run: python3 weave_copies.py copies.json -o plan.json  (use - for stdin)

Input is a JSON array. For example:
  [{"source":"a","lineage":{"status":"proven","id":"group"},"events":[1]},
   {"source":"b","lineage":{"status":"proven","id":"group"},"events":[1,2]}]

Import plan_copies(rows) after decoding and establishing lineage upstream.
A proven ID asserts a common origin and index zero. No inference from names,
compression, file lengths or matching content. Supply stable unique source
names and full ordered JSON event arrays, including duplicates. Object key
order is ignored. Compare all other values by canonical Python JSON encoding.

For each range process only primary[start:end] (zero-based, exclusive end).
Every listed source shares that path through end. The example covers b[0:1]
for a and b, then b[1:2] for b. Separate branches never rejoin. Unresolved
sources require further evidence and have no primary assignment. Empty arrays
contribute no events. Replay the full snapshot to replace a plan, never append
its ranges. This module does no decoding, discovery or downstream processing.
"""

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import sys
import tempfile


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _key(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _ranges(lineage, streams):
    # Walk the prefix tree iteratively. Partition only within the current
    # branch, folding runs with unchanged membership into a single span.
    pending = [(0, sorted(streams))]
    while pending:
        start, sources = pending.pop()
        end = start
        while True:
            children = defaultdict(list)
            for source in sources:
                events = streams[source]
                if end < len(events):
                    children[events[end]].append(source)
            if len(children) != 1:
                break
            if len(next(iter(children.values()))) != len(sources):
                break
            end += 1

        if end > start:
            # Prefer a continuing stream, then the smallest stable name.
            # Length only breaks ties *after* equality of the range is proven.
            yield {
                "lineage": lineage,
                "start": start,
                "end": end,
                "sources": sources,
                "primary": max(sources, key=lambda name: len(streams[name])),
            }
        # Children inherit sorted source order, including at a fork at zero.
        pending.extend((end, group) for group in reversed(list(children.values())))


def plan_copies(rows):
    """Return a deterministic plan. Conflicting observations fail the snapshot."""
    if not isinstance(rows, list):
        raise ValueError("expected a list of copies")
    families = defaultdict(dict)
    seen = {}
    unresolved = []
    for row in rows:
        if not isinstance(row, dict) or not _name(row.get("source")):
            raise ValueError("missing source")
        source = row["source"]
        events = row.get("events")
        if not isinstance(events, list):
            raise ValueError("expected ordered events")
        proof = row.get("lineage")
        keys = tuple(_key(event) for event in events)
        observation = (_key(proof), keys)
        if source in seen:
            if seen[source] != observation:
                raise ValueError("conflicting source")
            continue
        seen[source] = observation
        if (
            isinstance(proof, dict)
            and proof.get("status") == "proven"
            and _name(proof.get("id"))
        ):
            families[proof["id"]][source] = keys
        else:
            unresolved.append(source)

    return {
        "ranges": [
            span
            for family in sorted(families)
            for span in _ranges(family, families[family])
        ],
        "unresolved": sorted(unresolved),
    }


def write_plan(path, plan):
    """Publish a complete snapshot atomically, even on replay."""
    stage = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False)
    try:
        with stage:
            stage.write(_key(plan) + "\n")
        os.replace(stage.name, path)
    finally:
        Path(stage.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("input", help="decoded JSON array or -")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="atomically replace this file (default stdout)",
    )
    args = parser.parse_args()
    try:
        if args.input == "-":
            rows = json.load(sys.stdin, object_pairs_hook=_unique_fields)
        else:
            path = Path(args.input)
            if args.output and args.output.resolve() == path.resolve():
                parser.error("output must differ from input")
            with path.open(encoding="utf-8") as stream:
                rows = json.load(stream, object_pairs_hook=_unique_fields)
        plan = plan_copies(rows)
        if args.output:
            write_plan(args.output, plan)
        else:
            print(_key(plan))
    except (ValueError, OSError, RecursionError):
        parser.error("invalid copy snapshot or I/O failure")


if __name__ == "__main__":
    main()
