"""Pack one complete sanitized stream. See view_pack.md for the wire format."""
import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

KINDS = frozenset({"ask", "echo", "call", "result", "refusal", "correction", "revision", "outcome"})


class InvalidView(ValueError):
    """Only constant, content-free diagnostics may be emitted."""


def require(condition, message):
    if not condition:
        raise InvalidView(message)


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate key")
    return obj


def read(path):
    require(path.is_file() and not path.is_symlink(), "missing or indirect file")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def encode(obj):
    # Typed comparison (in Python, True == 1) and strict UTF-8 throughout.
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def label(value):
    return isinstance(value, str) and value.strip()


def expected(source):
    """Build the oracle from the original stream without consulting any view tables."""
    header = {k: v for k, v in source.items() if k != "events"}
    require(set(header) == {"stream", "revision", "first", "last", "last_complete"}
            and label(header["stream"]) and label(header["revision"]), "bad provenance")
    events = source["events"]
    encode(source)  # Reject non-finite values and unpaired surrogates before writing.
    first, last = header["first"], header["last"]
    require(type(first) is type(last) is int and first >= 0 and isinstance(events, list)
            and events and len(events) == last - first + 1, "incomplete bounds")
    by_id, calls, results = {}, set(), set()
    for index, event in enumerate(events, first):
        key, kind, text = event["id"], event["kind"], event["text"]
        require(type(event["row"]) is int and event["row"] == index and label(key)
                and key not in by_id and isinstance(text, str), "bad row")
        require(isinstance(kind, str) and kind in KINDS, "unknown kind")
        require(event.get("compacted", False) is False, "compacted source")
        size = len(text.encode("utf-8"))
        require(event.get("truncated", False) is False and
                encode(event.get("size_bytes", size)) == encode(size), "incomplete payload")
        if kind in ("call", "result"):
            call = event.get("call_id")
            require(label(call), "missing call id")
            if kind == "call":
                require(call not in calls, "duplicate call")
                calls.add(call)
            else:
                require(call in calls, "unknown call")
                require(call not in results, "duplicate result")
                results.add(call)
        else:
            require("call_id" not in event, "unexpected call id")
        if kind == "echo":
            original = by_id[event["echo_of"]]
            require(original["kind"] == "ask" and original["text"] == text, "invalid echo")
        else:
            require("echo_of" not in event, "unexpected echo link")
        by_id[key] = event
    require(events[-1]["id"] == header["last_complete"], "wrong tail")
    return header, by_id


def _chunks(text, limit):
    raw = text.encode("utf-8")
    start = 0
    while start < len(raw):
        end = min(start + limit, len(raw))
        while end < len(raw) and raw[end] & 0xC0 == 0x80:
            end -= 1
        yield raw[start:end]
        start = end


def receipt(number, data, start):
    # One distinct routing slot per overflow part, scoped to this view.
    return dict(slot=f"{number}-{start}", start=start, end=start + len(data),
                sha256=hashlib.sha256(data).hexdigest())


def write_private(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output:
        output.write(data)


def pack(source, directory, limit):
    header, _ = expected(source)
    require(type(limit) is int and limit >= 4, "part size must fit a UTF-8 character")
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        raise InvalidView("output exists") from None
    rows, prefixes, bodies = [], {}, {}
    for event in source["events"]:
        fields = event.copy()
        text = fields.pop("text")
        if text not in bodies:
            parts = _chunks(text, limit)
            first = next(parts, b"")
            prefix = prefixes.setdefault(first.decode(), len(prefixes))
            offsets = []
            start = len(first)
            for data in parts:
                path = directory / f"{len(bodies)}-{start}.txt"
                write_private(path, data)
                offsets.append(receipt(len(bodies), data, start))
                start += len(data)
            bodies[text] = (len(bodies), [prefix, offsets])
        rows.append([fields.pop("row"), fields.pop("id"), fields.pop("kind"),
                     fields, bodies[text][0]])
    view = dict(header, version=1, part_bytes=limit, rows=rows, prefixes=list(prefixes),
                bodies=[body for _, body in bodies.values()])
    pending = directory / ".view.pending"
    write_private(pending, encode(view) + b"\n")
    _verify(source, pending)
    pending.rename(directory / "view.json")


def lookup(table, index):
    require(type(index) is int and 0 <= index < len(table), "invalid reference")
    return table[index]


def verify(source, directory):
    return _verify(source, directory / "view.json")


def _verify(source, manifest):
    header, oracle = expected(source)
    directory = manifest.parent
    view = read(manifest)
    rows, prefixes, bodies = (view.pop(k) for k in ("rows", "prefixes", "bodies"))
    limit = view.pop("part_bytes")
    require(type(limit) is int and limit >= 4 and encode(view) == encode(dict(header, version=1)),
            "revision or bounds mismatch")
    require(all(isinstance(t, list) for t in (rows, prefixes, bodies))
            and len(rows) == len(oracle), "incomplete view")

    files = {manifest.name}
    texts = []
    for number, body in enumerate(bodies):
        require(isinstance(body, list), "bad body")
        prefix, parts = body
        data = bytearray(lookup(prefixes, prefix), "utf-8")
        require(len(data) <= limit and isinstance(parts, list), "bad body")
        for part in parts:
            name = f"{number}-{len(data)}.txt"
            path = directory / name
            require(path.is_file() and not path.is_symlink(), "missing payload")
            piece = path.read_bytes()
            piece.decode("utf-8")
            require(0 < len(piece) <= limit and encode(part) == encode(receipt(number, piece, len(data))),
                    "bad range or payload digest")
            files.add(name)
            data.extend(piece)
        texts.append(data.decode("utf-8"))
    require(files == {p.name for p in directory.iterdir()}, "unexpected files")

    events = []
    for row, original in zip(rows, oracle.values()):
        require(isinstance(row, list), "bad row")
        index, key, kind, fields, body = row
        require(isinstance(fields, dict) and not fields.keys() & {"row", "id", "kind", "text"},
                "invalid metadata")
        event = dict(fields, row=index, id=key, kind=kind, text=lookup(texts, body))
        require(encode(event) == encode(original), "event mismatch")
        events.append(event)
    require({row[-1] for row in rows} == set(range(len(bodies)))
            and {body[0] for body in bodies} == set(range(len(prefixes))), "unused entries")
    return dict(header, events=events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="action")
    for action in ("pack", "verify"):
        cmd = commands.add_parser(action)
        cmd.add_argument("source", type=Path)
        cmd.add_argument("directory", type=Path)
        if action == "pack":
            cmd.add_argument("--part-bytes", type=int, default=4000)
    args = parser.parse_args()
    try:
        source = read(args.source)
        if args.action == "pack":
            pack(source, args.directory, args.part_bytes)
        else:
            restored = verify(source, args.directory)
            sys.stdout.buffer.write(encode(restored) + b"\n")
    except InvalidView as error:
        sys.exit(f"view-pack: {error}")
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError):
        # Never repeat content from a malformed stream in diagnostics.
        sys.exit("view-pack: invalid stream, view or path")


if __name__ == "__main__":
    main()
