#!/usr/bin/env python3
"""Publish one masked, verified view of a held Codex census unit.

Run with python3 -I -B. Supply a trusted screening receipt digest independently.
--root is the trusted scanner installation, --run contains entry/release-pin.json,
--selection contains checks.json and inventory/domain-units.jsonl. --screen names
screen.json beside rescan.json. --output must already be private under the run.
The only publication is OUTPUT/U####/view.json. --split instead writes
part-k-of-N directories and parts.json when masked bodies exceed the size
bound; without the flag the publication stays one view. Exit 2 always means hold.
`--counts` reads one proof JSON object per stdin line and prints counts only.
"""
import argparse
from contextlib import redirect_stdout, suppress
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import privacy_gate as gate
import redact_projection
import view_pack

BOUND = 300_000
SCANNERS = ("redact-secrets", "redact-email", "shapes", "widened")
CLASSES = (*SCANNERS, "cred-shapes")
CORE = Path("pilot/tool")
EXTRA = Path("phase2/claude-stages/tool")
HISTORY = Path("side/hotvals/HASHES.json")
# ASCII equivalents of the LC_ALL=C expressions in privacy_gate.scan.
WIDENED = re.compile(rb"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
                     rb"|sk_live_[a-zA-Z0-9_]{8,}|xox[a-z]-[-a-zA-Z0-9]{8,}|glpat-[-_a-zA-Z0-9]+")

# Port of d1gate1599r3.py (cred-shapes-1599). Views are never gate receipts,
# so the reader's path-specific counter exemption does not apply.
EDGE = rb'(?:(?<![a-zA-Z0-9_-])|(?<=\\[nrt]))'
NAME = re.compile(EDGE + rb'(?:[a-z0-9]+[-_]){0,8}'
                  rb'(?:password|passwd|pwd|secret|token|api[-_]?key|access[-_]?key|private[-_]?key)'
                  rb'(?:[-_](?:access[-_])?key)?[\\\x22\x27]*(?P<separator>[ \t]*[:=][ \t]*)(?=\S)', re.I)
JWT = re.compile(EDGE + rb'eyJ[a-zA-Z0-9_-]*\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+')
URL = re.compile(rb'[a-zA-Z][a-zA-Z0-9+.-]{0,31}:(?:\\?/){2}(?P<authority>[^/?#\s\x22\x27<>]+)')
DELIMITER = re.compile(rb'''[\s,;&"'}\]]|\\[nrt]''')


def value_end(data, start):
    # Quoted values can contain spaces, punctuation and escaped quotes.
    for quote in (b'"', b"'", br'\"', br"\'"):
        if data.startswith(quote, start):
            slashes = 0
            for pos in range(start + len(quote), len(data)):
                if data[pos] == ord("\\"):
                    slashes += 1
                    continue
                # An outer JSON string doubles each backslash and adds one
                # before the quote. Three backslashes mean an embedded quote.
                closes = slashes % 2 == 0 if len(quote) == 1 else slashes % 4 == 1
                if data[pos] == quote[-1] and closes:
                    return pos + 1
                slashes = 0
            return len(data)
    delimiter = DELIMITER.search(data, start)
    return delimiter.start() if delimiter else len(data)


def cred_shapes(data):
    """Yield byte ranges only. Never retain a matched value in diagnostics."""
    for match in NAME.finditer(data):
        # Keep the name. The separator must go too, since even the opening
        # angle bracket of a replacement marker satisfies r3's lookahead.
        yield match.start("separator"), value_end(data, match.end())
    for match in JWT.finditer(data):
        yield match.span()
    for match in URL.finditer(data):
        start, end = match.span("authority")
        at = data.rfind(b"@", start, end)
        if at > start:
            colon = data.find(b":", start, at)
            if colon >= start:
                yield colon + 1, at


def inside(path, parent):
    gate.require(path.is_absolute() and path.resolve(strict=True) == path and parent in path.parents)
    return path


def checked(path, digest):
    data = gate.read_regular(path)
    gate.require(gate.digest(data) == digest)
    return data


def parse(data):
    return json.loads(data, object_pairs_hook=gate.unique)


def select(args):
    screen = parse(checked(args.screen, args.screen_sha256))
    gate.require(screen["exit"] == 0 and screen["pin_before"] == screen["pin_after"])
    pin = parse(checked(args.run / "entry/release-pin.json", screen["pin_before"]))
    rescan = parse(checked(args.screen.with_name("rescan.json"), screen["rescan"]))
    checks = parse(checked(args.selection / "checks.json", screen["checks"]))
    scripts = pin["scripts"]
    gate.require(rescan["checks"] == screen["checks"] and rescan["gate"] == scripts["privacy_gate.py"]
                 and checks["selector"] == scripts["condense.py"] and checks["decoder"] == scripts["domain_source.py"])

    def only(report):
        row, = [r for r in report["rows"] if r["unit"] == args.unit]
        return row

    hold, prior, wanted = only(screen), only(rescan), only(checks)
    pos = hold["receipt_row_zero_based"]
    gate.require(type(pos) is int and pos >= 0 and rescan["rows"][pos] == prior
                 and hold["status"] == "held" and hold["scanner"] in SCANNERS
                 and prior["receipt"] == dict(admitted=False, blocked=hold["scanner"])
                 and prior["events"] == wanted["events"] and hold["body_bytes"] == wanted["body_bytes"]
                 and wanted["flags"] == [])
    raw = checked(args.selection / "inventory/domain-units.jsonl", checks["input_sha256"])
    units = sorted(map(parse, raw.splitlines()), key=lambda u: u["unit_id"])
    number = int(args.unit[1:])
    gate.require(0 < number <= len(units) and len({u["unit_id"] for u in units}) == len(units))
    unit = units[number - 1]
    copy, = unit["copies"]
    gate.require(unit["schema_version"] == 1 and unit["mac"] == "M4" and unit["provider"] == "codex"
                 and unit["reasons"] and unit["uncertainty"] == [] and copy["uncertainty"] == [])
    return pin, unit, wanted, hold["scanner"]


def scanners(args, pin):
    versions = pin["scanner_versions"]
    gate.require(set(versions) == set(gate.clean_reports(1)) | {"gate", "grep"})
    gate.require(versions["gate"] == pin["scripts"]["privacy_gate.py"])
    checked(Path(gate.__file__), versions["gate"])
    checked(gate.GREP, versions["grep"])
    paths = {}
    for name in gate.clean_reports(1):
        folder = EXTRA if name in ("shapes", "hotvals") else CORE
        path = inside(args.root / folder / (name + ".py"), args.root)
        checked(path, versions[name])
        paths[name] = path
    index = pin["index"]
    gate.require(datetime.fromisoformat(index["built_utc"].replace("Z", "+00:00")) >=
                 datetime.fromisoformat(index["required_since"].replace("Z", "+00:00")))
    checked(inside(args.run / index["receipt"], args.run), index["receipt_sha256"])
    indices = [(Path(index["path"]), index["sha256"]), (HISTORY, index["historical_sha256"])]
    for relative, digest in indices:
        path = inside(gate.local(args.root, relative), args.root)
        gate.require(gate.digest(gate.read_index(path)) == digest)
    return paths, indices


def definitions(path):
    # Two pinned CLI scanners run at import. Give them zero files, suppress their
    # count banners and use only their compiled rules, never their file writers.
    previous = sys.argv
    try:
        sys.argv = [str(path), "count"]
        with redirect_stdout(io.StringIO()):
            return runpy.run_path(str(path))
    finally:
        sys.argv = previous


class Rules:
    def __init__(self, paths):
        self.secret = definitions(paths["redact-secrets"])
        self.email = definitions(paths["redact-email"])
        self.shapes = definitions(paths["shapes"])["RX"]

    def spans(self, text):
        data = text.encode()
        for start, end in cred_shapes(data):
            yield start, end, "cred-shapes"
        for match in gate.ATTACHMENT.finditer(data):
            yield (*match.span("token"), "widened")
        for match in WIDENED.finditer(data):
            yield (*match.span(), "widened")
        for pattern in self.shapes.values():
            for match in pattern.finditer(data):
                yield (*match.span(), "shapes")
        # Convert Unicode offsets to bytes once, including non-ASCII context.
        hits = []
        for _, pattern in self.secret["PATTERNS"]:
            for match in pattern.finditer(text):
                if not self.secret["SAFE"].match(match[2]):
                    hits.append((*match.span(2), "redact-secrets"))
        for match in self.email["EMAIL"].finditer(text):
            if not self.email["keep"](*match.groups()):
                hits.append((*match.span(), "redact-email"))
        if hits:
            offsets = [0]
            for char in text:
                offsets.append(offsets[-1] + len(char.encode()))
            for start, end, name in hits:
                yield offsets[start], offsets[end], name

    def mask(self, text, counts):
        # Collect first so a narrower match cannot hide a longer overlapping one.
        raw, cursor, pieces = text.encode(), 0, []
        for start, end, name in sorted(self.spans(text)):
            counts[name] += 1
            if start > cursor:
                pieces.append(raw[cursor:start])
            pieces.append(f"<redacted:{name}>".encode())
            cursor = max(cursor, end)
        pieces.append(raw[cursor:])
        return b"".join(pieces).decode()

    def counts(self, text):
        result = dict.fromkeys(CLASSES, 0)
        for _, _, name in self.spans(text):
            result[name] += 1
        return result


def verify(args, pin, indices, files):
    expected = [{"sha256": gate.digest(f.read_bytes())} for f in files]
    for index, digest in indices:
        result = gate.scan(argparse.Namespace(root=args.root, tools=CORE, extra_tools=EXTRA,
                           index=index, files=files, audience="reader"))
        gate.require(result["admitted"] is True and len(result["groups"]) == 9
                     and result["versions"] == dict(pin["scanner_versions"], index=digest)
                     and result["files"] == expected)
    scanners(args, pin)
    gate.require(expected == [{"sha256": gate.digest(f.read_bytes())} for f in files])
    return expected[0]["sha256"]


class Hold(Exception):
    """A policy hold without an underlying scanner or decoder exception."""


def body_len(events):
    return len("".join(event["text"] + "\n" for event in events).encode())


def slice_source(source, start, end):
    events = source["events"][start:end]
    return dict(stream=source["stream"], revision=source["revision"],
                first=events[0]["row"], last=events[-1]["row"],
                last_complete=events[-1]["id"], events=events)


def closed_slice(events, start, end):
    """A part must keep each call with its result and each echo with its ask."""
    chunk = events[start:end]
    if not chunk:
        return False
    ids = {event["id"] for event in chunk}
    calls = [event["call_id"] for event in chunk if event["kind"] == "call"]
    results = [event["call_id"] for event in chunk if event["kind"] == "result"]
    if len(calls) != len(set(calls)) or set(calls) != set(results):
        return False
    return all(event["kind"] != "echo" or event.get("echo_of") in ids for event in chunk)


def view_within_bound(part, directory):
    view_pack.pack(part, directory, BOUND)
    view_pack.verify(part, directory)
    return (directory / "view.json").stat().st_size <= BOUND


def plan_ranges(source, scratch):
    """Contiguous ranges of at most BOUND body bytes whose packed views fit.

    Cut at a turn boundary when the whole turn fits. A turn that does not fit
    is cut at a closed event boundary. One event that cannot fit returns None.
    """
    events = source["events"]
    starts = [i for i, event in enumerate(events)
              if i == 0 or event["turn_id"] != events[i - 1]["turn_id"]]
    starts.append(len(events))
    attempt = 0

    def trial(start, end):
        nonlocal attempt
        if body_len(events[start:end]) > BOUND or not closed_slice(events, start, end):
            return False
        attempt += 1
        return view_within_bound(slice_source(source, start, end), scratch / f"t{attempt}")

    atoms = []
    for begin, finish in zip(starts, starts[1:]):
        if trial(begin, finish):
            atoms.append((begin, finish))
            continue
        cursor = begin
        while cursor < finish:
            best = None
            end = cursor + 1
            while end <= finish:
                if not closed_slice(events, cursor, end):
                    end += 1
                    continue
                if body_len(events[cursor:end]) > BOUND or not trial(cursor, end):
                    break
                best = end
                end += 1
            if best is None:
                return None
            atoms.append((cursor, best))
            cursor = best
    ranges = []
    index = 0
    while index < len(atoms):
        start, end = atoms[index]
        nxt = index + 1
        while nxt < len(atoms) and trial(start, atoms[nxt][1]):
            end = atoms[nxt][1]
            nxt += 1
        ranges.append((start, end))
        index = nxt
    cursor = 0
    for start, end in ranges:
        if start != cursor:
            return None
        cursor = end
    if cursor != len(events) or len(ranges) < 2:
        return None
    return ranges


def publish_split(args, proof, source, rules, pin, indices):
    dest = args.output / args.unit
    with tempfile.TemporaryDirectory(dir=args.output) as tmp:
        root = Path(tmp)
        scratch = root / "scratch"
        stage = root / "stage"
        scratch.mkdir(mode=0o700)
        stage.mkdir(mode=0o700)
        proof["reason"] = "size"
        ranges = plan_ranges(source, scratch)
        if not ranges:
            proof["bound"] = BOUND
            raise Hold
        sizes, entries = [], []
        count = len(ranges)
        for number, (start, end) in enumerate(ranges, 1):
            part = slice_source(source, start, end)
            text = "".join(event["text"] + "\n" for event in part["events"])
            proof["reason"] = "residual"
            for sample in (text, view_pack.encode(part).decode()):
                proof["after"] = rules.counts(sample)
                if any(proof["after"].values()):
                    raise Hold
            directory = stage / f"part-{number}-of-{count}"
            proof["reason"] = "view"
            view_pack.pack(part, directory, BOUND)
            gate.require(view_pack.verify(part, directory) == part)
            data = (directory / "view.json").read_bytes()
            if len(data) > BOUND:
                proof.update(reason="size", bound=BOUND, bytes=len(data))
                raise Hold
            proof["after"] = rules.counts(data.decode())
            if any(proof["after"].values()):
                proof["reason"] = "residual"
                raise Hold
            joined = scratch / f"joined-{number}.txt"
            view_pack.write_private(joined, text.encode())
            proof["reason"] = "gate"
            digest = verify(args, pin, indices, [directory / "view.json", joined])
            gate.require((directory / "view.json").read_bytes() == data and joined.read_bytes() == text.encode())
            sizes.append(len(data))
            entries.append(dict(part=number, of=count, first=part["first"], last=part["last"],
                                bytes=len(data), digest=digest))
        manifest = stage / "parts.json"
        view_pack.write_private(manifest, view_pack.encode(dict(version=1, parts=entries)) + b"\n")
        digest = gate.digest(manifest.read_bytes())
        gate.require(not os.path.lexists(dest))
        stage.rename(dest)
    proof.pop("reason")
    proof.pop("step")
    proof.update(exit=0, parts=count, part_bytes=sizes, bytes=sum(sizes), sha256=digest)


def build(args, proof):
    proof["reason"] = "scope"
    gate.require(sys.flags.isolated and sys.dont_write_bytecode and args.run.is_dir()
                 and "docs.local" in args.run.parts[:-1])
    gate.require(args.root.resolve(strict=True) == args.root and args.run.resolve(strict=True) == args.run)
    inside(args.screen, args.run)
    inside(args.selection, args.run)
    inside(args.output, args.run)
    gate.require(args.output.is_dir() and args.output.stat().st_mode & 0o777 == 0o700)
    dest = args.output / args.unit
    gate.require(not os.path.lexists(dest))
    proof["reason"] = "selection"
    pin, unit, wanted, held = select(args)
    proof["reason"] = "scanner"
    paths, indices = scanners(args, pin)
    rules = Rules(paths)
    proof["reason"] = "record"
    source = redact_projection.project(unit, wanted, proof)
    proof["step"] = "mask"
    before = dict.fromkeys(CLASSES, 0)
    for row in source["events"]:
        for key in ("text", "tool"):
            if key in row:
                row[key] = rules.mask(row[key], before)
        row["size_bytes"] = len(row["text"].encode())
    proof["step"] = "expected"
    view_pack.expected(source)
    proof["before"] = before
    proof["reason"] = "scanner"
    gate.require(before[held] > 0)
    bodies = "".join(row["text"] + "\n" for row in source["events"])
    proof["reason"] = "residual"
    for text in (bodies, view_pack.encode(source).decode()):
        proof["after"] = rules.counts(text)
        if any(proof["after"].values()):
            raise Hold
    proof["bytes"] = len(bodies.encode())
    if proof["bytes"] > BOUND:
        if not args.split:
            proof.update(reason="size", bound=BOUND)
            raise Hold
        publish_split(args, proof, source, rules, pin, indices)
        return
    proof["reason"] = "view"
    with tempfile.TemporaryDirectory(dir=args.output) as tmp:
        stage = Path(tmp)
        view = stage / "view"
        view_pack.pack(source, view, BOUND)
        gate.require(view_pack.verify(source, view) == source)
        manifest = view / "view.json"
        data = manifest.read_bytes()
        proof["bytes"] = len(data)
        if len(data) > BOUND:
            proof.update(reason="size", bound=BOUND)
            raise Hold
        proof["after"] = rules.counts(data.decode())
        if any(proof["after"].values()):
            proof["reason"] = "residual"
            raise Hold
        # Check decoded text as well as its JSON representation, including joins.
        joined = stage / "joined.txt"
        view_pack.write_private(joined, bodies.encode())
        proof["reason"] = "gate"
        digest = verify(args, pin, indices, [manifest, joined])
        gate.require(manifest.read_bytes() == data and joined.read_bytes() == bodies.encode())
        gate.require(not os.path.lexists(dest))
        view.rename(dest)
    proof.pop("reason")
    proof.pop("step")
    proof.update(exit=0, parts=1, sha256=digest)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("arguments")


def _sites(namespace):
    return {f"{fn.__name__}:{line}" for fn in namespace.values()
            if getattr(fn, "__globals__", None) is namespace
            for _, _, line in fn.__code__.co_lines() if line}


def batch_counts(lines):
    """Count held reports by site and type, plus reported unmatched keys by category."""
    histogram = {}
    reasons = {"arguments", "scope", "selection", "scanner", "record", "residual", "size", "view", "gate"}
    sites = _sites(globals()) | _sites(redact_projection.__dict__)
    allowed = redact_projection.RECORD_TYPES | redact_projection.PAYLOAD_TYPES
    for line in lines:
        report = json.loads(line)
        if report.get("exit") == 0:
            continue
        reason, at = report["reason"], report["at"]
        redact_projection.require(reason in reasons and at in sites)
        if at.split(":", 1)[0] in redact_projection.ITEM_SITES:
            label = redact_projection.item_type(report.get("item_type"))
        else:
            kind = report.get("record_type")
            label = kind if isinstance(kind, str) and kind in allowed else "other"
        bucket = histogram.setdefault(reason, {}).setdefault(at, {})
        count_hold(bucket, label, report.get("mirror_mismatches"))
    return {"histogram": histogram}


def main():
    os.umask(0o077)
    # Include setup in project and final validation/publication in expected.
    proof = dict(exit=2, parts=0, reason="arguments", step="project")
    parser = Parser(description=__doc__)
    for key in ("root", "run", "selection", "screen", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--unit", required=True)
    parser.add_argument("--screen-sha256", required=True)
    parser.add_argument("--split", action="store_true",
                        help="cut a unit over the size bound into turn-aligned parts")
    try:
        if sys.argv[1:] == ["--counts"]:
            print(json.dumps(batch_counts(sys.stdin), sort_keys=True))
            return 0
        args = parser.parse_args()
        gate.require(re.fullmatch("U[0-9]{4}", args.unit))
        proof["unit"] = args.unit
        build(args, proof)
    except (Exception, SystemExit) as exc:
        proof["error"] = type(exc).__name__
        located = redact_projection.diagnostic(exc)
        if located:
            proof.update(located)
        if hasattr(exc, "item_type"):
            proof["item_type"] = redact_projection.item_type(exc.item_type)
        # Location is optional. A failed path lookup must never expose the traceback.
        with suppress(Exception):
            # Follow the traceback inward without formatting source, paths or values.
            scripts = Path(__file__).resolve().parent
            frame = exc.__traceback__
            caller = site = None
            while frame:
                code = frame.tb_frame.f_code
                if Path(code.co_filename).resolve().parent == scripts:
                    caller, site = site, frame
                frame = frame.tb_next
            # A shared raising helper would collapse distinct checks to one line.
            if caller and site.tb_frame.f_code.co_name in ("require", "need"):
                site = caller
            # Keep a projection frame's own site. Do not replace it with a callee.
            if site is not None and "at" not in proof:
                proof["at"] = f"{site.tb_frame.f_code.co_name}:{site.tb_lineno}"
    print(json.dumps(proof, sort_keys=True))
    return proof["exit"]


def count_hold(bucket, label, account):
    bucket[label] = bucket.get(label, 0) + 1
    entries = account.get("entries") if isinstance(account, dict) else None
    if isinstance(entries, list):
        for entry in entries[:redact_projection.MIRROR_LIMIT]:
            category = entry.get("category") if isinstance(entry, dict) else None
            if isinstance(category, str) and category in redact_projection.MIRROR_CATEGORIES:
                bucket[category] = bucket.get(category, 0) + 1


if __name__ == "__main__":
    sys.exit(main())
