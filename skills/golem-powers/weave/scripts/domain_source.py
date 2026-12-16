"""Read inventory copies without materializing uncompressed session files.

Domain corpus-manifest.json, sessions[].range_schema_version == 1:
  label is the verified native unit key. copies[] retains source_id, physical
  size and operation line numbers (one-based). decoded[source_id] holds the
  full decoded size and sha256, plus the admitted prefix's event count
  (events) and exclusive byte end (end). Future tails are verified but omitted.
  Iterate ranges in manifest order. For each, read primary[start:end] once
  from the named copy's decoded JSONL records, counting from zero.
  Framing: records are split on LF (0x0A) only; each record keeps its LF or CRLF ending.
  sources lists all copies sharing that branch and bytes[source_id] gives each one's
  half-open decoded byte interval, including original line endings. A branch
  never rejoins another. Object key order is irrelevant. Session size sums
  primary bytes, src names only the first primary. show-line counts logical
  records from one. A batch's range_manifest points back here by label.
  excluded_copies accounts for physical negatives, including empty files.
  edges preserves the census graph separately from shared ranges.
"""
import gzip
import hashlib
import json
import os
import stat
import zlib
from array import array
from contextlib import nullcontext
from decimal import Decimal, InvalidOperation
from itertools import groupby
from pathlib import Path

# Match the inventory's default record bound. Refuse oversized archives instead
# of treating a prefix as a complete session.
MAX_RECORD_BYTES = 32 * 1024 * 1024
MAX_SOURCE_BYTES = 1024 * 1024 * 1024


def _reject_constant(_):
    raise ValueError("non-JSON number")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def session_copy(session):
    """Resolve the selected physical copy, including its discovery-time digest."""
    src = session["src"]
    if "copies" not in session and src.endswith(".jsonl"):
        # Window discovery stores plain-file mtimes at whole-second precision.
        mtime = Path(src).stat().st_mtime
        if int(mtime) != session["mtime"]:
            raise ValueError("session source changed")
        return dict(session, mtime=mtime)
    matches = [c for c in session.get("copies", [])
               if c["src"] == src and c["source_id"] == session["source_id"]]
    if len(matches) != 1:
        raise ValueError("missing or ambiguous session source")
    expected = session.get("decoded_sha256")
    if src.endswith(".gz") and not expected:
        raise ValueError("missing decoded source digest; repeat discovery")
    return dict(matches[0], decoded_sha256=expected)


class SourceError(ValueError):
    """A decoder diagnostic safe to relay without paths or record contents."""


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field")
    return fields


def decoded_records(copy, *, allow_empty=False):
    """Yield exact bytes and parsed records. Exhaust to check the trailer."""
    try:
        yield from _records(copy, allow_empty)
    except ValueError as error:
        raise SourceError(str(error)) from None


def _records(copy, allow_empty):
    path = Path(copy["src"])
    if not path.is_absolute() or not path.name.endswith((".jsonl", ".jsonl.gz")):
        raise ValueError("unsupported domain source")
    expected = copy.get("decoded_sha256")
    digest = hashlib.sha256() if expected is not None else None
    try:
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or path.resolve(strict=True) != path or
                before.st_size != copy["size"] or before.st_mtime != copy["mtime"]):
            raise ValueError("domain source changed")
        if before.st_size > MAX_SOURCE_BYTES:
            raise ValueError("domain source too large")
        with path.open("rb") as raw:
            if _identity(os.fstat(raw.fileno())) != _identity(before):
                raise ValueError("domain source replaced")
            stream = gzip.GzipFile(fileobj=raw, mode="rb") if path.suffix == ".gz" else nullcontext(raw)
            with stream as source:
                total = 0
                while True:
                    line = source.readline(min(MAX_RECORD_BYTES, MAX_SOURCE_BYTES - total) + 1)
                    if not line:
                        break
                    total += len(line)
                    if len(line) > MAX_RECORD_BYTES or total > MAX_SOURCE_BYTES:
                        raise ValueError("decoded domain source exceeds limits")
                    try:
                        row = json.loads(line.decode("utf-8"), parse_constant=_reject_constant,
                                         parse_float=Decimal, object_pairs_hook=_unique_fields)
                        if not isinstance(row, dict):
                            raise ValueError
                    except (ValueError, InvalidOperation, RecursionError):
                        raise ValueError("invalid domain JSONL record") from None
                    if digest is not None:
                        digest.update(line)
                    yield line, row
                if not total and not allow_empty:
                    raise ValueError("empty domain source")
        if _identity(path.lstat()) != _identity(before):
            raise ValueError("domain source changed during import")
        if digest is not None and digest.hexdigest() != expected:
            raise ValueError("decoded source digest mismatch")
    except (OSError, EOFError, zlib.error):
        raise ValueError("unreadable or corrupt domain source") from None


def decoded_lines(copy):
    """Yield exact JSONL bytes, including line endings."""
    for line, _ in decoded_records(copy):
        yield line


def _exact(value):
    # Tag containers too, so no user-supplied array can impersonate a number.
    # JSON float -> binary64 would silently collapse nearby decimal values.
    if isinstance(value, Decimal):
        return ("decimal", str(value))
    if isinstance(value, list):
        return ("array", [_exact(v) for v in value])
    if isinstance(value, dict):
        return ("object", {k: _exact(v) for k, v in value.items()})
    return value


class CopyIndex:
    """Build evidence during admission. Keep no bodies or per-line keys for singletons."""

    def __init__(self, compare):
        self.digest = hashlib.sha256()
        self.size = self.count = self.end = 0
        self.events = [] if compare else None
        self.offsets = array("Q", [0])

    def add(self, line, row, future):
        self.digest.update(line)
        self.size += len(line)
        if future:
            return
        if self.end != self.size - len(line):
            raise ValueError("non-prefix census window")
        self.end = self.size
        self.count += 1
        if self.events is not None:
            key = json.dumps(_exact(row), sort_keys=True, separators=(",", ":"), allow_nan=False)
            self.events.append(hashlib.sha256(key.encode()).hexdigest())
            self.offsets.append(self.end)


def range_plan(unit, indexes):
    """Only called after every physical source proved the same native key and origin."""
    from weave_copies import plan_copies

    key = unit["unit_id"]
    # Stable planner names preserve plain-first ties without depending on enumeration.
    names = {str(int(c["src"].endswith(".gz"))) + c["src"]: c["source_id"] for c in unit["copies"]}
    if len(names) == 1:
        sid, = names.values()
        index = indexes[sid]
        ranges = [dict(lineage=key, primary=sid, sources=[sid], start=0, end=index.count,
                       bytes={sid: [0, index.end]})]
    else:
        plan = plan_copies([dict(source=name, lineage=dict(status="proven", id=key),
                                 events=indexes[sid].events) for name, sid in names.items()])
        if plan["unresolved"] or not plan["ranges"]:
            raise ValueError("unresolved domain copies")
        ranges = plan["ranges"]
        for span in ranges:
            span["primary"] = names[span["primary"]]
            span["sources"] = [names[name] for name in span["sources"]]
            span["bytes"] = {sid: [indexes[sid].offsets[i] for i in (span["start"], span["end"])]
                             for sid in span["sources"]}
    decoded = {sid: dict(size=i.size, sha256=i.digest.hexdigest(), events=i.count, end=i.end)
               for sid, i in sorted(indexes.items())}
    return dict(range_schema_version=1, ranges=ranges, decoded=decoded)


def primary_lines(session):
    """Read manifest-order primaries. Validate each used stream through EOF before publication."""
    if "range_schema_version" not in session and "ranges" not in session:
        yield from decoded_lines(session_copy(session))
        return
    if session.get("range_schema_version") != 1 or not session.get("ranges"):
        raise ValueError("invalid range plan")
    copies = {c["source_id"]: c for c in session["copies"]}
    for sid, spans in groupby(session["ranges"], key=lambda s: s["primary"]):
        copy = dict(copies[sid], decoded_sha256=session["decoded"][sid]["sha256"])
        lines = decoded_lines(copy)
        cursor = offset = 0
        for span in spans:
            start, end = span["start"], span["end"]
            if (span["lineage"] != session["label"] or sid not in span["sources"] or
                    not cursor <= start < end <= session["decoded"][sid]["events"]):
                raise ValueError("invalid primary range")
            while cursor < end:
                line = next(lines, None)
                if line is None:
                    raise ValueError("truncated primary range")
                if cursor == start:
                    first = offset
                if cursor >= start:
                    yield line
                offset += len(line)
                cursor += 1
            if span["bytes"][sid] != [first, offset]:
                raise ValueError("invalid primary byte boundaries")
        for _ in lines:
            pass
